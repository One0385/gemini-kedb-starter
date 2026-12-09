# Gemini KEDB System Architecture

![Gemini KEDB High-Level Architecture](assets/architecture-animated.svg)

> **Design Objective:** Deliver commercial-grade IT Operations knowledge retrieval, messy-ticket ingestion, and audit-safe peer governance at **$0 demo operating cost**, with a clean hexagonal migration path to **enterprise banking GCP infrastructure**.

---

## 1. Demo ($0 FinOps) vs. Production Banking Architecture

| Concern | Public Demo Architecture (`$0` Guardrailed) | Enterprise Banking Production Target | Code / Infra Boundary |
| :--- | :--- | :--- | :--- |
| **Compute & Scaling** | Cloud Run `us-central1` (`min=0, max=1`, `256Mi`, `cpu_idle=true`, `timeout=15s`) | Multi-zone Cloud Run / GKE Autopilot behind Internal HTTPS Load Balancer (`min >= 1` for SEV-1 zero-cold-start SLA) | [`infra/terraform/main.tf`](../infra/terraform/main.tf) |
| **Identity & Access** | Explicit `actor` attribution in request body + backend Four-Eyes check | **Cloud IAP + OIDC JWT identity headers** (`X-Goog-Authenticated-User-Email`) mapped directly into `actor` / `approver` | [`src/gemini_kedb/governance.py`](../src/gemini_kedb/governance.py) |
| **Persistence & Concurrency** | Local SQLite (`DATABASE_URL`) + SQLAlchemy `version` optimistic lock (`409 Conflict`) | **Cloud SQL for PostgreSQL** (Private VPC) using the exact same `SQLKnownErrorStore` protocol & row-level `version` lock | [`src/gemini_kedb/store.py`](../src/gemini_kedb/store.py) |
| **Secret & API Hygiene** | Optional `GEMINI_API_KEY`; demo runs cleanly offline with `0` API calls | **GCP Secret Manager** mounted via Cloud Run secret env ref + egress firewalling | [`src/gemini_kedb/triage.py`](../src/gemini_kedb/triage.py) |
| **Sensitive Data Guard** | Deterministic local regex pre-redaction (`IPv4`, email, bearer/API keys) *before* AI extraction | Local scrubber + Cloud DLP inspect template before VPC Service Controls LLM call | [`src/gemini_kedb/extractor.py`](../src/gemini_kedb/extractor.py) |
| **Search & Retrieval** | Pure-Python Okapi `BM25Retriever` Top-K -> `gemini-4-hydrogen` JSON Schema + ID guardrail | PostgreSQL `tsvector` GIN + `pgvector` HNSW (Reciprocal Rank Fusion) -> Gemini rerank + semantic cache | [`src/gemini_kedb/triage.py`](../src/gemini_kedb/triage.py) |
| **Abuse & Cost Control** | Sliding-window per-IP limiter (`429 Retry-After`) + Artifact Registry `keep_count=1` + USD 1 budget | Cloud Armor WAF + per-identity quota + FinOps billing export alerts | [`src/gemini_kedb/resilience.py`](../src/gemini_kedb/resilience.py) |
| **Observability** | Structured JSON HTTP logs with `X-Request-ID` + `triage_runs` table (`match_rate`, `p95_latency_ms`) | Cloud Logging -> BigQuery / Power BI SLA dashboards & Prometheus latency SLO alerts | [`src/gemini_kedb/resilience.py`](../src/gemini_kedb/resilience.py) |

---

## 2. Core System Invariants

1. **Pre-Redaction Before AI (`extractor.py`):** IPv4 addresses, email addresses, and bearer/API tokens are masked locally *before* text is sent to `GeminiDraftExtractor` or `OfflineDraftExtractor`.
2. **Approved-Only Live Search (`triage.py`):** `TriageService.search()` reads exclusively from `store.list_approved()`. `DRAFT`, `IN_REVIEW`, and `REJECTED` records never enter the candidate prompt or BM25 corpus.
3. **Four-Eyes Maker-Checker Separation (`governance.py`):** `GovernanceService.approve()` rejects (`403 Forbidden`) when `approver` matches either `record.submitted_by` or the most recent `EDIT` actor in the active review cycle.
4. **Automatic Re-Review on Edit (`governance.py`):** Modifying any field on an `APPROVED` entry via `PATCH /api/known-errors/{id}` captures a field-level `FieldDiff` (`before -> after`) and demotes the entry back to `IN_REVIEW` until re-approved by an independent reviewer.
5. **Optimistic Concurrency Control (`store.py` + `governance.py`):** Every `KnownErrorRecord` carries a monotonic `version` integer. Writes supplying a stale `expected_version` fail atomically in SQL (`WHERE id = :id AND version = :expected_version`) with `409 Conflict`.
6. **Zero-Hallucination Citation Guardrail + Graceful Fallback (`triage.py`):** Unrecognized model-cited IDs are blocked cleanly; upstream Gemini outages or timeouts catch `TriageEngineError` and return a `200 OK` deterministic Okapi BM25 result with `degraded_mode: true` instead of failing incident responders with a `502`.

---

## 3. Failure-Mode Matrix

| Failure Mode | Trigger | System Response | HTTP / UX Outcome |
| :--- | :--- | :--- | :--- |
| **Gemini API Quota / Timeout** | `GeminiTriageEngine` raises `TriageEngineError` | `TriageService` catches and runs `OfflineBM25TriageEngine` fallback | `200 OK` (`degraded_mode: true` + yellow UI banner) |
| **LLM Fabricates Unapproved ID** | Model returns `matched_id: "KE-999"` or a `DRAFT` ID | Guardrail verifies `matched_id in approved_records_by_id` | `matched: false` + safe on-call SME escalation |
| **Concurrent Conflicting Edit** | Two reviewers save edits on stale `v1` | Atomic SQL `UPDATE ... WHERE version = expected_version` matches 0 rows | `409 Conflict` (`ConcurrencyConflictError`) |
| **Self-Approval Attempt** | Original author or recent editor clicks Approve | Case-insensitive comparison blocks self-approval before transition | `403 Forbidden` (`SelfApprovalNotAllowedError`) |
| **Unredacted Ticket Paste** | Raw chat contains internal IPv4, email, or bearer secret | Local regex scrubber masks values *before* extractor runs | Redacted draft + summary of masked pattern counts |
| **Burst / Bot Scraping** | Client exceeds `RATE_LIMIT_PER_MINUTE` on `/search` or `/extract` | Sliding-window in-memory bucket rejects excess calls | `429 Too Many Requests` + `Retry-After` header |

---

## 4. Scale Evolution (`10` -> `100,000+` Known Errors)

- **Stage 1 (`10 - 1,000` records — Current Starter):** Full `APPROVED` list loaded into pure-Python Okapi `BM25Retriever` (`< 2 ms` per query), SQLite or single Cloud SQL instance, `gemini-4-hydrogen` / `gemini-3.5-flash-lite` structured output over Top-5 candidates.
- **Stage 2 (`1,000 - 25,000` records):** Push candidate pre-filtering into PostgreSQL `tsvector` + GIN indexes via a `SQLKnownErrorStore.search_candidates(query, limit=10)` method while keeping the `TriageService` contract unchanged.
- **Stage 3 (`25,000 - 100,000+` records):** Add `pgvector` HNSW dense embeddings alongside `tsvector` lexical search combined via Reciprocal Rank Fusion (RRF), plus semantic caching for repeated SEV-1 outage bursts.

---

## 5. Architecture Decision Records (ADRs)

- [`ADR-001`: Dual-Target Persistence — Ephemeral SQLite Demo vs. Cloud SQL PostgreSQL Production](adr/ADR-001-sqlite-demo-vs-cloud-sql-prod.md)
- [`ADR-002`: Local Pre-Redaction and Four-Eyes Governance State Machine](adr/ADR-002-pre-redaction-and-four-eyes-governance.md)
- [`ADR-003`: Hybrid Okapi BM25 + Gemini Interactions Retrieval with Graceful Degradation](adr/ADR-003-hybrid-retrieval-and-graceful-bm25-degradation.md)
