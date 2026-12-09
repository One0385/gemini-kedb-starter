# ADR-003: Hybrid Okapi BM25 + Gemini Interactions Retrieval with Graceful Degradation

**Status:** Accepted

## Context

Pure keyword search misses paraphrased incident symptoms, while pure LLM search risks high latency, token cost scaling with catalog size, hallucinated record IDs, or complete outage when an upstream AI endpoint returns `429` or `503` during a major incident.

## Decision

1. **Two-Stage Hybrid Retrieval (`src/gemini_kedb/triage.py`):** Pre-rank `APPROVED` records locally using zero-dependency Okapi `BM25Retriever` (`Top-5` shortlist), then pass only those compact approved candidates to `GeminiTriageEngine` via the modern `google-genai` `client.interactions.create` API (`gemini-4-hydrogen`) constrained to `TriageResponse.model_json_schema()`.
2. **Strict Citation ID Guardrail:** Any LLM response whose `matched_id` is absent from the `APPROVED` catalog is rejected and converted into a safe `matched=false` SME escalation response.
3. **Graceful Degradation on AI Outage:** Inside `TriageService.search()`, if the primary AI engine raises `TriageEngineError`, catch it and automatically fall back to `OfflineBM25TriageEngine`, returning HTTP `200 OK` with `degraded_mode: true` and `fallback_reason` instead of `502 Bad Gateway`.
4. **Bounded Egress Protection:** Protect search and extraction endpoints with a sliding-window rate limiter (`SlidingWindowRateLimiter`, HTTP `429` + `Retry-After`) and measure every search outcome in `triage_runs`.

## Consequences

- **Positive:** Token usage stays small and constant regardless of catalog growth, zero unapproved records can leak, local CI evals (`eval_runner.py`) run deterministically at `100%` Top-1 accuracy with zero API keys, and responders still receive verified matches if external AI endpoints fail.
- **Trade-off:** Degraded fallback matches rely on lexical BM25 overlap until upstream Gemini availability recovers.

## Production Migration Path

As records scale beyond `1,000+`, delegate stage-1 candidate generation to PostgreSQL `tsvector` + `pgvector` HNSW (RRF) inside `SQLKnownErrorStore` while keeping `TriageService`, JSON Schema enforcement, and deterministic BM25 fallback unchanged.
