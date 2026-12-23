"""Feature 5 — case workflow: assignments, SLA/escalation flags, search.

Pure, deterministic logic over the case record (no I/O, no LLM): the store
owns mutation + audit entries, this module owns the rules — how long a case
may sit before it breaches its SLA, which escalation flags it carries, how
the work queue is ordered, and how a search query ranks cases.

SLA policy: the clock starts at case creation and the window depends on
risk — a CRITICAL sanctions match gets a day, a LOW case gets two weeks.
A case is DUE_SOON once the last quarter of its window remains, BREACHED
once the window passes while the case is still open. Closed cases report
whether they closed inside their window (``met``) instead of a live state.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Iterable, Optional

from .documents import CaseDocument
from .models import (Case, CaseStatus, RiskLevel, SearchHit, SlaInfo,
                     SlaState, WorkflowQueueItem, utcnow)

# Hours from creation to SLA deadline, by risk level.
SLA_HOURS: dict[RiskLevel, int] = {
    RiskLevel.CRITICAL: 24,
    RiskLevel.HIGH: 72,
    RiskLevel.MEDIUM: 168,   # 7 days
    RiskLevel.LOW: 336,      # 14 days
}

RISK_WEIGHT: dict[RiskLevel, int] = {
    RiskLevel.CRITICAL: 4,
    RiskLevel.HIGH: 3,
    RiskLevel.MEDIUM: 2,
    RiskLevel.LOW: 1,
}

# An open case nobody has touched for this long is flagged stale.
STALE_AFTER = timedelta(hours=48)

_STATE_RANK = {
    SlaState.BREACHED: 0,
    SlaState.DUE_SOON: 1,
    SlaState.ON_TRACK: 2,
    SlaState.CLOSED: 3,
}


def sla_info(case: Case, now: Optional[datetime] = None) -> SlaInfo:
    """The case's SLA position at ``now`` (defaults to the current time)."""
    now = now or utcnow()
    window = timedelta(hours=SLA_HOURS[case.risk_level])
    due_at = case.created_at + window
    age_hours = round((now - case.created_at).total_seconds() / 3600, 2)
    if case.status == CaseStatus.CLOSED:
        return SlaInfo(
            state=SlaState.CLOSED,
            due_at=due_at,
            window_hours=SLA_HOURS[case.risk_level],
            age_hours=age_hours,
            hours_remaining=None,
            met=case.updated_at <= due_at,
        )
    remaining = (due_at - now).total_seconds() / 3600
    if remaining < 0:
        state = SlaState.BREACHED
    elif remaining <= window.total_seconds() / 3600 * 0.25:
        state = SlaState.DUE_SOON
    else:
        state = SlaState.ON_TRACK
    return SlaInfo(
        state=state,
        due_at=due_at,
        window_hours=SLA_HOURS[case.risk_level],
        age_hours=age_hours,
        hours_remaining=round(remaining, 2),
        met=None,
    )


def escalation_flags(case: Case, sla: SlaInfo,
                     now: Optional[datetime] = None) -> list[str]:
    """Deterministic escalation flags for an open case, most urgent first.

    Closed cases carry no flags — there is nothing left to escalate.
    """
    if case.status == CaseStatus.CLOSED:
        return []
    now = now or utcnow()
    flags: list[str] = []
    if sla.state == SlaState.BREACHED:
        flags.append("SLA_BREACHED")
    elif sla.state == SlaState.DUE_SOON:
        flags.append("SLA_DUE_SOON")
    if case.assigned_to is None:
        flags.append("UNASSIGNED")
    if case.risk_level == RiskLevel.CRITICAL:
        flags.append("CRITICAL_RISK")
    if case.status == CaseStatus.ESCALATED:
        flags.append("ESCALATED")
    if now - case.updated_at > STALE_AFTER:
        flags.append("STALE_NO_UPDATE")
    if not case.evidence_notes:
        flags.append("NO_EVIDENCE_NOTES")
    return flags


def queue_item(case: Case, now: Optional[datetime] = None) -> WorkflowQueueItem:
    sla = sla_info(case, now=now)
    return WorkflowQueueItem(
        case=case, sla=sla, flags=escalation_flags(case, sla, now=now)
    )


def sort_queue(items: list[WorkflowQueueItem]) -> list[WorkflowQueueItem]:
    """Work-queue order: breached first, then due-soon, then on-track;
    within a band, higher risk first, then earliest deadline."""
    return sorted(
        items,
        key=lambda i: (
            _STATE_RANK[i.sla.state],
            -RISK_WEIGHT[i.case.risk_level],
            i.sla.due_at,
            i.case.id,
        ),
    )


# ---------------------------------------------------------------------------
# Search across cases
# ---------------------------------------------------------------------------
# Field weights: an exact id/account hit should outrank a passing mention
# in a document body.
_FIELD_WEIGHTS = {
    "id": 10,
    "subject_account": 8,
    "title": 6,
    "subject": 6,
    "assigned_to": 4,
    "alert_type": 3,
    "status": 3,
    "risk_level": 3,
    "description": 3,
    "transaction": 2,
    "evidence_note": 2,
    "document": 2,
}

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _terms(query: str) -> list[str]:
    return _TOKEN_RE.findall(query.lower())


def _snippet(text: str, terms: list[str], width: int = 160) -> str:
    """A short excerpt of ``text`` around the first matching term."""
    flat = " ".join(text.split())
    lowered = flat.lower()
    positions = [lowered.find(t) for t in terms if lowered.find(t) >= 0]
    if not positions:
        return flat[:width]
    start = max(0, min(positions) - 60)
    excerpt = flat[start:start + width]
    if start > 0:
        excerpt = "…" + excerpt
    if start + width < len(flat):
        excerpt = excerpt + "…"
    return excerpt


def search_case(case: Case, documents: Iterable[CaseDocument],
                query: str) -> Optional[SearchHit]:
    """Score one case against a query; None when nothing matches.

    Every query term that appears in a field adds that field's weight once,
    so a case matching more terms in more important fields ranks higher.
    Transactions, evidence notes, and case documents (seed + uploaded) are
    searchable evidence, not just the case header.
    """
    terms = _terms(query)
    if not terms:
        return None
    fields: dict[str, str] = {
        "id": case.id,
        "subject_account": case.subject_account,
        "title": case.title,
        "subject": case.subject,
        "assigned_to": case.assigned_to or "",
        "alert_type": case.alert_type.value,
        "status": case.status.value,
        "risk_level": case.risk_level.value,
        "description": case.description,
        "transaction": " ".join(
            f"{t.id} {t.counterparty} {t.note}" for t in case.transactions
        ),
        "evidence_note": " ".join(
            f"{n.author} {n.text}" for n in case.evidence_notes
        ),
        "document": " ".join(f"{d.title} {d.body}" for d in documents),
    }
    score = 0
    matched: list[str] = []
    for field, text in fields.items():
        lowered = text.lower()
        hits = sum(1 for t in terms if t in lowered)
        if hits:
            score += _FIELD_WEIGHTS[field] * hits
            matched.append(field)
    if not matched:
        return None
    matched.sort(key=lambda f: -_FIELD_WEIGHTS[f])
    # Snippet from the most descriptive matching field available.
    snippet_source = next(
        (fields[f] for f in ("description", "evidence_note", "document",
                             "transaction", "title") if f in matched),
        case.title,
    )
    return SearchHit(
        case=case,
        score=score,
        matched_fields=matched,
        snippet=_snippet(snippet_source, terms),
    )


def sort_hits(hits: list[SearchHit]) -> list[SearchHit]:
    """Search order: score first, then risk, then newest case."""
    return sorted(
        hits,
        key=lambda h: (-h.score, -RISK_WEIGHT[h.case.risk_level],
                       -h.case.created_at.timestamp(), h.case.id),
    )
