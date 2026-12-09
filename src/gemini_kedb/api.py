"""FastAPI application exposing KEDB triage search, governance workflow, metrics, and Web UI."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, field_validator

from gemini_kedb.extractor import (
    SUPPORTED_EXTRACT_MODELS,
    DraftExtractionError,
    DraftExtractionService,
    DraftExtractor,
    ExtractedKnownErrorDraft,
    create_draft_extractor,
)
from gemini_kedb.governance import (
    GovernanceService,
    InvalidStateTransitionError,
    KnownErrorNotFoundError,
)
from gemini_kedb.models import (
    KnownErrorCreate,
    KnownErrorRecord,
    KnownErrorStatus,
    KnownErrorUpdate,
    TriageMetrics,
)
from gemini_kedb.store import KnownErrorStore, SQLKnownErrorStore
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


class ExtractDraftRequest(BaseModel):
    """Messy ticket/chat dump submitted for pre-redaction and KEDB draft cleanup."""

    raw_notes: str = Field(min_length=10, max_length=8000)
    model: str | None = Field(default=None, max_length=80)

    @field_validator("raw_notes")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Incident notes must not be blank.")
        return value.strip()


class HealthResponse(BaseModel):
    """Health, lifecycle counts, storage backend, and active triage/cleaner metadata."""

    status: str
    approved_count: int
    in_review_count: int
    draft_count: int
    rejected_count: int
    total_count: int
    storage: str
    engine: str
    extractor: str
    live_ai_enabled: bool
    supported_extract_models: list[str]


def _default_store() -> KnownErrorStore:
    db_url = os.getenv("DATABASE_URL", "sqlite:///./data/kedb.db").strip() or "sqlite:///./data/kedb.db"
    sql_store = SQLKnownErrorStore(db_url)
    sql_store.seed_if_empty(_DEFAULT_FIXTURE)
    return sql_store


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
    store: KnownErrorStore | None = None,
    engine: TriageEngine | None = None,
    extractor: DraftExtractor | None = None,
) -> FastAPI:
    """Create a configured FastAPI instance with injectable store, engine, and cleaner."""
    resolved_store = store if store is not None else _default_store()
    resolved_engine = engine if engine is not None else create_triage_engine()
    resolved_extractor = extractor if extractor is not None else create_draft_extractor()
    governance = GovernanceService(resolved_store)
    triage = TriageService(store=resolved_store, engine=resolved_engine)
    extraction = DraftExtractionService(extractor=resolved_extractor)

    app = FastAPI(
        title="Gemini KEDB Starter",
        version="0.2.0",
        description=(
            "NDA-safe AIOps Known Error Database with Gemini structured triage, "
            "BM25 hybrid retrieval, revision diffs, and HITL approval."
        ),
    )

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def serve_ui() -> HTMLResponse:
        return HTMLResponse(_STATIC_INDEX.read_text(encoding="utf-8"))

    @app.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        records = governance.list_all()
        counts = {s: 0 for s in KnownErrorStatus}
        for rec in records:
            counts[rec.status] += 1
        return HealthResponse(
            status="ok",
            approved_count=counts[KnownErrorStatus.APPROVED],
            in_review_count=counts[KnownErrorStatus.IN_REVIEW],
            draft_count=counts[KnownErrorStatus.DRAFT],
            rejected_count=counts[KnownErrorStatus.REJECTED],
            total_count=len(records),
            storage=getattr(resolved_store, "storage_backend", "memory"),
            engine=triage.engine_name,
            extractor=extraction.extractor_name,
            live_ai_enabled=extraction.live_ai_enabled,
            supported_extract_models=list(SUPPORTED_EXTRACT_MODELS),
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

    @app.post("/api/known-errors/extract", response_model=ExtractedKnownErrorDraft)
    def extract_known_error_draft(body: ExtractDraftRequest) -> ExtractedKnownErrorDraft:
        try:
            return extraction.extract(body.raw_notes, model_override=body.model)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        except DraftExtractionError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    @app.patch("/api/known-errors/{record_id}", response_model=KnownErrorRecord)
    def edit_known_error(record_id: str, body: KnownErrorUpdate) -> KnownErrorRecord:
        return _run_governance_op(lambda: governance.edit_record(record_id, body))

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

    @app.get("/api/metrics", response_model=TriageMetrics)
    def get_metrics() -> TriageMetrics:
        return resolved_store.get_metrics()

    return app


app = create_app()
