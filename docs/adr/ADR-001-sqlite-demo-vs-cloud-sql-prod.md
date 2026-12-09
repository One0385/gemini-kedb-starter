# ADR-001: Ephemeral SQLite Demo vs. Cloud SQL PostgreSQL Production

**Status:** Accepted

## Context

Commercial ITSM suites charge ongoing per-seat licensing, while even managed relational databases (Google Cloud SQL for PostgreSQL) have **no Always Free tier** (~USD 9-12/month baseline) that could accrue idle billing on a public portfolio demonstration. At the same time, production banking operations require ACID persistence, concurrent multi-engineer editing safety, and structured audit logs.

## Decision

1. Define a single storage boundary (`KnownErrorStore` protocol in [`src/gemini_kedb/store.py`](../../src/gemini_kedb/store.py)) backed by `SQLKnownErrorStore` using SQLAlchemy `2.x`.
2. Default local and Cloud Run `$0` FinOps demo deployments to SQLite (`DATABASE_URL=sqlite:////tmp/kedb.db` on Cloud Run, `sqlite:///./data/kedb.db` locally), with zero external DB infrastructure provisioned by default.
3. Enforce atomic **optimistic concurrency control** via a first-class `version` column (`UPDATE ... WHERE id = :id AND version = :expected_version`), returning `409 Conflict` (`ConcurrencyConflictError`) on stale updates across both SQLite and PostgreSQL.
4. Keep an automatic additive column check (`ALTER TABLE known_errors ADD COLUMN version ...`) at startup so existing demo databases upgrade without manual migration scripts.

## Consequences

- **Positive:** Public Cloud Run demonstrations run inside Google Cloud Always Free quotas with zero surprise database charges, while `DATABASE_URL=postgresql+psycopg://...` enables Cloud SQL in production with no domain-code changes.
- **Trade-off:** Ephemeral `/tmp/kedb.db` inside Cloud Run resets cleanly to synthetic fixture data on cold container restarts, making it unsuitable for persistent production state until switched to Cloud SQL.

## Production Migration Path

Mount Private VPC connectivity from Cloud Run, inject `DATABASE_URL` via Secret Manager pointing at Cloud SQL for PostgreSQL (`psycopg[binary]`), and back full history exports into BigQuery/Power BI.
