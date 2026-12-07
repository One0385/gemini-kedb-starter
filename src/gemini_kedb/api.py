"""FastAPI application exposing KEDB triage search, governance workflow, and Web UI."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, field_validator

from gemini_kedb.governance import (
    GovernanceService,
    InvalidStateTransitionError,
    KnownErrorNotFoundError,
)
from gemini_kedb.models import KnownErrorCreate, KnownErrorRecord, KnownErrorStatus
from gemini_kedb.store import InMemoryKnownErrorStore
from gemini_kedb.triage import (
    TriageEngine,
    TriageEngineError,
    TriageResponse,
    TriageService,
    create_triage_engine,
)

_DEFAULT_FIXTURE = Path(__file__).resolve().parents[2] / "data" / "sample_incidents.json"
_STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


class ActorNoteRequest(BaseModel):
    """Payload for submit/approve governance actions."""

    actor: str = Field(default="problem-reviewer", min_length=2, max_length=80)
    note: str | None = Field(default=None, max_length=300)


class RejectRequest(BaseModel):
    """Payload requiring a rationale when rejecting a proposed known error."""

    actor: str = Field(default="problem-reviewer", min_length=2, max_length=80)
    reason: str = Field(min_length=3, max_length=300)

    @field_validator("reason")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Rejection reason must not be blank.")
        return value.strip()


class TriageQueryRequest(BaseModel):
    """Natural-language incident symptom query submitted by triage engineers."""

    query: str = Field(min_length=2, max_length=1000)

    @field_validator("query")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Query must not be blank.")
        return value.strip()


class HealthResponse(BaseModel):
    """Health and engine mode metadata."""

    status: str
    approved_count: int
    total_count: int
    engine: str


def _default_store() -> InMemoryKnownErrorStore:
    if _STATIC_INDEX and _DEFAULT_FIXTURE.exists():
        return InMemoryKnownErrorStore.from_json_file(_DEFAULT_FIXTURE)
    return InMemoryKnownErrorStore()


def _run_governance_op[T](fn: Callable[[], T]) -> T:
    try:
        return fn()
    except KnownErrorNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc


def create_app(
    *,
    store: InMemoryKnownErrorStore | None = None,
    engine: TriageEngine | None = None,
) -> FastAPI:
    """Create a configured FastAPI instance with injectable store and triage engine."""
    resolved_store = store if store is not None else _default_store()
    resolved_engine = engine if engine is not None else create_triage_engine()
    governance = GovernanceService(resolved_store)
    triage = TriageService(store=resolved_store, engine=resolved_engine)

    app = FastAPI(
        title="Gemini KEDB Starter",
        version="0.1.0",
        description=(
            "NDA-safe AIOps Known Error Database with Gemini structured triage & HITL approval."
        ),
    )

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def serve_ui() -> HTMLResponse:
        return HTMLResponse(_STATIC_INDEX.read_text(encoding="utf-8"))

    @app.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            approved_count=len(governance.list_approved()),
            total_count=len(governance.list_all()),
            engine=triage.engine_name,
        )

    @app.get("/api/known-errors", response_model=list[KnownErrorRecord])
    def list_known_errors(
        record_status: KnownErrorStatus | None = Query(default=None, alias="status"),
    ) -> list[KnownErrorRecord]:
        if record_status is not None:
            return resolved_store.list_by_status(record_status)
        return governance.list_all()

    @app.post(
        "/api/known-errors",
        response_model=KnownErrorRecord,
        status_code=status.HTTP_201_CREATED,
    )
    def create_known_error(payload: KnownErrorCreate) -> KnownErrorRecord:
        return governance.create_draft(payload)

    @app.post("/api/known-errors/{record_id}/submit", response_model=KnownErrorRecord)
    def submit_known_error(record_id: str, body: ActorNoteRequest) -> KnownErrorRecord:
        return _run_governance_op(
            lambda: governance.submit_for_review(record_id, actor=body.actor, note=body.note)
        )

    @app.post("/api/known-errors/{record_id}/approve", response_model=KnownErrorRecord)
    def approve_known_error(record_id: str, body: ActorNoteRequest) -> KnownErrorRecord:
        return _run_governance_op(
            lambda: governance.approve(record_id, approver=body.actor, note=body.note)
        )

    @app.post("/api/known-errors/{record_id}/reject", response_model=KnownErrorRecord)
    def reject_known_error(record_id: str, body: RejectRequest) -> KnownErrorRecord:
        return _run_governance_op(
            lambda: governance.reject(record_id, reviewer=body.actor, reason=body.reason)
        )

    @app.post("/api/triage/search", response_model=TriageResponse)
    def triage_search(body: TriageQueryRequest) -> TriageResponse:
        try:
            return triage.search(body.query)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        except TriageEngineError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return app


app = create_app()
