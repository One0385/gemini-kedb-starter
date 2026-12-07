"""Domain models for the Known Error Database (KEDB)."""

from datetime import UTC, datetime
from enum import StrEnum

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


class AuditEntry(BaseModel):
    """Immutable audit log event recording a governance transition."""

    action: str
    actor: str
    from_status: KnownErrorStatus | None = None
    to_status: KnownErrorStatus
    note: str | None = None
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
    updated_at: datetime = Field(default_factory=utc_now)
    audit_trail: list[AuditEntry] = Field(default_factory=list)
