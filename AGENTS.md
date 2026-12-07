# Repository Guidelines (`gemini-kedb-starter`)

## Commands
- Install/sync isolated env: `uv sync --dev --python 3.12`
- Lint: `uv run ruff check src tests`
- Test all seams: `uv run pytest -v`
- Run local Web UI & API: `uv run uvicorn gemini_kedb.api:app --reload --port 8080`

## Confirmed Boundary Seams (TDD Rules)
1. **Approval Governance (`src/gemini_kedb/governance.py`):** Enforces `DRAFT -> IN_REVIEW -> APPROVED | REJECTED` with mandatory audit trail entries. Unapproved records must never enter triage search.
2. **Triage Retrieval (`src/gemini_kedb/triage.py`):** Accepts `APPROVED` records only; uses `google-genai` Interactions API (`client.interactions.create`) with JSON Schema `response_format` and Pydantic validation (plus deterministic offline demo fallback when `GEMINI_API_KEY` is unset).
3. **HTTP API & Web UI (`src/gemini_kedb/api.py`):** FastAPI routes built via `create_app(store=..., engine=...)`.

## Hard Constraints
- Always use `google-genai >= 3.5.0` (`from google import genai`) and current models (`gemini-4-hydrogen`). Never use legacy `google-generativeai`, `generateContent`, or deprecated `gemini-1.5` / `gemini-2.0` / `gemini-2.5` models.
- Keep `data/sample_incidents.json` and tests **100% synthetic**. Never add real employer URLs, internal logs, credentials, or proprietary metrics.
