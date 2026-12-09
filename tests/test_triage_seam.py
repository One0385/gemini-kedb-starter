from types import SimpleNamespace

import pytest

from gemini_kedb.governance import GovernanceService
from gemini_kedb.models import KnownErrorCreate, KnownErrorRecord
from gemini_kedb.store import InMemoryKnownErrorStore
from gemini_kedb.triage import (
    BM25Retriever,
    GeminiTriageEngine,
    OfflineBM25TriageEngine,
    OfflineKeywordTriageEngine,
    TriageEngineError,
    TriageResponse,
    TriageService,
    create_triage_engine,
)


def _seed_mixed_store() -> InMemoryKnownErrorStore:
    store = InMemoryKnownErrorStore()
    gov = GovernanceService(store)

    ke_approved = gov.create_draft(
        KnownErrorCreate(
            id="KE-101",
            title="PostgreSQL Connection Pool Exhaustion Under Burst Traffic",
            service="cloud-sql-pool",
            severity="SEV-1",
            symptoms=[
                "HTTP 503 Service Unavailable",
                "remaining connection slots reserved",
                "SQLAlchemy QueuePool limit exceeded timeout 30s",
            ],
            root_cause="Direct worker connections exceeded Cloud SQL max_connections.",
            workaround_steps=["Route worker traffic through PgBouncer pooler on port 6432."],
            submitted_by="sre-bot",
        )
    )
    gov.submit_for_review(ke_approved.id, actor="sre-bot")
    gov.approve(ke_approved.id, approver="problem-lead")

    ke_gateway = gov.create_draft(
        KnownErrorCreate(
            id="KE-104",
            title="API Gateway 502 Bad Gateway from Upstream Keep-Alive Race",
            service="payflow-gateway",
            severity="SEV-1",
            symptoms=[
                "Spikes of HTTP 502 upstream prematurely closed connection",
                "Failures correlate with low idle traffic",
            ],
            root_cause="Upstream idle keep-alive timeout was shorter than Envoy pool timeout.",
            workaround_steps=["Increase uvicorn timeout-keep-alive from 5s to 75s."],
            submitted_by="cloud-sre",
        )
    )
    gov.submit_for_review(ke_gateway.id, actor="cloud-sre")
    gov.approve(ke_gateway.id, approver="it-ops-lead")

    ke_review = gov.create_draft(
        KnownErrorCreate(
            id="KE-102",
            title="Unverified Draft Pool Leak Hypothesis",
            service="cloud-sql-pool",
            severity="SEV-2",
            symptoms=["connection pool exhausted leak draft"],
            root_cause="Unverified hypothesis still in peer review.",
            workaround_steps=["Do not surface before approval."],
            submitted_by="junior-sre",
        )
    )
    gov.submit_for_review(ke_review.id, actor="junior-sre")

    gov.create_draft(
        KnownErrorCreate(
            id="KE-103",
            title="Draft Workaround Not Ready",
            service="payflow-gateway",
            severity="SEV-3",
            symptoms=["connection pool exhausted draft"],
            root_cause="Still investigating.",
            workaround_steps=["Pending validation."],
            submitted_by="junior-sre",
        )
    )
    return store


def test_triage_service_passes_only_approved_records_and_records_telemetry() -> None:
    store = _seed_mixed_store()
    seen_ids: list[str] = []

    class StubEngine:
        engine_name = "stub-engine"

        def diagnose(
            self, query: str, approved_records: list[KnownErrorRecord]
        ) -> TriageResponse:
            seen_ids.extend(record.id for record in approved_records)
            return TriageResponse(
                matched=True,
                matched_id="KE-101",
                title="PostgreSQL Connection Pool Exhaustion Under Burst Traffic",
                service="cloud-sql-pool",
                confidence=0.92,
                root_cause="Direct worker connections exceeded Cloud SQL max_connections.",
                workaround_steps=["Route worker traffic through PgBouncer pooler on port 6432."],
                rationale="Matched approved connection pool signature.",
                engine=self.engine_name,
            )

    service = TriageService(store=store, engine=StubEngine())
    result = service.search("connection pool exhausted on cloud-sql-pool")

    assert seen_ids == ["KE-101", "KE-104"]
    assert result.matched is True
    assert result.matched_id == "KE-101"
    assert result.latency_ms >= 0.0

    metrics = store.get_metrics()
    assert metrics.total_searches == 1
    assert metrics.matched_searches == 1
    assert metrics.by_engine == {"stub-engine": 1}


def test_bm25_retriever_ranks_rare_signatures_and_returns_candidates() -> None:
    approved = _seed_mixed_store().list_approved()
    retriever = BM25Retriever()

    candidates = retriever.rank(
        "upstream closed connection 502 spikes during idle traffic",
        approved,
        top_k=3,
    )

    assert len(candidates) >= 1
    assert candidates[0].id == "KE-104"
    assert candidates[0].score > 0.0
    assert "502" in candidates[0].matched_terms


def test_offline_bm25_engine_cites_symptoms_and_handles_no_match() -> None:
    assert OfflineKeywordTriageEngine is OfflineBM25TriageEngine
    approved = _seed_mixed_store().list_approved()
    engine = OfflineBM25TriageEngine()

    hit = engine.diagnose("cloud-sql-pool HTTP 503 QueuePool limit exceeded", approved)
    assert hit.matched is True
    assert hit.matched_id == "KE-101"
    assert hit.engine == "offline-bm25-demo"
    assert len(hit.candidates) >= 1
    assert any("503" in symptom or "QueuePool" in symptom for symptom in hit.cited_symptoms)

    miss = engine.diagnose("quantum flux capacitor failure on mars lander", approved)
    assert miss.matched is False
    assert miss.matched_id is None
    assert "Escalate" in miss.rationale or "No approved" in miss.rationale


def test_gemini_engine_uses_interactions_api_and_blocks_hallucinated_ids() -> None:
    approved = _seed_mixed_store().list_approved()
    recorded_calls: list[dict] = []

    class FakeInteractions:
        def create(self, **kwargs):
            recorded_calls.append(kwargs)
            payload = TriageResponse(
                matched=True,
                matched_id="KE-101",
                title="PostgreSQL Connection Pool Exhaustion Under Burst Traffic",
                service="cloud-sql-pool",
                confidence=0.95,
                root_cause="Direct worker connections exceeded Cloud SQL max_connections.",
                workaround_steps=["Route worker traffic through PgBouncer pooler on port 6432."],
                rationale="Exact symptom alignment with KE-101.",
                engine="gemini-4-hydrogen",
            )
            return SimpleNamespace(output_text=payload.model_dump_json())

    engine = GeminiTriageEngine(
        client=SimpleNamespace(interactions=FakeInteractions()),
        model="gemini-4-hydrogen",
    )
    result = engine.diagnose("HTTP 503 QueuePool limit exceeded", approved)

    assert len(recorded_calls) == 1
    assert recorded_calls[0]["model"] == "gemini-4-hydrogen"
    assert recorded_calls[0]["response_format"]["schema"] == TriageResponse.model_json_schema()
    assert result.matched_id == "KE-101"
    assert result.engine == "gemini-4-hydrogen"
    assert len(result.candidates) >= 1

    # Guardrail: fabricated or unapproved IDs returned by an LLM must never leak through.
    class HallucinatingInteractions:
        def create(self, **kwargs):
            payload = TriageResponse(
                matched=True,
                matched_id="KE-999",
                title="Fabricated Record",
                service="unknown",
                confidence=0.99,
                root_cause="Made up root cause.",
                workaround_steps=["Made up step."],
                rationale="Fabricated citation.",
                engine="gemini-4-hydrogen",
            )
            return SimpleNamespace(output_text=payload.model_dump_json())

    guarded_engine = GeminiTriageEngine(
        client=SimpleNamespace(interactions=HallucinatingInteractions()),
        model="gemini-4-hydrogen",
    )
    guarded = guarded_engine.diagnose("HTTP 503 QueuePool", approved)
    assert guarded.matched is False
    assert guarded.matched_id is None
    assert "guardrail" in guarded.rationale.lower()


def test_gemini_engine_raises_clear_error_on_malformed_model_output() -> None:
    approved = _seed_mixed_store().list_approved()

    class BrokenInteractions:
        def create(self, **kwargs):
            return SimpleNamespace(output_text="{not valid json")

    engine = GeminiTriageEngine(
        client=SimpleNamespace(interactions=BrokenInteractions()),
        model="gemini-4-hydrogen",
    )
    with pytest.raises(TriageEngineError):
        engine.diagnose("503 error", approved)


def test_create_triage_engine_selects_offline_or_gemini_by_api_key() -> None:
    offline = create_triage_engine(api_key="", model="gemini-4-hydrogen")
    assert isinstance(offline, OfflineBM25TriageEngine)

    live = create_triage_engine(api_key="synthetic-test-key", model="gemini-4-hydrogen")
    assert isinstance(live, GeminiTriageEngine)


def test_triage_service_gracefully_degrades_to_bm25_when_primary_engine_fails() -> None:
    store = _seed_mixed_store()

    class FailingGeminiEngine:
        engine_name = "gemini-4-hydrogen"

        def diagnose(
            self, query: str, approved_records: list[KnownErrorRecord]
        ) -> TriageResponse:
            raise TriageEngineError("Upstream Gemini API quota timeout (503)")

    service = TriageService(store=store, engine=FailingGeminiEngine())
    result = service.search("cloud-sql-pool HTTP 503 QueuePool limit exceeded")

    assert result.matched is True
    assert result.matched_id == "KE-101"
    assert result.degraded_mode is True
    assert result.fallback_reason is not None
    assert "timeout" in result.fallback_reason.lower()
    assert result.engine == "offline-bm25-demo"

    metrics = store.get_metrics()
    assert metrics.total_searches == 1
    assert metrics.matched_searches == 1
    assert metrics.by_engine == {"offline-bm25-demo": 1}
