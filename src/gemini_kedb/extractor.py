"""Pre-redaction and low-to-zero-cost messy ticket cleaner for Known Error Drafts."""

from __future__ import annotations

import os
import re
import time
from typing import Any, Protocol

from google import genai
from pydantic import BaseModel, Field, ValidationError

DEFAULT_EXTRACT_MODEL = "gemini-3.5-flash-lite"
SUPPORTED_EXTRACT_MODELS = (
    "gemini-3.5-flash-lite",
    "gemma-4-26b-a4b-it",
    "gemini-4-hydrogen",
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._-]+|AIza[0-9A-Za-z_-]{16,}|sk-[A-Za-z0-9_-]{8,}|"
    r"(?i:\b(?:password|passwd|secret|api[_-]?key)\s*[:=]\s*\S+))"
)
_IPV4_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
)
_KNOWN_SEV_RE = re.compile(r"\b(?:SEV[- ]?([1-4])|P([1-4]))\b", re.IGNORECASE)
_HYPHEN_SERVICE_RE = re.compile(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+){1,4}\b")
_STOP_HYPHEN_TOKENS = {
    "known-error",
    "root-cause",
    "redacted-ip",
    "redacted-email",
    "redacted-secret",
    "long-term",
    "on-call",
    "post-mortem",
    "high-level",
    "follow-up",
    "step-by-step",
}


class DraftExtractionError(Exception):
    """Raised when the AI cleaner returns invalid or empty structured output."""


class ExtractedKnownErrorDraft(BaseModel):
    """Cleaned Known Error fields ready to populate the draft form."""

    title: str = Field(min_length=3, max_length=160)
    service: str = Field(min_length=2, max_length=80)
    severity: str = Field(default="SEV-2", pattern=r"^SEV-[1-4]$")
    symptoms: list[str] = Field(min_length=1)
    root_cause: str = Field(min_length=5)
    workaround_steps: list[str] = Field(min_length=1)
    permanent_fix: str | None = None
    redactions_applied: list[str] = Field(default_factory=list)
    extractor: str = "offline-rule-cleaner"
    latency_ms: float = 0.0


class DraftExtractor(Protocol):
    """Protocol for rule-based and LLM messy-ticket draft cleaners."""

    extractor_name: str

    def extract(self, redacted_text: str) -> ExtractedKnownErrorDraft:
        """Transform redacted messy incident notes into a clean KEDB draft."""


def redact_sensitive_text(raw_text: str) -> tuple[str, list[str]]:
    """Mask emails, API/bearer secrets, and IPv4 addresses prior to extraction or AI calls."""
    redactions: list[str] = []

    text, email_count = _EMAIL_RE.subn("[REDACTED-EMAIL]", raw_text)
    if email_count:
        redactions.append(f"Masked {email_count} email address(es)")

    text, secret_count = _SECRET_RE.subn("[REDACTED-SECRET]", text)
    if secret_count:
        redactions.append(f"Masked {secret_count} secret/token(s)")

    text, ip_count = _IPV4_RE.subn("[REDACTED-IP]", text)
    if ip_count:
        redactions.append(f"Masked {ip_count} IP address(es)")

    return text, redactions


def _infer_severity(text: str) -> str:
    match = _KNOWN_SEV_RE.search(text)
    if match:
        digit = match.group(1) or match.group(2)
        return f"SEV-{digit}"
    lower = text.lower()
    if any(word in lower for word in ("outage", "critical", "sev1", "down")):
        return "SEV-1"
    if any(word in lower for word in ("high", "degraded", "major", "503", "502", "504")):
        return "SEV-2"
    return "SEV-2"


def _infer_service(text: str) -> str:
    labeled = re.search(
        r"(?im)^\s*(?:service|app|system|component)\s*[:=-]\s*([A-Za-z0-9._-]+)", text
    )
    if labeled:
        return labeled.group(1).lower()[:80]
    prepositional = re.search(
        r"(?i)\b(?:on|for|affecting)\s+([a-z][a-z0-9]*(?:-[a-z0-9]+){1,4})\b", text
    )
    if prepositional and prepositional.group(1).lower() not in _STOP_HYPHEN_TOKENS:
        return prepositional.group(1).lower()[:80]
    for candidate in _HYPHEN_SERVICE_RE.findall(text.lower()):
        if (
            candidate not in _STOP_HYPHEN_TOKENS
            and not candidate.startswith("redacted-")
            and not candidate.endswith(("-lead", "-engineer", "-oncall", "-bot"))
        ):
            return candidate[:80]
    return "core-platform-service"


def _clean_line(line: str) -> str:
    cleaned = re.sub(r"^\s*(?:[-*]+|\d+[.)])\s*", "", line).strip()
    return re.sub(r"\s+", " ", cleaned)


class OfflineDraftExtractor:
    """Zero-cost deterministic parser for turning messy chat/email logs into KEDB drafts."""

    extractor_name = "offline-rule-cleaner"

    def extract(self, redacted_text: str) -> ExtractedKnownErrorDraft:
        lines = [line.strip() for line in redacted_text.splitlines() if line.strip()]
        if not lines:
            raise ValueError("Incident notes cannot be empty.")

        severity = _infer_severity(redacted_text)
        service = _infer_service(redacted_text)

        symptoms: list[str] = []
        workaround_steps: list[str] = []
        root_cause: str | None = None
        permanent_fix: str | None = None
        explicit_title: str | None = None

        section: str | None = None
        for raw_line in lines:
            lower = raw_line.lower()
            if re.match(r"^(?:title|subject|incident)\s*:", lower):
                explicit_title = _clean_line(raw_line.split(":", 1)[1])
                section = None
                continue
            if re.match(r"^(?:root\s*cause|cause)\s*:", lower):
                val = _clean_line(raw_line.split(":", 1)[1])
                if val:
                    root_cause = val
                section = "root_cause"
                continue
            if re.match(r"^(?:permanent\s*fix|long[- ]?term\s*fix|prevention)\s*:", lower):
                val = _clean_line(raw_line.split(":", 1)[1])
                if val:
                    permanent_fix = val
                section = "permanent_fix"
                continue
            if re.match(r"^(?:workaround|resolution|mitigation|steps?|fix)\s*:", lower):
                val = _clean_line(raw_line.split(":", 1)[1])
                if val:
                    workaround_steps.append(val)
                section = "workaround"
                continue
            if re.match(r"^(?:symptoms?|errors?|alerts?)\s*:", lower):
                val = _clean_line(raw_line.split(":", 1)[1])
                if val:
                    symptoms.append(val)
                section = "symptoms"
                continue

            cleaned = _clean_line(raw_line)
            if not cleaned:
                continue

            if section == "workaround" or re.match(r"^\s*(?:\d+[.)]|[-*])\s+", raw_line):
                workaround_steps.append(cleaned)
                continue
            if section == "root_cause" and root_cause is None:
                root_cause = cleaned
                continue
            if section == "permanent_fix" and permanent_fix is None:
                permanent_fix = cleaned
                continue
            if section == "symptoms" or any(
                k in lower
                for k in ("http", "50", "40", "error", "exception", "timeout", "fail", "alert")
            ):
                symptoms.append(cleaned)
            elif any(k in lower for k in ("because", "due to", "caused by", "exhaust", "expired")):
                root_cause = root_cause or cleaned

        if not symptoms:
            symptoms = [_clean_line(lines[0])[:160]]
        if not root_cause:
            root_cause = f"Observed incident trigger on {service}: {symptoms[0]}"
            if len(root_cause) < 5:
                root_cause = "Root cause requires confirmation from incident logs."
        if not workaround_steps:
            workaround_steps = [
                f"Inspect {service} logs and verify health checks before closing incident."
            ]

        title = explicit_title or f"{service}: {symptoms[0]}"
        title = re.sub(r"\[REDACTED-[A-Z]+\]", "", title).strip(" :-")
        title = re.sub(r"\s+", " ", title)
        if len(title) < 3:
            title = f"{service} incident recovery"
        title = title[:160]

        return ExtractedKnownErrorDraft(
            title=title,
            service=service,
            severity=severity,
            symptoms=symptoms[:6],
            root_cause=root_cause,
            workaround_steps=workaround_steps[:8],
            permanent_fix=permanent_fix,
            extractor=self.extractor_name,
        )


class GeminiDraftExtractor:
    """Low-cost Gemini / Gemma Interactions API cleaner returning validated KEDB draft JSON."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = DEFAULT_EXTRACT_MODEL,
        client: Any | None = None,
    ) -> None:
        self.model = model
        self.extractor_name = model
        self._client = client if client is not None else genai.Client(api_key=api_key)

    def extract(
        self, redacted_text: str, *, model: str | None = None
    ) -> ExtractedKnownErrorDraft:
        selected_model = model or self.model
        prompt = (
            "Convert these messy incident notes into a concise, clean Known Error Database "
            "(KEDB) draft JSON record. Preserve any [REDACTED-*] markers if referenced, never "
            "invent sensitive IPs or emails, and normalize severity to SEV-1 through SEV-4.\n\n"
            f"REDACTED INCIDENT NOTES:\n{redacted_text}"
        )
        try:
            interaction = self._client.interactions.create(
                model=selected_model,
                input=prompt,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": ExtractedKnownErrorDraft.model_json_schema(),
                },
            )
            raw_text = interaction.output_text
            if not raw_text:
                raise DraftExtractionError("AI cleaner returned an empty output.")
            parsed = ExtractedKnownErrorDraft.model_validate_json(raw_text)
            return parsed.model_copy(update={"extractor": selected_model})
        except DraftExtractionError:
            raise
        except (ValidationError, Exception) as exc:
            raise DraftExtractionError(f"AI draft cleaning failed: {exc}") from exc


class DraftExtractionService:
    """Enforces pre-redaction before dispatching to rule or AI draft cleaners."""

    def __init__(self, *, extractor: DraftExtractor, api_key: str | None = None) -> None:
        self._extractor = extractor
        self._api_key = (os.getenv("GEMINI_API_KEY", "") if api_key is None else api_key).strip()
        self._offline = OfflineDraftExtractor()

    @property
    def extractor_name(self) -> str:
        """Return default active cleaner name."""
        return self._extractor.extractor_name

    @property
    def live_ai_enabled(self) -> bool:
        """Return True when live Gemini/Gemma API cleaning is available."""
        return bool(self._api_key) or isinstance(self._extractor, GeminiDraftExtractor)

    def extract(
        self, raw_notes: str, *, model_override: str | None = None
    ) -> ExtractedKnownErrorDraft:
        """Redact sensitive strings first, clean notes into structured KEDB fields, and time it."""
        cleaned_notes = raw_notes.strip()
        if len(cleaned_notes) < 10:
            raise ValueError("Please paste at least 10 characters of incident notes.")

        start = time.perf_counter()
        redacted_text, redactions = redact_sensitive_text(cleaned_notes)

        override = (model_override or "").strip()
        if override == OfflineDraftExtractor.extractor_name:
            draft = self._offline.extract(redacted_text)
        elif override:
            if override not in SUPPORTED_EXTRACT_MODELS:
                raise ValueError(
                    f"Unsupported model '{override}'. Choose one of: "
                    + ", ".join((OfflineDraftExtractor.extractor_name, *SUPPORTED_EXTRACT_MODELS))
                )
            if isinstance(self._extractor, GeminiDraftExtractor):
                draft = self._extractor.extract(redacted_text, model=override)
            elif self._api_key:
                draft = GeminiDraftExtractor(api_key=self._api_key, model=override).extract(
                    redacted_text
                )
            else:
                raise ValueError(
                    f"Model '{override}' requires GEMINI_API_KEY; use "
                    f"'{OfflineDraftExtractor.extractor_name}' for zero-cost offline cleaning."
                )
        else:
            draft = self._extractor.extract(redacted_text)

        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return draft.model_copy(
            update={"redactions_applied": redactions, "latency_ms": elapsed_ms}
        )


def create_draft_extractor(
    *,
    api_key: str | None = None,
    model: str | None = None,
) -> DraftExtractor:
    """Select low-cost Gemini Flash-Lite cleaner when key is set, else zero-cost offline parser."""
    resolved_key = (os.getenv("GEMINI_API_KEY", "") if api_key is None else api_key).strip()
    resolved_model = (
        os.getenv("GEMINI_EXTRACT_MODEL", DEFAULT_EXTRACT_MODEL) if model is None else model
    ).strip() or DEFAULT_EXTRACT_MODEL

    if not resolved_key:
        return OfflineDraftExtractor()
    return GeminiDraftExtractor(api_key=resolved_key, model=resolved_model)
