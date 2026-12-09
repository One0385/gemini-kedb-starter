"""Domain models for the Known Error Database (KEDB)."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    """Return the current UTC timestamp."""
    return datetime.now(UTC)


class KnownErrorStatus(StrEnum):
    """Lifecycle states enforced by the KEDB approval gate."""

    DRAFT = "DRAFT"
    IN_REVIEW = "IN_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class FieldDiff(BaseModel):
    """Before/after values for a single modified record field."""

    before: Any
    after: Any


class AuditEntry(BaseModel):
    """Immutable audit log event recording a governance transition."""

    action: str
    actor: str
    from_status: KnownErrorStatus | None = None
    to_status: KnownErrorStatus
    note: str | None = None
    changes: dict[str, FieldDiff] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=utc_now)


class KnownErrorCreate(BaseModel):
    """Input payload for submitting a new draft known error."""

    id: str | None = None
    title: str = Field(min_length=3, max_length=160)
    service: str = Field(min_length=2, max_length=80)
    severity: str = Field(default="SEV-2", pattern=r"^SEV-[1-4]$")
    symptoms: list[str] = Field(min_length=1)
    root_cause: str = Field(min_length=5)
    workaround_steps: list[str] = Field(min_length=1)
    permanent_fix: str | None = None
    submitted_by: str = Field(min_length=2, max_length=80)


class KnownErrorUpdate(BaseModel):
    """Patch payload for editing an existing known error with audit attribution."""

    title: str | None = Field(default=None, min_length=3, max_length=160)
    service: str | None = Field(default=None, min_length=2, max_length=80)
    severity: str | None = Field(default=None, pattern=r"^SEV-[1-4]$")
    symptoms: list[str] | None = Field(default=None, min_length=1)
    root_cause: str | None = Field(default=None, min_length=5)
    workaround_steps: list[str] | None = Field(default=None, min_length=1)
    permanent_fix: str | None = None
    actor: str = Field(min_length=2, max_length=80)
    note: str | None = Field(default=None, max_length=300)
    expected_version: int | None = Field(default=None, ge=1)


class KnownErrorRecord(BaseModel):
    """Stored known-error record with full approval state and audit history."""

    id: str
    title: str
    service: str
    severity: str = "SEV-2"
    symptoms: list[str]
    root_cause: str
    workaround_steps: list[str]
    permanent_fix: str | None = None
    status: KnownErrorStatus = KnownErrorStatus.DRAFT
    submitted_by: str
    approver: str | None = None
    rejection_reason: str | None = None
    version: int = 1
    updated_at: datetime = Field(default_factory=utc_now)
    audit_trail: list[AuditEntry] = Field(default_factory=list)


class TriageRunRecord(BaseModel):
    """Recorded execution telemetry for a single KEDB triage query."""

    id: int | None = None
    query: str
    matched: bool
    matched_id: str | None = None
    confidence: float = 0.0
    engine: str
    latency_ms: float
    timestamp: datetime = Field(default_factory=utc_now)


class TriageMetrics(BaseModel):
    """Aggregated retrieval telemetry returned by /api/metrics."""

    total_searches: int = 0
    matched_searches: int = 0
    match_rate: float = 0.0
    avg_latency_ms: float = 0.0
    p95_latency_ms: float = 0.0
    by_engine: dict[str, int] = Field(default_factory=dict)
    recent_runs: list[TriageRunRecord] = Field(default_factory=list)
