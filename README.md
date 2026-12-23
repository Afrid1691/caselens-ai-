# CaseLens AI — Audit-Ready Case Management Portal & AI Investigator Copilot

A personal portfolio project: a compliance-investigation case management
portal where **every action is written to an append-only audit log**, with an
AI Investigator Copilot that summarizes cases, flags red flags, and answers
questions from the case documents with citations — every AI suggestion
audit-logged alongside the human actions.

> **Synthetic data only.** Every person, account, transaction, and institution
> in this project is fictional and invented for demonstration. This is not
> employer work and describes no real customer or investigation.

## Status

Feature 5 of 8 is built — see [FEATURES.md](FEATURES.md) for the weekly roadmap.

**Feature 5 — Case workflow: assignments, SLA/escalation flags, search**
- Assign, reassign, or unassign a case (`PATCH /cases/{id}/assignment`, with
  an optional reason) — every change audit-logged (`CASE_ASSIGNED` /
  `CASE_UNASSIGNED`); closed cases cannot be assigned and re-assigning the
  current assignee is a `409`, not audit noise
- SLA clock from creation, window by risk (CRITICAL 24h, HIGH 72h, MEDIUM
  7 days, LOW 14 days): `ON_TRACK` → `DUE_SOON` (last quarter of the window)
  → `BREACHED`; closed cases report whether they met their SLA
- Escalation flags on every open case (`SLA_BREACHED`, `UNASSIGNED`,
  `CRITICAL_RISK`, `ESCALATED`, `STALE_NO_UPDATE`, `NO_EVIDENCE_NOTES`),
  a most-urgent-first work queue (`GET /workflow/queue`), and per-investigator
  workload with the unassigned bucket first (`GET /workflow/workload`)
- Ranked search across cases and their evidence (`GET /cases/search?q=`):
  weighted field matches over id/account, title, subject, description,
  transactions, evidence notes, and documents, with matched fields + snippet

**Feature 4 — Document ingestion: upload, parse, chunk, index**
- Investigators attach documents to a case (`POST /cases/{id}/documents/upload`);
  `.txt`, `.md`, `.csv`, and `.json` uploads are parsed to plain text with the
  standard library only — unsupported, empty, non-UTF-8, or oversized (>1 MB)
  files are rejected with a clear error, and re-uploading the same bytes is a
  `409` (SHA-256 duplicate check), so evidence is never attached twice
- Documents are chunked by paragraph, with long paragraphs windowed at word
  boundaries with overlap; each chunk carries a stable citation id
  (`DOC-UPL-0001#2`) and is indexed alongside the canned seed documents
- The copilot, case summary, and disposition draft retrieve and cite uploaded
  evidence exactly like seed evidence; every upload is audit-logged
  (`DOCUMENT_UPLOADED`, with filename, chunk count, and content hash)

**Feature 3 — Disposition narrative drafting + approve/edit flow** (demo mode:
deterministic + extractive, no LLM call, no API key)
- Five-section disposition narrative (executive summary, evidence reviewed,
  findings, recommendation, next steps) drafted from the copilot summary,
  with a citation behind every claim and a deterministic recommended
  disposition (file a SAR, escalate to senior review, request information,
  monitor, or close with no further action)
- Investigator approve/edit flow: one disposition per case, starting as a
  draft; edits are partial, bump the version, and archive the superseded
  text; approval records the approver and is final
- Every step is written to the audit trail
  (`DISPOSITION_DRAFT_GENERATED`, `DISPOSITION_DRAFT_EDITED`,
  `DISPOSITION_APPROVED`)

**Feature 2 — Investigator Copilot v1** (demo mode: rule-based + extractive,
no LLM call, no API key)
- Structured case summary: overview, key facts, transaction timeline
- Deterministic red-flag checklist with a citation behind every flag
  (sub-threshold cash clustering, new-beneficiary wires, unconfirmed sanctions
  matches, credential-stuffing patterns, same-day pass-through, unassigned
  cases, missing notes)
- RAG question answering over canned case documents: the copilot retrieves the
  most relevant passages and answers with citations (`DOC-xxxx-#n`); when the
  documents don't cover a question it falls back to the case record, and says
  so when neither has an answer
- Every copilot use is written to the audit trail
  (`COPILOT_SUMMARY_GENERATED`, `COPILOT_QUESTION_ASKED`)

**Feature 1 — Case API + append-only audit log**
- Case model: id, title, subject, alert type, status, risk level,
  timestamps, plus structured transactions and evidence notes
- Append-only audit log service: case created / viewed / status changed /
  note added each write an immutable entry (timestamp, actor, action,
  case id, details). There is no update or delete path for audit entries —
  by design, not by convention
- FastAPI app with an in-memory store and synthetic seed data (6 fictional cases)

## Run it (demo mode)

Demo mode is the default: the app runs fully offline with the seed data —
no API key, no external services, same pattern as my AI Code Review Agent.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m case_portal          # http://127.0.0.1:8000
```

Start with an empty case queue instead of the seed data:

```bash
CASE_PORTAL_NO_SEED=1 .venv/bin/python -m case_portal
```

Run the tests:

```bash
.venv/bin/python -m pytest
```

## API

| Method | Path | Description |
|---|---|---|
| GET | `/health` | Health check |
| GET | `/cases` | List cases; filter with `?status=` and `?risk_level=` |
| GET | `/cases/{id}` | Get one case (the view itself is audit-logged) |
| POST | `/cases` | Create a case (starts `OPEN`) |
| PATCH | `/cases/{id}/status` | Change status — validated transitions, `CLOSED` is terminal |
| POST | `/cases/{id}/notes` | Add an evidence note |
| PATCH | `/cases/{id}/assignment` | Assign / reassign / unassign (`null`) — audit-logged |
| GET | `/cases/search?q=` | Ranked search across cases + evidence; status/risk/alert/assignee filters |
| GET | `/workflow/queue` | Work queue, most urgent first — SLA state + escalation flags per case |
| GET | `/workflow/workload` | Open-case load per investigator, unassigned bucket first |
| GET | `/cases/{id}/audit` | The case's audit trail |
| GET | `/audit` | The global audit trail |
| GET | `/cases/{id}/documents` | Case documents — canned seed evidence + uploads |
| POST | `/cases/{id}/documents/upload` | Upload a document (`.txt`/`.md`/`.csv`/`.json`) — parsed, chunked, indexed for the copilot, audit-logged |
| GET | `/cases/{id}/documents/{doc_id}/chunks` | The indexed chunks of one document, with citation ids |
| GET | `/cases/{id}/copilot/summary` | Copilot summary + red-flag checklist, with citations |
| POST | `/cases/{id}/copilot/ask` | Ask the copilot a question — `{"question": "..."}` — answered from the case documents with citations |
| POST | `/cases/{id}/disposition/draft` | Draft the disposition narrative for a case (one per case) |
| GET | `/cases/{id}/disposition` | Get the case's disposition draft, including version history |
| PATCH | `/cases/{id}/disposition` | Edit the draft — only the sections supplied are replaced |
| POST | `/cases/{id}/disposition/approve` | Approve the draft — final, the disposition can no longer be edited |

The actor recorded in the audit trail comes from the `X-Actor` header
(default `investigator.demo`).

Status flow: `OPEN → IN_REVIEW → ESCALATED → CLOSED`, with `OPEN → ESCALATED`
and `OPEN → CLOSED` also allowed; `ESCALATED` can step back to `IN_REVIEW`.
Invalid transitions return `409`.

Example:

```bash
curl -s http://127.0.0.1:8000/cases?status=OPEN
curl -s -X PATCH http://127.0.0.1:8000/cases/CASE-1001/status \
  -H 'Content-Type: application/json' -d '{"status": "IN_REVIEW"}'
curl -s http://127.0.0.1:8000/cases/CASE-1001/audit
curl -s http://127.0.0.1:8000/cases/CASE-1001/copilot/summary
curl -s -X POST http://127.0.0.1:8000/cases/CASE-1001/copilot/ask \
  -H 'Content-Type: application/json' -d '{"question": "Why were the cash deposits flagged?"}'
curl -s -X POST http://127.0.0.1:8000/cases/CASE-1002/documents/upload \
  -F file=@wire-memo.txt -F title="Wire explanation memo"
curl -s -X POST http://127.0.0.1:8000/cases/CASE-1001/disposition/draft
curl -s -X POST http://127.0.0.1:8000/cases/CASE-1001/disposition/approve \
  -H 'Content-Type: application/json' -d '{}'
curl -s http://127.0.0.1:8000/workflow/queue
curl -s -X PATCH http://127.0.0.1:8000/cases/CASE-1005/assignment \
  -H 'Content-Type: application/json' -d '{"assigned_to": "analyst.two", "reason": "rapid-movement queue"}'
curl -s 'http://127.0.0.1:8000/cases/search?q=sanctions'
```

## Roadmap

One feature per week — full detail in [FEATURES.md](FEATURES.md):

1. **F1** Scaffold + cases API + append-only audit log *(done)*
2. **F2** Investigator Copilot v1 — case summary + red-flag checklist, RAG over case documents with citations *(done)*
3. **F3** Disposition narrative drafting with citations + investigator approve/edit flow, audit-logged *(done)*
4. **F4** Document ingestion — upload/parse case documents, chunk + index for the copilot *(done)*
5. **F5** Case workflow — assignments, SLA/escalation flags, search *(done)*
6. **F6** React investigator UI — case queue, case detail, copilot panel, audit trail viewer
7. **F7** Copilot evaluation — LLM-as-a-judge scoring (demo fallback) + guardrail checks
8. **F8** Polish — worked example case in `examples/`, final test pass, README completion

## Stack

Python, FastAPI, Pydantic, pytest. The Feature 2 copilot is rule-based and
extractive in demo mode (token-overlap retrieval over canned documents, no
LLM call); a LangGraph/LangChain-backed copilot plugs into the same
`build_summary` / `answer_question` surface later.
