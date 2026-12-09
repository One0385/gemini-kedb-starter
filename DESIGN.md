# Design Direction: Gemini KEDB Portal

**Design Read:** Reading this as: Known Error Search and Approval Portal for IT operations and support teams, in a clean archival-ledger style, dial `ENERGY 1 / RHYTHM 2 / MOTION 1`.

## Dials and Identity Motif

| Dial | Value | Visual Behavior |
|---|---|---|
| **ENERGY** | `1` (Calm) | Archival paper ground in light mode, matte obsidian in dark mode, zero gradients, zero neon glows |
| **RHYTHM** | `2` (Balanced) | Asymmetric `5fr / 7fr` search view, 4-cell KEDB summary strip, stacked approval cards, 2-column form |
| **MOTION** | `1` (Focused) | Crisp hover/focus color shifts only; disabled under `prefers-reduced-motion: reduce`; zero looping animations |

- **Identity Motif:** A 3px solid left status rail (`APPROVED`, `IN_REVIEW`, `DRAFT`, `REJECTED`) paired with hairline borders and monospace `KE-XXX` record IDs.

## Design System Tokens (`:root` CSS Custom Properties)

Palette cap: 2 core neutral tones (`bg`, `surface`) plus 1 deliberate action accent (`#B83B1D` light / `#EE6C4D` dark), plus explicit semantic status pairs. Every pair below was verified against WCAG 2.1 AA (`>= 4.5:1` normal text, `>= 3.0:1` UI borders) via `contrast-check.py`.

```css
:root {
  --bg: #F7F6F2;
  --surface: #FFFFFF;
  --surface-inset: #EFECE5;
  --ink: #17191C;
  --muted: #4A525D;
  --border-subtle: #DBD7CE;
  --border-control: #707885;
  --accent: #B83B1D;
  --accent-ink: #FFFFFF;
  --accent-text: #B83B1D;
  --status-approved-fg: #0F5E45;
  --status-approved-bg: #E7F6F0;
  --status-review-fg: #8A4B00;
  --status-review-bg: #FEF5E4;
  --status-draft-fg: #1E4E8C;
  --status-draft-bg: #EAF2FC;
  --status-rejected-fg: #9E1C1C;
  --status-rejected-bg: #FDECEC;
}

html.dark {
  --bg: #111315;
  --surface: #191C20;
  --surface-inset: #22262C;
  --ink: #F2F0EB;
  --muted: #B4B8BF;
  --border-subtle: #2A2F36;
  --border-control: #6D7684;
  --accent: #EE6C4D;
  --accent-ink: #111315;
  --accent-text: #F48668;
  --status-approved-fg: #6EE7B7;
  --status-approved-bg: #102A21;
  --status-review-fg: #FCD34D;
  --status-review-bg: #2C2008;
  --status-draft-fg: #93C5FD;
  --status-draft-bg: #132238;
  --status-rejected-fg: #FCA5A5;
  --status-rejected-bg: #301417;
}
```

## Navigation Structure and Separation of Concerns

- **Header:** Brand title, plain-English portal subtitle, and Light/Dark theme toggle only (no backend engine or storage internals).
- **KEDB Summary Strip:** Real counts for `Approved Records`, `Waiting for Review`, `Drafts`, and `Searches Run`.
- **Tabs:**
  1. `Search KEDB`: Lookup approved workarounds, close matches, degraded offline fallback notice, and recommended fix steps.
  2. `Review & Approvals`: Filter records, set active Reviewer Name for four-eyes verification, submit drafts, approve/reject entries via modal dialogs with optimistic version locking, edit records, and view change history diffs.
  3. `Add New Entry`: Paste messy chat/email logs into the Draft Cleaner (`offline-rule-cleaner`, `gemini-3.5-flash-lite`, `gemma-4-26b-a4b-it`, `gemini-4-hydrogen`) with automatic IP/email/secret masking before reviewing and saving a draft.
  4. `System & Stats`: Separate home for technical details (Search Engine, Draft Cleaner, Database Storage, Record Breakdown, embedded High-Level System Architecture SVG respecting `prefers-reduced-motion: reduce`, Search Activity & Speed, and Recent Searches).

## Typography, Radii, and Breakpoints

- **Fonts:** `IBM Plex Sans` for UI copy and headings (`clamp(1.2rem, 1.8vw, 1.55rem)` H1), paired with `IBM Plex Mono` strictly for record IDs, match scores, speed stats, and change diffs.
- **Radius Hierarchy:** `4px` on status tags, `6px` on form inputs and action buttons, `8px` on cards and dialogs (no uniform `999px` pill styling).
- **Responsive States:**
  - Desktop (`>= 961px`): 4-column summary strip, `5fr / 7fr` Search KEDB split, top tab navigation.
  - Tablet (`621px .. 960px`): 2x2 summary strip, stacked search panels, wrapped tab strip.
  - Phone (`<= 620px`): Single-column reflow, fixed bottom tab bar (`min-height: 44px` tap targets) with `84px` main bottom clearance.

## Decision Log (R-31 Reasons)

- **Color (`#F7F6F2` + `#B83B1D`):** Paper-ledger contrast keeps incident text easy to read while reserving red-ochre for primary search, edit warnings, and reject actions.
- **Separation (`System & Stats` tab):** Moves backend plumbing (`Engine`, `Store`, speed stats) out of daily support views so KEDB search and approvals stay distraction-free.
- **Typography (`IBM Plex Sans` + `IBM Plex Mono`):** Separates plain-English descriptions from exact `KE-XXX` IDs, table scores, and field diffs without wrapping IDs across lines.
- **No Icons / Stock Illustrations:** Clear text action labels (`Search Known Errors`, `Approve Entry`, `Edit Record`) remove guesswork and generic AI decoration.
