"""Feature 1 tests: case CRUD, status transitions, append-only audit log."""

from case_portal.models import AuditAction
from case_portal.store import AuditLog

NEW_CASE = {
    "title": "Unexplained third-party deposits",
    "subject": "Jordan Ellis (fictional)",
    "subject_account": "ACCT-FIC-01111",
    "alert_type": "OTHER",
    "risk_level": "MEDIUM",
    "description": "Deposits from unrelated third parties with no stated purpose.",
}


# ---------------------------------------------------------------- cases CRUD
def test_list_returns_seed_cases(client):
    resp = client.get("/cases")
    assert resp.status_code == 200
    cases = resp.json()
    assert len(cases) == 6
    assert {c["id"] for c in cases} == {
        "CASE-1001", "CASE-1002", "CASE-1003", "CASE-1004", "CASE-1005", "CASE-1006",
    }


def test_list_filter_by_status(client):
    cases = client.get("/cases", params={"status": "OPEN"}).json()
    assert {c["id"] for c in cases} == {"CASE-1001", "CASE-1005"}
    assert all(c["status"] == "OPEN" for c in cases)


def test_list_filter_by_risk_level(client):
    cases = client.get("/cases", params={"risk_level": "HIGH"}).json()
    assert {c["id"] for c in cases} == {"CASE-1001", "CASE-1004"}


def test_get_case_includes_transactions_and_notes(client):
    case = client.get("/cases/CASE-1001").json()
    assert case["subject"].startswith("Marcus Delaney")
    assert len(case["transactions"]) == 3
    assert len(case["evidence_notes"]) == 1


def test_get_missing_case_404(client):
    assert client.get("/cases/CASE-9999").status_code == 404


def test_create_case(client):
    resp = client.post("/cases", json=NEW_CASE)
    assert resp.status_code == 201
    case = resp.json()
    assert case["id"] == "CASE-1007"
    assert case["status"] == "OPEN"
    assert len(client.get("/cases").json()) == 7


def test_create_case_rejects_bad_alert_type(client):
    bad = dict(NEW_CASE, alert_type="NOT_A_TYPE")
    assert client.post("/cases", json=bad).status_code == 422


# ------------------------------------------------------- status transitions
def test_valid_status_transition(client):
    resp = client.patch("/cases/CASE-1001/status", json={"status": "IN_REVIEW"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "IN_REVIEW"


def test_closed_case_is_terminal(client):
    resp = client.patch("/cases/CASE-1006/status", json={"status": "OPEN"})
    assert resp.status_code == 409


def test_same_status_transition_rejected(client):
    resp = client.patch("/cases/CASE-1001/status", json={"status": "OPEN"})
    assert resp.status_code == 409


def test_status_change_on_missing_case_404(client):
    resp = client.patch("/cases/CASE-9999/status", json={"status": "CLOSED"})
    assert resp.status_code == 404


# --------------------------------------------------------------------- notes
def test_add_note(client):
    resp = client.post(
        "/cases/CASE-1005/notes",
        json={"author": "investigator.demo", "text": "Requested source-of-funds documents."},
    )
    assert resp.status_code == 201
    notes = resp.json()["evidence_notes"]
    assert len(notes) == 1
    assert notes[0]["text"].startswith("Requested source-of-funds")


def test_add_note_missing_case_404(client):
    resp = client.post("/cases/CASE-9999/notes", json={"author": "a", "text": "b"})
    assert resp.status_code == 404


# ---------------------------------------------------------------- audit trail
def test_seed_cases_write_created_entries(client):
    trail = client.get("/audit").json()
    created = [e for e in trail if e["action"] == "CASE_CREATED"]
    assert len(created) == 6
    assert {e["case_id"] for e in created} == {
        "CASE-1001", "CASE-1002", "CASE-1003", "CASE-1004", "CASE-1005", "CASE-1006",
    }


def test_viewing_a_case_is_audited(client):
    client.get("/cases/CASE-1002", headers={"X-Actor": "investigator.demo"})
    trail = client.get("/cases/CASE-1002/audit").json()
    viewed = [e for e in trail if e["action"] == "CASE_VIEWED"]
    assert len(viewed) == 1
    assert viewed[0]["actor"] == "investigator.demo"


def test_status_change_is_audited_with_from_and_to(client):
    client.patch("/cases/CASE-1001/status", json={"status": "ESCALATED"})
    trail = client.get("/cases/CASE-1001/audit").json()
    changes = [e for e in trail if e["action"] == "CASE_STATUS_CHANGED"]
    assert len(changes) == 1
    assert changes[0]["details"] == {"from": "OPEN", "to": "ESCALATED"}


def test_note_added_is_audited(client):
    client.post("/cases/CASE-1001/notes", json={"author": "inv", "text": "Called the branch."})
    actions = [e["action"] for e in client.get("/cases/CASE-1001/audit").json()]
    assert "CASE_NOTE_ADDED" in actions


def test_case_audit_trail_only_contains_that_case(client):
    client.get("/cases/CASE-1003")
    trail = client.get("/cases/CASE-1003/audit").json()
    assert trail
    assert all(e["case_id"] == "CASE-1003" for e in trail)


def test_audit_ids_are_sequential_and_trail_only_grows(client):
    before = client.get("/audit").json()
    client.post("/cases", json=NEW_CASE)
    client.get("/cases/CASE-1001")
    after = client.get("/audit").json()
    assert len(after) == len(before) + 2
    assert [e["id"] for e in after] == list(range(1, len(after) + 1))
    # earlier entries are untouched by later activity
    assert after[: len(before)] == before


def test_audit_entries_cannot_be_modified_or_deleted_via_api(client):
    assert client.delete("/audit").status_code == 405
    # /audit/{id} matches no route at all (404) — either way there is no
    # update or delete path for an audit entry.
    assert client.delete("/audit/1").status_code in (404, 405)
    assert client.put("/audit/1", json={}).status_code in (404, 405)
    assert client.patch("/cases/CASE-1001/audit", json={}).status_code == 405
    assert client.delete("/cases/CASE-1001").status_code == 405


def test_audit_log_returns_copies_not_live_entries():
    log = AuditLog()
    entry = log.append(actor="a", action=AuditAction.CASE_CREATED, case_id="CASE-1",
                       details={"k": "original"})
    entry.details["k"] = "tampered"
    stored = log.all()[0]
    assert stored.details["k"] == "original"


def test_audit_log_has_no_update_or_delete_operations():
    log = AuditLog()
    for forbidden in ("update", "delete", "remove", "edit", "clear", "pop"):
        assert not hasattr(log, forbidden)
