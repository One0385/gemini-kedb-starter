"""Hybrid BM25 + Gemini Interactions API triage retrieval with citation guardrails."""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections import Counter
from typing import Any, Protocol

from google import genai
from pydantic import BaseModel, Field, ValidationError

from gemini_kedb.models import KnownErrorRecord, TriageRunRecord
from gemini_kedb.store import KnownErrorStore

DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
_STOP_WORDS = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "into",
    "onto",
    "that",
    "this",
    "when",
    "right",
    "seeing",
    "getting",
    "during",
    "under",
    "after",
    "another",
    "because",
    "error",
    "errors",
    "issue",
    "issues",
    "problem",
    "problems",
    "exceed",
    "exceeded",
    "exceeding",
}


class TriageEngineError(Exception):
    """Raised when the AI triage backend fails or returns invalid structured output."""


class CandidateMatch(BaseModel):
    """Ranked candidate retrieved prior to or alongside final selection."""

    id: str
    title: str
    service: str
    severity: str
    score: float
    matched_terms: list[str] = Field(default_factory=list)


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
    cited_symptoms: list[str] = Field(
        default_factory=list,
        description="Matching symptom strings from the cited approved record.",
    )
    rationale: str = Field(
        description=(
            "Brief explanation linking query symptoms to the matched record or escalation."
        )
    )
    engine: str = Field(default="offline-bm25-demo", description="Identifier of engine used.")
    candidates: list[CandidateMatch] = Field(
        default_factory=list, description="Top ranked approved candidates evaluated."
    )
    latency_ms: float = Field(
        default=0.0, description="Measured triage lookup latency in milliseconds."
    )
    degraded_mode: bool = Field(
        default=False,
        description="True when primary AI lookup failed and fell back to deterministic BM25.",
    )
    fallback_reason: str | None = Field(
        default=None, description="Diagnostic reason when degraded_mode is True."
    )


class TriageEngine(Protocol):
    """Protocol for swappable KEDB triage retrieval engines."""

    engine_name: str

    def diagnose(self, query: str, approved_records: list[KnownErrorRecord]) -> TriageResponse:
        """Match incident symptoms against APPROVED known errors only."""


def _normalize_token(token: str) -> str:
    if len(token) >= 5:
        if token.endswith("ies"):
            return token[:-3] + "y"
        if token.endswith("ing") and len(token) > 6:
            return token[:-3]
        if token.endswith("ed") and len(token) > 5:
            return token[:-2]
        if token.endswith("s") and not token.endswith(("ss", "us", "is")):
            return token[:-1]
    return token


def _tokenize_list(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in re.findall(r"[a-z0-9][a-z0-9._-]{1,}", text.lower()):
        cleaned = raw.strip("._-")
        if len(cleaned) <= 1 or cleaned in _STOP_WORDS:
            continue
        norm = _normalize_token(cleaned)
        if norm not in _STOP_WORDS:
            tokens.append(norm)
        parts = [p for p in re.split(r"[-_.]", cleaned) if len(p) > 1]
        if len(parts) > 1:
            for part in parts:
                part_norm = _normalize_token(part)
                if part_norm not in _STOP_WORDS:
                    tokens.append(part_norm)
    return tokens


def _matching_symptoms(query_terms: set[str], record: KnownErrorRecord) -> list[str]:
    hits: list[str] = []
    for symptom in record.symptoms:
        sym_terms = set(_tokenize_list(symptom))
        if sym_terms & query_terms:
            hits.append(symptom)
    return hits or record.symptoms[:1]


class BM25Retriever:
    """Okapi BM25 retriever over approved Known Error records."""

    def __init__(self, *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b

    def rank_with_coverage(
        self, query: str, records: list[KnownErrorRecord], top_k: int = 3
    ) -> tuple[list[CandidateMatch], float]:
        """Rank approved records and return (top_k candidates, top IDF coverage ratio)."""
        query_terms = list(dict.fromkeys(_tokenize_list(query)))
        if not query_terms or not records:
            return [], 0.0

        docs: list[list[str]] = []
        for rec in records:
            weighted_text = " ".join(
                [
                    rec.id,
                    rec.title,
                    rec.title,
                    rec.service,
                    rec.service,
                    *rec.symptoms,
                    *rec.symptoms,
                    rec.root_cause,
                ]
            )
            docs.append(_tokenize_list(weighted_text))

        num_docs = len(docs)
        avg_dl = sum(len(doc) for doc in docs) / max(num_docs, 1)
        doc_freqs = Counter(term for doc in docs for term in set(doc))

        def idf(term: str) -> float:
            df = doc_freqs.get(term, 0)
            return math.log((num_docs - df + 0.5) / (df + 0.5) + 1.0)

        max_unknown_idf = math.log((num_docs + 0.5) / 0.5 + 1.0)
        total_query_idf = sum(
            idf(t) if t in doc_freqs else max_unknown_idf for t in query_terms
        )

        scored: list[tuple[CandidateMatch, float]] = []
        for rec, doc in zip(records, docs, strict=True):
            tf = Counter(doc)
            dl = len(doc)
            raw_score = 0.0
            matched_terms: list[str] = []
            matched_idf = 0.0

            for term in query_terms:
                freq = tf.get(term, 0)
                if freq == 0:
                    continue
                term_idf = idf(term)
                denom = freq + self.k1 * (1.0 - self.b + self.b * (dl / max(avg_dl, 1.0)))
                raw_score += term_idf * ((freq * (self.k1 + 1.0)) / denom)
                matched_terms.append(term)
                matched_idf += term_idf

            if rec.service.lower() in query.lower():
                raw_score += 2.0

            if raw_score <= 0.0 or not matched_terms:
                continue

            coverage = matched_idf / max(total_query_idf, 1e-6)
            scored.append(
                (
                    CandidateMatch(
                        id=rec.id,
                        title=rec.title,
                        service=rec.service,
                        severity=rec.severity,
                        score=round(raw_score, 3),
                        matched_terms=matched_terms,
                    ),
                    coverage,
                )
            )

        scored.sort(key=lambda item: item[0].score, reverse=True)
        top_items = scored[:top_k]
        top_coverage = top_items[0][1] if top_items else 0.0
        return [item[0] for item in top_items], top_coverage

    def rank(
        self, query: str, records: list[KnownErrorRecord], top_k: int = 3
    ) -> list[CandidateMatch]:
        """Rank approved records using Okapi BM25 scores."""
        candidates, _ = self.rank_with_coverage(query, records, top_k=top_k)
        return candidates


class OfflineBM25TriageEngine:
    """Zero-dependency Okapi BM25 triage matcher for local dev, evals, and CI."""

    engine_name = "offline-bm25-demo"

    def __init__(self, retriever: BM25Retriever | None = None) -> None:
        self._retriever = retriever or BM25Retriever()

    def diagnose(self, query: str, approved_records: list[KnownErrorRecord]) -> TriageResponse:
        if not approved_records:
            return _no_match_response(
                self.engine_name, "No approved known errors exist in the KEDB yet."
            )

        query_terms = set(_tokenize_list(query))
        if not query_terms:
            return _no_match_response(
                self.engine_name, "Query contained no searchable technical keywords."
            )

        candidates, top_coverage = self._retriever.rank_with_coverage(
            query, approved_records, top_k=3
        )
        if not candidates:
            return _no_match_response(
                self.engine_name,
                "No approved known error matched the incident query. Escalate to on-call SME.",
            )

        best = candidates[0]
        if best.score < 3.0 or (len(best.matched_terms) < 2 and top_coverage < 0.30):
            return _no_match_response(
                self.engine_name,
                "No approved known error met the match threshold. Escalate to on-call SME.",
                candidates=candidates,
            )

        records_by_id = {rec.id: rec for rec in approved_records}
        best_record = records_by_id[best.id]
        confidence = round(min(0.96, max(0.45, 0.35 + top_coverage * 0.65)), 2)

        return TriageResponse(
            matched=True,
            matched_id=best_record.id,
            title=best_record.title,
            service=best_record.service,
            confidence=confidence,
            root_cause=best_record.root_cause,
            workaround_steps=best_record.workaround_steps,
            cited_symptoms=_matching_symptoms(query_terms, best_record),
            rationale=(
                f"BM25 top match {best_record.id} (score {best.score:.2f}) via terms: "
                + ", ".join(best.matched_terms[:5])
                + "."
            ),
            engine=self.engine_name,
            candidates=candidates,
        )


OfflineKeywordTriageEngine = OfflineBM25TriageEngine


class GeminiTriageEngine:
    """Gemini Interactions API triage engine backed by BM25 candidate shortlisting."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = DEFAULT_GEMINI_MODEL,
        client: Any | None = None,
        retriever: BM25Retriever | None = None,
    ) -> None:
        self.model = model
        self.engine_name = model
        self._client = client if client is not None else genai.Client(api_key=api_key)
        self._retriever = retriever or BM25Retriever()

    def diagnose(self, query: str, approved_records: list[KnownErrorRecord]) -> TriageResponse:
        if not approved_records:
            return _no_match_response(
                self.engine_name, "No approved known errors exist in the KEDB yet."
            )

        records_by_id = {rec.id: rec for rec in approved_records}
        candidates = self._retriever.rank(query, approved_records, top_k=5)
        shortlisted = (
            [records_by_id[cand.id] for cand in candidates if cand.id in records_by_id]
            or approved_records[:8]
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
            for record in shortlisted
        ]

        prompt = (
            "You are an enterprise SRE triage assistant. Match the incident query ONLY against "
            "the approved Known Error Database records below. Never invent IDs or steps outside "
            "the catalog. Cite matching symptoms verbatim. If no record clearly applies, set "
            "matched=false and guide escalation.\n\n"
            f"INCIDENT QUERY:\n{query}\n\n"
            f"APPROVED KEDB SHORTLIST:\n{json.dumps(catalog, indent=2)}"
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
        except TriageEngineError:
            raise
        except (ValidationError, Exception) as exc:
            raise TriageEngineError(f"Gemini triage lookup failed: {exc}") from exc

        # Citation guardrail: reject hallucinated or unapproved IDs returned by the model.
        if parsed.matched:
            if not parsed.matched_id or parsed.matched_id not in records_by_id:
                return _no_match_response(
                    self.engine_name,
                    (
                        f"Guardrail blocked unapproved or unknown citation "
                        f"'{parsed.matched_id}'. Escalate to on-call SME."
                    ),
                    candidates=candidates[:3],
                )
            matched_rec = records_by_id[parsed.matched_id]
            cited = parsed.cited_symptoms or _matching_symptoms(
                set(_tokenize_list(query)), matched_rec
            )
            return parsed.model_copy(
                update={
                    "engine": self.engine_name,
                    "cited_symptoms": cited,
                    "candidates": candidates[:3],
                }
            )

        return parsed.model_copy(
            update={"engine": self.engine_name, "candidates": candidates[:3]}
        )


class TriageService:
    """High-level boundary enforcing APPROVED-only scoping, fallback, and telemetry recording."""

    def __init__(
        self,
        *,
        store: KnownErrorStore,
        engine: TriageEngine,
        fallback_engine: TriageEngine | None = None,
    ) -> None:
        self._store = store
        self._engine = engine
        if fallback_engine is not None:
            self._fallback_engine: TriageEngine | None = fallback_engine
        elif not isinstance(engine, OfflineBM25TriageEngine):
            self._fallback_engine = OfflineBM25TriageEngine()
        else:
            self._fallback_engine = None

    @property
    def engine_name(self) -> str:
        """Return active engine identifier for health checks and UI badges."""
        return self._engine.engine_name

    def search(self, query: str) -> TriageResponse:
        """Search approved known errors, falling back to BM25 on AI engine errors."""
        cleaned = query.strip()
        if not cleaned:
            raise ValueError("Incident query cannot be empty.")

        start = time.perf_counter()
        approved = self._store.list_approved()
        try:
            response = self._engine.diagnose(cleaned, approved)
        except TriageEngineError as exc:
            if self._fallback_engine is None:
                raise
            response = self._fallback_engine.diagnose(cleaned, approved).model_copy(
                update={
                    "degraded_mode": True,
                    "fallback_reason": str(exc),
                }
            )
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)

        final_response = response.model_copy(update={"latency_ms": elapsed_ms})
        self._store.record_triage_run(
            TriageRunRecord(
                query=cleaned,
                matched=final_response.matched,
                matched_id=final_response.matched_id,
                confidence=final_response.confidence,
                engine=final_response.engine,
                latency_ms=elapsed_ms,
            )
        )
        return final_response


def create_triage_engine(
    *,
    api_key: str | None = None,
    model: str | None = None,
) -> TriageEngine:
    """Select live Gemini Interactions engine if API key is set, else offline BM25 engine."""
    resolved_key = (os.getenv("GEMINI_API_KEY", "") if api_key is None else api_key).strip()
    resolved_model = (
        os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL) if model is None else model
    ).strip() or DEFAULT_GEMINI_MODEL

    if not resolved_key:
        return OfflineBM25TriageEngine()
    return GeminiTriageEngine(api_key=resolved_key, model=resolved_model)


def _no_match_response(
    engine_name: str,
    rationale: str,
    *,
    candidates: list[CandidateMatch] | None = None,
) -> TriageResponse:
    return TriageResponse(
        matched=False,
        matched_id=None,
        title=None,
        service=None,
        confidence=0.0,
        root_cause=None,
        workaround_steps=[],
        cited_symptoms=[],
        rationale=rationale,
        engine=engine_name,
        candidates=candidates or [],
    )
