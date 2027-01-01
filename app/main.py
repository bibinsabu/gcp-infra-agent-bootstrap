"""FastAPI server for the Hybrid GCP Terraform Infra Agent."""

from __future__ import annotations

import hmac
import os
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

import agent
import diagram
import github_client
import guardrail
import session_store
import tf_runner

app = FastAPI(title="GCP Infra Agent", version="1.0.0")
INDEX_HTML = Path(__file__).parent / "templates" / "index.html"


class ChatRequest(BaseModel):
    message: str
    history: list[dict] = []
    session_id: str | None = None


class FilesRequest(BaseModel):
    files: dict[str, str]
    session_id: str | None = None


class PRRequest(BaseModel):
    files: dict[str, str]
    title: str
    description: str = ""
    session_id: str | None = None


class ApplyRequest(BaseModel):
    files: dict[str, str] | None = None
    session_id: str | None = None
    title: str = "Add applied GCP infrastructure"
    description: str = ""
    auto_pr: bool = True


class DestroyRequest(BaseModel):
    session_id: str | None = None


class DiagnoseRequest(BaseModel):
    stage: str
    error_output: str
    files: dict[str, str] | None = None


def _build_pr_summary(description: str, resources: list[str], files: dict[str, str]) -> str:
    resources_md = "\n".join(f"- `{r}`" for r in resources) or "- None"
    files_md = "\n".join(f"- `{f}`" for f in files.keys())
    return (
        f"{description.strip()}\n\n"
        f"### Resources to Create\n{resources_md}\n\n"
        f"### Terraform Files\n{files_md}"
    ).strip()


def _require_admin(x_admin_pin: str | None) -> None:
    expected = os.getenv("ADMIN_PIN", "").strip()
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="ADMIN_PIN is not configured on the server.",
        )
    if not x_admin_pin or not hmac.compare_digest(x_admin_pin.strip(), expected):
        raise HTTPException(status_code=401, detail="Invalid or missing Admin PIN.")


@app.get("/")
async def index():
    return FileResponse(INDEX_HTML)


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.post("/api/auth/verify")
async def verify_pin(x_admin_pin: str | None = Header(default=None)):
    _require_admin(x_admin_pin)
    return {"authenticated": True}


@app.get("/api/config")
async def get_config():
    return {
        "project_id": tf_runner.GCP_PROJECT_ID,
        "region": tf_runner.GCP_REGION,
        "github_repo": os.getenv("GITHUB_REPO", "bibinsabu/gcp-infra-deployments"),
        "github_enabled": bool(os.getenv("GITHUB_TOKEN", "").strip()),
        "allowlist": sorted(guardrail.ALLOWED_RESOURCES),
    }


@app.get("/api/state")
async def get_state(session_id: str | None = None):
    return {
        "resources": tf_runner.list_state(session_id) if session_id else [],
        "all": tf_runner.list_all_states(),
    }


@app.get("/api/state/all")
async def get_all_states():
    return tf_runner.list_all_states()


@app.get("/api/sessions")
async def list_sessions():
    return {"sessions": session_store.list_sessions()}


@app.get("/api/sessions/{session_id}")
async def get_session(session_id: str):
    sess = session_store.get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found.")
    return sess


@app.delete("/api/sessions/{session_id}")
async def delete_session(session_id: str, x_admin_pin: str | None = Header(default=None)):
    _require_admin(x_admin_pin)
    deleted = session_store.delete_session(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found.")
    return {"deleted": True, "session_id": session_id}


@app.post("/api/chat")
async def chat(req: ChatRequest):
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    try:
        result = agent.generate_response(req.message, req.history)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Agent error: {exc}") from exc

    files = result.get("files")
    guardrail_res = None
    validation_res = None

    if files:
        guardrail_obj = guardrail.check_files(files, enforce_allowlist=False)
        guardrail_res = guardrail_obj.to_dict()
        validation_res = tf_runner.format_and_validate(files)
        files = validation_res.get("formatted_files", files)

        # Auto-heal once if terraform validate fails
        if not validation_res.get("valid"):
            fix_prompt = (
                f"The Terraform HCL you just generated failed `terraform validate` with this error:\n"
                f"{validation_res.get('output', '')}\n\n"
                f"Fix the HCL and return the corrected complete files for the user's request: {req.message}"
            )
            try:
                fixed = agent.generate_response(fix_prompt, req.history)
                if fixed.get("files"):
                    fixed_guardrail = guardrail.check_files(fixed["files"], enforce_allowlist=False)
                    fixed_val = tf_runner.format_and_validate(fixed["files"])
                    if fixed_val.get("valid"):
                        result = fixed
                        files = fixed_val.get("formatted_files", fixed["files"])
                        guardrail_res = fixed_guardrail.to_dict()
                        validation_res = fixed_val
            except Exception:
                pass

    payload = {
        "explanation": result.get("explanation", ""),
        "estimated_cost": result.get("estimated_cost", ""),
        "cost_breakdown": result.get("cost_breakdown"),
        "mermaid": diagram.build_mermaid(files) if files else "",
        "diagram_image": diagram.build_gcp_diagram(files) if files else "",
        "files": files,
        "guardrail": guardrail_res,
        "validation": validation_res,
    }
    sid, title = session_store.append_turn(req.session_id, req.message, payload)
    payload["session_id"] = sid
    payload["session_title"] = title
    return payload


def _summarize_tf_output(output: str, fallback: str) -> str:
    for line in reversed((output or "").splitlines()):
        s = line.strip()
        if s.startswith(("Plan:", "No changes.", "Apply complete!", "Destroy complete!", "Error:")):
            return s
    return fallback


@app.post("/api/plan")
async def run_plan(req: FilesRequest):
    guardrail_obj = guardrail.check_files(req.files, enforce_allowlist=False)
    if not guardrail_obj.passed:
        return {
            "success": False,
            "output": "Blocked by Security Guardrail:\n- "
            + "\n- ".join(guardrail_obj.errors),
            "cost_breakdown": None,
        }
    plan_res = tf_runner.plan(req.files, session_id=req.session_id)
    cost_breakdown = None
    if plan_res.get("success") and plan_res.get("plan_summary"):
        cost_breakdown = agent.estimate_plan_costs(plan_res["plan_summary"])
    plan_res["cost_breakdown"] = cost_breakdown
    if plan_res.get("success"):
        plan_res["mermaid"] = diagram.build_mermaid(req.files, plan_res.get("plan_summary"))
        plan_res["diagram_image"] = diagram.build_gcp_diagram(req.files, plan_res.get("plan_summary"))

    summary = _summarize_tf_output(
        plan_res.get("output", ""),
        "Terraform plan succeeded." if plan_res.get("success") else "Terraform plan failed.",
    )
    if cost_breakdown and cost_breakdown.get("total_monthly_cost"):
        summary += f" · Est. Cost: {cost_breakdown['total_monthly_cost']}"
    plan_res["summary"] = summary
    session_store.append_event(
        req.session_id,
        {"action": "plan", "success": bool(plan_res.get("success")), "summary": summary},
    )
    return plan_res


@app.post("/api/apply")
async def run_apply(
    req: ApplyRequest | None = None,
    x_admin_pin: str | None = Header(default=None),
):
    _require_admin(x_admin_pin)
    sid = req.session_id if req else None
    if req and req.files:
        guardrail_obj = guardrail.check_files(req.files, enforce_allowlist=True)
        if not guardrail_obj.passed:
            return {
                "success": False,
                "output": "Apply blocked by Free-Tier Policy Guardrail:\n- "
                + "\n- ".join(guardrail_obj.errors),
                "resources": tf_runner.list_state(sid),
                "pr": None,
            }
    else:
        guardrail_obj = None

    res = tf_runner.apply(session_id=sid, files=req.files if req else None)
    res["resources"] = tf_runner.list_state(sid)
    res["all"] = tf_runner.list_all_states()
    res["pr"] = None

    if (
        res.get("success")
        and req
        and req.auto_pr
        and req.files
        and os.getenv("GITHUB_TOKEN", "").strip()
    ):
        resources = guardrail_obj.resources_found if guardrail_obj else []
        summary = _build_pr_summary(req.description, resources, req.files)
        res["pr"] = github_client.create_pull_request(
            files=req.files,
            title=req.title,
            description=summary,
        )

    event_summary = _summarize_tf_output(
        res.get("output", ""),
        "Terraform apply succeeded." if res.get("success") else "Terraform apply failed.",
    )
    res["summary"] = event_summary
    session_store.append_event(
        sid,
        {
            "action": "apply",
            "success": bool(res.get("success")),
            "summary": event_summary,
            "pr": res.get("pr"),
        },
    )
    return res


@app.post("/api/destroy")
async def run_destroy(
    req: DestroyRequest | None = None,
    x_admin_pin: str | None = Header(default=None),
):
    _require_admin(x_admin_pin)
    sid = req.session_id if req else None
    res = tf_runner.destroy(session_id=sid)
    res["resources"] = tf_runner.list_state(sid)
    res["all"] = tf_runner.list_all_states()
    event_summary = _summarize_tf_output(
        res.get("output", ""),
        "Terraform destroy succeeded." if res.get("success") else "Terraform destroy failed.",
    )
    res["summary"] = event_summary
    session_store.append_event(
        sid,
        {"action": "destroy", "success": bool(res.get("success")), "summary": event_summary},
    )
    return res


@app.post("/api/destroy-all")
async def run_destroy_all(
    req: DestroyRequest | None = None,
    x_admin_pin: str | None = Header(default=None),
):
    _require_admin(x_admin_pin)
    sid = req.session_id if req else None
    res = tf_runner.destroy_all_sessions()
    res["resources"] = tf_runner.list_state(sid)
    res["all"] = tf_runner.list_all_states()
    return res


@app.post("/api/diagnose")
async def diagnose(req: DiagnoseRequest):
    return agent.diagnose_failure(req.stage, req.error_output, req.files)


@app.post("/api/pr")
async def open_pr(req: PRRequest, x_admin_pin: str | None = Header(default=None)):
    _require_admin(x_admin_pin)
    guardrail_obj = guardrail.check_files(req.files, enforce_allowlist=False)
    if not guardrail_obj.passed:
        return {
            "success": False,
            "error": "Blocked by Security Guardrail: "
            + "; ".join(guardrail_obj.errors),
        }
    summary = _build_pr_summary(req.description, guardrail_obj.resources_found, req.files)
    pr_res = github_client.create_pull_request(
        files=req.files,
        title=req.title,
        description=summary,
    )
    if pr_res.get("success"):
        session_store.append_event(
            req.session_id,
            {
                "action": "pr",
                "success": True,
                "summary": f"Opened Pull Request #{pr_res.get('pr_number')} on {pr_res.get('branch')}.",
                "pr": pr_res,
            },
        )
    return pr_res
