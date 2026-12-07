"""In-memory repository for KEDB records with JSON fixture seeding."""

from __future__ import annotations

import json
from pathlib import Path
from threading import Lock

from gemini_kedb.models import AuditEntry, KnownErrorRecord, KnownErrorStatus


class InMemoryKnownErrorStore:
    """Thread-safe in-memory store for known-error records."""

    def __init__(self, initial_records: list[KnownErrorRecord] | None = None) -> None:
        self._lock = Lock()
        self._records: dict[str, KnownErrorRecord] = {}
        for record in initial_records or []:
            self._records[record.id] = record

    @classmethod
    def from_json_file(cls, path: Path) -> InMemoryKnownErrorStore:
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
        return cls(records)

    def next_id(self) -> str:
        """Generate the next sequential KE-XXX identifier."""
        with self._lock:
            numeric_ids = [
                int(rec_id.split("-")[1])
                for rec_id in self._records
                if rec_id.startswith("KE-") and rec_id.split("-")[1].isdigit()
            ]
            next_num = max(numeric_ids, default=0) + 1
            return f"KE-{next_num:03d}"

    def add(self, record: KnownErrorRecord) -> KnownErrorRecord:
        """Persist a new record."""
        with self._lock:
            self._records[record.id] = record
            return record

    def get(self, record_id: str) -> KnownErrorRecord | None:
        """Fetch a record by ID, or None if missing."""
        with self._lock:
            return self._records.get(record_id)

    def save(self, record: KnownErrorRecord) -> KnownErrorRecord:
        """Persist updates to an existing record."""
        with self._lock:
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
