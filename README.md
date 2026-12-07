# Gemini KEDB Starter

**NDA-safe AIOps Known Error Database (KEDB)** pairing natural-language incident triage (**Google Gemini Interactions API** structured JSON output + zero-cost offline demo fallback) with a strict **multi-stage human-in-the-loop approval portal**.

> **Problem Solved:** During high-severity triage, engineers waste critical minutes digging through fragmented runbooks or outdated wikis—while unverified quick fixes risk spreading bad advice. This starter separates **knowledge governance** (`Draft → In Review → Approved`) from **AI triage retrieval**, ensuring Gemini only surfaces peer-reviewed, approved workarounds.

---

## Architecture Flow

```mermaid
flowchart LR
    A[Synthesized Incident Records] --> B{Approval Gate\nDraft → In Review → Approved}
    B -- Unapproved / Rejected --> X[Excluded from Search]
    B -- Approved Only --> C[TriageService]
    C -- GEMINI_API_KEY set --> D[Gemini Interactions API\ngemini-4-hydrogen JSON Schema]
    C -- No API Key / Demo --> E[Offline Keyword Engine]
    D --> F[Structured Root Cause &\nWorkaround Steps + Confidence]
    E --> F
```

---

## Key Capabilities

- **Human-in-the-Loop Governance State Machine:** Enforces `DRAFT → IN_REVIEW → APPROVED | REJECTED` with immutable audit trails; direct `DRAFT → APPROVED` jumps are blocked (`409 Conflict`).
- **Current Gemini Interactions SDK (`google-genai >= 3.5.0`):** Uses `client.interactions.create` with `gemini-4-hydrogen`, polymorphic JSON Schema `response_format`, and Pydantic `model_validate_json` verification.
- **Zero-Cost Demo Mode Out of the Box:** Runs cleanly with **no API key** using a deterministic keyword matcher (`OfflineKeywordTriageEngine`), and automatically switches to live Gemini 4 Hydrogen when `GEMINI_API_KEY` is provided.
- **Built Test-First (TDD):** 14 seam tests written Red → Green across governance, triage retrieval, and HTTP boundaries (`pytest` + `ruff` verified in GitHub Actions).
- **Cloud Run & Codespaces Ready:** Includes a non-root `Dockerfile` on port `8080`, `docker-compose.yml`, and `.devcontainer` for zero-setup browser execution.

---

## Zero-Setup Quickstart

### Option 1: One-Click Browser IDE (GitHub Codespaces / Cloud Shell)
Open in **GitHub Codespaces**—`.devcontainer/devcontainer.json` installs `uv`, syncs Python `3.12`, and forwards port `8080`. Then run:

```bash
uv run uvicorn gemini_kedb.api:app --host 0.0.0.0 --port 8080
```

### Option 2: Docker / Cloud Run Compatible
```bash
docker compose up --build
# With live Gemini 4 Hydrogen triage:
GEMINI_API_KEY=your-key docker compose up --build
```

### Option 3: Local Isolated `uv` Environment
```bash
uv sync --dev --python 3.12
cp .env.example .env   # optional: add GEMINI_API_KEY
uv run uvicorn gemini_kedb.api:app --reload --port 8080
```

Open **`http://localhost:8080`** for the interactive UI (or **`http://localhost:8080/docs`** for Swagger/OpenAPI).

---

## API & Tested Seams

| Seam | Module | Endpoints / Public Interface | What Tests Verify |
| :--- | :--- | :--- | :--- |
| **1. Approval Governance** | `gemini_kedb.governance` | `create_draft`, `submit_for_review`, `approve`, `reject`, `list_approved` | Draft exclusion, audit trail events, `InvalidStateTransitionError`, rejection reason validation |
| **2. Triage Retrieval** | `gemini_kedb.triage` | `TriageService.search`, `GeminiTriageEngine`, `OfflineKeywordTriageEngine` | Strict `APPROVED`-only scoping, Interactions API JSON schema contract, invalid output guard |
| **3. FastAPI HTTP API** | `gemini_kedb.api` | `GET /health`, `GET/POST /api/known-errors`, `/{id}/submit`, `/{id}/approve`, `/{id}/reject`, `POST /api/triage/search` | Status codes (`201`/`200`/`409`/`422`), end-to-end promotion into live search, Web UI delivery |

Run tests and linter cleanly:
```bash
uv run ruff check src tests
uv run pytest -v
```

---

## Disclaimer

All incident scenarios in [`data/sample_incidents.json`](data/sample_incidents.json) (`payflow-gateway`, `ledger-sync-worker`, `auth-token-broker`, `cloud-sql-pool`, `radius-edge-gateway`, `ingress-tls-controller`) are **100% synthetic architectural examples**. Zero proprietary source code, internal endpoints, or employer data is included.

MIT License © 2026 Lokman Hakim Muhd
