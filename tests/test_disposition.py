"""Tests for Feature 3 — disposition narrative drafting + approve/edit flow."""

import re

from case_portal.models import DispositionRecommendation

CITATION_RE = re.compile(r"\[(TXN-\d+|NOTE-\d+|DOC-\d+-[A-Z]#\d+)\]")


def _draft(client, case_id, actor="investigator.demo"):
    response = client.post(
        f"/cases/{case_id}/disposition/draft", headers={"X-Actor": actor}
    )
    assert response.status_code == 201, response.text
    return response.json()


def _audit_actions(client, case_id):
    response = client.get(f"/cases/{case_id}/audit")
    assert response.status_code == 200
    return [entry["action"] for entry in response.json()]


def test_draft_structuring_case_recommends_sar(client):
    draft = _draft(client, "CASE-1001")
    assert draft["status"] == "DRAFT"
    assert draft["version"] == 1
    assert draft["recommended_disposition"] == "FILE_SAR"
    narrative = draft["narrative"]
    for section in ("executive_summary", "evidence_reviewed", "findings",
                    "recommendation", "next_steps"):
        assert narrative[section], f"empty section: {section}"
    assert "structuring" in narrative["executive_summary"].lower()
    assert "TXN-9001" in narrative["evidence_reviewed"]
    assert "DOC-1001-A#1" in narrative["evidence_reviewed"]
    # Every inline citation in the narrative must exist in the citation list.
    cited_refs = {c["ref"] for c in draft["citations"]}
    for section in narrative.values():
        for ref in CITATION_RE.findall(section):
            assert ref in cited_refs, f"uncited ref {ref} in narrative"
    assert "DISPOSITION_DRAFT_GENERATED" in _audit_actions(client, "CASE-1001")


def test_draft_recommendations_by_case(client):
    expectations = {
        # Unconfirmed sanctions match must be confirmed or cleared first.
        "CASE-1003": "ESCALATE_SENIOR_REVIEW",
        # Wire with supporting documents still outstanding.
        "CASE-1002": "REQUEST_INFORMATION",
        # Same-day pass-through of inbound funds.
        "CASE-1005": "FILE_SAR",
        # Credential stuffing + transfer to a new payee.
        "CASE-1004": "FILE_SAR",
        # Closed card-testing case, no red flags.
        "CASE-1006": "CLOSE_NO_ACTION",
    }
    for case_id, expected in expectations.items():
        draft = _draft(client, case_id)
        assert draft["recommended_disposition"] == expected, case_id


def test_draft_unknown_case_404(client):
    response = client.post("/cases/CASE-9999/disposition/draft")
    assert response.status_code == 404


def test_second_draft_is_rejected(client):
    _draft(client, "CASE-1001")
    response = client.post("/cases/CASE-1001/disposition/draft")
    assert response.status_code == 409


def test_get_disposition_before_and_after_draft(client):
    response = client.get("/cases/CASE-1001/disposition")
    assert response.status_code == 404
    _draft(client, "CASE-1001")
    response = client.get("/cases/CASE-1001/disposition")
    assert response.status_code == 200
    assert response.json()["case_id"] == "CASE-1001"
    assert response.json()["status"] == "DRAFT"


def test_get_disposition_unknown_case_404(client):
    response = client.get("/cases/CASE-9999/disposition")
    assert response.status_code == 404


def test_edit_draft_bumps_version_and_keeps_history(client):
    draft = _draft(client, "CASE-1001")
    original_findings = draft["narrative"]["findings"]
    response = client.patch(
        "/cases/CASE-1001/disposition",
        json={
            "findings": "Edited findings: deposits confirmed as structuring. [TXN-9001]",
            "edit_note": "Tightened wording after branch call",
        },
        headers={"X-Actor": "investigator.demo"},
    )
    assert response.status_code == 200, response.text
    edited = response.json()
    assert edited["version"] == 2
    assert edited["status"] == "DRAFT"
    assert edited["narrative"]["findings"].startswith("Edited findings")
    # Untouched sections survive the partial edit.
    assert edited["narrative"]["executive_summary"] == draft["narrative"]["executive_summary"]
    # The superseded v1 text is archived, not lost.
    assert len(edited["history"]) == 1
    assert edited["history"][0]["version"] == 1
    assert edited["history"][0]["narrative"]["findings"] == original_findings
    assert edited["history"][0]["edit_note"] == "Tightened wording after branch call"
    assert "DISPOSITION_DRAFT_EDITED" in _audit_actions(client, "CASE-1001")


def test_edit_with_no_sections_is_rejected(client):
    _draft(client, "CASE-1001")
    response = client.patch("/cases/CASE-1001/disposition", json={})
    assert response.status_code == 422


def test_edit_without_draft_404(client):
    response = client.patch(
        "/cases/CASE-1001/disposition", json={"findings": "x"}
    )
    assert response.status_code == 404


def test_approve_draft(client):
    _draft(client, "CASE-1001")
    response = client.post(
        "/cases/CASE-1001/disposition/approve",
        json={"note": "Reviewed against the cited documents."},
        headers={"X-Actor": "senior.reviewer"},
    )
    assert response.status_code == 200, response.text
    approved = response.json()
    assert approved["status"] == "APPROVED"
    assert approved["approved_by"] == "senior.reviewer"
    assert approved["approved_at"] is not None
    assert approved["version"] == 1
    assert "DISPOSITION_APPROVED" in _audit_actions(client, "CASE-1001")


def test_approve_twice_is_rejected(client):
    _draft(client, "CASE-1001")
    client.post("/cases/CASE-1001/disposition/approve", json={})
    response = client.post("/cases/CASE-1001/disposition/approve", json={})
    assert response.status_code == 409


def test_edit_after_approval_is_rejected(client):
    _draft(client, "CASE-1001")
    client.post("/cases/CASE-1001/disposition/approve", json={})
    response = client.patch(
        "/cases/CASE-1001/disposition", json={"findings": "too late"}
    )
    assert response.status_code == 409


def test_approve_without_draft_404(client):
    response = client.post("/cases/CASE-1001/disposition/approve", json={})
    assert response.status_code == 404


def test_full_flow_is_audit_logged_in_order(client):
    _draft(client, "CASE-1002", actor="investigator.demo")
    client.patch(
        "/cases/CASE-1002/disposition",
        json={"next_steps": "Call the customer for the property documents."},
        headers={"X-Actor": "investigator.demo"},
    )
    client.post(
        "/cases/CASE-1002/disposition/approve",
        json={},
        headers={"X-Actor": "senior.reviewer"},
    )
    actions = _audit_actions(client, "CASE-1002")
    flow = [a for a in actions if a.startswith("DISPOSITION_")]
    assert flow == [
        "DISPOSITION_DRAFT_GENERATED",
        "DISPOSITION_DRAFT_EDITED",
        "DISPOSITION_APPROVED",
    ]
    # The audit trail is append-only: ids stay strictly increasing.
    response = client.get("/cases/CASE-1002/audit")
    ids = [entry["id"] for entry in response.json()]
    assert ids == sorted(ids) and len(ids) == len(set(ids))


def test_draft_recommendation_enum_values_are_stable():
    assert {r.value for r in DispositionRecommendation} == {
        "FILE_SAR",
        "ESCALATE_SENIOR_REVIEW",
        "REQUEST_INFORMATION",
        "MONITOR",
        "CLOSE_NO_ACTION",
    }
