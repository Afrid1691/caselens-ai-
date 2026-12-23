"""In-memory case store plus the append-only audit log service.

The audit log is the heart of the portal: every significant action writes an
entry, and entries can never be updated or deleted — there is deliberately
no code path that mutates or removes an existing entry. Reads return deep
copies so callers cannot alter stored history either.
"""

from __future__ import annotations

import copy
import threading
from typing import Optional

from .documents import CASE_DOCUMENTS, CaseDocument
from .ingestion import IngestionError, content_hash, parse_document
from .models import (AuditAction, AuditEntry, Case, CaseCreate,
                     CaseStatus, CopilotAnswer, CaseSummary, Disposition,
                     DispositionApproveRequest, DispositionEditRequest,
                     DispositionNarrative, DispositionRecommendation,
                     DispositionStatus, DispositionVersion, EvidenceNote,
                     NoteCreate, RiskLevel, SearchHit, SlaState,
                     WorkloadEntry, WorkflowQueueItem, utcnow)
from .seed import seed_cases

ALLOWED_TRANSITIONS: dict[CaseStatus, set[CaseStatus]] = {
    CaseStatus.OPEN: {CaseStatus.IN_REVIEW, CaseStatus.ESCALATED, CaseStatus.CLOSED},
    CaseStatus.IN_REVIEW: {CaseStatus.ESCALATED, CaseStatus.CLOSED},
    CaseStatus.ESCALATED: {CaseStatus.IN_REVIEW, CaseStatus.CLOSED},
    CaseStatus.CLOSED: set(),  # closed is terminal
}


class CaseNotFound(Exception):
    pass


class InvalidTransition(Exception):
    pass


class DispositionNotFound(Exception):
    pass


class DispositionExists(Exception):
    pass


class DispositionAlreadyApproved(Exception):
    pass


class DuplicateDocument(Exception):
    pass


class CaseClosed(Exception):
    pass


class AssignmentUnchanged(Exception):
    pass


class AuditLog:
    """Append-only audit trail. Append and read are the only operations."""

    def __init__(self) -> None:
        self._entries: list[AuditEntry] = []
        self._lock = threading.Lock()

    def append(
        self,
        actor: str,
        action: AuditAction,
        case_id: Optional[str],
        details: Optional[dict] = None,
    ) -> AuditEntry:
        with self._lock:
            entry = AuditEntry(
                id=len(self._entries) + 1,
                timestamp=utcnow(),
                actor=actor,
                action=action,
                case_id=case_id,
                details=details or {},
            )
            self._entries.append(entry)
            return copy.deepcopy(entry)

    def all(self) -> list[AuditEntry]:
        return copy.deepcopy(self._entries)

    def for_case(self, case_id: str) -> list[AuditEntry]:
        return [copy.deepcopy(e) for e in self._entries if e.case_id == case_id]

    def __len__(self) -> int:
        return len(self._entries)


class CaseStore:
    def __init__(self, seed: bool = True) -> None:
        self._cases: dict[str, Case] = {}
        self._dispositions: dict[str, Disposition] = {}
        # Feature 4: documents per case — canned seed evidence plus uploads.
        self._documents: dict[str, list[CaseDocument]] = {}
        self._next_upload_num = 1
        self.audit = AuditLog()
        self._next_case_num = 1001
        self._next_note_num = 6001
        if seed:
            for case in seed_cases():
                self._cases[case.id] = case
                self.audit.append(
                    actor="system",
                    action=AuditAction.CASE_CREATED,
                    case_id=case.id,
                    details={"source": "seed", "title": case.title},
                )
            self._next_case_num = 1001 + len(self._cases)
            for doc in CASE_DOCUMENTS:
                self._documents.setdefault(doc.case_id, []).append(doc)

    # -- reads ---------------------------------------------------------
    def list_cases(
        self,
        status: Optional[CaseStatus] = None,
        risk_level: Optional[RiskLevel] = None,
    ) -> list[Case]:
        cases = list(self._cases.values())
        if status is not None:
            cases = [c for c in cases if c.status == status]
        if risk_level is not None:
            cases = [c for c in cases if c.risk_level == risk_level]
        return copy.deepcopy(cases)

    def get_case(self, case_id: str) -> Optional[Case]:
        case = self._cases.get(case_id)
        return copy.deepcopy(case) if case else None

    def view_case(self, case_id: str, actor: str) -> Optional[Case]:
        """Fetch a case and record the view in the audit trail."""
        case = self._cases.get(case_id)
        if case is None:
            return None
        self.audit.append(actor=actor, action=AuditAction.CASE_VIEWED, case_id=case_id)
        return copy.deepcopy(case)

    # -- writes (each one audit-logged) --------------------------------
    def create_case(self, payload: CaseCreate, actor: str) -> Case:
        case_id = f"CASE-{self._next_case_num}"
        self._next_case_num += 1
        now = utcnow()
        case = Case(
            id=case_id,
            title=payload.title,
            subject=payload.subject,
            subject_account=payload.subject_account,
            alert_type=payload.alert_type,
            status=CaseStatus.OPEN,
            risk_level=payload.risk_level,
            description=payload.description,
            assigned_to=payload.assigned_to,
            transactions=payload.transactions,
            evidence_notes=[],
            created_at=now,
            updated_at=now,
        )
        self._cases[case_id] = case
        self.audit.append(
            actor=actor,
            action=AuditAction.CASE_CREATED,
            case_id=case_id,
            details={"title": case.title, "alert_type": case.alert_type.value,
                     "risk_level": case.risk_level.value},
        )
        return copy.deepcopy(case)

    def change_status(self, case_id: str, new_status: CaseStatus, actor: str) -> Case:
        case = self._cases.get(case_id)
        if case is None:
            raise CaseNotFound(case_id)
        if new_status not in ALLOWED_TRANSITIONS[case.status]:
            raise InvalidTransition(
                f"Cannot move case {case_id} from {case.status.value} to {new_status.value}"
            )
        old_status = case.status
        case.status = new_status
        case.updated_at = utcnow()
        self.audit.append(
            actor=actor,
            action=AuditAction.CASE_STATUS_CHANGED,
            case_id=case_id,
            details={"from": old_status.value, "to": new_status.value},
        )
        return copy.deepcopy(case)

    def add_note(self, case_id: str, payload: NoteCreate, actor: str) -> Case:
        case = self._cases.get(case_id)
        if case is None:
            raise CaseNotFound(case_id)
        note = EvidenceNote(
            id=f"NOTE-{self._next_note_num}",
            author=payload.author,
            text=payload.text,
            created_at=utcnow(),
        )
        self._next_note_num += 1
        case.evidence_notes.append(note)
        case.updated_at = utcnow()
        self.audit.append(
            actor=actor,
            action=AuditAction.CASE_NOTE_ADDED,
            case_id=case_id,
            details={"note_id": note.id, "author": payload.author},
        )
        return copy.deepcopy(case)

    # -- copilot (Feature 2; every use is audit-logged) -------------------
    def case_documents(self, case_id: str) -> Optional[list[CaseDocument]]:
        """All documents for a case (seed + uploaded), or None if no case."""
        if case_id not in self._cases:
            return None
        return list(self._documents.get(case_id, []))

    def upload_document(
        self, case_id: str, filename: str, raw: bytes, actor: str,
        title: str = "", source: str = "",
    ) -> CaseDocument:
        """Ingest an uploaded document: parse, chunk, index, audit-log.

        Raises CaseNotFound, IngestionError (unparseable / unsupported /
        oversized), or DuplicateDocument (same bytes already on the case —
        the audit trail should never carry the same evidence twice).
        """
        case = self._cases.get(case_id)
        if case is None:
            raise CaseNotFound(case_id)
        body = parse_document(filename, raw)
        digest = content_hash(raw)
        existing = self._documents.setdefault(case_id, [])
        if any(doc.sha256 == digest for doc in existing):
            raise DuplicateDocument(
                f"This exact file is already attached to case {case_id}"
            )
        document = CaseDocument(
            id=f"DOC-UPL-{self._next_upload_num:04d}",
            case_id=case_id,
            title=title.strip() or filename,
            source=source.strip() or f"Uploaded by {actor}",
            date=utcnow().date().isoformat(),
            body=body,
            origin="upload",
            filename=filename,
            sha256=digest,
        )
        self._next_upload_num += 1
        existing.append(document)
        case.updated_at = utcnow()
        self.audit.append(
            actor=actor,
            action=AuditAction.DOCUMENT_UPLOADED,
            case_id=case_id,
            details={
                "document_id": document.id,
                "filename": filename,
                "title": document.title,
                "chunk_count": len(document.chunks()),
                "sha256": digest[:16],
            },
        )
        return document

    def copilot_summary(self, case_id: str, actor: str) -> Optional[CaseSummary]:
        """Build the copilot summary and record the generation in the audit trail."""
        from .copilot import build_summary

        case = self._cases.get(case_id)
        if case is None:
            return None
        summary = build_summary(case, documents=self.case_documents(case_id) or [])
        self.audit.append(
            actor=actor,
            action=AuditAction.COPILOT_SUMMARY_GENERATED,
            case_id=case_id,
            details={
                "mode": summary.mode,
                "red_flag_count": len(summary.red_flags),
                "top_flag": summary.red_flags[0].id if summary.red_flags else None,
            },
        )
        return summary

    def copilot_ask(
        self, case_id: str, question: str, actor: str
    ) -> Optional[CopilotAnswer]:
        """Answer a copilot question (RAG over the case documents) and audit it."""
        from .copilot import answer_question

        case = self._cases.get(case_id)
        if case is None:
            return None
        answer = answer_question(
            case, question, documents=self.case_documents(case_id) or []
        )
        self.audit.append(
            actor=actor,
            action=AuditAction.COPILOT_QUESTION_ASKED,
            case_id=case_id,
            details={
                "mode": answer.mode,
                "question": question,
                "citation_count": len(answer.citations),
            },
        )
        return answer

    # -- disposition drafting (Feature 3; every step is audit-logged) -----
    def get_disposition(self, case_id: str) -> Optional[Disposition]:
        """The case's disposition, or None if no draft exists yet."""
        disposition = self._dispositions.get(case_id)
        return copy.deepcopy(disposition) if disposition else None

    def draft_disposition(self, case_id: str, actor: str) -> Optional[Disposition]:
        """Generate the first draft disposition for a case.

        Returns None if the case does not exist; raises DispositionExists
        if the case already has a disposition (draft or approved) — a case
        gets one disposition, edited in place, never silently replaced.
        """
        from .disposition import build_disposition_draft

        case = self._cases.get(case_id)
        if case is None:
            return None
        if case_id in self._dispositions:
            raise DispositionExists(case_id)
        narrative, recommendation, citations = build_disposition_draft(
            case, documents=self.case_documents(case_id) or []
        )
        now = utcnow()
        disposition = Disposition(
            case_id=case_id,
            version=1,
            status=DispositionStatus.DRAFT,
            recommended_disposition=recommendation,
            narrative=narrative,
            citations=citations,
            created_at=now,
            updated_at=now,
        )
        self._dispositions[case_id] = disposition
        self.audit.append(
            actor=actor,
            action=AuditAction.DISPOSITION_DRAFT_GENERATED,
            case_id=case_id,
            details={
                "version": 1,
                "recommended_disposition": recommendation.value,
                "citation_count": len(citations),
            },
        )
        return copy.deepcopy(disposition)

    def edit_disposition(
        self, case_id: str, payload: DispositionEditRequest, actor: str
    ) -> Disposition:
        """Edit a draft disposition, archiving the previous version.

        Only DRAFT dispositions can be edited; an APPROVED disposition is
        final. Each edit bumps the version and appends the superseded text
        to ``history`` so no draft wording is ever lost.
        """
        case = self._cases.get(case_id)
        if case is None:
            raise CaseNotFound(case_id)
        disposition = self._dispositions.get(case_id)
        if disposition is None:
            raise DispositionNotFound(case_id)
        if disposition.status == DispositionStatus.APPROVED:
            raise DispositionAlreadyApproved(case_id)

        now = utcnow()
        disposition.history.append(DispositionVersion(
            version=disposition.version,
            narrative=disposition.narrative,
            edited_by=actor,
            edited_at=now,
            edit_note=payload.edit_note,
        ))
        current = disposition.narrative.model_dump()
        for field in ("executive_summary", "evidence_reviewed", "findings",
                      "recommendation", "next_steps"):
            value = getattr(payload, field)
            if value is not None:
                current[field] = value
        disposition.narrative = DispositionNarrative(**current)
        disposition.version += 1
        disposition.updated_at = now
        self.audit.append(
            actor=actor,
            action=AuditAction.DISPOSITION_DRAFT_EDITED,
            case_id=case_id,
            details={
                "version": disposition.version,
                "edit_note": payload.edit_note,
            },
        )
        return copy.deepcopy(disposition)

    def approve_disposition(
        self, case_id: str, payload: DispositionApproveRequest, actor: str
    ) -> Disposition:
        """Approve a draft disposition. Approval is final: the disposition
        moves to APPROVED and can no longer be edited."""
        case = self._cases.get(case_id)
        if case is None:
            raise CaseNotFound(case_id)
        disposition = self._dispositions.get(case_id)
        if disposition is None:
            raise DispositionNotFound(case_id)
        if disposition.status == DispositionStatus.APPROVED:
            raise DispositionAlreadyApproved(case_id)

        now = utcnow()
        disposition.status = DispositionStatus.APPROVED
        disposition.approved_by = actor
        disposition.approved_at = now
        disposition.updated_at = now
        self.audit.append(
            actor=actor,
            action=AuditAction.DISPOSITION_APPROVED,
            case_id=case_id,
            details={
                "version": disposition.version,
                "recommended_disposition": disposition.recommended_disposition.value,
                "note": payload.note,
            },
        )
        return copy.deepcopy(disposition)

    # -- case workflow (Feature 5; assignments are audit-logged) ----------
    def assign_case(
        self, case_id: str, assigned_to, reason: str, actor: str
    ) -> Case:
        """Assign / reassign / unassign a case and audit-log the change.

        ``assigned_to=None`` unassigns. Closed cases cannot be (re)assigned,
        a blank assignee is rejected, and assigning the current assignee
        again is a conflict rather than audit noise.
        """
        case = self._cases.get(case_id)
        if case is None:
            raise CaseNotFound(case_id)
        if case.status == CaseStatus.CLOSED:
            raise CaseClosed(case_id)
        new_assignee = assigned_to.strip() if isinstance(assigned_to, str) else None
        if assigned_to is not None and not new_assignee:
            raise ValueError("assigned_to must not be blank; use null to unassign")
        if new_assignee == case.assigned_to:
            raise AssignmentUnchanged(case_id)
        old_assignee = case.assigned_to
        case.assigned_to = new_assignee
        case.updated_at = utcnow()
        self.audit.append(
            actor=actor,
            action=(AuditAction.CASE_ASSIGNED if new_assignee
                    else AuditAction.CASE_UNASSIGNED),
            case_id=case_id,
            details={"from": old_assignee, "to": new_assignee,
                     "reason": reason},
        )
        return copy.deepcopy(case)

    def workflow_queue(
        self,
        now=None,
        assigned_to=None,
        unassigned_only: bool = False,
        sla_state=None,
        include_closed: bool = False,
    ) -> list[WorkflowQueueItem]:
        """The investigator work queue, most urgent first (see workflow.py).

        Closed cases are excluded unless ``include_closed`` — the queue is
        work still to do.
        """
        from .workflow import queue_item, sort_queue

        items = []
        for case in self._cases.values():
            if case.status == CaseStatus.CLOSED and not include_closed:
                continue
            if unassigned_only and case.assigned_to is not None:
                continue
            if assigned_to is not None and case.assigned_to != assigned_to:
                continue
            item = queue_item(copy.deepcopy(case), now=now)
            if sla_state is not None and item.sla.state != sla_state:
                continue
            items.append(item)
        return sort_queue(items)

    def workload(self, now=None) -> list[WorkloadEntry]:
        """Open-case load per investigator, unassigned bucket included.

        Ordered with the unassigned bucket first (work nobody owns is the
        most urgent), then most breached, then heaviest load.
        """
        from .workflow import sla_info

        buckets: dict = {}
        for case in self._cases.values():
            if case.status == CaseStatus.CLOSED:
                continue
            entry = buckets.setdefault(case.assigned_to, {
                "assigned_to": case.assigned_to, "total_open": 0, "open": 0,
                "in_review": 0, "escalated": 0, "breached": 0,
                "due_soon": 0, "critical": 0,
            })
            entry["total_open"] += 1
            entry[{CaseStatus.OPEN: "open",
                   CaseStatus.IN_REVIEW: "in_review",
                   CaseStatus.ESCALATED: "escalated"}[case.status]] += 1
            state = sla_info(case, now=now).state
            if state == SlaState.BREACHED:
                entry["breached"] += 1
            elif state == SlaState.DUE_SOON:
                entry["due_soon"] += 1
            if case.risk_level == RiskLevel.CRITICAL:
                entry["critical"] += 1
        entries = [WorkloadEntry(**b) for b in buckets.values()]
        return sorted(
            entries,
            key=lambda e: (e.assigned_to is not None, -e.breached,
                           -e.total_open, e.assigned_to or ""),
        )

    def search_cases(
        self,
        query: str,
        status=None,
        risk_level=None,
        alert_type=None,
        assigned_to=None,
        unassigned_only: bool = False,
    ) -> list[SearchHit]:
        """Ranked search across cases and their evidence (see workflow.py)."""
        from .workflow import search_case, sort_hits

        hits = []
        for case in self._cases.values():
            if status is not None and case.status != status:
                continue
            if risk_level is not None and case.risk_level != risk_level:
                continue
            if alert_type is not None and case.alert_type != alert_type:
                continue
            if unassigned_only and case.assigned_to is not None:
                continue
            if assigned_to is not None and case.assigned_to != assigned_to:
                continue
            hit = search_case(
                copy.deepcopy(case),
                self._documents.get(case.id, []),
                query,
            )
            if hit is not None:
                hits.append(hit)
        return sort_hits(hits)
