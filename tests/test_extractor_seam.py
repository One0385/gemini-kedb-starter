from types import SimpleNamespace

import pytest

from gemini_kedb.extractor import (
    DEFAULT_EXTRACT_MODEL,
    DraftExtractionError,
    DraftExtractionService,
    ExtractedKnownErrorDraft,
    GeminiDraftExtractor,
    OfflineDraftExtractor,
    create_draft_extractor,
    redact_sensitive_text,
)


def test_redact_sensitive_text_masks_ips_emails_and_secrets() -> None:
    raw = (
        "Alert from host 10.42.8.15 reported by oncall-ops@bank.example.\n"
        "Headers: Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.test\n"
        "Backup key AIzaSyDemoFakeKeyValue1234567890 failed on HTTP/1.1 healthcheck."
    )

    masked, redactions = redact_sensitive_text(raw)

    assert "10.42.8.15" not in masked
    assert "oncall-ops@bank.example" not in masked
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in masked
    assert "AIzaSyDemoFakeKeyValue1234567890" not in masked
    assert "HTTP/1.1" in masked
    assert "[REDACTED-IP]" in masked
    assert "[REDACTED-EMAIL]" in masked
    assert "[REDACTED-SECRET]" in masked
    assert any("IP" in r for r in redactions)
    assert any("email" in r.lower() for r in redactions)
    assert any("secret" in r.lower() for r in redactions)


def test_offline_extractor_cleans_messy_chat_and_email_dumps() -> None:
    raw = """
    [14:02] ops-lead (oncall-ops@example.com): P1 outage on redis-session-cache!
    Node 10.42.8.15 throwing HTTP 503 and ConnectionResetError during login spike.
    Root cause: Idle client pool connections dropped after firewall timeout without keepalive.
    Workaround:
    1. Flush stale idle pools on redis-session-cache pods.
    2. Enable TCP keepalive=60s in config and verify HTTP 503 drops to 0.
    Permanent fix: Roll out Redis client v5 with automatic socket health checks.
    """
    service = DraftExtractionService(extractor=OfflineDraftExtractor())

    cleaned = service.extract(raw)

    assert cleaned.extractor == "offline-rule-cleaner"
    assert cleaned.severity == "SEV-1"
    assert cleaned.service == "redis-session-cache"
    assert "10.42.8.15" not in str(cleaned.model_dump())
    assert "oncall-ops@example.com" not in str(cleaned.model_dump())
    assert len(cleaned.symptoms) >= 1
    assert "firewall timeout" in cleaned.root_cause.lower()
    assert len(cleaned.workaround_steps) >= 2
    assert cleaned.permanent_fix is not None
    assert len(cleaned.redactions_applied) >= 2


def test_gemini_extractor_uses_flash_lite_or_gemma_interactions_api_after_redaction() -> None:
    recorded_calls: list[dict] = []

    class FakeInteractions:
        def create(self, **kwargs):
            recorded_calls.append(kwargs)
            payload = ExtractedKnownErrorDraft(
                title="Payment Webhook Relay 504 Timeout",
                service="payment-webhook-relay",
                severity="SEV-2",
                symptoms=["HTTP 504 Gateway Timeout calling webhook endpoint"],
                root_cause="Outbound TLS handshake timed out due to small connection pool.",
                workaround_steps=["Increase relay worker pool size and retry failed events."],
                permanent_fix="Move partner webhook dispatch to async queue workers.",
                extractor=kwargs["model"],
            )
            return SimpleNamespace(output_text=payload.model_dump_json())

    fake_client = SimpleNamespace(interactions=FakeInteractions())
    service = DraftExtractionService(
        extractor=GeminiDraftExtractor(client=fake_client, model="gemini-3.5-flash-lite"),
        api_key="synthetic-test-key",
    )

    messy = (
        "Incident on payment-webhook-relay from 192.168.10.22 reported by alert@example.com: "
        "Seeing HTTP 504 Gateway Timeout; Bearer super_secret_token_value failed."
    )
    cleaned = service.extract(messy, model_override="gemma-4-26b-a4b-it")

    assert len(recorded_calls) == 1
    call = recorded_calls[0]
    assert call["model"] == "gemma-4-26b-a4b-it"
    assert call["response_format"]["schema"] == ExtractedKnownErrorDraft.model_json_schema()
    # Sensitive strings must never reach the model prompt.
    assert "192.168.10.22" not in call["input"]
    assert "alert@example.com" not in call["input"]
    assert "super_secret_token_value" not in call["input"]
    assert "[REDACTED-IP]" in call["input"]
    assert cleaned.extractor == "gemma-4-26b-a4b-it"
    assert cleaned.service == "payment-webhook-relay"
    assert len(cleaned.redactions_applied) >= 3


def test_gemini_extractor_raises_error_on_malformed_output_and_factory_defaults() -> None:
    class BrokenInteractions:
        def create(self, **kwargs):
            return SimpleNamespace(output_text="{invalid")

    broken = GeminiDraftExtractor(
        client=SimpleNamespace(interactions=BrokenInteractions()),
        model=DEFAULT_EXTRACT_MODEL,
    )
    with pytest.raises(DraftExtractionError):
        broken.extract("Service payflow-gateway seeing 502 errors during burst")

    assert isinstance(create_draft_extractor(api_key=""), OfflineDraftExtractor)
    live = create_draft_extractor(api_key="synthetic-key")
    assert isinstance(live, GeminiDraftExtractor)
    assert live.extractor_name == "gemini-3.5-flash-lite"
