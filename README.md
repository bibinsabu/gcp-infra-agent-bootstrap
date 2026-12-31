# GCP Infra Agent — AI Terraform Workbench

A portfolio-ready, **Human-in-the-Loop (HITL)** AI Infrastructure Workbench hosted on **Google Cloud Run** (`min_instances = 0`) that turns natural language into validated **Terraform HCL**, estimates per-resource monthly GCP costs, enforces security & free-tier guardrails, and deploys or opens GitHub Pull Requests in a separate deployments repository.

---

## Screenshots

### 3-Pane Split-Screen Workbench (`Saved Sessions` · `Chat` · `Code (.tf)`)
![Workbench Code View](docs/screenshots/workbench-code.png)

### Immediate Pre-Plan & `plan.json` Cost Breakdown (`Cost & Plan`)
![Workbench Cost & Plan](docs/screenshots/workbench-cost-plan.png)

### Live `terraform apply` & Auto-Created GitHub Pull Request (`Deploy & PR`)
![Workbench Apply & Auto-PR](docs/screenshots/workbench-apply-pr.png)

---

## Architecture

```text
User Browser (3-Pane Workbench: Sessions Sidebar | Chat Stream | Terraform Inspector)
        │
        ▼
Cloud Run (FastAPI + Terraform CLI + Pre-warmed Google Provider Cache)
   ├── Gemini API (google-genai) ────► HCL Generation + Pre-Plan/Plan Costing + Auto-Diagnosis
   ├── Policy & Cost Guardrail ──────► Public Plan for any GCP resource; Apply restricted to Free-Tier Allowlist
   ├── terraform fmt & validate ─────► Real CLI validation with 1-shot AI self-healing
   ├── Firestore (Native Mode) ──────► Shared Showcase Sessions + Plan/Apply/Destroy/PR Audit Events
   ├── Per-Session GCS Remote State ─► gs://<project>-tf-agent-state/agent-managed/<session_id>/
   ├── Admin PIN Gate (X-Admin-Pin)
   │     ├── terraform apply / destroy / destroy-all
   │     └── GitHub REST API ────────► Auto-opens PRs in bibinsabu/gcp-infra-deployments
   └── Secret Manager ───────────────► GEMINI_API_KEY, ADMIN_PIN, GITHUB_TOKEN
```

### Key Features
* **Public `Plan` vs. Admin `Apply`:** Any visitor can generate HCL for *any* GCP resource (including GKE, Compute VMs, Cloud SQL), view immediate pre-plan monthly cost estimates, and run a real `terraform plan`. **`Apply`**, **`Destroy Session`**, **`Destroy All`**, and **`Open GitHub PR`** are gated behind `ADMIN_PIN`, and `Apply` enforces the Free-Tier Allowlist.
* **2-Repo GitOps Separation:** Bootstrap/app code lives in `bibinsabu/gcp-infra-agent-bootstrap`, while all AI-generated Terraform Pull Requests are opened against **`bibinsabu/gcp-infra-deployments`** using a repo-scoped Fine-Grained PAT.
* **Per-Session State + Global Teardown:** Each chat session uses an isolated GCS state prefix (`agent-managed/<session_id>/`) so sessions never overwrite each other, while the header **Destroy All** button tears down resources across every active session.
* **Auto-Diagnosis & Self-Healing:** Failed `validate`, `plan`, or `apply` runs trigger an **Auto-Diagnosis** card in chat with root cause, fix options, and a **Proceed with Fix →** button.
* **Scale-to-Zero:** Cloud Run runs with `min_instance_count = 0`, Firestore & GCS stay within Always Free limits, and Gemini uses the Google AI Studio Free Tier.

---

## Projects & API Keys

| Component | Project / Scope | Purpose |
| :--- | :--- | :--- |
| **GCP Infra Project** | `gen-lang-client-0518948364` (billing linked) | Hosts Cloud Run, Artifact Registry, Secret Manager, Firestore, GCS state bucket, and agent-managed demo resources. |
| **Gemini API Key (AI Studio)** | `gen-lang-client-0381395692` (**unbilled Free Tier**) | Created in [Google AI Studio](https://aistudio.google.com/apikey) in a separate unbilled project so `gemini-3.5-flash-lite` stays on the **Free Tier** (avoids `402` prepayment errors on billed projects). Stored in Secret Manager as `gemini-api-key`. |
| **GitHub Fine-Grained PAT** | `bibinsabu/gcp-infra-deployments` only | Scoped strictly to the separate deployments repo (isolating bootstrap/app code from agent PRs) with `Contents: Read & write`, `Pull requests: Read & write`, and `Metadata: Read-only`. Stored in Secret Manager as `github-token`. |

---

## Terraform-Provisioned Resources (`terraform/`)

Running `terraform apply -var="deploy_cloud_run=true"` provisions **26 resources**:

| Resource | Name / Count | Purpose |
| :--- | :--- | :--- |
| `google_project_service` | 9 APIs | Enables `run`, `artifactregistry`, `secretmanager`, `iam`, `pubsub`, `cloudscheduler`, `cloudbuild`, `cloudresourcemanager`, `firestore`. |
| `google_artifact_registry_repository` | `gcp-infra-agent` | Docker repository in `us-central1` for the agent container image. |
| `google_storage_bucket` | `gen-lang-client-0518948364-tf-agent-state` | Remote GCS Terraform state bucket (`uniform_bucket_level_access = true`, `force_destroy = true`, versioning enabled). |
| `google_firestore_database` | `(default)` | Firestore Native database in `us-central1` for shared sessions & action events (`DELETE_PROTECTION_DISABLED`). |
| `google_service_account` | `gcp-infra-agent-sa` | Dedicated service account attached to Cloud Run. |
| `google_project_iam_member` | 9 scoped roles | `storage.admin`, `pubsub.admin`, `run.admin`, `iam.serviceAccountAdmin`, `resourcemanager.projectIamAdmin`, `cloudscheduler.admin`, `secretmanager.secretAccessor`, `datastore.user`, `viewer`. |
| `google_secret_manager_secret` | 3 secrets | `gemini-api-key`, `admin-pin`, `github-token`. |
| `google_cloud_run_v2_service` | `gcp-infra-agent` | Serverless web UI + FastAPI + Terraform CLI (`min_instance_count = 0`, `max_instance_count = 2`, 1 vCPU, 1 GiB). |
| `google_cloud_run_v2_service_iam_member` | `allUsers` (`roles/run.invoker`) | Makes the UI publicly accessible while write actions stay gated behind `ADMIN_PIN`. |

---

## Quick Start (Local Development)

```bash
cd app
python -m venv .venv
# Windows: .venv\Scripts\activate
pip install -r requirements.txt

set GEMINI_API_KEY=your-ai-studio-key
set ADMIN_PIN=1234
set GCP_PROJECT_ID=gen-lang-client-0518948364

uvicorn main:app --reload --port 8080
```
Open `http://localhost:8080`.

---

## Deploy to GCP with Terraform

### 1. Authenticate `gcloud`
*(Or run these commands directly in **Google Cloud Shell**)*
```bash
gcloud auth login
gcloud auth application-default login
gcloud config set project gen-lang-client-0518948364
```

### 2. Bootstrap Base Infra (APIs, Artifact Registry, State Bucket, Firestore, Secrets, IAM)
```bash
cd terraform
terraform init
terraform apply
```

### 3. Add Secret Values to Secret Manager
```bash
echo -n "YOUR_GEMINI_API_KEY" | gcloud secrets versions add gemini-api-key --data-file=-
echo -n "YOUR_CHOSEN_ADMIN_PIN" | gcloud secrets versions add admin-pin --data-file=-
# Optional (needed for "Open GitHub PR" / Auto-PR; use a placeholder if skipping GitHub PRs):
echo -n "YOUR_GITHUB_PAT" | gcloud secrets versions add github-token --data-file=-
```
*(On Windows `cmd.exe`, use `<nul set /p="VALUE"| gcloud secrets versions add ... --data-file=-` to avoid trailing newlines.)*

### 4. Build & Push the Container Image
```bash
cd ../app
gcloud builds submit --tag us-central1-docker.pkg.dev/gen-lang-client-0518948364/gcp-infra-agent/gcp-infra-agent:latest
```

### 5. Deploy Cloud Run Service
```bash
cd ../terraform
terraform apply -var="deploy_cloud_run=true"
```
Terraform will output your live `cloud_run_url`!

---

## Teardown (Clean Up Everything)
1. In the web UI, click **Destroy All** in the header (if any demo resources are active across sessions) so all agent-managed GCS states are empty.
2. Destroy the bootstrap infrastructure:
```bash
cd terraform
terraform destroy -var="deploy_cloud_run=true"
```
