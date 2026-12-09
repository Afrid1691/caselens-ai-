# CaseLens AI — Feature Roadmap (one feature per week)

| # | Feature | Status |
|---|---|---|
| F1 | Scaffold + cases API + append-only audit log | ✅ Done — 2026-11-26 |
| F2 | Investigator Copilot v1 — case summary + red-flag checklist, RAG over case documents with citations | ✅ Done — 2026-12-02 |
| F3 | Disposition narrative drafting with citations + investigator approve/edit flow, audit-logged | ✅ Done — 2026-12-09 |
| F4 | Document ingestion — upload/parse case documents, chunk + index for the copilot | Planned |
| F5 | Case workflow — assignments, SLA/escalation flags, search | Planned |
| F6 | React investigator UI — case queue, case detail, copilot panel, audit trail viewer | Planned |
| F7 | Copilot evaluation — LLM-as-a-judge scoring (demo fallback) + guardrail checks | Planned |
| F8 | Polish — worked example case in examples/, final test pass, README completion | Planned |

## F1 — what shipped (2026-11-26)

- Python package layout (`case_portal/`), requirements, `.gitignore`, `.env.example`
- Case domain model (status / risk / alert-type enums, structured transactions
  and evidence notes) with 6 clearly synthetic seed cases
- Append-only audit log service — create / view / status-change / note actions
  all write immutable entries; no update or delete path exists, and reads
  return copies so stored history cannot be tampered with through the API
- FastAPI endpoints: list cases with status/risk filters, get case, create
  case, change status (validated transitions, CLOSED terminal), add note,
  per-case audit trail, global audit trail
- Demo mode: runs fully offline on seed data, no API key
- 22 pytest tests covering CRUD, filters, status transitions, and the
  audit log's append-only guarantees — all passing

## F2 — what shipped (2026-12-02)

- Investigator Copilot v1, demo mode (rule-based + extractive, no LLM call):
  structured case summary (overview, key facts, timeline), a deterministic
  red-flag checklist (structuring clusters, new-beneficiary wires, unconfirmed
  sanctions matches, credential-stuffing patterns, same-day pass-through,
  unassigned / note-less cases), and RAG question answering over canned case
  documents with citations on every claim
- Canned case documents (7 fictional documents across the 6 seed cases) with
  paragraph chunking and a token-overlap retriever; questions with no document
  match fall back to the case record (transactions / notes), and say so when
  neither has an answer
- Copilot endpoints: `GET /cases/{id}/copilot/summary`,
  `POST /cases/{id}/copilot/ask`, `GET /cases/{id}/documents`
- Every copilot use is audit-logged (`COPILOT_SUMMARY_GENERATED`,
  `COPILOT_QUESTION_ASKED`); the append-only guarantee is unchanged
- 20 new pytest tests (42 total) covering summaries, flags, retrieval,
  citations, fallbacks, and copilot audit entries — all passing

## F3 — what shipped (2026-12-09)

- Disposition narrative drafting, demo mode (deterministic + extractive, no
  LLM call): a five-section narrative (executive summary, evidence reviewed,
  findings, recommendation, next steps) built from the Feature 2 copilot
  summary, with an inline citation ref (`[TXN-9001]`, `[DOC-1001-A#1]`)
  behind every claim and a deterministic recommended disposition —
  FILE_SAR for filing-level patterns (structuring clusters, same-day
  pass-through, credential stuffing), ESCALATE_SENIOR_REVIEW for the
  unconfirmed sanctions match, REQUEST_INFORMATION where supporting
  documents are still outstanding, MONITOR / CLOSE_NO_ACTION for quiet cases
- Investigator approve/edit flow: a case gets one disposition, starting as
  a DRAFT; edits replace only the sections supplied, bump the version, and
  archive the superseded text in the draft's own history (append-only, like
  the audit log); approval records the approver and timestamp and is final
  — an approved disposition cannot be edited or re-approved, and a second
  draft is rejected
- Disposition endpoints: `POST /cases/{id}/disposition/draft`,
  `GET /cases/{id}/disposition`, `PATCH /cases/{id}/disposition`,
  `POST /cases/{id}/disposition/approve`
- Every step is audit-logged (`DISPOSITION_DRAFT_GENERATED`,
  `DISPOSITION_DRAFT_EDITED`, `DISPOSITION_APPROVED`); the append-only
  guarantee is unchanged
- 15 new pytest tests (57 total) covering recommendations per case type,
  partial edits, version history, approval finality, and the audit trail
  order — all passing
