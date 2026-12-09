"""Repository adapters (in-memory and SQLAlchemy) for KEDB records and triage metrics."""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path
from threading import Lock
from typing import Protocol

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import make_url

from gemini_kedb.models import (
    AuditEntry,
    KnownErrorRecord,
    KnownErrorStatus,
    TriageMetrics,
    TriageRunRecord,
)


class ConcurrencyConflictError(Exception):
    """Raised when an optimistic-locking version check fails."""


class KnownErrorStore(Protocol):
    """Storage boundary implemented by both in-memory and SQL backends."""

    storage_backend: str

    def next_id(self) -> str:
        """Generate the next sequential KE-XXX identifier."""

    def add(self, record: KnownErrorRecord) -> KnownErrorRecord:
        """Persist a new known-error record."""

    def get(self, record_id: str) -> KnownErrorRecord | None:
        """Fetch a record by ID, or None if missing."""

    def save(
        self, record: KnownErrorRecord, *, expected_version: int | None = None
    ) -> KnownErrorRecord:
        """Persist updates to an existing record, enforcing optional version lock."""

    def list_all(self) -> list[KnownErrorRecord]:
        """Return all stored records."""

    def list_by_status(self, status: KnownErrorStatus) -> list[KnownErrorRecord]:
        """Return records matching the given lifecycle status."""

    def list_approved(self) -> list[KnownErrorRecord]:
        """Return only records approved for live triage search."""

    def record_triage_run(self, run: TriageRunRecord) -> TriageRunRecord:
        """Persist execution telemetry for a triage query."""

    def get_metrics(self, recent_limit: int = 10) -> TriageMetrics:
        """Return aggregate retrieval telemetry and recent searches."""

    def seed_if_empty(self, path: Path) -> int:
        """Populate fixture records only when the store is empty."""


def load_fixture_records(path: Path) -> list[KnownErrorRecord]:
    """Load synthetic sample known errors from a JSON fixture file."""
    raw_items = json.loads(path.read_text(encoding="utf-8"))
    records: list[KnownErrorRecord] = []
    for item in raw_items:
        status = KnownErrorStatus(item.get("status", KnownErrorStatus.DRAFT))
        audit = item.get("audit_trail") or [
            AuditEntry(
                action="SEED",
                actor=item.get("approver") or item.get("submitted_by", "system"),
                from_status=None,
                to_status=status,
                note="Seeded from synthetic fixture",
            )
        ]
        records.append(KnownErrorRecord(**{**item, "audit_trail": audit}))
    return records


def _next_sequence_id(record_ids: list[str]) -> str:
    numeric_ids = [
        int(rec_id.split("-")[1])
        for rec_id in record_ids
        if rec_id.startswith("KE-") and rec_id.split("-")[1].isdigit()
    ]
    next_num = max(numeric_ids, default=0) + 1
    return f"KE-{next_num:03d}"


def _compute_metrics(runs: list[TriageRunRecord], recent_limit: int) -> TriageMetrics:
    total = len(runs)
    if total == 0:
        return TriageMetrics()

    matched_count = sum(1 for run in runs if run.matched)
    latencies = sorted(run.latency_ms for run in runs)
    avg_latency = round(sum(latencies) / total, 2)
    p95_index = max(0, min(total - 1, math.ceil(0.95 * total) - 1))
    # For small samples linear interpolation gives a smoother upper tail estimate.
    if total >= 2:
        rank = 0.95 * (total - 1)
        lo = math.floor(rank)
        hi = math.ceil(rank)
        frac = rank - lo
        p95_latency = round(latencies[lo] + frac * (latencies[hi] - latencies[lo]), 2)
    else:
        p95_latency = round(latencies[p95_index], 2)

    engine_counts = dict(Counter(run.engine for run in runs))
    newest_first = list(reversed(runs))[:recent_limit]
    return TriageMetrics(
        total_searches=total,
        matched_searches=matched_count,
        match_rate=round(matched_count / total, 4),
        avg_latency_ms=avg_latency,
        p95_latency_ms=p95_latency,
        by_engine=engine_counts,
        recent_runs=newest_first,
    )


class InMemoryKnownErrorStore:
    """Thread-safe in-memory store for known-error records and triage telemetry."""

    storage_backend = "memory"

    def __init__(self, initial_records: list[KnownErrorRecord] | None = None) -> None:
        self._lock = Lock()
        self._records: dict[str, KnownErrorRecord] = {}
        self._runs: list[TriageRunRecord] = []
        for record in initial_records or []:
            self._records[record.id] = record

    @classmethod
    def from_json_file(cls, path: Path) -> InMemoryKnownErrorStore:
        """Load synthetic sample known errors from a JSON fixture file."""
        return cls(load_fixture_records(path))

    def next_id(self) -> str:
        """Generate the next sequential KE-XXX identifier."""
        with self._lock:
            return _next_sequence_id(list(self._records.keys()))

    def add(self, record: KnownErrorRecord) -> KnownErrorRecord:
        """Persist a new record."""
        with self._lock:
            self._records[record.id] = record
            return record

    def get(self, record_id: str) -> KnownErrorRecord | None:
        """Fetch a record by ID, or None if missing."""
        with self._lock:
            return self._records.get(record_id)

    def save(
        self, record: KnownErrorRecord, *, expected_version: int | None = None
    ) -> KnownErrorRecord:
        """Persist updates to an existing record, enforcing optional version lock."""
        with self._lock:
            existing = self._records.get(record.id)
            if expected_version is not None:
                if existing is None or existing.version != expected_version:
                    actual = existing.version if existing is not None else None
                    raise ConcurrencyConflictError(
                        f"Record '{record.id}' was modified concurrently "
                        f"(expected version {expected_version}, found {actual})."
                    )
            self._records[record.id] = record
            return record

    def list_all(self) -> list[KnownErrorRecord]:
        """Return all stored records."""
        with self._lock:
            return list(self._records.values())

    def list_by_status(self, status: KnownErrorStatus) -> list[KnownErrorRecord]:
        """Return records matching the given lifecycle status."""
        with self._lock:
            return [record for record in self._records.values() if record.status == status]

    def list_approved(self) -> list[KnownErrorRecord]:
        """Return only records approved for live triage search."""
        return self.list_by_status(KnownErrorStatus.APPROVED)

    def record_triage_run(self, run: TriageRunRecord) -> TriageRunRecord:
        """Append a triage run record into memory."""
        with self._lock:
            stored = run.model_copy(update={"id": len(self._runs) + 1})
            self._runs.append(stored)
            return stored

    def get_metrics(self, recent_limit: int = 10) -> TriageMetrics:
        """Compute aggregate retrieval telemetry from recorded runs."""
        with self._lock:
            return _compute_metrics(self._runs, recent_limit)

    def seed_if_empty(self, path: Path) -> int:
        """Seed fixture records only if none currently exist."""
        with self._lock:
            if self._records or not path.exists():
                return 0
            records = load_fixture_records(path)
            for record in records:
                self._records[record.id] = record
            return len(records)


class SQLKnownErrorStore:
    """SQLAlchemy-backed store supporting local SQLite and production PostgreSQL."""

    def __init__(self, database_url: str = "sqlite:///./data/kedb.db") -> None:
        url = make_url(database_url)
        connect_args: dict[str, object] = {}
        if url.get_backend_name() == "sqlite":
            connect_args["check_same_thread"] = False
            if url.database and url.database != ":memory:":
                Path(url.database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
            self.storage_backend = "sqlite"
        else:
            self.storage_backend = "postgresql"

        self._lock = Lock()
        self._engine = create_engine(database_url, connect_args=connect_args, future=True)
        self._metadata = MetaData()
        self._records_table = Table(
            "known_errors",
            self._metadata,
            Column("id", String(32), primary_key=True),
            Column("status", String(24), nullable=False, index=True),
            Column("service", String(80), nullable=False),
            Column("severity", String(16), nullable=False),
            Column("version", Integer, nullable=False, default=1),
            Column("updated_at", DateTime(timezone=True), nullable=False),
            Column("payload_json", Text, nullable=False),
        )
        self._runs_table = Table(
            "triage_runs",
            self._metadata,
            Column("id", Integer, primary_key=True, autoincrement=True),
            Column("query", Text, nullable=False),
            Column("matched", Boolean, nullable=False),
            Column("matched_id", String(32), nullable=True),
            Column("confidence", Float, nullable=False),
            Column("engine", String(80), nullable=False),
            Column("latency_ms", Float, nullable=False),
            Column("timestamp", DateTime(timezone=True), nullable=False),
        )
        self._metadata.create_all(self._engine)
        existing_cols = {
            col["name"] for col in inspect(self._engine).get_columns("known_errors")
        }
        if "version" not in existing_cols:
            with self._engine.begin() as conn:
                conn.execute(
                    text("ALTER TABLE known_errors ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
                )

    def next_id(self) -> str:
        """Generate the next sequential KE-XXX identifier."""
        with self._lock, self._engine.connect() as conn:
            ids = list(conn.execute(select(self._records_table.c.id)).scalars())
            return _next_sequence_id(ids)

    def add(self, record: KnownErrorRecord) -> KnownErrorRecord:
        """Insert a new record into the database."""
        with self._lock, self._engine.begin() as conn:
            conn.execute(
                self._records_table.insert().values(
                    id=record.id,
                    status=record.status.value,
                    service=record.service,
                    severity=record.severity,
                    version=record.version,
                    updated_at=record.updated_at,
                    payload_json=record.model_dump_json(),
                )
            )
            return record

    def get(self, record_id: str) -> KnownErrorRecord | None:
        """Fetch a record by ID, or None if missing."""
        with self._lock, self._engine.connect() as conn:
            payload = conn.execute(
                select(self._records_table.c.payload_json).where(
                    self._records_table.c.id == record_id
                )
            ).scalar_one_or_none()
            if payload is None:
                return None
            return KnownErrorRecord.model_validate_json(payload)

    def save(
        self, record: KnownErrorRecord, *, expected_version: int | None = None
    ) -> KnownErrorRecord:
        """Update an existing record atomically, enforcing optional optimistic version lock."""
        with self._lock, self._engine.begin() as conn:
            values = {
                "status": record.status.value,
                "service": record.service,
                "severity": record.severity,
                "version": record.version,
                "updated_at": record.updated_at,
                "payload_json": record.model_dump_json(),
            }
            if expected_version is not None:
                res = conn.execute(
                    self._records_table.update()
                    .where(
                        self._records_table.c.id == record.id,
                        self._records_table.c.version == expected_version,
                    )
                    .values(**values)
                )
                if res.rowcount != 1:
                    raise ConcurrencyConflictError(
                        f"Record '{record.id}' was modified concurrently "
                        f"(expected version {expected_version})."
                    )
                return record

            existing = conn.execute(
                select(self._records_table.c.id).where(self._records_table.c.id == record.id)
            ).scalar_one_or_none()
            if existing is None:
                conn.execute(self._records_table.insert().values(id=record.id, **values))
            else:
                conn.execute(
                    self._records_table.update()
                    .where(self._records_table.c.id == record.id)
                    .values(**values)
                )
            return record

    def list_all(self) -> list[KnownErrorRecord]:
        """Return all stored records ordered by ID."""
        with self._lock, self._engine.connect() as conn:
            rows = conn.execute(
                select(self._records_table.c.payload_json).order_by(self._records_table.c.id)
            ).scalars()
            return [KnownErrorRecord.model_validate_json(raw) for raw in rows]

    def list_by_status(self, status: KnownErrorStatus) -> list[KnownErrorRecord]:
        """Return records matching the given lifecycle status."""
        with self._lock, self._engine.connect() as conn:
            rows = conn.execute(
                select(self._records_table.c.payload_json)
                .where(self._records_table.c.status == status.value)
                .order_by(self._records_table.c.id)
            ).scalars()
            return [KnownErrorRecord.model_validate_json(raw) for raw in rows]

    def list_approved(self) -> list[KnownErrorRecord]:
        """Return only records approved for live triage search."""
        return self.list_by_status(KnownErrorStatus.APPROVED)

    def record_triage_run(self, run: TriageRunRecord) -> TriageRunRecord:
        """Persist a triage search execution row."""
        with self._lock, self._engine.begin() as conn:
            res = conn.execute(
                self._runs_table.insert().values(
                    query=run.query,
                    matched=run.matched,
                    matched_id=run.matched_id,
                    confidence=run.confidence,
                    engine=run.engine,
                    latency_ms=run.latency_ms,
                    timestamp=run.timestamp,
                )
            )
            inserted_id = res.inserted_primary_key[0] if res.inserted_primary_key else None
            return run.model_copy(update={"id": inserted_id})

    def get_metrics(self, recent_limit: int = 10) -> TriageMetrics:
        """Compute aggregate retrieval telemetry from persisted triage runs."""
        with self._lock, self._engine.connect() as conn:
            rows = conn.execute(
                select(self._runs_table).order_by(self._runs_table.c.id)
            ).mappings()
            runs = [
                TriageRunRecord(
                    id=row["id"],
                    query=row["query"],
                    matched=bool(row["matched"]),
                    matched_id=row["matched_id"],
                    confidence=float(row["confidence"]),
                    engine=row["engine"],
                    latency_ms=float(row["latency_ms"]),
                    timestamp=row["timestamp"],
                )
                for row in rows
            ]
            return _compute_metrics(runs, recent_limit)

    def seed_if_empty(self, path: Path) -> int:
        """Seed synthetic fixture rows only when the database table is empty."""
        if not path.exists():
            return 0
        with self._lock, self._engine.begin() as conn:
            existing_count = conn.execute(
                select(func.count()).select_from(self._records_table)
            ).scalar_one()
            if existing_count > 0:
                return 0
            records = load_fixture_records(path)
            for record in records:
                conn.execute(
                    self._records_table.insert().values(
                        id=record.id,
                        status=record.status.value,
                        service=record.service,
                        severity=record.severity,
                        version=record.version,
                        updated_at=record.updated_at,
                        payload_json=record.model_dump_json(),
                    )
                )
            return len(records)
