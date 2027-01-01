"""Deterministic Terraform HCL to Mermaid flowchart generator with optional plan status overlay."""

from __future__ import annotations

import re

RESOURCE_HDR_RE = re.compile(r'resource\s+"([^"]+)"\s+"([^"]+)"\s*\{')


def _extract_resources(combined_hcl: str) -> list[tuple[str, str, str]]:
    """Return list of (resource_type, resource_name, block_body)."""
    results: list[tuple[str, str, str]] = []
    for match in RESOURCE_HDR_RE.finditer(combined_hcl):
        rtype, rname = match.group(1), match.group(2)
        start = match.end()
        depth = 1
        idx = start
        n = len(combined_hcl)
        while idx < n and depth > 0:
            ch = combined_hcl[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            idx += 1
        body = combined_hcl[start : idx - 1] if depth == 0 else combined_hcl[start:]
        results.append((rtype, rname, body))
    return results


def _action_map(plan_summary: list[dict] | None) -> dict[str, str]:
    """Map base resource address (type.name) to simplified Terraform plan action."""
    mapping: dict[str, str] = {}
    for item in plan_summary or []:
        addr = item.get("address", "")
        base = addr.split("[", 1)[0]
        actions = item.get("actions") or []
        if actions == ["create"]:
            mapping[base] = "create"
        elif actions == ["delete"]:
            mapping[base] = "delete"
        elif "delete" in actions and "create" in actions:
            mapping[base] = "replace"
        elif "update" in actions:
            mapping[base] = "update"
    return mapping


def _short_type(rtype: str) -> str:
    return rtype[7:] if rtype.startswith("google_") else rtype


def build_mermaid(files: dict[str, str] | None, plan_summary: list[dict] | None = None) -> str:
    """Build a Mermaid flowchart LR diagram from .tf files and optional plan_summary."""
    if not files:
        return ""
    combined = "\n".join(c for name, c in files.items() if name.endswith(".tf"))
    resources = _extract_resources(combined)
    if not resources:
        return ""

    actions = _action_map(plan_summary)
    node_ids: dict[str, str] = {}
    lines: list[str] = [
        "flowchart LR",
        "  classDef pre fill:#0f172a,stroke:#6366f1,color:#e2e8f0,stroke-width:1.5px;",
        "  classDef create fill:#052e16,stroke:#22c55e,color:#dcfce7,stroke-width:2px;",
        "  classDef update fill:#451a03,stroke:#f59e0b,color:#fef3c7,stroke-width:2px;",
        "  classDef delete fill:#450a0a,stroke:#ef4444,color:#fee2e2,stroke-width:2px;",
    ]

    for idx, (rtype, rname, _) in enumerate(resources):
        addr = f"{rtype}.{rname}"
        nid = f"n{idx}"
        node_ids[addr] = nid
        act = actions.get(addr)
        badge = ""
        cls = "pre"
        if act == "create":
            badge = "\n[+ create]"
            cls = "create"
        elif act == "update":
            badge = "\n[~ update]"
            cls = "update"
        elif act == "replace":
            badge = "\n[-/+ replace]"
            cls = "update"
        elif act == "delete":
            badge = "\n[- destroy]"
            cls = "delete"

        label = f"{_short_type(rtype)}\n{rname}{badge}".replace('"', "'")
        lines.append(f'  {nid}["{label}"]:::{cls}')

    seen_edges: set[tuple[str, str]] = set()
    for rtype, rname, body in resources:
        src_addr = f"{rtype}.{rname}"
        src_id = node_ids[src_addr]
        for target_addr, target_id in node_ids.items():
            if target_addr == src_addr:
                continue
            if re.search(rf"\b{re.escape(target_addr)}\b", body):
                edge = (src_id, target_id)
                if edge not in seen_edges:
                    seen_edges.add(edge)
                    lines.append(f"  {src_id} --> {target_id}")

    return "\n".join(lines)
