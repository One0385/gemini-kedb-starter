import sqlite3
from pathlib import Path

import pytest

from gemini_kedb.models import (
    AuditEntry,
    FieldDiff,
    KnownErrorRecord,
    KnownErrorStatus,
    TriageRunRecord,
)
from gemini_kedb.store import ConcurrencyConflictError, SQLKnownErrorStore

_FIXTURE = Path(__file__).resolve().parents[1] / "data" / "sample_incidents.json"


def test_sql_store_persists_records_and_audit_diffs_across_restarts(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'nested' / 'kedb.db'}"
    store1 = SQLKnownErrorStore(db_url)

    record = KnownErrorRecord(
        id=store1.next_id(),
        title="Cloud SQL Pool Exhaustion",
        service="cloud-sql-pool",
        severity="SEV-1",
        symptoms=["HTTP 503", "connection slots reserved"],
        root_cause="Workers bypassed PgBouncer.",
        workaround_steps=["Point workers at port 6432."],
        status=KnownErrorStatus.DRAFT,
        submitted_by="sre-oncall",
        audit_trail=[
            AuditEntry(
                action="EDIT",
                actor="sre-oncall",
                from_status=KnownErrorStatus.DRAFT,
                to_status=KnownErrorStatus.DRAFT,
                note="Clarified root cause",
                changes={
                    "root_cause": FieldDiff(
                        before="Old cause", after="Workers bypassed PgBouncer."
                    )
                },
            )
        ],
    )
    store1.add(record)
    assert store1.next_id() == "KE-002"

    # Re-open against the same file to confirm real persistence across process restarts.
    store2 = SQLKnownErrorStore(db_url)
    loaded = store2.get("KE-001")
    assert loaded is not None
    assert loaded.title == "Cloud SQL Pool Exhaustion"
    assert loaded.audit_trail[0].changes["root_cause"].before == "Old cause"
    assert loaded.audit_trail[0].changes["root_cause"].after == "Workers bypassed PgBouncer."
    assert store2.list_approved() == []

    approved = loaded.model_copy(
        update={"status": KnownErrorStatus.APPROVED, "approver": "platform-lead"}
    )
    store2.save(approved)

    store3 = SQLKnownErrorStore(db_url)
    assert [r.id for r in store3.list_approved()] == ["KE-001"]


def test_sql_store_seed_if_empty_is_idempotent(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'seed.db'}"
    store = SQLKnownErrorStore(db_url)

    seeded_first = store.seed_if_empty(_FIXTURE)
    assert seeded_first == 8
    initial_total = len(store.list_all())
    assert initial_total == 8

    # Second startup must never overwrite or duplicate existing data.
    seeded_second = store.seed_if_empty(_FIXTURE)
    assert seeded_second == 0
    assert len(store.list_all()) == initial_total


def test_sql_store_records_triage_runs_and_computes_metrics_across_restarts(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{tmp_path / 'metrics.db'}"
    store1 = SQLKnownErrorStore(db_url)

    empty_metrics = store1.get_metrics()
    assert empty_metrics.total_searches == 0
    assert empty_metrics.match_rate == 0.0
    assert empty_metrics.recent_runs == []

    runs = [
        TriageRunRecord(
            query="HTTP 503 pool exhausted",
            matched=True,
            matched_id="KE-001",
            confidence=0.91,
            engine="offline-bm25-demo",
            latency_ms=10.0,
        ),
        TriageRunRecord(
            query="502 upstream closed connection",
            matched=True,
            matched_id="KE-006",
            confidence=0.88,
            engine="offline-bm25-demo",
            latency_ms=20.0,
        ),
        TriageRunRecord(
            query="unknown quantum flux failure",
            matched=False,
            matched_id=None,
            confidence=0.0,
            engine="offline-bm25-demo",
            latency_ms=30.0,
        ),
        TriageRunRecord(
            query="JWT unknown kid 401",
            matched=True,
            matched_id="KE-003",
            confidence=0.95,
            engine="gemini-4-hydrogen",
            latency_ms=100.0,
        ),
    ]
    for run in runs:
        store1.record_triage_run(run)

    store2 = SQLKnownErrorStore(db_url)
    metrics = store2.get_metrics()
    assert metrics.total_searches == 4
    assert metrics.matched_searches == 3
    assert metrics.match_rate == pytest.approx(0.75)
    assert metrics.avg_latency_ms == pytest.approx(40.0)
    assert metrics.p95_latency_ms >= 85.0
    assert metrics.by_engine == {"offline-bm25-demo": 3, "gemini-4-hydrogen": 1}
    assert metrics.recent_runs[0].query == "JWT unknown kid 401"


def test_sql_store_enforces_optimistic_locking_and_migrates_legacy_schema(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "optimistic.db"
    db_url = f"sqlite:///{db_file}"

    # Simulate legacy SQLite schema without the version column before store startup.
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            """
            CREATE TABLE known_errors (
                id VARCHAR(32) PRIMARY KEY,
                status VARCHAR(24) NOT NULL,
                service VARCHAR(80) NOT NULL,
                severity VARCHAR(16) NOT NULL,
                updated_at DATETIME NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        legacy_record = KnownErrorRecord(
            id="KE-001",
            title="Legacy Schema Record",
            service="cloud-sql-pool",
            severity="SEV-2",
            symptoms=["timeout"],
            root_cause="Pool saturated.",
            workaround_steps=["Restart worker."],
            status=KnownErrorStatus.DRAFT,
            submitted_by="sre-oncall",
        )
        conn.execute(
            "INSERT INTO known_errors (id, status, service, severity, updated_at, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                legacy_record.id,
                legacy_record.status.value,
                legacy_record.service,
                legacy_record.severity,
                legacy_record.updated_at.isoformat(),
                legacy_record.model_dump_json(),
            ),
        )
        conn.commit()

    store = SQLKnownErrorStore(db_url)
    loaded = store.get("KE-001")
    assert loaded is not None
    assert loaded.version == 1

    # Matching expected_version succeeds and bumps persisted version to 2.
    updated = loaded.model_copy(update={"severity": "SEV-1", "version": 2})
    saved = store.save(updated, expected_version=1)
    assert saved.version == 2

    # Stale expected_version=1 must fail atomically with ConcurrencyConflictError.
    stale_attempt = saved.model_copy(update={"severity": "SEV-3", "version": 2})
    with pytest.raises(ConcurrencyConflictError):
        store.save(stale_attempt, expected_version=1)
