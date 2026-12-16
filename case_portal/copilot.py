"""Investigator Copilot v1 (Feature 2).

Demo-mode copilot: rule-based and extractive, no LLM call and no API key.
It derives a structured case summary and a red-flag checklist from the case
record, and answers investigator questions by retrieving passages from the
canned case documents (RAG over the demo corpus) with citations.

Every copilot claim carries a citation — a transaction id, an evidence-note
id, or a document chunk id — so an investigator can verify it against the
case file. Every copilot use is audit-logged by the store (see
``CaseStore.copilot_summary`` / ``CaseStore.copilot_ask``).

An LLM-backed copilot can plug into the same surface later: ``build_summary``
and ``answer_question`` take a case and a document index and return plain
dataclasses, so a model-backed implementation only has to produce the same
shapes.
"""

from __future__ import annotations

from typing import Optional

from .documents import CaseDocument, DocumentIndex, documents_for_case
from .models import (AlertType, Case, CaseSummary, Citation, CopilotAnswer,
                     RedFlag)

DEMO_MODE = "demo"
REPORTING_THRESHOLD = 10_000.0


# ---------------------------------------------------------------------------
# Red-flag checklist — deterministic rules over the case record.
# ---------------------------------------------------------------------------
def red_flag_checklist(case: Case) -> list[RedFlag]:
    flags: list[RedFlag] = []
    txns = case.transactions

    def txn_citations(ids: list[str]) -> list[Citation]:
        out = []
        for txn in txns:
            if txn.id in ids:
                out.append(Citation(
                    source="transaction",
                    ref=txn.id,
                    excerpt=f"{txn.date}: ${txn.amount:,.2f} {txn.direction.lower()} — "
                            f"{txn.counterparty}. {txn.note}",
                ))
        return out

    def note_citations() -> list[Citation]:
        return [
            Citation(source="note", ref=n.id, excerpt=f"{n.author}: {n.text}")
            for n in case.evidence_notes
        ]

    if case.alert_type == AlertType.STRUCTURING:
        sub_threshold = [
            t for t in txns
            if t.direction == "CREDIT" and 9_000 <= t.amount < REPORTING_THRESHOLD
        ]
        if len(sub_threshold) >= 2:
            flags.append(RedFlag(
                id="RF-STRUCTURING-CLUSTER",
                title="Sub-threshold cash deposits clustered below $10,000",
                severity="HIGH",
                detail=(
                    f"{len(sub_threshold)} cash deposits between "
                    f"${min(t.amount for t in sub_threshold):,.0f} and "
                    f"${max(t.amount for t in sub_threshold):,.0f} over the case "
                    "window, each just under the $10,000 reporting threshold."
                ),
                citations=txn_citations([t.id for t in sub_threshold]),
            ))
        branches = {t.counterparty for t in sub_threshold}
        if len(branches) >= 2:
            flags.append(RedFlag(
                id="RF-STRUCTURING-BRANCHES",
                title="Deposits spread across multiple branches",
                severity="MEDIUM",
                detail=(
                    f"Sub-threshold deposits were made at {len(branches)} different "
                    "branches, which can indicate an attempt to avoid detection at "
                    "any single location."
                ),
                citations=txn_citations([t.id for t in sub_threshold]),
            ))

    if case.alert_type == AlertType.UNUSUAL_WIRE:
        wires = [t for t in txns if t.direction == "DEBIT" and t.amount >= 10_000]
        if wires:
            flags.append(RedFlag(
                id="RF-NEW-BENEFICIARY-WIRE",
                title="Large wire to a newly added beneficiary",
                severity="HIGH",
                detail=(
                    "A wire of "
                    f"${wires[0].amount:,.2f} was sent to a beneficiary added the "
                    "same day, on an account whose history shows only small "
                    "domestic transfers."
                ),
                citations=txn_citations([w.id for w in wires]) + note_citations(),
            ))

    if case.alert_type == AlertType.SANCTIONS_MATCH:
        flags.append(RedFlag(
            id="RF-SANCTIONS-FUZZY-MATCH",
            title="Fuzzy sanctions-list name match is unconfirmed",
            severity="HIGH",
            detail=(
                "Screening matched the subject's name at 0.87, but the date of "
                "birth differs by one digit and the nationality differs. The "
                "match must be confirmed or cleared before any account action."
            ),
            citations=note_citations(),
        ))

    if case.alert_type == AlertType.ACCOUNT_TAKEOVER:
        flags.append(RedFlag(
            id="RF-CREDENTIAL-STUFFING",
            title="Credential-stuffing pattern followed by account changes",
            severity="HIGH",
            detail=(
                "Repeated failed logins from rotating IPs, then a successful "
                "login from an unrecognized device, an immediate password and "
                "contact-email change, and a transfer to a new payee minutes later."
            ),
            citations=txn_citations([t.id for t in txns]) + note_citations(),
        ))

    if case.alert_type == AlertType.RAPID_MOVEMENT:
        credits = sum(t.amount for t in txns if t.direction == "CREDIT")
        debits = sum(t.amount for t in txns if t.direction == "DEBIT")
        if credits > 0 and debits >= 0.9 * credits:
            flags.append(RedFlag(
                id="RF-RAPID-PASSTHROUGH",
                title="Funds moved out the same day they arrived",
                severity="HIGH",
                detail=(
                    f"${credits:,.2f} arrived and ${debits:,.2f} left the same day, "
                    "leaving a near-zero balance — consistent with pass-through "
                    "activity."
                ),
                citations=txn_citations([t.id for t in txns]),
            ))

    if case.risk_level.value in ("HIGH", "CRITICAL"):
        flags.append(RedFlag(
            id="RF-ELEVATED-RISK",
            title=f"Case rated {case.risk_level.value} risk",
            severity="MEDIUM",
            detail=(
                "The case's risk rating calls for priority review and a documented "
                "disposition before closure."
            ),
            citations=[],
        ))

    if not case.assigned_to:
        flags.append(RedFlag(
            id="RF-UNASSIGNED",
            title="No investigator assigned",
            severity="LOW",
            detail="The case is sitting in the queue with no owner.",
            citations=[],
        ))

    if not case.evidence_notes:
        flags.append(RedFlag(
            id="RF-NO-NOTES",
            title="No investigator notes yet",
            severity="LOW",
            detail="No evidence notes have been recorded on this case.",
            citations=[],
        ))

    severity_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    return sorted(flags, key=lambda f: severity_rank[f.severity])


# ---------------------------------------------------------------------------
# Case summary
# ---------------------------------------------------------------------------
def build_summary(
    case: Case, documents: Optional[list[CaseDocument]] = None
) -> CaseSummary:
    # Feature 4: the store passes seed + uploaded documents; direct callers
    # (tests, demo scripts) fall back to the canned documents for the case.
    if documents is None:
        documents = documents_for_case(case.id)
    citations: list[Citation] = []

    for txn in case.transactions:
        citations.append(Citation(
            source="transaction",
            ref=txn.id,
            excerpt=f"{txn.date}: ${txn.amount:,.2f} {txn.direction.lower()} — "
                    f"{txn.counterparty}. {txn.note}",
        ))
    for note in case.evidence_notes:
        citations.append(Citation(
            source="note", ref=note.id, excerpt=f"{note.author}: {note.text}"
        ))
    for doc in documents:
        for chunk in doc.chunks():
            citations.append(Citation(
                source="document", ref=chunk.chunk_id, excerpt=chunk.text
            ))

    credits = sum(t.amount for t in case.transactions if t.direction == "CREDIT")
    debits = sum(t.amount for t in case.transactions if t.direction == "DEBIT")
    dates = sorted(t.date for t in case.transactions)
    key_facts = [
        f"Alert type: {case.alert_type.value.replace('_', ' ').title()}",
        f"Status: {case.status.value} — risk level: {case.risk_level.value}",
        f"Subject: {case.subject} ({case.subject_account})",
        f"Transactions on file: {len(case.transactions)} "
        f"(in ${credits:,.2f}, out ${debits:,.2f})",
        f"Evidence notes: {len(case.evidence_notes)}",
        f"Case documents: {len(documents)}",
    ]
    if dates:
        key_facts.append(f"Transaction window: {dates[0]} to {dates[-1]}")
    key_facts.append(f"Assigned to: {case.assigned_to or 'unassigned'}")

    timeline = [
        f"{t.date} — ${t.amount:,.2f} {t.direction.lower()} ({t.id}): {t.counterparty}"
        for t in sorted(case.transactions, key=lambda t: t.date)
    ]
    timeline += [
        f"{n.created_at.date().isoformat()} — note by {n.author} ({n.id})"
        for n in sorted(case.evidence_notes, key=lambda n: n.created_at)
    ]

    flags = red_flag_checklist(case)
    overview = (
        f"{case.alert_type.value.replace('_', ' ').title()} alert on "
        f"{case.subject} ({case.subject_account}). {case.description} "
        f"The copilot found {len(flags)} red flag(s); the most severe is "
        f"'{flags[0].title}'." if flags else
        f"{case.alert_type.value.replace('_', ' ').title()} alert on "
        f"{case.subject} ({case.subject_account}). {case.description} "
        "The copilot found no red flags on the current evidence."
    )

    return CaseSummary(
        case_id=case.id,
        title=case.title,
        overview=overview,
        key_facts=key_facts,
        timeline=timeline,
        red_flags=flags,
        citations=citations,
    )


# ---------------------------------------------------------------------------
# RAG question answering over the canned documents
# ---------------------------------------------------------------------------
def answer_question(
    case: Case, question: str, documents: Optional[list[CaseDocument]] = None
) -> CopilotAnswer:
    if documents is None:
        documents = documents_for_case(case.id)
    index = DocumentIndex.from_documents(documents)
    retrieved = index.retrieve(question, top_k=3)

    if not retrieved:
        # Fall back to the case record itself (transactions + notes).
        record_hits = _search_case_record(case, question)
        if not record_hits:
            return CopilotAnswer(
                case_id=case.id,
                question=question,
                answer=(
                    "Demo mode: the case documents and case record contain no "
                    "information about that. Try asking about the transactions, "
                    "the alert, or the evidence notes on this case."
                ),
                citations=[],
            )
        citations = record_hits
        answer = (
            "Demo mode: the case documents do not cover that, but the case "
            "record does — see the cited entries below."
        )
        return CopilotAnswer(
            case_id=case.id, question=question, answer=answer, citations=citations
        )

    citations = [
        Citation(source="document", ref=r.chunk.chunk_id, excerpt=r.chunk.text)
        for r in retrieved
    ]
    lines = [
        "Demo mode: based on the case documents, here is what the file shows:"
    ]
    for r in retrieved:
        lines.append(f"- [{r.chunk.chunk_id}] {r.chunk.text}")
    lines.append(
        "This is an extractive summary of the cited passages, not a live model "
        "response. Verify each point against the cited document before acting on it."
    )
    return CopilotAnswer(
        case_id=case.id,
        question=question,
        answer="\n".join(lines),
        citations=citations,
    )


def _search_case_record(case: Case, question: str) -> list[Citation]:
    from .documents import _terms

    query_terms = _terms(question)
    hits: list[Citation] = []
    for txn in case.transactions:
        haystack = f"{txn.counterparty} {txn.note} {txn.direction} {txn.amount}"
        if query_terms & _terms(haystack):
            hits.append(Citation(
                source="transaction",
                ref=txn.id,
                excerpt=f"{txn.date}: ${txn.amount:,.2f} {txn.direction.lower()} — "
                        f"{txn.counterparty}. {txn.note}",
            ))
    for note in case.evidence_notes:
        if query_terms & _terms(f"{note.author} {note.text}"):
            hits.append(Citation(
                source="note", ref=note.id, excerpt=f"{note.author}: {note.text}"
            ))
    return hits[:3]
