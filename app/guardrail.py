"""Deterministic Policy & Security Guardrail for generated Terraform HCL."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

ALLOWED_RESOURCES: set[str] = {
    "google_storage_bucket",
    "google_storage_bucket_iam_member",
    "google_pubsub_topic",
    "google_pubsub_subscription",
    "google_cloud_run_v2_service",
    "google_cloud_run_v2_service_iam_member",
    "google_service_account",
    "google_project_iam_member",
    "google_secret_manager_secret",
    "google_cloud_scheduler_job",
    "time_sleep",
    "random_id",
    "random_string",
}

FORBIDDEN_IAM_ROLES: set[str] = {
    "roles/owner",
    "roles/editor",
    "roles/iam.securityAdmin",
}

RESOURCE_RE = re.compile(r'resource\s+"([^"]+)"\s+"([^"]+)"\s*\{')
PROVISIONER_RE = re.compile(r'\bprovisioner\s+"(local-exec|remote-exec)"')
PUBLIC_MEMBER_RE = re.compile(r'member\s*=\s*"(allUsers|allAuthenticatedUsers)"')
MIN_INSTANCE_RE = re.compile(r'min_instance_count\s*=\s*(\d+)')
UNIFORM_ACCESS_RE = re.compile(r'uniform_bucket_level_access\s*=\s*true')


@dataclass
class GuardrailResult:
    passed: bool
    free_tier_eligible: bool = True
    resources_found: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "free_tier_eligible": self.free_tier_eligible,
            "resources_found": self.resources_found,
            "errors": self.errors,
            "warnings": self.warnings,
        }


def check_files(files: dict[str, str], enforce_allowlist: bool = False) -> GuardrailResult:
    """Validate generated .tf files.

    Security rules (no provisioners, no owner/editor, no public GCS) always block.
    Free-tier resource allowlist warns during chat/plan and blocks when enforce_allowlist=True (apply).
    """
    errors: list[str] = []
    warnings: list[str] = []
    resources_found: list[str] = []
    free_tier_eligible = True

    combined = "\n".join(
        content for name, content in files.items() if name.endswith(".tf")
    )

    if not combined.strip():
        return GuardrailResult(
            passed=False,
            free_tier_eligible=False,
            errors=["No Terraform (.tf) content was generated."],
        )

    # 1. Block provisioners (no arbitrary shell execution)
    for match in PROVISIONER_RE.finditer(combined):
        errors.append(
            f"Security policy: '{match.group(1)}' provisioners are blocked."
        )

    # 2. Check resource allowlist
    matches = list(RESOURCE_RE.finditer(combined))
    if not matches:
        errors.append("No 'resource' blocks found in the generated Terraform.")

    for match in matches:
        res_type, res_name = match.group(1), match.group(2)
        resources_found.append(f"{res_type}.{res_name}")
        if res_type not in ALLOWED_RESOURCES:
            free_tier_eligible = False
            msg = f"Cost policy: '{res_type}' is outside the free-tier allowlist (plan allowed, apply blocked)."
            if enforce_allowlist:
                errors.append(msg)
            else:
                warnings.append(msg)

    # 3. Check overly broad IAM roles
    for role in FORBIDDEN_IAM_ROLES:
        if role in combined:
            errors.append(
                f"Security policy: overly broad IAM role '{role}' is blocked."
            )

    # 4. Block public GCS bucket bindings
    if "google_storage_bucket_iam_member" in combined:
        for pub in PUBLIC_MEMBER_RE.finditer(combined):
            errors.append(
                f"Security policy: public GCS bucket member '{pub.group(1)}' is blocked."
            )

    # 5. Scale-to-zero check on Cloud Run v2
    for min_inst in MIN_INSTANCE_RE.finditer(combined):
        if int(min_inst.group(1)) > 0:
            free_tier_eligible = False
            msg = (
                f"Cost policy: Cloud Run min_instance_count={min_inst.group(1)} "
                "exceeds free-tier scale-to-zero."
            )
            if enforce_allowlist:
                errors.append(msg)
            else:
                warnings.append(msg)

    # 6. Warn if GCS bucket omits uniform_bucket_level_access = true
    if "google_storage_bucket" in combined and not UNIFORM_ACCESS_RE.search(combined):
        warnings.append(
            "Recommendation: set 'uniform_bucket_level_access = true' on GCS buckets."
        )

    return GuardrailResult(
        passed=len(errors) == 0,
        free_tier_eligible=free_tier_eligible,
        resources_found=resources_found,
        errors=errors,
        warnings=warnings,
    )
