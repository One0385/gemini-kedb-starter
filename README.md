# Gemini KEDB Starter

**NDA-safe AIOps Known Error Database (KEDB)** pairing **AI Messy-Ticket Draft Cleaning** (automatic IP/email/secret masking + `gemini-3.5-flash-lite` / `gemma-4-26b-a4b-it` / zero-cost offline parser) and hybrid **Okapi BM25 + Gemini Interactions API** search with **SQLite/PostgreSQL persistence**, **field-level audit diffs**, **golden retrieval evaluations**, and **FinOps-hardened Cloud Run Terraform IaC**.

> **Problem Solved:** Operations engineers often copy messy chat/ticket dumps into external AI chats to clean fields before pasting into KEDB—risking accidental exposure of internal IPs/emails—while unverified workarounds risk spreading bad fixes. This starter masks sensitive data *before* extraction, enforces `Draft → In Review → Approved` governance (including automatic re-review on edits to approved records), and guarantees search results only cite peer-reviewed entries.

---

## Architecture Flow

```mermaid
flowchart LR
    M[Raw Ticket / Chat Dump] --> P[Pre-Redaction\nMask IPs, Emails, Secrets]
    P --> X[Draft Cleaner\ngemini-3.5-flash-lite / Gemma 4 / Offline]
    X --> A[SQLKnownErrorStore\nSQLite / PostgreSQL]
    A --> B{Approval Gate\nDraft → In Review → Approved}
    B -- Unapproved / Edited Approved --> H[Hidden from Search]
    B -- Approved Only --> C[BM25Retriever Top-K]
    C -- GEMINI_API_KEY set --> D[Gemini Interactions API\ngemini-4-hydrogen + ID Guardrail]
    C -- No API Key / Demo --> E[OfflineBM25TriageEngine]
    D --> F[Matching Symptoms + Steps +\nSearch Stats]
    E --> F
```

---

## Key Capabilities

- **Messy-Ticket Cleaner with Pre-Redaction (`extractor.py`):** Masks IPv4 addresses, emails, and bearer/API tokens locally first, then converts unstructured chat/email dumps into structured KEDB drafts using zero-cost `OfflineDraftExtractor` or low-cost `gemini-3.5-flash-lite` / `gemma-4-26b-a4b-it` (`POST /api/known-errors/extract`).
- **SQLite & PostgreSQL Persistence (`store.py`):** Persists KEDB records, immutable revision audit logs (`FieldDiff` before/after values), and real search stats (`triage_runs`) via `DATABASE_URL`. Auto-seeds synthetic fixtures once on empty DB.
- **Human-in-the-Loop Governance & Re-Review Invariant (`governance.py`):** Enforces `DRAFT → IN_REVIEW → APPROVED | REJECTED`, records field-level diffs on `PATCH /api/known-errors/{id}`, and automatically demotes edited `APPROVED` records back to `IN_REVIEW`.
- **Hybrid BM25 + Gemini Interactions Retrieval (`triage.py`):** Shortlists `APPROVED` records via Okapi BM25 (`OfflineBM25TriageEngine` works cleanly with zero API key), sends structured JSON Schema output via `client.interactions.create` (`gemini-4-hydrogen`), and blocks hallucinated/unapproved record IDs.
- **Golden Eval Harness (`eval_runner.py`):** Evaluates 12 direct, paraphrased, and unapproved-leak test cases (`evals/golden_cases.json`) on every CI run (Top-1 accuracy, Recall@3, 0% unapproved leak rate, 100% citation fidelity).
- **FinOps-Guarded Cloud Run IaC (`infra/terraform/` + [`docs/CLOUD_RUN_DEPLOY.md`](docs/CLOUD_RUN_DEPLOY.md)):** Provisions `us-central1` Tier-1 Cloud Run (`min=0`, `max=1`, `256Mi`, ephemeral SQLite), Artifact Registry auto-cleanup (`keep_count = 1` under 0.5 GB free tier), and optional USD 1 billing budget alerts.
- **Built Test-First (TDD):** 27 seam tests across store, governance, cleaner/redaction, hybrid triage, eval harness, and HTTP boundaries (`pytest` + `ruff` + `eval_runner` + `terraform validate` in GitHub Actions).

---

## Zero-Setup Quickstart

### Option 1: One-Click Browser IDE (GitHub Codespaces / Cloud Shell)
Open in **GitHub Codespaces**—`.devcontainer/devcontainer.json` installs `uv`, syncs Python `3.12`, and forwards port `8080`. Then run:

```bash
uv run uvicorn gemini_kedb.api:app --host 0.0.0.0 --port 8080
```

### Option 2: GCP Cloud Run (FinOps Free-Tier Guarded)
See [`docs/CLOUD_RUN_DEPLOY.md`](docs/CLOUD_RUN_DEPLOY.md) for the step-by-step **Google Cloud Shell** + Terraform deployment runbook (`us-central1`, `max_instances=1`, `256Mi`, Artifact Registry `keep_count=1`, USD 1 budget alert).

### Option 3: Local Isolated `uv` Environment
```bash
uv sync --dev --python 3.12
cp .env.example .env   # optional: add GEMINI_API_KEY, GEMINI_EXTRACT_MODEL, or Postgres DATABASE_URL
uv run uvicorn gemini_kedb.api:app --reload --port 8080
```

Open **`http://localhost:8080`** for the portal UI (`Search KEDB`, `Review & Approvals`, `Add New Entry` with Messy-Note Cleaner, `System & Stats`) or **`http://localhost:8080/docs`** for OpenAPI docs.

---

## API & Tested Seams

| Seam | Module | Endpoints / Public Interface | What Tests Verify |
| :--- | :--- | :--- | :--- |
| **1. Persistent Store** | `gemini_kedb.store` | `SQLKnownErrorStore`, `InMemoryKnownErrorStore` | Cross-restart SQLite persistence, idempotent seeding, stats & p95 latency |
| **2. Governance & Diffs** | `gemini_kedb.governance` | `create_draft`, `edit_record`, `submit_for_review`, `approve`, `reject` | Field-level `before -> after` diffs, `APPROVED -> IN_REVIEW` demotion on edit |
| **3. AI Draft Cleaner** | `gemini_kedb.extractor` | `redact_sensitive_text`, `OfflineDraftExtractor`, `GeminiDraftExtractor` | Pre-redaction of IPs/emails/tokens, `gemini-3.5-flash-lite` & `gemma-4-26b-a4b-it` schema |
| **4. Hybrid Search** | `gemini_kedb.triage` | `BM25Retriever`, `OfflineBM25TriageEngine`, `GeminiTriageEngine`, `TriageService` | `APPROVED`-only scoping, Interactions JSON Schema, fabricated-ID guardrail |
| **5. Eval Harness** | `gemini_kedb.eval_runner` | `run_eval(dataset_path, triage_service)` | Top-1 >= 85%, Recall@3 = 100%, 0% unapproved leak & false positives |
| **6. FastAPI HTTP API** | `gemini_kedb.api` | `GET /health`, `POST /api/known-errors/extract`, `PATCH /{id}`, `GET /api/metrics` | Status codes (`201`/`200`/`409`/`422`), redaction output, Web UI delivery |

Run linter, tests, and golden evals locally:
```bash
uv run ruff check src tests
uv run pytest -v
uv run python -m gemini_kedb.eval_runner
```

---

## Disclaimer

All incident scenarios in [`data/sample_incidents.json`](data/sample_incidents.json), [`evals/golden_cases.json`](evals/golden_cases.json), and [`infra/terraform/terraform.tfvars.example`](infra/terraform/terraform.tfvars.example) (`payflow-gateway`, `ledger-sync-worker`, `auth-token-broker`, `cloud-sql-pool`, `radius-edge-gateway`, `ingress-tls-controller`, `redis-session-cache`) are **100% synthetic architectural examples**. Zero proprietary source code, internal endpoints, or employer data is included.

MIT License © 2026 Lokman Hakim Muhd
