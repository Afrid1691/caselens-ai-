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
