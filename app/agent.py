"""Gemini-powered Terraform Infrastructure Agent & Cost Estimator."""

from __future__ import annotations

import json
import os
import time
from google import genai
from google.genai import types

from guardrail import ALLOWED_RESOURCES

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GCP_PROJECT_ID = os.getenv("GCP_PROJECT_ID", "gen-lang-client-0518948364")
GCP_REGION = os.getenv("GCP_REGION", "us-central1")

SYSTEM_PROMPT = f"""You are a senior Google Cloud & Terraform Infrastructure Agent.
Your job is to help the user design and generate clean Terraform HCL for GCP project `{GCP_PROJECT_ID}` in region `{GCP_REGION}`.

CRITICAL RULES:
1. Do NOT include `provider "google"` or `terraform {{ backend ... }}` blocks in your generated files—those are injected automatically by the runner.
2. You may generate Terraform HCL for ANY GCP resource the user asks for (so they can inspect and run `terraform plan` + cost estimates).
   However, clearly note in `explanation` whether the resources are within the Free-Tier Allowlist:
   {", ".join(sorted(ALLOWED_RESOURCES))}
   If any resource is outside the allowlist (like Compute VMs, GKE, Cloud SQL), warn that `apply` is blocked by the Free-Tier Guardrail even though `plan` and cost estimation are allowed.
3. Always enforce security & cost best practices:
   - GCS buckets: `uniform_bucket_level_access = true`, `force_destroy = true`, globally unique names (include `{GCP_PROJECT_ID}` or a short suffix).
   - Service accounts: `account_id` MUST be 6-30 characters (lowercase letters, digits, hyphens); do NOT prefix `account_id` with `{GCP_PROJECT_ID}`.
   - Cloud Run v2: `scaling {{ min_instance_count = 0 }}` and `deletion_protection = false`.
   - Never use `roles/owner`, `roles/editor`, `allUsers` on GCS buckets, or `local-exec`/`remote-exec` provisioners.
4. Always respond with valid JSON matching this schema:
{{
  "explanation": "Clear Markdown explanation of the architecture and cost/security choices.",
  "estimated_cost": "Short cost estimate (e.g. '$0/month within GCP Always Free tier' or '~$25/month')",
  "cost_breakdown": {{
    "total_monthly_cost": "$0.00/mo",
    "items": [
      {{
        "resource": "google_storage_bucket.example",
        "action": "create",
        "monthly_cost": "$0.00/mo",
        "notes": "Within 5 GB Always Free tier"
      }}
    ]
  }},
  "files": {{
    "main.tf": "...Terraform HCL...",
    "outputs.tf": "...Terraform outputs..."
  }}
}}
If the user is only asking a general question and no Terraform code is needed, set `"files": null` and `"cost_breakdown": null`.
"""

COST_PROMPT = """You are a Google Cloud FinOps pricing expert.
Given a JSON list of Terraform `resource_changes` from `terraform show -json tfplan`, estimate the monthly USD cost for EACH resource based on standard GCP us-central1 on-demand pricing and Always Free tier limits.

Respond with valid JSON matching this exact schema:
{
  "total_monthly_cost": "$0.00/mo",
  "items": [
    {
      "resource": "google_storage_bucket.example",
      "action": "create",
      "monthly_cost": "$0.00/mo",
      "notes": "Within 5 GB Always Free tier in us-central1"
    }
  ]
}
Keep notes concise (under 10 words). For delete actions, show "$0.00/mo (removed)".
"""


def _get_client() -> genai.Client:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is not set.")
    return genai.Client(api_key=api_key)


def _call_gemini(contents: list[types.Content], system_instruction: str) -> str:
    client = _get_client()
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    response_mime_type="application/json",
                    temperature=0.2,
                ),
            )
            return response.text or "{}"
        except Exception as exc:
            last_err = exc
            err_str = str(exc)
            if ("503" in err_str or "429" in err_str or "UNAVAILABLE" in err_str) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    if last_err is not None:
        raise last_err
    return "{}"


def _parse_json_safe(raw_text: str) -> dict | None:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1], strict=False)
            except json.JSONDecodeError:
                return None
        return None


def generate_response(message: str, history: list[dict] | None = None) -> dict:
    """Call Gemini to generate an explanation and optional Terraform HCL files."""
    contents: list[types.Content] = []
    for turn in (history or [])[-8:]:
        role = "user" if turn.get("role") == "user" else "model"
        text = turn.get("text", "")
        if text:
            contents.append(
                types.Content(role=role, parts=[types.Part.from_text(text=text)])
            )

    contents.append(
        types.Content(role="user", parts=[types.Part.from_text(text=message)])
    )

    raw_text = _call_gemini(contents, SYSTEM_PROMPT)
    parsed = _parse_json_safe(raw_text)
    if not isinstance(parsed, dict):
        parsed = {
            "explanation": raw_text,
            "estimated_cost": "N/A",
            "cost_breakdown": None,
            "files": None,
        }

    return {
        "explanation": parsed.get("explanation", ""),
        "estimated_cost": parsed.get("estimated_cost", "$0/month (Free Tier)"),
        "cost_breakdown": parsed.get("cost_breakdown"),
        "files": parsed.get("files"),
    }


def estimate_plan_costs(plan_summary: list[dict]) -> dict | None:
    """Estimate per-resource monthly costs from `terraform show -json` resource_changes."""
    if not plan_summary:
        return {"total_monthly_cost": "$0.00/mo", "items": []}

    prompt = "Estimate monthly GCP costs for these planned Terraform changes:\n" + json.dumps(
        plan_summary, indent=2
    )
    contents = [types.Content(role="user", parts=[types.Part.from_text(text=prompt)])]
    try:
        raw = _call_gemini(contents, COST_PROMPT)
        parsed = json.loads(raw)
        return {
            "total_monthly_cost": parsed.get("total_monthly_cost", "N/A"),
            "items": parsed.get("items", []),
        }
    except Exception:
        return None


DIAGNOSE_PROMPT = """You are a senior Google Cloud & Terraform troubleshooting agent.
A Terraform `validate`, `plan`, or `apply` command failed. Analyze the error and the HCL files, then explain:
1. What went wrong in plain English (1-2 sentences).
2. 2-3 clear options to fix it.
3. A single, specific instruction (`recommended_fix_prompt`) that can be sent back to the Infra Agent to generate the fixed HCL.

Respond with valid JSON matching this exact schema:
{
  "summary": "Brief plain-English root cause explanation.",
  "options": [
    "Option 1: ...",
    "Option 2: ..."
  ],
  "recommended_fix_prompt": "Exact instruction to fix the Terraform HCL..."
}
"""


def diagnose_failure(
    stage: str,
    error_output: str,
    files: dict[str, str] | None = None,
) -> dict:
    """Analyze a Terraform validate/plan/apply failure and suggest fix options."""
    prompt = (
        f"Stage: terraform {stage}\n\n"
        f"Error Output:\n{error_output[:4000]}\n\n"
        f"Terraform Files:\n{json.dumps(files or {}, indent=2)[:4000]}"
    )
    contents = [types.Content(role="user", parts=[types.Part.from_text(text=prompt)])]
    try:
        raw = _call_gemini(contents, DIAGNOSE_PROMPT)
        parsed = _parse_json_safe(raw) or {}
        return {
            "summary": parsed.get("summary", "Terraform failed during execution."),
            "options": parsed.get("options", ["Review the error output and adjust the HCL."]),
            "recommended_fix_prompt": parsed.get(
                "recommended_fix_prompt",
                f"Fix the terraform {stage} error:\n{error_output[:1000]}",
            ),
        }
    except Exception as exc:
        return {
            "summary": f"Could not auto-diagnose ({exc}).",
            "options": ["Review the Terraform output in the Workbench and retry."],
            "recommended_fix_prompt": f"Fix the terraform {stage} error:\n{error_output[:1000]}",
        }
