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

from fastapi import FastAPI, Header, HTTPException

from .models import (AuditEntry, Case, CaseCreate, CaseDocumentOut, CaseStatus,
                     CaseSummary, CopilotAnswer, CopilotAskRequest, NoteCreate,
                     RiskLevel, StatusUpdate)
from .store import CaseNotFound, CaseStore, InvalidTransition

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
    @app.get("/cases/{case_id}/documents", response_model=list[CaseDocumentOut])
    def case_documents(case_id: str) -> list[CaseDocumentOut]:
        docs = store.case_documents(case_id)
        if docs is None:
            raise HTTPException(status_code=404, detail="Case not found")
        return [
            CaseDocumentOut(
                id=d.id, case_id=d.case_id, title=d.title, source=d.source,
                date=d.date, body=d.body,
            )
            for d in docs
        ]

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

    return app


app = create_app(seed=os.environ.get("CASE_PORTAL_NO_SEED") != "1")
