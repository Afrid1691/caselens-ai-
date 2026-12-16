"""Disposition narrative drafting (Feature 3).

Demo-mode drafting: deterministic and extractive, no LLM call and no API
key. The draft is assembled from the copilot summary built in Feature 2 —
the same key facts, red-flag checklist, and citations — so every claim in
the narrative points at a transaction, an evidence note, or a document
chunk an investigator can verify.

The draft is a *proposal*, not a decision: it starts as a DRAFT, an
investigator edits it (each edit archives the previous version, so the
draft's own history is append-only like the audit log), and approves it
explicitly. Approval is final for that draft — after approval the text
cannot be edited. Every step writes an audit entry
(``DISPOSITION_DRAFT_GENERATED`` / ``DISPOSITION_DRAFT_EDITED`` /
``DISPOSITION_APPROVED``), so the full life of a disposition is visible in
the case's audit trail.

An LLM-backed drafter can plug into the same surface later:
``build_disposition_draft`` takes a case and returns a narrative, a
recommendation, and citations, so a model-backed implementation only has to
produce the same shapes.
"""

from __future__ import annotations

from typing import Optional

from .copilot import build_summary
from .documents import CaseDocument
from .models import (Case, Citation, DispositionNarrative,
                     DispositionRecommendation, RedFlag)

# Flags whose presence points at a filing, an escalation, or a request for
# more information — in that priority order.
_SAR_FLAG_IDS = {
    "RF-STRUCTURING-CLUSTER",
    "RF-RAPID-PASSTHROUGH",
    "RF-CREDENTIAL-STUFFING",
}
_SANCTIONS_FLAG_IDS = {"RF-SANCTIONS-FUZZY-MATCH"}
_INFO_FLAG_IDS = {"RF-NEW-BENEFICIARY-WIRE"}

_RECOMMENDATION_LABELS = {
    DispositionRecommendation.FILE_SAR: "File a Suspicious Activity Report (SAR)",
    DispositionRecommendation.ESCALATE_SENIOR_REVIEW: "Escalate to senior review",
    DispositionRecommendation.REQUEST_INFORMATION: "Request information from the customer",
    DispositionRecommendation.MONITOR: "Monitor the account",
    DispositionRecommendation.CLOSE_NO_ACTION: "Close with no further action",
}


def recommend_disposition(flags: list[RedFlag]) -> DispositionRecommendation:
    """Pick the recommended disposition from the copilot's red-flag checklist.

    Priority: an unconfirmed sanctions match must be confirmed or cleared
    before any other action; filing-level patterns come next; a case that
    only needs missing documentation asks for it; a quiet case with only
    low-severity hygiene flags is monitored or closed depending on risk.
    """
    flag_ids = {f.id for f in flags}
    if flag_ids & _SANCTIONS_FLAG_IDS:
        return DispositionRecommendation.ESCALATE_SENIOR_REVIEW
    if flag_ids & _SAR_FLAG_IDS:
        return DispositionRecommendation.FILE_SAR
    if flag_ids & _INFO_FLAG_IDS:
        return DispositionRecommendation.REQUEST_INFORMATION
    if any(f.severity == "HIGH" for f in flags):
        return DispositionRecommendation.FILE_SAR
    if any(f.severity == "MEDIUM" for f in flags):
        return DispositionRecommendation.REQUEST_INFORMATION
    if flags:
        return DispositionRecommendation.MONITOR
    return DispositionRecommendation.CLOSE_NO_ACTION


def _refs(citations: list[Citation]) -> str:
    """Inline citation refs, e.g. ``[TXN-9001] [DOC-1001-A#1]``."""
    return " ".join(f"[{c.ref}]" for c in citations)


def build_disposition_draft(
    case: Case, documents: Optional[list[CaseDocument]] = None
) -> tuple[DispositionNarrative, DispositionRecommendation, list[Citation]]:
    """Draft a disposition narrative for a case from its copilot summary.

    ``documents`` carries seed + uploaded evidence (Feature 4) so uploaded
    passages are cited in the draft exactly like canned ones.
    """
    summary = build_summary(case, documents=documents)
    flags = summary.red_flags
    recommendation = recommend_disposition(flags)
    label = _RECOMMENDATION_LABELS[recommendation]

    credits = sum(t.amount for t in case.transactions if t.direction == "CREDIT")
    debits = sum(t.amount for t in case.transactions if t.direction == "DEBIT")
    dates = sorted(t.date for t in case.transactions)
    window = f"{dates[0]} to {dates[-1]}" if dates else "no transactions on file"

    txn_citations = [c for c in summary.citations if c.source == "transaction"]
    doc_citations = [c for c in summary.citations if c.source == "document"]
    note_citations = [c for c in summary.citations if c.source == "note"]

    executive_summary = (
        f"This case concerns a {case.alert_type.value.replace('_', ' ').title()} "
        f"alert on {case.subject} ({case.subject_account}), covering "
        f"{window}. {len(case.transactions)} transaction(s) are on file "
        f"(in ${credits:,.2f}, out ${debits:,.2f}), together with "
        f"{len(case.evidence_notes)} evidence note(s) and "
        f"{len(doc_citations)} cited document passage(s). "
        f"The copilot identified {len(flags)} red flag(s). "
        f"Recommended disposition: {label}."
    )

    evidence_lines = [
        f"Transactions reviewed: {len(case.transactions)} "
        f"(in ${credits:,.2f}, out ${debits:,.2f}) {_refs(txn_citations)}",
        f"Evidence notes reviewed: {len(case.evidence_notes)} "
        f"{_refs(note_citations)}",
    ]
    doc_titles = sorted({c.ref.split('#')[0] for c in doc_citations})
    if doc_titles:
        evidence_lines.append(
            f"Case documents reviewed: {', '.join(doc_titles)} {_refs(doc_citations)}"
        )
    else:
        evidence_lines.append("Case documents reviewed: none on file for this case.")
    evidence_reviewed = "\n".join(f"- {line}" for line in evidence_lines)

    if flags:
        finding_parts = []
        for flag in flags:
            part = (
                f"{flag.title} [{flag.severity}]: {flag.detail}"
                + (f" {_refs(flag.citations)}" if flag.citations else "")
            )
            finding_parts.append(f"- {part}")
        findings = "\n".join(finding_parts)
    else:
        findings = (
            "- No red flags were identified on the current evidence. "
            "The transactions, notes, and documents on file do not show a "
            "pattern requiring further action."
        )

    if recommendation == DispositionRecommendation.FILE_SAR:
        rationale = (
            "The red-flag pattern meets the threshold for a suspicious "
            "activity filing: the activity is inconsistent with the "
            "account's known profile and the evidence points to possible "
            "illicit conduct rather than an explainable business purpose."
        )
    elif recommendation == DispositionRecommendation.ESCALATE_SENIOR_REVIEW:
        rationale = (
            "The sanctions-screening match is unconfirmed and cannot be "
            "resolved at investigator level: it must be confirmed or "
            "cleared by a senior reviewer before any account action or "
            "filing decision."
        )
    elif recommendation == DispositionRecommendation.REQUEST_INFORMATION:
        rationale = (
            "The evidence is incomplete: the customer's explanation has not "
            "yet been supported by the requested documentation, so no filing "
            "decision can be made until that information is received."
        )
    elif recommendation == DispositionRecommendation.MONITOR:
        rationale = (
            "The case shows only low-severity hygiene issues, but the "
            "account warrants continued monitoring before it is closed out."
        )
    else:
        rationale = (
            "The evidence on file does not support a filing, an escalation, "
            "or a further information request, and the matter is resolved."
        )
    recommendation_text = (
        f"Recommended disposition: {label}. {rationale} "
        f"This recommendation follows from the {len(flags)} red flag(s) "
        "above; verify each cited passage before acting on it."
    )

    if recommendation == DispositionRecommendation.FILE_SAR:
        next_steps = (
            "- Prepare the SAR filing from the cited transactions and documents.\n"
            "- Preserve the case file and audit trail for the filing record.\n"
            "- Do not notify the subject of the filing."
        )
    elif recommendation == DispositionRecommendation.ESCALATE_SENIOR_REVIEW:
        next_steps = (
            "- Route the case to a senior reviewer with the cited screening report.\n"
            "- Hold any account action until the match is confirmed or cleared.\n"
            "- Record the senior reviewer's decision in the case notes."
        )
    elif recommendation == DispositionRecommendation.REQUEST_INFORMATION:
        next_steps = (
            "- Send a written request for the outstanding supporting documents.\n"
            "- Set a response deadline and diary the case for follow-up.\n"
            "- Reassess the disposition if the documents arrive or the deadline passes."
        )
    elif recommendation == DispositionRecommendation.MONITOR:
        next_steps = (
            "- Keep the account on monitoring for the next review cycle.\n"
            "- Reopen the case if new alerts fire on the account."
        )
    else:
        next_steps = (
            "- Close the case with this disposition recorded.\n"
            "- Retain the case file and audit trail per retention policy."
        )

    narrative = DispositionNarrative(
        executive_summary=executive_summary,
        evidence_reviewed=evidence_reviewed,
        findings=findings,
        recommendation=recommendation_text,
        next_steps=next_steps,
    )
    return narrative, recommendation, summary.citations
