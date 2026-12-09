# Cloud Run Free-Tier Guarded Deployment (Google Cloud Shell)

Deploy `gemini-kedb-starter` cleanly in **Google Cloud Shell** (`https://shell.cloud.google.com`) with FinOps limits keeping usage inside Google Cloud's Always Free tier:

- **Region (`us-central1`):** Tier-1 pricing plus `1 GB/month` free outbound egress (avoid APAC egress billing on low-traffic public demos).
- **Hard Container Cap (`min=0`, `max=1`, `256Mi`, `timeout=15s`):** Scales to zero when idle and caps concurrent instances at `1`.
- **No Cloud SQL Charges:** Uses ephemeral auto-seeded SQLite at `/tmp/kedb.db` (reset cleanly on cold starts; Postgres stays opt-in via `DATABASE_URL`).
- **No Accidental AI Quota Drain:** Public demo runs zero-cost `offline-bm25-demo` and `offline-rule-cleaner` unless you intentionally inject `GEMINI_API_KEY` via Secret Manager.
- **Artifact Registry Cleanup:** Keeps only the latest container image (`keep_count = 1`) so storage stays under the `0.5 GB` Always Free limit.

---

## Step 1: Set a USD 1 / RM 5 Billing Budget First (GCP Console)

Before creating resources, open **GCP Console → Billing → Budgets & alerts → Create Budget**, set **Amount = USD 1 (or RM 5)**, and keep alerts enabled at `10%`, `50%`, `90%`, and `100%`.

*(Note: GCP budget emails are alerts, not hard stops — the hard ceiling below (`max_instances = 1` + `256Mi` + `us-central1` + Artifact Registry cleanup + no Cloud SQL) prevents runaway spend.)*

---

## Step 2: Build & Push Image + Deploy via Cloud Shell

Open [Google Cloud Shell](https://shell.cloud.google.com) and run:

```bash
git clone https://github.com/One0385/gemini-kedb-starter.git
cd gemini-kedb-starter

export PROJECT_ID="YOUR_GCP_PROJECT_ID"
export REGION="us-central1"
export SERVICE="gemini-kedb-starter"
export IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${SERVICE}/app:v2"

gcloud config set project "${PROJECT_ID}"
gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com billingbudgets.googleapis.com

# Create Docker repository if deploying via CLI first
gcloud artifacts repositories create "${SERVICE}" \
  --repository-format=docker \
  --location="${REGION}" \
  --description="Docker images for gemini-kedb-starter" || true

# Build container (Cloud Build includes 2,500 free e2-standard-2 build-minutes/month)
gcloud builds submit --tag "${IMAGE}" .
```

### Option A: Deploy via Terraform (Recommended — provisions cleanup policy + IAM + optional budget)

```bash
cd infra/terraform
terraform init
terraform apply \
  -var="project_id=${PROJECT_ID}" \
  -var="region=${REGION}" \
  -var="service_name=${SERVICE}" \
  -var="container_image=${IMAGE}"
```

### Option B: Direct `gcloud run deploy` with Equivalent Guardrails

```bash
gcloud run deploy "${SERVICE}" \
  --image "${IMAGE}" \
  --region "${REGION}" \
  --platform managed \
  --allow-unauthenticated \
  --min-instances 0 \
  --max-instances 1 \
  --memory 256Mi \
  --cpu 1 \
  --cpu-throttling \
  --no-cpu-boost \
  --concurrency 80 \
  --timeout 15 \
  --set-env-vars "DATABASE_URL=sqlite:////tmp/kedb.db,GEMINI_MODEL=gemini-4-hydrogen,GEMINI_EXTRACT_MODEL=gemini-3.5-flash-lite"
```

Once deployed, view logs, revisions, and your live `*.run.app` URL at **`https://console.cloud.google.com/run`**.

---

## Step 3: Optional Teardown Anytime

```bash
gcloud run services delete gemini-kedb-starter --region us-central1 --quiet
gcloud artifacts repositories delete gemini-kedb-starter --location us-central1 --quiet
```
