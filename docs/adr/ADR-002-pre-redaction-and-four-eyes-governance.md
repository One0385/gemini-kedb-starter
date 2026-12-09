# ADR-002: Local Pre-Redaction and Four-Eyes Governance State Machine

**Status:** Accepted

## Context

In day-to-day IT operations, engineers frequently copy raw chat threads or ticket logs containing internal IP addresses, staff emails, or debug tokens into external LLM chats to tidy fields before logging a Known Error. Meanwhile, posting unverified AI guesses or self-approved workarounds directly into live incident search creates severe operational risk.

## Decision

1. **Mask Sensitive Data Locally Before AI (`src/gemini_kedb/extractor.py`):** Run deterministic regex pre-redaction (`redact_sensitive_text`) for IPv4 addresses, email addresses, and bearer/API tokens *before* any payload reaches either `GeminiDraftExtractor` or `OfflineDraftExtractor`.
2. **Mandatory Approval State Machine (`src/gemini_kedb/governance.py`):** Every new or cleaned draft starts in `DRAFT`, transitions to `IN_REVIEW`, and enters live search (`list_approved()`) only when explicitly moved to `APPROVED`.
3. **Four-Eyes (Maker-Checker) Separation:** `GovernanceService.approve()` raises `SelfApprovalNotAllowedError` (HTTP `403 Forbidden`) whenever `approver` matches either the original author (`submitted_by`) or the most recent `EDIT` actor in the current review cycle.
4. **Audit Diffs + Re-Review Demotion:** Editing any `APPROVED` record logs before/after `FieldDiff` entries and automatically demotes the record back to `IN_REVIEW` until re-approved.

## Consequences

- **Positive:** Prevents accidental leakage of internal infrastructure identifiers into LLM prompts and prevents unverified or self-approved changes from reaching SEV-1 responders.
- **Trade-off:** In the public demo without SSO, the UI accepts a configurable `Reviewer Name` so evaluators can test both `403` blocks and independent approvals; production requires verified identity claims.

## Production Migration Path

Enable Cloud IAP / OIDC authentication on Cloud Run and bind `actor` / `approver` strictly from verified JWT claims rather than client-supplied request fields.
