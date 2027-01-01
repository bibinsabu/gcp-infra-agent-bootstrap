"""Deterministic Terraform HCL to GCP Architecture Diagram (official GCP icons + Mermaid fallback)."""

from __future__ import annotations

import base64
import os
import re
import tempfile
from pathlib import Path

RESOURCE_HDR_RE = re.compile(r'resource\s+"([^"]+)"\s+"([^"]+)"\s*\{')
ROLE_RE = re.compile(r'role\s*=\s*"([^"]+)"')
GCP_PROJECT_ID = os.getenv("GCP_PROJECT_ID", "gen-lang-client-0518948364")

# Utility resources that clutter architecture diagrams if drawn as nodes
SKIP_UTILITY_TYPES = {"random_id", "random_string", "time_sleep"}

# IAM binding resources that are much clearer as labeled arrows between principal -> target
IAM_EDGE_TYPES = {
    "google_storage_bucket_iam_member",
    "google_cloud_run_v2_service_iam_member",
    "google_project_iam_member",
}

FRIENDLY_NAMES = {
    "google_storage_bucket": "GCS Bucket",
    "google_storage_bucket_object": "GCS Object",
    "google_service_account": "Service Account",
    "google_secret_manager_secret": "Secret Manager",
    "google_pubsub_topic": "Pub/Sub Topic",
    "google_pubsub_subscription": "Pub/Sub Sub",
    "google_cloud_run_v2_service": "Cloud Run",
    "google_cloud_scheduler_job": "Cloud Scheduler",
    "google_cloudfunctions2_function": "Cloud Functions",
    "google_cloudfunctions_function": "Cloud Functions",
    "google_compute_instance": "Compute VM",
    "google_container_cluster": "GKE Cluster",
    "google_sql_database_instance": "Cloud SQL",
    "google_firestore_database": "Firestore",
    "google_redis_instance": "Memorystore Redis",
    "google_spanner_instance": "Cloud Spanner",
    "google_bigquery_dataset": "BigQuery Dataset",
    "google_bigquery_table": "BigQuery Table",
    "google_compute_network": "VPC Network",
    "google_compute_subnetwork": "Subnet",
    "google_compute_firewall": "Firewall Rule",
    "google_compute_router": "Cloud Router",
    "google_compute_router_nat": "Cloud NAT",
    "google_compute_global_address": "Global Static IP",
    "google_compute_address": "Static IP",
    "google_compute_global_forwarding_rule": "Global Forwarding Rule",
    "google_compute_forwarding_rule": "Forwarding Rule",
    "google_compute_target_https_proxy": "Target HTTPS Proxy",
    "google_compute_target_http_proxy": "Target HTTP Proxy",
    "google_compute_url_map": "URL Map",
    "google_compute_backend_bucket": "Backend Bucket",
    "google_compute_backend_service": "Backend Service",
    "google_compute_managed_ssl_certificate": "Managed SSL Cert",
    "google_compute_ssl_certificate": "SSL Certificate",
    "google_dns_managed_zone": "Cloud DNS Zone",
    "google_dns_record_set": "DNS Record",
}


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


def _friendly_type(rtype: str) -> str:
    if rtype in FRIENDLY_NAMES:
        return FRIENDLY_NAMES[rtype]
    short = rtype[7:] if rtype.startswith("google_") else rtype
    return short.replace("_", " ").title()


def _extract_iam_edges(
    resources: list[tuple[str, str, str]],
    arch_addrs: set[str],
) -> list[tuple[str, str, str]]:
    """Convert IAM member resources into (principal_addr, target_addr, role_label) edges."""
    edges: list[tuple[str, str, str]] = []
    for rtype, _, body in resources:
        if rtype not in IAM_EDGE_TYPES:
            continue
        role_match = ROLE_RE.search(body)
        role_label = role_match.group(1).replace("roles/", "") if role_match else "iam"

        sa_refs = [
            a for a in arch_addrs
            if a.startswith("google_service_account.") and re.search(rf"\b{re.escape(a)}\b", body)
        ]
        target_refs = [
            a for a in arch_addrs
            if not a.startswith("google_service_account.") and re.search(rf"\b{re.escape(a)}\b", body)
        ]
        for sa in sa_refs:
            for tgt in target_refs:
                edges.append((sa, tgt, role_label))
    return edges


def build_mermaid(files: dict[str, str] | None, plan_summary: list[dict] | None = None) -> str:
    """Build a clean Mermaid flowchart LR diagram from .tf files and optional plan_summary."""
    if not files:
        return ""
    combined = "\n".join(c for name, c in files.items() if name.endswith(".tf"))
    resources = _extract_resources(combined)
    if not resources:
        return ""

    arch_resources = [
        (rt, rn, b) for rt, rn, b in resources
        if rt not in SKIP_UTILITY_TYPES and rt not in IAM_EDGE_TYPES
    ]
    if not arch_resources:
        arch_resources = resources

    actions = _action_map(plan_summary)
    node_ids: dict[str, str] = {}
    lines: list[str] = [
        "flowchart LR",
        "  classDef pre fill:#0f172a,stroke:#6366f1,color:#e2e8f0,stroke-width:1.5px;",
        "  classDef create fill:#052e16,stroke:#22c55e,color:#dcfce7,stroke-width:2px;",
        "  classDef update fill:#451a03,stroke:#f59e0b,color:#fef3c7,stroke-width:2px;",
        "  classDef delete fill:#450a0a,stroke:#ef4444,color:#fee2e2,stroke-width:2px;",
    ]

    for idx, (rtype, rname, _) in enumerate(arch_resources):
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

        label = f"{_friendly_type(rtype)}\n{rname}{badge}".replace('"', "'")
        lines.append(f'  {nid}["{label}"]:::{cls}')

    seen_edges: set[tuple[str, str, str]] = set()
    for rtype, rname, body in arch_resources:
        src_addr = f"{rtype}.{rname}"
        src_id = node_ids[src_addr]
        for target_addr, target_id in node_ids.items():
            if target_addr == src_addr:
                continue
            if re.search(rf"\b{re.escape(target_addr)}\b", body):
                edge = (src_id, target_id, "")
                if edge not in seen_edges:
                    seen_edges.add(edge)
                    lines.append(f"  {src_id} --> {target_id}")

    for sa, tgt, role_label in _extract_iam_edges(resources, set(node_ids.keys())):
        edge = (node_ids[sa], node_ids[tgt], role_label)
        if edge not in seen_edges:
            seen_edges.add(edge)
            lines.append(f'  {node_ids[sa]} -->|"{role_label}"| {node_ids[tgt]}')

    return "\n".join(lines)


def _get_gcp_node_class(rtype: str):
    """Map Terraform resource type to official diagrams.gcp.* icon class."""
    import diagrams.gcp.analytics as gcp_analytics
    import diagrams.gcp.compute as gcp_compute
    import diagrams.gcp.database as gcp_database
    import diagrams.gcp.devtools as gcp_devtools
    import diagrams.gcp.network as gcp_network
    import diagrams.gcp.security as gcp_security
    import diagrams.gcp.storage as gcp_storage

    cert_cls = getattr(gcp_security, "CertificateManager", gcp_security.KMS)
    secret_cls = getattr(gcp_security, "SecretManager", gcp_security.KMS)
    routes_cls = getattr(gcp_network, "Routes", gcp_network.LoadBalancing)
    traffic_cls = getattr(gcp_network, "TrafficDirector", gcp_network.LoadBalancing)
    cdn_cls = getattr(gcp_network, "CDN", gcp_network.LoadBalancing)
    subnetwork_cls = getattr(gcp_network, "Network", gcp_network.VPC)
    psc_cls = getattr(gcp_network, "PrivateServiceConnect", gcp_network.VPC)
    nic_cls = getattr(gcp_network, "NetworkIntelligenceCenter", gcp_network.LoadBalancing)
    build_cls = getattr(gcp_devtools, "Build", gcp_devtools.Code)
    ar_cls = getattr(gcp_devtools, "ContainerRegistry", gcp_devtools.Code)
    filestore_cls = getattr(gcp_storage, "Filestore", gcp_storage.GCS)

    mapping = {
        "google_storage_bucket": gcp_storage.GCS,
        "google_storage_bucket_object": gcp_storage.GCS,
        "google_filestore_instance": filestore_cls,
        "google_service_account": gcp_security.Iam,
        "google_secret_manager_secret": secret_cls,
        "google_iap_web_backend_service_iam_member": gcp_security.IAP,
        "google_kms_crypto_key": gcp_security.KMS,
        "google_kms_key_ring": gcp_security.KMS,
        "google_pubsub_topic": gcp_analytics.PubSub,
        "google_pubsub_subscription": gcp_analytics.PubSub,
        "google_bigquery_dataset": gcp_analytics.BigQuery,
        "google_bigquery_table": gcp_analytics.BigQuery,
        "google_dataflow_job": getattr(gcp_analytics, "Dataflow", gcp_devtools.Code),
        "google_dataproc_cluster": getattr(gcp_analytics, "Dataproc", gcp_devtools.Code),
        "google_composer_environment": getattr(gcp_analytics, "Composer", gcp_devtools.Code),
        "google_cloud_run_v2_service": gcp_compute.Run,
        "google_cloud_scheduler_job": gcp_devtools.Scheduler,
        "google_cloudbuild_trigger": build_cls,
        "google_artifact_registry_repository": ar_cls,
        "google_cloudfunctions2_function": gcp_compute.Functions,
        "google_cloudfunctions_function": gcp_compute.Functions,
        "google_app_engine_application": gcp_compute.AppEngine,
        "google_compute_instance": gcp_compute.ComputeEngine,
        "google_container_cluster": gcp_compute.GKE,
        "google_sql_database_instance": gcp_database.SQL,
        "google_firestore_database": gcp_database.Firestore,
        "google_datastore_index": gcp_database.Datastore,
        "google_redis_instance": gcp_database.Memorystore,
        "google_spanner_instance": gcp_database.Spanner,
        "google_bigtable_instance": gcp_database.Bigtable,
        "google_compute_network": gcp_network.VPC,
        "google_compute_subnetwork": subnetwork_cls,
        "google_compute_route": routes_cls,
        "google_compute_firewall": gcp_network.FirewallRules,
        "google_compute_router": gcp_network.Router,
        "google_compute_router_nat": gcp_network.NAT,
        "google_compute_vpn_gateway": gcp_network.VPN,
        "google_vpc_access_connector": psc_cls,
        "google_compute_global_address": gcp_network.ExternalIpAddresses,
        "google_compute_address": gcp_network.ExternalIpAddresses,
        "google_compute_global_forwarding_rule": gcp_network.LoadBalancing,
        "google_compute_forwarding_rule": gcp_network.LoadBalancing,
        "google_compute_target_https_proxy": traffic_cls,
        "google_compute_target_http_proxy": traffic_cls,
        "google_compute_url_map": routes_cls,
        "google_compute_backend_bucket": cdn_cls,
        "google_compute_backend_service": gcp_network.LoadBalancing,
        "google_compute_health_check": nic_cls,
        "google_compute_managed_ssl_certificate": cert_cls,
        "google_compute_ssl_certificate": cert_cls,
        "google_compute_security_policy": gcp_network.Armor,
        "google_dns_managed_zone": gcp_network.DNS,
        "google_dns_record_set": gcp_network.DNS,
    }
    if rtype in mapping:
        return mapping[rtype]

    # Keyword fallbacks for any other GCP resource types
    if "storage_bucket" in rtype:
        return gcp_storage.GCS
    if "ssl" in rtype or "certificate" in rtype:
        return cert_cls
    if "url_map" in rtype or "route" in rtype:
        return routes_cls
    if "proxy" in rtype:
        return traffic_cls
    if "backend_bucket" in rtype or "cdn" in rtype:
        return cdn_cls
    if "forwarding_rule" in rtype or "backend_" in rtype:
        return gcp_network.LoadBalancing
    if "address" in rtype:
        return gcp_network.ExternalIpAddresses
    if "firewall" in rtype:
        return gcp_network.FirewallRules
    if "dns" in rtype:
        return gcp_network.DNS
    if "subnetwork" in rtype:
        return subnetwork_cls
    if "compute_network" in rtype:
        return gcp_network.VPC
    if "iam" in rtype or "service_account" in rtype:
        return gcp_security.Iam
    if "sql" in rtype:
        return gcp_database.SQL
    return gcp_devtools.Code


def build_gcp_diagram(files: dict[str, str] | None, plan_summary: list[dict] | None = None) -> str:
    """Render a clean PNG architecture diagram with official GCP icons and return a data URI."""
    if not files:
        return ""
    combined = "\n".join(c for name, c in files.items() if name.endswith(".tf"))
    resources = _extract_resources(combined)
    if not resources:
        return ""

    arch_resources = [
        (rt, rn, b) for rt, rn, b in resources
        if rt not in SKIP_UTILITY_TYPES and rt not in IAM_EDGE_TYPES
    ]
    if not arch_resources:
        arch_resources = resources

    try:
        from diagrams import Cluster, Diagram, Edge

        actions = _action_map(plan_summary)
        with tempfile.TemporaryDirectory() as tmpdir:
            out_base = str(Path(tmpdir) / "gcp_arch")
            graph_attr = {
                "bgcolor": "#090d16",
                "fontcolor": "#e2e8f0",
                "pad": "0.35",
                "nodesep": "0.9",
                "ranksep": "1.15",
                "dpi": "100",
                "splines": "ortho",
            }
            node_attr = {
                "fontcolor": "#e2e8f0",
                "fontsize": "10",
                "fontname": "Sans-Serif",
                "imagescale": "true",
            }
            edge_attr = {
                "fontsize": "10",
                "fontcolor": "#e0f2fe",
                "fontname": "Sans-Serif",
            }
            cluster_attr = {
                "bgcolor": "#0f172a",
                "pencolor": "#334155",
                "fontcolor": "#93c5fd",
                "fontsize": "11",
                "margin": "18",
            }

            with Diagram(
                "",
                filename=out_base,
                outformat="png",
                show=False,
                direction="LR",
                graph_attr=graph_attr,
                node_attr=node_attr,
                edge_attr=edge_attr,
            ):
                with Cluster(f"GCP Project: {GCP_PROJECT_ID}", graph_attr=cluster_attr):
                    nodes: dict[str, object] = {}
                    for rtype, rname, _ in arch_resources:
                        addr = f"{rtype}.{rname}"
                        act = actions.get(addr)
                        badge = ""
                        if act == "create":
                            badge = "\n[+ create]"
                        elif act == "update":
                            badge = "\n[~ update]"
                        elif act == "replace":
                            badge = "\n[-/+ replace]"
                        elif act == "delete":
                            badge = "\n[- destroy]"

                        cls = _get_gcp_node_class(rtype)
                        nodes[addr] = cls(f"{_friendly_type(rtype)}\n{rname}{badge}")

                    seen_edges: set[tuple[str, str, str]] = set()
                    for rtype, rname, body in arch_resources:
                        src = f"{rtype}.{rname}"
                        for target in nodes:
                            if target == src:
                                continue
                            if re.search(rf"\b{re.escape(target)}\b", body):
                                edge = (src, target, "")
                                if edge not in seen_edges:
                                    seen_edges.add(edge)
                                    act = actions.get(src)
                                    color = (
                                        "#22c55e"
                                        if act == "create"
                                        else "#f59e0b"
                                        if act in ("update", "replace")
                                        else "#ef4444"
                                        if act == "delete"
                                        else "#818cf8"
                                    )
                                    nodes[src] >> Edge(color=color) >> nodes[target]

                    for sa, tgt, role_label in _extract_iam_edges(resources, set(nodes.keys())):
                        edge = (sa, tgt, role_label)
                        if edge not in seen_edges:
                            seen_edges.add(edge)
                            nodes[sa] >> Edge(
                                color="#38bdf8",
                                style="dashed",
                                xlabel=role_label,
                                fontcolor="#e0f2fe",
                                fontsize="10",
                            ) >> nodes[tgt]

            png_path = Path(f"{out_base}.png")
            if not png_path.exists():
                return ""
            b64 = base64.b64encode(png_path.read_bytes()).decode("ascii")
            return f"data:image/png;base64,{b64}"
    except Exception:
        return ""
