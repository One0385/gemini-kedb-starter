from fastapi.testclient import TestClient

from gemini_kedb.api import create_app
from gemini_kedb.store import InMemoryKnownErrorStore
from gemini_kedb.triage import OfflineKeywordTriageEngine


def _test_client() -> TestClient:
    app = create_app(store=InMemoryKnownErrorStore(), engine=OfflineKeywordTriageEngine())
    return TestClient(app)


def test_health_endpoint_reports_ok_counts_and_engine() -> None:
    client = _test_client()

    resp = client.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["approved_count"] == 0
    assert body["engine"] == "offline-keyword-demo"


def test_approval_lifecycle_controls_triage_visibility() -> None:
    client = _test_client()

    create_resp = client.post(
        "/api/known-errors",
        json={
            "title": "Kafka Consumer Group Rebalance Storm",
            "service": "ledger-sync-worker",
            "severity": "SEV-2",
            "symptoms": ["consumer lag spiking", "heartbeat session timeout"],
            "root_cause": "Long batch processing exceeded max_poll_interval_ms.",
            "workaround_steps": ["Reduce max_poll_records to 100 and restart consumers."],
            "submitted_by": "sre-oncall",
        },
    )
    assert create_resp.status_code == 201
    record_id = create_resp.json()["id"]
    assert create_resp.json()["status"] == "DRAFT"

    # Direct approval from DRAFT is blocked by the state machine
    conflict_resp = client.post(
        f"/api/known-errors/{record_id}/approve",
        json={"actor": "problem-lead"},
    )
    assert conflict_resp.status_code == 409

    # DRAFT -> IN_REVIEW -> APPROVED
    submit_resp = client.post(
        f"/api/known-errors/{record_id}/submit",
        json={"actor": "sre-oncall", "note": "Verified workaround in staging"},
    )
    assert submit_resp.status_code == 200
    assert submit_resp.json()["status"] == "IN_REVIEW"

    approve_resp = client.post(
        f"/api/known-errors/{record_id}/approve",
        json={"actor": "problem-lead"},
    )
    assert approve_resp.status_code == 200
    assert approve_resp.json()["status"] == "APPROVED"

    # Now searchable in triage
    search_resp = client.post(
        "/api/triage/search",
        json={"query": "ledger-sync-worker consumer lag spiking heartbeat timeout"},
    )
    assert search_resp.status_code == 200
    triage = search_resp.json()
    assert triage["matched"] is True
    assert triage["matched_id"] == record_id


def test_reject_endpoint_excludes_record_from_triage_search() -> None:
    client = _test_client()

    created = client.post(
        "/api/known-errors",
        json={
            "title": "Unverified Memory Spike Hypothesis",
            "service": "payflow-gateway",
            "severity": "SEV-2",
            "symptoms": ["oomkill memory spike unique_token_xyz"],
            "root_cause": "Suspected cache growth.",
            "workaround_steps": ["Restart pods."],
            "submitted_by": "junior-sre",
        },
    ).json()
    record_id = created["id"]

    client.post(f"/api/known-errors/{record_id}/submit", json={"actor": "junior-sre"})
    reject_resp = client.post(
        f"/api/known-errors/{record_id}/reject",
        json={"actor": "problem-lead", "reason": "Needs heap profile evidence first"},
    )
    assert reject_resp.status_code == 200
    assert reject_resp.json()["status"] == "REJECTED"

    search_resp = client.post(
        "/api/triage/search",
        json={"query": "oomkill memory spike unique_token_xyz"},
    )
    assert search_resp.status_code == 200
    assert search_resp.json()["matched"] is False


def test_triage_search_rejects_blank_query_and_root_serves_web_ui() -> None:
    client = _test_client()

    bad_resp = client.post("/api/triage/search", json={"query": "   "})
    assert bad_resp.status_code == 422

    ui_resp = client.get("/")
    assert ui_resp.status_code == 200
    assert "text/html" in ui_resp.headers["content-type"]
    assert "Gemini KEDB" in ui_resp.text
