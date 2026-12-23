"""Domain models for compliance-investigation cases and the audit trail."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CaseStatus(str, Enum):
    OPEN = "OPEN"
    IN_REVIEW = "IN_REVIEW"
    ESCALATED = "ESCALATED"
    CLOSED = "CLOSED"


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class AlertType(str, Enum):
    STRUCTURING = "STRUCTURING"
    UNUSUAL_WIRE = "UNUSUAL_WIRE"
    SANCTIONS_MATCH = "SANCTIONS_MATCH"
    ACCOUNT_TAKEOVER = "ACCOUNT_TAKEOVER"
    RAPID_MOVEMENT = "RAPID_MOVEMENT"
    OTHER = "OTHER"


class Transaction(BaseModel):
    """A single synthetic transaction attached to a case as evidence."""

    id: str
    date: str  # ISO date, e.g. "2026-11-02"
    amount: float
    currency: str = "USD"
    direction: str  # "DEBIT" or "CREDIT"
    counterparty: str
    note: str = ""


class EvidenceNote(BaseModel):
    id: str
    author: str
    text: str
    created_at: datetime


class Case(BaseModel):
    id: str
    title: str
    subject: str
    subject_account: str
    alert_type: AlertType
    status: CaseStatus
    risk_level: RiskLevel
    description: str = ""
    assigned_to: Optional[str] = None
    transactions: list[Transaction] = Field(default_factory=list)
    evidence_notes: list[EvidenceNote] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class CaseCreate(BaseModel):
    title: str
    subject: str
    subject_account: str
    alert_type: AlertType
    risk_level: RiskLevel
    description: str = ""
    assigned_to: Optional[str] = None
    transactions: list[Transaction] = Field(default_factory=list)


class StatusUpdate(BaseModel):
    status: CaseStatus


class NoteCreate(BaseModel):
    author: str
    text: str


class AuditAction(str, Enum):
    CASE_CREATED = "CASE_CREATED"
    CASE_VIEWED = "CASE_VIEWED"
    CASE_STATUS_CHANGED = "CASE_STATUS_CHANGED"
    CASE_NOTE_ADDED = "CASE_NOTE_ADDED"
    COPILOT_SUMMARY_GENERATED = "COPILOT_SUMMARY_GENERATED"
    COPILOT_QUESTION_ASKED = "COPILOT_QUESTION_ASKED"
    DISPOSITION_DRAFT_GENERATED = "DISPOSITION_DRAFT_GENERATED"
    DISPOSITION_DRAFT_EDITED = "DISPOSITION_DRAFT_EDITED"
    DISPOSITION_APPROVED = "DISPOSITION_APPROVED"
    DOCUMENT_UPLOADED = "DOCUMENT_UPLOADED"
    CASE_ASSIGNED = "CASE_ASSIGNED"
    CASE_UNASSIGNED = "CASE_UNASSIGNED"


class AuditEntry(BaseModel):
    """One immutable audit-trail entry. Entries are only ever appended."""

    id: int
    timestamp: datetime
    actor: str
    action: AuditAction
    case_id: Optional[str]
    details: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Feature 2 — Investigator Copilot response models
# ---------------------------------------------------------------------------
class Citation(BaseModel):
    """One verifiable pointer behind a copilot claim."""

    source: str  # "transaction" | "note" | "document"
    ref: str  # e.g. "TXN-9001", "NOTE-5001", "DOC-1001-A#1"
    excerpt: str


class RedFlag(BaseModel):
    id: str
    title: str
    severity: str  # LOW | MEDIUM | HIGH
    detail: str
    citations: list[Citation] = Field(default_factory=list)


class CaseSummary(BaseModel):
    case_id: str
    title: str
    overview: str
    key_facts: list[str] = Field(default_factory=list)
    timeline: list[str] = Field(default_factory=list)
    red_flags: list[RedFlag] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    mode: str = "demo"


class CopilotAskRequest(BaseModel):
    question: str


class CopilotAnswer(BaseModel):
    case_id: str
    question: str
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    mode: str = "demo"


class CaseDocumentOut(BaseModel):
    id: str
    case_id: str
    title: str
    source: str
    date: str
    body: str
    origin: str = "seed"  # "seed" | "upload" (Feature 4)
    filename: str = ""
    chunk_count: int = 0


class DocumentChunkOut(BaseModel):
    """One indexed chunk of a case document, with its citation id."""

    document_id: str
    chunk_id: str
    title: str
    source: str
    text: str


# ---------------------------------------------------------------------------
# Feature 3 — Disposition narrative models
# ---------------------------------------------------------------------------
class DispositionRecommendation(str, Enum):
    FILE_SAR = "FILE_SAR"
    ESCALATE_SENIOR_REVIEW = "ESCALATE_SENIOR_REVIEW"
    REQUEST_INFORMATION = "REQUEST_INFORMATION"
    MONITOR = "MONITOR"
    CLOSE_NO_ACTION = "CLOSE_NO_ACTION"


class DispositionStatus(str, Enum):
    DRAFT = "DRAFT"
    APPROVED = "APPROVED"


class DispositionNarrative(BaseModel):
    """The five sections of a disposition narrative. Each section carries
    inline citation refs (``[TXN-9001]``, ``[DOC-1001-A#1]``) pointing at
    entries in the disposition's ``citations`` list."""

    executive_summary: str
    evidence_reviewed: str
    findings: str
    recommendation: str
    next_steps: str


class DispositionVersion(BaseModel):
    """One superseded draft version, kept so the draft's own history is
    append-only: edits archive the previous text instead of overwriting it."""

    version: int
    narrative: DispositionNarrative
    edited_by: str
    edited_at: datetime
    edit_note: str = ""


class Disposition(BaseModel):
    case_id: str
    version: int = 1
    status: DispositionStatus = DispositionStatus.DRAFT
    recommended_disposition: DispositionRecommendation
    narrative: DispositionNarrative
    citations: list[Citation] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    approved_by: Optional[str] = None
    approved_at: Optional[datetime] = None
    history: list[DispositionVersion] = Field(default_factory=list)


class DispositionEditRequest(BaseModel):
    """Partial edit of a draft: only the sections supplied are replaced.
    At least one section must be supplied."""

    executive_summary: Optional[str] = None
    evidence_reviewed: Optional[str] = None
    findings: Optional[str] = None
    recommendation: Optional[str] = None
    next_steps: Optional[str] = None
    edit_note: str = ""


class DispositionApproveRequest(BaseModel):
    note: str = ""


# ---------------------------------------------------------------------------
# Feature 5 — Case workflow models (assignments, SLA, search)
# ---------------------------------------------------------------------------
class AssignmentUpdate(BaseModel):
    """Assign, reassign, or unassign a case. ``assigned_to: null`` unassigns;
    the field must be supplied explicitly so an empty body cannot silently
    unassign a case."""

    assigned_to: Optional[str] = None
    reason: str = ""


class SlaState(str, Enum):
    ON_TRACK = "ON_TRACK"
    DUE_SOON = "DUE_SOON"    # last quarter of the SLA window remains
    BREACHED = "BREACHED"    # window passed, case still open
    CLOSED = "CLOSED"        # no live clock; ``met`` says how it closed


class SlaInfo(BaseModel):
    state: SlaState
    due_at: datetime
    window_hours: int
    age_hours: float
    hours_remaining: Optional[float] = None  # negative once breached
    met: Optional[bool] = None  # closed cases only: closed inside window?


class WorkflowQueueItem(BaseModel):
    """One row of the investigator work queue: the case, its SLA position,
    and its escalation flags (SLA_BREACHED, UNASSIGNED, CRITICAL_RISK, …)."""

    case: Case
    sla: SlaInfo
    flags: list[str] = Field(default_factory=list)


class WorkloadEntry(BaseModel):
    """Open-case load for one investigator (``assigned_to: null`` is the
    unassigned bucket)."""

    assigned_to: Optional[str]
    total_open: int
    open: int
    in_review: int
    escalated: int
    breached: int
    due_soon: int
    critical: int


class SearchHit(BaseModel):
    """One case matching a search query, with where it matched and why it
    ranked where it did."""

    case: Case
    score: int
    matched_fields: list[str] = Field(default_factory=list)
    snippet: str = ""
