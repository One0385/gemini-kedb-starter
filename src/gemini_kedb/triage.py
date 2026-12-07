"""AI triage retrieval engines powered by Gemini Interactions API + offline demo fallback."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Protocol

from google import genai
from pydantic import BaseModel, Field, ValidationError

from gemini_kedb.models import KnownErrorRecord
from gemini_kedb.store import InMemoryKnownErrorStore

DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
_STOP_WORDS = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "into",
    "onto",
    "seeing",
    "during",
    "under",
    "error",
    "issue",
    "problem",
}


class TriageEngineError(Exception):
    """Raised when the AI triage backend fails or returns invalid structured output."""


class TriageResponse(BaseModel):
    """Structured triage response enforced via Gemini JSON Schema output."""

    matched: bool = Field(description="True when an approved known error explains the symptoms.")
    matched_id: str | None = Field(
        default=None, description="ID of the matching approved known error, e.g. KE-001."
    )
    title: str | None = Field(default=None, description="Title of the matched known error.")
    service: str | None = Field(default=None, description="Affected service name.")
    confidence: float = Field(
        ge=0.0, le=1.0, description="Confidence score between 0.0 and 1.0."
    )
    root_cause: str | None = Field(
        default=None, description="Concise root-cause summary from the matched record."
    )
    workaround_steps: list[str] = Field(
        default_factory=list, description="Validated mitigation steps for incident responders."
    )
    rationale: str = Field(
        description=(
            "Brief explanation linking query symptoms to the matched record or escalation."
        )
    )
    engine: str = Field(default="offline-keyword-demo", description="Identifier of engine used.")


class TriageEngine(Protocol):
    """Protocol for swappable KEDB triage retrieval engines."""

    engine_name: str

    def diagnose(self, query: str, approved_records: list[KnownErrorRecord]) -> TriageResponse:
        """Match incident symptoms against APPROVED known errors only."""


def _tokenize(text: str) -> set[str]:
    tokens = {
        tok
        for tok in re.findall(r"[a-z0-9][a-z0-9._-]{1,}", text.lower())
        if len(tok) > 1 and tok not in _STOP_WORDS
    }
    expanded: set[str] = set(tokens)
    for tok in tokens:
        expanded.update(part for part in re.split(r"[-_.]", tok) if len(part) > 1)
    return expanded


class OfflineKeywordTriageEngine:
    """Zero-dependency deterministic triage matcher for local dev and CI tests."""

    engine_name = "offline-keyword-demo"

    def diagnose(self, query: str, approved_records: list[KnownErrorRecord]) -> TriageResponse:
        if not approved_records:
            return _no_match_response(
                self.engine_name, "No approved known errors exist in the KEDB yet."
            )

        query_tokens = _tokenize(query)
        if not query_tokens:
            return _no_match_response(
                self.engine_name, "Query contained no searchable technical keywords."
            )

        best_score = 0.0
        best_record: KnownErrorRecord | None = None

        for record in approved_records:
            corpus = " ".join(
                [record.id, record.title, record.service, *record.symptoms, record.root_cause]
            )
            record_tokens = _tokenize(corpus)
            overlap = query_tokens & record_tokens
            if not overlap:
                continue
            score = len(overlap) / max(len(query_tokens), 1)
            if record.service.lower() in query.lower():
                score = min(1.0, score + 0.25)
            if score > best_score:
                best_score = score
                best_record = record

        if best_record is None or best_score < 0.2:
            return _no_match_response(
                self.engine_name,
                "No approved known error met the match threshold. Escalate to on-call SME.",
            )

        confidence = round(min(0.95, max(0.35, best_score)), 2)
        return TriageResponse(
            matched=True,
            matched_id=best_record.id,
            title=best_record.title,
            service=best_record.service,
            confidence=confidence,
            root_cause=best_record.root_cause,
            workaround_steps=best_record.workaround_steps,
            rationale=(
                f"Matched approved record {best_record.id} via symptom/service token overlap."
            ),
            engine=self.engine_name,
        )


class GeminiTriageEngine:
    """Gemini Interactions API triage engine returning validated Pydantic JSON output."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = DEFAULT_GEMINI_MODEL,
        client: Any | None = None,
    ) -> None:
        self.model = model
        self.engine_name = model
        self._client = client if client is not None else genai.Client(api_key=api_key)

    def diagnose(self, query: str, approved_records: list[KnownErrorRecord]) -> TriageResponse:
        if not approved_records:
            return _no_match_response(
                self.engine_name, "No approved known errors exist in the KEDB yet."
            )

        catalog = [
            {
                "id": record.id,
                "title": record.title,
                "service": record.service,
                "severity": record.severity,
                "symptoms": record.symptoms,
                "root_cause": record.root_cause,
                "workaround_steps": record.workaround_steps,
            }
            for record in approved_records
        ]

        prompt = (
            "You are an enterprise SRE triage assistant. Match the incident query ONLY against "
            "the approved Known Error Database records below. Never invent IDs or steps outside "
            "the catalog. If no record clearly applies, set matched=false and guide escalation.\n\n"
            f"INCIDENT QUERY:\n{query}\n\n"
            f"APPROVED KEDB CATALOG:\n{json.dumps(catalog, indent=2)}"
        )

        try:
            interaction = self._client.interactions.create(
                model=self.model,
                input=prompt,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": TriageResponse.model_json_schema(),
                },
            )
            raw_text = interaction.output_text
            if not raw_text:
                raise TriageEngineError("Gemini returned an empty interaction output.")
            parsed = TriageResponse.model_validate_json(raw_text)
            return parsed.model_copy(update={"engine": self.engine_name})
        except TriageEngineError:
            raise
        except (ValidationError, Exception) as exc:
            raise TriageEngineError(f"Gemini triage lookup failed: {exc}") from exc


class TriageService:
    """High-level boundary enforcing APPROVED-only scoping before AI retrieval."""

    def __init__(self, *, store: InMemoryKnownErrorStore, engine: TriageEngine) -> None:
        self._store = store
        self._engine = engine

    @property
    def engine_name(self) -> str:
        """Return active engine identifier for health checks and UI badges."""
        return self._engine.engine_name

    def search(self, query: str) -> TriageResponse:
        """Search approved known errors matching the given incident symptom query."""
        cleaned = query.strip()
        if not cleaned:
            raise ValueError("Incident query cannot be empty.")
        approved = self._store.list_approved()
        return self._engine.diagnose(cleaned, approved)


def create_triage_engine(
    *,
    api_key: str | None = None,
    model: str | None = None,
) -> TriageEngine:
    """Select live Gemini Interactions engine if API key is set, else offline demo engine."""
    resolved_key = (os.getenv("GEMINI_API_KEY", "") if api_key is None else api_key).strip()
    resolved_model = (
        os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL) if model is None else model
    ).strip() or DEFAULT_GEMINI_MODEL

    if not resolved_key:
        return OfflineKeywordTriageEngine()
    return GeminiTriageEngine(api_key=resolved_key, model=resolved_model)


def _no_match_response(engine_name: str, rationale: str) -> TriageResponse:
    return TriageResponse(
        matched=False,
        matched_id=None,
        title=None,
        service=None,
        confidence=0.0,
        root_cause=None,
        workaround_steps=[],
        rationale=rationale,
        engine=engine_name,
    )
