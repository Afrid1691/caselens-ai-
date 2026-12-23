"""FastAPI app for the Audit-Ready Case Management Portal (Feature 1).

Demo mode: the app starts with synthetic seed cases and runs fully offline —
no API key, no external services. Set CASE_PORTAL_NO_SEED=1 to start with an
empty queue instead.

The actor recorded in the audit trail comes from the X-Actor header
(default "investigator.demo").
"""

from __future__ import annotations

import os
from typing import Optional

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile

from .ingestion import IngestionError
from .models import (AlertType, AssignmentUpdate, AuditEntry, Case, CaseCreate,
                     CaseDocumentOut, CaseStatus, CaseSummary, CopilotAnswer,
                     CopilotAskRequest, Disposition, DispositionApproveRequest,
                     DispositionEditRequest, DocumentChunkOut, NoteCreate,
                     RiskLevel, SearchHit, SlaState, StatusUpdate,
                     WorkloadEntry, WorkflowQueueItem)
from .store import (AssignmentUnchanged, CaseClosed, CaseNotFound, CaseStore,
                    DispositionAlreadyApproved, DispositionExists,
                    DispositionNotFound, DuplicateDocument, InvalidTransition)

DEFAULT_ACTOR = "investigator.demo"


def create_app(seed: bool = True) -> FastAPI:
    store = CaseStore(seed=seed)
    app = FastAPI(
        title="Audit-Ready Case Management Portal",
        description="Compliance-investigation cases with an append-only audit trail. "
                    "All data is synthetic.",
        version="0.1.0",
    )
    app.state.store = store

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/cases", response_model=list[Case])
    def list_cases(
        status: Optional[CaseStatus] = None,
        risk_level: Optional[RiskLevel] = None,
    ) -> list[Case]:
        return store.list_cases(status=status, risk_level=risk_level)

    # -- Case workflow (Feature 5) -----------------------------------------
    # NOTE: /cases/search and /workflow/* are registered before
    # /cases/{case_id} so "search" is never read as a case id.
    @app.get("/cases/search", response_model=list[SearchHit])
    def search_cases(
        q: str,
        status: Optional[CaseStatus] = None,
        risk_level: Optional[RiskLevel] = None,
        alert_type: Optional[AlertType] = None,
        assigned_to: Optional[str] = None,
        unassigned_only: bool = False,
    ) -> list[SearchHit]:
        if not q.strip():
            raise HTTPException(status_code=422, detail="Search query must not be empty")
        return store.search_cases(
            q, status=status, risk_level=risk_level, alert_type=alert_type,
            assigned_to=assigned_to, unassigned_only=unassigned_only,
        )

    @app.get("/workflow/queue", response_model=list[WorkflowQueueItem])
    def workflow_queue(
        assigned_to: Optional[str] = None,
        unassigned_only: bool = False,
        sla_state: Optional[SlaState] = None,
        include_closed: bool = False,
    ) -> list[WorkflowQueueItem]:
        return store.workflow_queue(
            assigned_to=assigned_to, unassigned_only=unassigned_only,
            sla_state=sla_state, include_closed=include_closed,
        )

    @app.get("/workflow/workload", response_model=list[WorkloadEntry])
    def workflow_workload() -> list[WorkloadEntry]:
        return store.workload()

    @app.get("/cases/{case_id}", response_model=Case)
    def get_case(case_id: str, x_actor: str = Header(default=DEFAULT_ACTOR)) -> Case:
        case = store.view_case(case_id, actor=x_actor)
        if case is None:
            raise HTTPException(status_code=404, detail="Case not found")
        return case

    @app.post("/cases", response_model=Case, status_code=201)
    def create_case(payload: CaseCreate, x_actor: str = Header(default=DEFAULT_ACTOR)) -> Case:
        return store.create_case(payload, actor=x_actor)

    @app.patch("/cases/{case_id}/status", response_model=Case)
    def update_status(
        case_id: str,
        payload: StatusUpdate,
        x_actor: str = Header(default=DEFAULT_ACTOR),
    ) -> Case:
        try:
            return store.change_status(case_id, payload.status, actor=x_actor)
        except CaseNotFound:
            raise HTTPException(status_code=404, detail="Case not found")
        except InvalidTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.patch("/cases/{case_id}/assignment", response_model=Case)
    def update_assignment(
        case_id: str,
        payload: AssignmentUpdate,
        x_actor: str = Header(default=DEFAULT_ACTOR),
    ) -> Case:
        if "assigned_to" not in payload.model_fields_set:
            raise HTTPException(
                status_code=422,
                detail="assigned_to must be supplied (null unassigns the case)",
            )
        try:
            return store.assign_case(
                case_id, payload.assigned_to, reason=payload.reason, actor=x_actor
            )
        except CaseNotFound:
            raise HTTPException(status_code=404, detail="Case not found")
        except CaseClosed:
            raise HTTPException(
                status_code=409, detail="Closed cases cannot be assigned"
            )
        except AssignmentUnchanged:
            raise HTTPException(
                status_code=409, detail="Case already has that assignment"
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/cases/{case_id}/notes", response_model=Case, status_code=201)
    def add_note(
        case_id: str,
        payload: NoteCreate,
        x_actor: str = Header(default=DEFAULT_ACTOR),
    ) -> Case:
        try:
            return store.add_note(case_id, payload, actor=x_actor)
        except CaseNotFound:
            raise HTTPException(status_code=404, detail="Case not found")

    @app.get("/cases/{case_id}/audit", response_model=list[AuditEntry])
    def case_audit(case_id: str) -> list[AuditEntry]:
        if store.get_case(case_id) is None:
            raise HTTPException(status_code=404, detail="Case not found")
        return store.audit.for_case(case_id)

    @app.get("/audit", response_model=list[AuditEntry])
    def global_audit() -> list[AuditEntry]:
        return store.audit.all()

    # -- Investigator Copilot (Feature 2) --------------------------------
    def _document_out(d) -> CaseDocumentOut:
        return CaseDocumentOut(
            id=d.id, case_id=d.case_id, title=d.title, source=d.source,
            date=d.date, body=d.body, origin=d.origin, filename=d.filename,
            chunk_count=len(d.chunks()),
        )

    @app.get("/cases/{case_id}/documents", response_model=list[CaseDocumentOut])
    def case_documents(case_id: str) -> list[CaseDocumentOut]:
        docs = store.case_documents(case_id)
        if docs is None:
            raise HTTPException(status_code=404, detail="Case not found")
        return [_document_out(d) for d in docs]

    # -- Document ingestion (Feature 4) -----------------------------------
    @app.post("/cases/{case_id}/documents/upload",
              response_model=CaseDocumentOut, status_code=201)
    async def upload_document(
        case_id: str,
        file: UploadFile = File(...),
        title: str = Form(default=""),
        source: str = Form(default=""),
        x_actor: str = Header(default=DEFAULT_ACTOR),
    ) -> CaseDocumentOut:
        raw = await file.read()
        try:
            document = store.upload_document(
                case_id, file.filename or "upload.txt", raw, actor=x_actor,
                title=title, source=source,
            )
        except CaseNotFound:
            raise HTTPException(status_code=404, detail="Case not found")
        except DuplicateDocument as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except IngestionError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        return _document_out(document)

    @app.get("/cases/{case_id}/documents/{document_id}/chunks",
             response_model=list[DocumentChunkOut])
    def document_chunks(case_id: str, document_id: str) -> list[DocumentChunkOut]:
        docs = store.case_documents(case_id)
        if docs is None:
            raise HTTPException(status_code=404, detail="Case not found")
        for doc in docs:
            if doc.id == document_id:
                return [
                    DocumentChunkOut(
                        document_id=c.document_id, chunk_id=c.chunk_id,
                        title=c.title, source=c.source, text=c.text,
                    )
                    for c in doc.chunks()
                ]
        raise HTTPException(status_code=404, detail="Document not found on this case")

    @app.get("/cases/{case_id}/copilot/summary", response_model=CaseSummary)
    def copilot_summary(
        case_id: str, x_actor: str = Header(default=DEFAULT_ACTOR)
    ) -> CaseSummary:
        summary = store.copilot_summary(case_id, actor=x_actor)
        if summary is None:
            raise HTTPException(status_code=404, detail="Case not found")
        return summary

    @app.post("/cases/{case_id}/copilot/ask", response_model=CopilotAnswer)
    def copilot_ask(
        case_id: str,
        payload: CopilotAskRequest,
        x_actor: str = Header(default=DEFAULT_ACTOR),
    ) -> CopilotAnswer:
        if not payload.question.strip():
            raise HTTPException(status_code=422, detail="Question must not be empty")
        answer = store.copilot_ask(case_id, payload.question, actor=x_actor)
        if answer is None:
            raise HTTPException(status_code=404, detail="Case not found")
        return answer

    # -- Disposition drafting (Feature 3) ---------------------------------
    @app.post("/cases/{case_id}/disposition/draft", response_model=Disposition,
              status_code=201)
    def draft_disposition(
        case_id: str, x_actor: str = Header(default=DEFAULT_ACTOR)
    ) -> Disposition:
        try:
            disposition = store.draft_disposition(case_id, actor=x_actor)
        except DispositionExists:
            raise HTTPException(
                status_code=409,
                detail=f"Case {case_id} already has a disposition; edit it instead",
            )
        if disposition is None:
            raise HTTPException(status_code=404, detail="Case not found")
        return disposition

    @app.get("/cases/{case_id}/disposition", response_model=Disposition)
    def get_disposition(case_id: str) -> Disposition:
        if store.get_case(case_id) is None:
            raise HTTPException(status_code=404, detail="Case not found")
        disposition = store.get_disposition(case_id)
        if disposition is None:
            raise HTTPException(
                status_code=404, detail="No disposition drafted for this case yet"
            )
        return disposition

    @app.patch("/cases/{case_id}/disposition", response_model=Disposition)
    def edit_disposition(
        case_id: str,
        payload: DispositionEditRequest,
        x_actor: str = Header(default=DEFAULT_ACTOR),
    ) -> Disposition:
        sections = (
            payload.executive_summary, payload.evidence_reviewed, payload.findings,
            payload.recommendation, payload.next_steps,
        )
        if all(section is None for section in sections):
            raise HTTPException(
                status_code=422, detail="At least one narrative section must be supplied"
            )
        try:
            return store.edit_disposition(case_id, payload, actor=x_actor)
        except CaseNotFound:
            raise HTTPException(status_code=404, detail="Case not found")
        except DispositionNotFound:
            raise HTTPException(
                status_code=404, detail="No disposition drafted for this case yet"
            )
        except DispositionAlreadyApproved:
            raise HTTPException(
                status_code=409,
                detail="Disposition is approved and can no longer be edited",
            )

    @app.post("/cases/{case_id}/disposition/approve", response_model=Disposition)
    def approve_disposition(
        case_id: str,
        payload: DispositionApproveRequest,
        x_actor: str = Header(default=DEFAULT_ACTOR),
    ) -> Disposition:
        try:
            return store.approve_disposition(case_id, payload, actor=x_actor)
        except CaseNotFound:
            raise HTTPException(status_code=404, detail="Case not found")
        except DispositionNotFound:
            raise HTTPException(
                status_code=404, detail="No disposition drafted for this case yet"
            )
        except DispositionAlreadyApproved:
            raise HTTPException(
                status_code=409, detail="Disposition is already approved"
            )

    return app


app = create_app(seed=os.environ.get("CASE_PORTAL_NO_SEED") != "1")
