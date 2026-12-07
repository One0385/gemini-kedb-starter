from types import SimpleNamespace

import pytest

from gemini_kedb.governance import GovernanceService
from gemini_kedb.models import KnownErrorCreate, KnownErrorRecord
from gemini_kedb.store import InMemoryKnownErrorStore
from gemini_kedb.triage import (
    GeminiTriageEngine,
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
                "connection pool exhausted",
            ],
            root_cause="Direct worker connections exceeded Cloud SQL max_connections.",
            workaround_steps=["Route worker traffic through PgBouncer pooler on port 6432."],
            submitted_by="sre-bot",
        )
    )
    gov.submit_for_review(ke_approved.id, actor="sre-bot")
    gov.approve(ke_approved.id, approver="problem-lead")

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


def test_triage_service_passes_only_approved_records_to_engine() -> None:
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

    assert seen_ids == ["KE-101"]
    assert result.matched is True
    assert result.matched_id == "KE-101"
    assert result.confidence == pytest.approx(0.92)
    assert result.engine == "stub-engine"


def test_offline_engine_matches_approved_incident_and_handles_no_match() -> None:
    approved = _seed_mixed_store().list_approved()
    engine = OfflineKeywordTriageEngine()

    hit = engine.diagnose("ledger-sync-worker seeing connection pool exhausted HTTP 503", approved)
    assert hit.matched is True
    assert hit.matched_id == "KE-101"
    assert "PgBouncer" in hit.workaround_steps[0]
    assert hit.engine == "offline-keyword-demo"

    miss = engine.diagnose("quantum flux capacitor failure on mars lander", approved)
    assert miss.matched is False
    assert miss.matched_id is None
    assert "Escalate" in miss.rationale or "No approved" in miss.rationale


def test_gemini_engine_uses_interactions_api_with_structured_json_schema() -> None:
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

    fake_client = SimpleNamespace(interactions=FakeInteractions())
    engine = GeminiTriageEngine(client=fake_client, model="gemini-4-hydrogen")

    result = engine.diagnose("HTTP 503 connection pool exhausted", approved)

    assert len(recorded_calls) == 1
    call = recorded_calls[0]
    assert call["model"] == "gemini-4-hydrogen"
    assert call["response_format"]["type"] == "text"
    assert call["response_format"]["mime_type"] == "application/json"
    assert call["response_format"]["schema"] == TriageResponse.model_json_schema()
    assert "KE-101" in call["input"]
    assert result.matched_id == "KE-101"
    assert result.engine == "gemini-4-hydrogen"


def test_gemini_engine_raises_clear_error_on_malformed_model_output() -> None:
    approved = _seed_mixed_store().list_approved()

    class BrokenInteractions:
        def create(self, **kwargs):
            return SimpleNamespace(output_text="{not valid json")

    fake_client = SimpleNamespace(interactions=BrokenInteractions())
    engine = GeminiTriageEngine(client=fake_client, model="gemini-4-hydrogen")

    with pytest.raises(TriageEngineError):
        engine.diagnose("503 error", approved)


def test_create_triage_engine_selects_offline_or_gemini_by_api_key() -> None:
    offline = create_triage_engine(api_key="", model="gemini-4-hydrogen")
    assert isinstance(offline, OfflineKeywordTriageEngine)

    live = create_triage_engine(api_key="synthetic-test-key", model="gemini-4-hydrogen")
    assert isinstance(live, GeminiTriageEngine)
