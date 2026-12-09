from fastapi.testclient import TestClient

from gemini_kedb.api import create_app
from gemini_kedb.store import InMemoryKnownErrorStore
from gemini_kedb.triage import OfflineBM25TriageEngine, TriageEngineError


def _test_client() -> TestClient:
    app = create_app(store=InMemoryKnownErrorStore(), engine=OfflineBM25TriageEngine())
    return TestClient(app)


def test_health_endpoint_reports_ok_counts_storage_and_engine() -> None:
    client = _test_client()

    resp = client.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["approved_count"] == 0
    assert body["in_review_count"] == 0
    assert body["draft_count"] == 0
    assert body["rejected_count"] == 0
    assert body["storage"] == "memory"
    assert body["engine"] == "offline-bm25-demo"
    assert body["extractor"] == "offline-rule-cleaner"
    assert body["live_ai_enabled"] is False
    assert "gemini-3.5-flash-lite" in body["supported_extract_models"]


def test_approval_lifecycle_and_patch_demotion_control_triage_visibility() -> None:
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
    assert triage["latency_ms"] >= 0.0
    assert len(triage["candidates"]) >= 1

    # Editing an APPROVED record demotes it back to IN_REVIEW and removes it from live search.
    patch_resp = client.patch(
        f"/api/known-errors/{record_id}",
        json={
            "severity": "SEV-1",
            "actor": "platform-engineer",
            "note": "Escalated severity after production impact",
        },
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["status"] == "IN_REVIEW"
    assert patched["severity"] == "SEV-1"
    assert patched["audit_trail"][-1]["changes"]["severity"] == {
        "before": "SEV-2",
        "after": "SEV-1",
    }

    post_edit_search = client.post(
        "/api/triage/search",
        json={"query": "ledger-sync-worker consumer lag spiking heartbeat timeout"},
    )
    assert post_edit_search.status_code == 200
    assert post_edit_search.json()["matched"] is False


def test_metrics_endpoint_tracks_real_searches_and_reject_stays_hidden() -> None:
    client = _test_client()

    initial_metrics = client.get("/api/metrics")
    assert initial_metrics.status_code == 200
    assert initial_metrics.json()["total_searches"] == 0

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

    metrics_after = client.get("/api/metrics").json()
    assert metrics_after["total_searches"] == 1
    assert metrics_after["matched_searches"] == 0
    assert metrics_after["by_engine"] == {"offline-bm25-demo": 1}


def test_triage_search_rejects_blank_query_and_root_serves_web_ui() -> None:
    client = _test_client()

    bad_resp = client.post("/api/triage/search", json={"query": "   "})
    assert bad_resp.status_code == 422

    ui_resp = client.get("/")
    assert ui_resp.status_code == 200
    assert "text/html" in ui_resp.headers["content-type"]
    assert "Gemini KEDB" in ui_resp.text


def test_extract_endpoint_cleans_messy_notes_and_masks_sensitive_data() -> None:
    client = _test_client()

    bad = client.post("/api/known-errors/extract", json={"raw_notes": "   "})
    assert bad.status_code == 422

    resp = client.post(
        "/api/known-errors/extract",
        json={
            "raw_notes": (
                "P1 on redis-session-cache reported by ops@bank.example from 10.42.8.15.\n"
                "HTTP 503 ConnectionResetError during login burst.\n"
                "Root cause: Idle connection pool closed by firewall.\n"
                "Workaround:\n"
                "1. Flush idle pool.\n"
                "2. Turn on TCP keepalive=60s."
            ),
            "model": "offline-rule-cleaner",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["severity"] == "SEV-1"
    assert data["service"] == "redis-session-cache"
    assert data["extractor"] == "offline-rule-cleaner"
    assert "10.42.8.15" not in str(data)
    assert "ops@bank.example" not in str(data)
    assert len(data["redactions_applied"]) >= 2


def test_four_eyes_403_optimistic_lock_409_and_request_id_header() -> None:
    client = _test_client()

    created = client.post(
        "/api/known-errors",
        json={
            "title": "Redis Eviction Surge",
            "service": "redis-session-cache",
            "severity": "SEV-2",
            "symptoms": ["evicted_keys climbing rapidly"],
            "root_cause": "TTL missing on transient session keys.",
            "workaround_steps": ["Set EX 1800 on transient keys."],
            "submitted_by": "author-sre",
        },
    )
    assert created.status_code == 201
    assert created.headers.get("X-Request-ID")
    rec = created.json()
    assert rec["version"] == 1

    submit_resp = client.post(
        f"/api/known-errors/{rec['id']}/submit",
        json={"actor": "author-sre"},
        headers={"X-Request-ID": "trace-demo-001"},
    )
    assert submit_resp.status_code == 200
    assert submit_resp.headers.get("X-Request-ID") == "trace-demo-001"
    v2 = submit_resp.json()["version"]
    assert v2 == 2

    # Self-approval is blocked with 403 Forbidden.
    self_approve = client.post(
        f"/api/known-errors/{rec['id']}/approve",
        json={"actor": "author-sre"},
    )
    assert self_approve.status_code == 403
    assert "four-eyes" in self_approve.json()["detail"].lower()

    # Stale expected_version on PATCH returns 409 Conflict.
    stale_patch = client.patch(
        f"/api/known-errors/{rec['id']}",
        json={"severity": "SEV-1", "actor": "peer-ops", "expected_version": 1},
    )
    assert stale_patch.status_code == 409

    # Independent reviewer approves cleanly.
    ok_approve = client.post(
        f"/api/known-errors/{rec['id']}/approve",
        json={"actor": "problem-manager", "expected_version": v2},
    )
    assert ok_approve.status_code == 200
    assert ok_approve.json()["status"] == "APPROVED"


def test_api_search_degrades_gracefully_and_rate_limiter_enforces_429() -> None:
    store = InMemoryKnownErrorStore()
    failing_app = create_app(
        store=store,
        engine=type(
            "FailingEngine",
            (),
            {
                "engine_name": "gemini-4-hydrogen",
                "diagnose": lambda self, q, recs: (_ for _ in ()).throw(
                    TriageEngineError("AI timeout")
                ),
            },
        )(),
        rate_limit_per_minute=2,
    )
    client = TestClient(failing_app)

    # Seed & approve one entry.
    c = client.post(
        "/api/known-errors",
        json={
            "title": "PostgreSQL Connection Pool Exhaustion",
            "service": "cloud-sql-pool",
            "severity": "SEV-1",
            "symptoms": ["HTTP 503 QueuePool limit exceeded"],
            "root_cause": "Missing PgBouncer pooling.",
            "workaround_steps": ["Route via PgBouncer on 6432."],
            "submitted_by": "sre-bot",
        },
    ).json()
    client.post(f"/api/known-errors/{c['id']}/submit", json={"actor": "sre-bot"})
    client.post(f"/api/known-errors/{c['id']}/approve", json={"actor": "problem-lead"})

    r1 = client.post(
        "/api/triage/search", json={"query": "cloud-sql-pool HTTP 503 QueuePool limit exceeded"}
    )
    assert r1.status_code == 200
    body = r1.json()
    assert body["matched"] is True
    assert body["degraded_mode"] is True
    assert body["engine"] == "offline-bm25-demo"

    # 2nd request under window still allowed; 3rd request hits sliding-window 429.
    r2 = client.post("/api/triage/search", json={"query": "503 QueuePool"})
    assert r2.status_code == 200

    r3 = client.post("/api/triage/search", json={"query": "503 QueuePool"})
    assert r3.status_code == 429
    assert int(r3.headers["Retry-After"]) >= 1


def test_architecture_svg_endpoint_serves_svg_xml() -> None:
    client = _test_client()
    resp = client.get("/assets/architecture-animated.svg")
    assert resp.status_code == 200
    assert "image/svg+xml" in resp.headers["content-type"]
    assert "<svg" in resp.text
