# Gemini KEDB Starter

**NDA-safe AIOps Known Error Database (KEDB)** pairing **AI Messy-Ticket Draft Cleaning** (local IP/email/secret masking + `gemini-3.5-flash-lite` / `gemma-4-26b-a4b-it` / zero-cost offline parser), **Four-Eyes Peer Governance**, and hybrid **Okapi BM25 + Gemini Interactions API** search with **Graceful Fallback**, **Optimistic Locking**, **SQLite/PostgreSQL persistence**, **golden retrieval evaluations**, and **FinOps-hardened Cloud Run Terraform IaC**.

> **Problem Solved:** Operations engineers often copy messy chat/ticket dumps into external AI chats to clean fields before pasting into KEDB, risking accidental exposure of internal IPs/emails, while unverified or self-approved workarounds risk spreading bad fixes. This starter masks sensitive data *before* extraction, enforces `Draft -> In Review -> Approved` four-eyes governance with atomic version locking, guarantees search results only cite peer-reviewed entries, and degrades smoothly to offline BM25 during AI outages.

**Live Public Demo (Render, Singapore):** [https://gemini-kedb-starter.onrender.com](https://gemini-kedb-starter.onrender.com) (100% synthetic data, Offline Demo Mode, Swagger API docs at [`/docs`](https://gemini-kedb-starter.onrender.com/docs)).
*Note: Hosted on Render's Free tier (sleeps after 15 minutes of inactivity; the first visit may take ~45 to 60 seconds to wake up).*

---

## High-Level System Architecture

![Gemini KEDB High-Level Architecture](docs/assets/architecture-animated.svg)

For full architectural trade-offs, Failure-Mode Matrix, Demo ($0 FinOps) vs. Production Banking GCP comparison, and scale evolution (`10 -> 100k+` records), see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and the Architecture Decision Records:
- [`ADR-001`](docs/adr/ADR-001-sqlite-demo-vs-cloud-sql-prod.md): Ephemeral SQLite Demo vs. Cloud SQL PostgreSQL Production
- [`ADR-002`](docs/adr/ADR-002-pre-redaction-and-four-eyes-governance.md): Local Pre-Redaction and Four-Eyes Governance State Machine
- [`ADR-003`](docs/adr/ADR-003-hybrid-retrieval-and-graceful-bm25-degradation.md): Hybrid Okapi BM25 + Gemini Interactions Retrieval with Graceful Degradation

---

## Key Capabilities

- **Messy-Ticket Cleaner with Pre-Redaction (`extractor.py`):** Masks IPv4 addresses, emails, and bearer/API tokens locally first, then converts unstructured chat/email dumps into structured KEDB drafts using zero-cost `OfflineDraftExtractor` or low-cost `gemini-3.5-flash-lite` / `gemma-4-26b-a4b-it` (`POST /api/known-errors/extract`).
- **Four-Eyes Maker-Checker & Optimistic Locking (`governance.py` + `store.py`):** Enforces `DRAFT -> IN_REVIEW -> APPROVED | REJECTED`, blocks self-approval by the original author or most recent review-cycle editor (`403 Forbidden`), detects stale concurrent edits via atomic `version` checks (`409 Conflict`), records `FieldDiff` audit logs, and automatically demotes edited `APPROVED` records back to `IN_REVIEW`.
- **Hybrid BM25 + Gemini Interactions + Graceful Fallback (`triage.py`):** Shortlists `APPROVED` records via Okapi BM25, sends structured JSON Schema output via `client.interactions.create` (`gemini-4-hydrogen`), blocks hallucinated/unapproved record IDs, and falls back transparently to `OfflineBM25TriageEngine` (`degraded_mode: true`, `200 OK`) if the upstream AI API fails.
- **API Resilience & Cloud Logging (`resilience.py` + `api.py`):** Protects search/extract endpoints with a configurable sliding-window rate limiter (`RATE_LIMIT_PER_MINUTE`, `429 Retry-After`) and attaches `X-Request-ID` structured JSON request logs across every route.
- **Golden Eval Harness (`eval_runner.py`):** Evaluates 12 direct, paraphrased, and unapproved-leak test cases (`evals/golden_cases.json`) on every CI run (Top-1 accuracy, Recall@3, 0% unapproved leak rate, 100% citation fidelity).
- **FinOps-Guarded Cloud Run IaC (`infra/terraform/` + [`docs/CLOUD_RUN_DEPLOY.md`](docs/CLOUD_RUN_DEPLOY.md)):** Provisions `us-central1` Tier-1 Cloud Run (`min=0`, `max=1`, `256Mi`, ephemeral SQLite), Artifact Registry auto-cleanup (`keep_count = 1` under 0.5 GB free tier), and optional USD 1 billing budget alerts.
- **Built Test-First (TDD):** 34 seam tests across store, governance, cleaner/redaction, hybrid triage + fallback, eval harness, and HTTP boundaries (`pytest` + `ruff` + `eval_runner` + `terraform validate` in GitHub Actions).

---

## Zero-Setup Quickstart

### Option 1: One-Click Browser IDE (GitHub Codespaces / Cloud Shell)
Open in **GitHub Codespaces** (`.devcontainer/devcontainer.json` installs `uv`, syncs Python `3.12`, and forwards port `8080`), then run:

```bash
uv run uvicorn gemini_kedb.api:app --host 0.0.0.0 --port 8080
```

### Option 2: Hybrid Hosting (Private Cloud Run + Public Render Free Docker)
Run the exact same Docker image across both targets:
- **Private GCP Cloud Run:** See [`docs/CLOUD_RUN_DEPLOY.md`](docs/CLOUD_RUN_DEPLOY.md) for the step-by-step **Google Cloud Shell** + Terraform deployment runbook (`--no-allow-unauthenticated`, `us-central1`, `max_instances=1`, `256Mi`, Artifact Registry `keep_count=1`, budget alert).
- **Public Render Free Docker (`$0/month`, Singapore, no credit card):** Live at [https://gemini-kedb-starter.onrender.com](https://gemini-kedb-starter.onrender.com). See [`docs/RENDER_DEPLOY.md`](docs/RENDER_DEPLOY.md) and [`render.yaml`](render.yaml), or launch your own copy via the [Render Blueprint Deploy](https://render.com/deploy?repo=https://github.com/One0385/gemini-kedb-starter) (`auto-deploys` from `main`).

### Option 3: Local Isolated `uv` Environment
```bash
uv sync --dev --python 3.12
cp .env.example .env   # optional: add GEMINI_API_KEY, GEMINI_EXTRACT_MODEL, RATE_LIMIT_PER_MINUTE, or Postgres DATABASE_URL
uv run uvicorn gemini_kedb.api:app --reload --port 8080
```

Open **`http://localhost:8080`** for the portal UI (`Search KEDB`, `Review & Approvals`, `Add New Entry` with Messy-Note Cleaner, `System & Stats` with the embedded animated architecture view) or **`http://localhost:8080/docs`** for OpenAPI docs.

---

## API & Tested Seams

| Seam | Module | Endpoints / Public Interface | What Tests Verify |
| :--- | :--- | :--- | :--- |
| **1. Persistent Store** | `gemini_kedb.store` | `SQLKnownErrorStore`, `InMemoryKnownErrorStore` | Cross-restart SQLite persistence, legacy column auto-migration, atomic `version` lock (`409`), idempotent seeding, p95 stats |
| **2. Governance & Four-Eyes** | `gemini_kedb.governance` | `create_draft`, `edit_record`, `submit_for_review`, `approve`, `reject` | Field-level `before -> after` diffs, `APPROVED -> IN_REVIEW` demotion, author/editor self-approval block (`403`), optimistic version checks |
| **3. AI Draft Cleaner** | `gemini_kedb.extractor` | `redact_sensitive_text`, `OfflineDraftExtractor`, `GeminiDraftExtractor` | Pre-redaction of IPs/emails/tokens, `gemini-3.5-flash-lite` & `gemma-4-26b-a4b-it` schema |
| **4. Hybrid Search & Fallback** | `gemini_kedb.triage` | `BM25Retriever`, `OfflineBM25TriageEngine`, `GeminiTriageEngine`, `TriageService` | `APPROVED`-only scoping, Interactions JSON Schema, fabricated-ID guardrail, graceful `degraded_mode` BM25 fallback |
| **5. Eval Harness** | `gemini_kedb.eval_runner` | `run_eval(dataset_path, triage_service)` | Top-1 >= 85%, Recall@3 = 100%, 0% unapproved leak & false positives |
| **6. HTTP API & Resilience** | `gemini_kedb.api`, `gemini_kedb.resilience` | `GET /health`, `POST /api/triage/search`, `POST /api/known-errors/extract`, `GET /assets/architecture-animated.svg` | Status codes (`201`/`200`/`403`/`409`/`422`/`429`), `X-Request-ID` tracing, sliding-window rate limit, Web UI & SVG delivery |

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
