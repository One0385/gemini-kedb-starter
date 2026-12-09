# Repository Guidelines (`gemini-kedb-starter`)

## Commands
- Install/sync isolated env: `uv sync --dev --python 3.12`
- Lint: `uv run ruff check src tests`
- Test all seams: `uv run pytest -v`
- Run golden retrieval evals: `uv run python -m gemini_kedb.eval_runner`
- Validate Cloud Run IaC (Cloud Shell / CI): `terraform fmt -check -recursive infra/terraform` and `terraform -chdir=infra/terraform validate`
- Run local Web UI & API: `uv run uvicorn gemini_kedb.api:app --reload --port 8080`

## Confirmed Boundary Seams (TDD Rules)
1. **Persistent Store (`src/gemini_kedb/store.py`):** `KnownErrorStore` protocol implemented by `SQLKnownErrorStore` (SQLite default / PostgreSQL via `DATABASE_URL`) and `InMemoryKnownErrorStore`, storing KEDB records with optimistic `version` locking, auto-migrated `version` column, field-level `AuditEntry` diffs, and `triage_runs` metrics.
2. **Approval Governance (`src/gemini_kedb/governance.py`):** Enforces `DRAFT -> IN_REVIEW -> APPROVED | REJECTED`, four-eyes maker-checker separation (`SelfApprovalNotAllowedError` -> `403`), optimistic version checks (`ConcurrencyConflictError` -> `409`), `edit_record()` field-diff logging, and automatic `APPROVED -> IN_REVIEW` demotion on edit.
3. **Hybrid Triage Retrieval (`src/gemini_kedb/triage.py`):** Accepts `APPROVED` records only; ranks candidates via `BM25Retriever`; supports `OfflineBM25TriageEngine` and `GeminiTriageEngine` (`client.interactions.create` + JSON Schema + citation ID guardrail) with automatic `degraded_mode` BM25 fallback inside `TriageService`.
4. **Messy-Ticket Draft Cleaner (`src/gemini_kedb/extractor.py`):** Masks IPs, emails, and secrets prior to extraction; supports zero-cost `OfflineDraftExtractor` and low-cost `GeminiDraftExtractor` (`gemini-3.5-flash-lite` default, `gemma-4-26b-a4b-it`, `gemini-4-hydrogen`).
5. **Golden Eval Harness (`src/gemini_kedb/eval_runner.py`):** Runs `evals/golden_cases.json` verifying Top-1 accuracy, Recall@3, zero unapproved/false-positive leaks, citation fidelity, and latency.
6. **HTTP API, Resilience & Architecture Assets (`src/gemini_kedb/api.py`, `src/gemini_kedb/resilience.py`):** FastAPI routes built via `create_app(...)`, adding `X-Request-ID` structured JSON logs, sliding-window rate limiting (`RATE_LIMIT_PER_MINUTE` -> `429`), and `GET /assets/architecture-animated.svg` (`docs/assets/architecture-animated.svg`, alongside `docs/ARCHITECTURE.md` and `docs/adr/`).

## Hard Constraints
- Always use `google-genai >= 3.5.0` (`from google import genai`) and current models (`gemini-4-hydrogen`, `gemini-3.5-flash-lite`, `gemma-4-26b-a4b-it`). Never use legacy `google-generativeai`, `generateContent`, or deprecated `gemini-1.5` / `gemini-2.0` / `gemini-2.5` models.
- Keep `data/sample_incidents.json`, `evals/golden_cases.json`, Terraform defaults, and tests **100% synthetic**. Never add real employer URLs, internal logs, credentials, or proprietary metrics.
- Enforce scale-to-zero and free-tier guardrails in Cloud Run IaC (`min_instance_count = 0`, `max_instance_count = 1`, `256Mi`, `us-central1`, Artifact Registry `keep_count = 1`).

## Anti-Slop Filter
- When editing the web UI (`DESIGN.md`, `src/gemini_kedb/static/`), user-facing copy, or code comments, apply the `antislop` plugin (`antislop`, `antislop-ui`, `antislop-human`, `antislop-layoutmobile`, `antislop-copywriting`, `antislop-code`). Skip antislop for pure backend, data, infra, or `pytest`-only work.
