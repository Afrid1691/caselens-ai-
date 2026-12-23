"""Feature 5 — case workflow: assignments, SLA/escalation flags, search.

Seed cases were created 2026-11-01..18, so SLA unit tests pin ``now`` to a
fixed date instead of depending on when the suite runs. API tests that use
the real clock only assert facts that stay true as the seeds age (every
open seed case is eventually breached; a freshly created case is not).
"""

from datetime import datetime, timezone

from case_portal.models import SlaState
from case_portal.store import CaseStore
from case_portal.workflow import escalation_flags, sla_info

NOW = datetime(2026, 11, 19, 9, 0, tzinfo=timezone.utc)


def queue_by_id(store, **kwargs):
    return {i.case.id: i for i in store.workflow_queue(now=NOW, **kwargs)}


# -- SLA policy --------------------------------------------------------------
def test_sla_window_depends_on_risk():
    store = CaseStore(seed=True)
    items = queue_by_id(store)
    assert items["CASE-1003"].sla.window_hours == 24    # CRITICAL
    assert items["CASE-1001"].sla.window_hours == 72    # HIGH
    assert items["CASE-1005"].sla.window_hours == 168   # MEDIUM
    closed = queue_by_id(store, include_closed=True)["CASE-1006"]
    assert closed.sla.window_hours == 336               # LOW


def test_sla_states_breached_on_track_and_closed_met():
    store = CaseStore(seed=True)
    items = queue_by_id(store, include_closed=True)
    # Created 2026-11-06, CRITICAL: due 2026-11-07, long past at NOW.
    assert items["CASE-1003"].sla.state == SlaState.BREACHED
    assert items["CASE-1003"].sla.hours_remaining < 0
    # Created 2026-11-18, MEDIUM: due 2026-11-25, comfortably on track.
    assert items["CASE-1005"].sla.state == SlaState.ON_TRACK
    assert items["CASE-1005"].sla.hours_remaining > 0
    # Closed 2026-11-04 inside its 14-day window.
    assert items["CASE-1006"].sla.state == SlaState.CLOSED
    assert items["CASE-1006"].sla.met is True
    assert items["CASE-1006"].sla.hours_remaining is None


def test_sla_due_soon_in_last_quarter_of_window():
    store = CaseStore(seed=True)
    case = store.get_case("CASE-1005")  # MEDIUM, due 2026-11-25 16:00
    just_before = datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc)
    assert sla_info(case, now=just_before).state == SlaState.DUE_SOON
    assert "SLA_DUE_SOON" in escalation_flags(
        case, sla_info(case, now=just_before), now=just_before)


def test_escalation_flags():
    store = CaseStore(seed=True)
    items = queue_by_id(store, include_closed=True)
    assert items["CASE-1003"].flags == [
        "SLA_BREACHED", "CRITICAL_RISK", "ESCALATED", "STALE_NO_UPDATE"]
    assert items["CASE-1005"].flags == ["UNASSIGNED", "NO_EVIDENCE_NOTES"]
    assert items["CASE-1006"].flags == []  # closed: nothing to escalate


def test_queue_order_most_urgent_first_and_closed_excluded():
    store = CaseStore(seed=True)
    queue = store.workflow_queue(now=NOW)
    # Breached band by risk then deadline, then the on-track case.
    assert [i.case.id for i in queue] == [
        "CASE-1003", "CASE-1001", "CASE-1004", "CASE-1002", "CASE-1005"]
    with_closed = store.workflow_queue(now=NOW, include_closed=True)
    assert with_closed[-1].case.id == "CASE-1006"


def test_queue_filters():
    store = CaseStore(seed=True)
    assert [i.case.id for i in store.workflow_queue(now=NOW, unassigned_only=True)] \
        == ["CASE-1005"]
    breached = store.workflow_queue(now=NOW, sla_state=SlaState.BREACHED)
    assert {i.case.id for i in breached} == {
        "CASE-1001", "CASE-1002", "CASE-1003", "CASE-1004"}
    mine = store.workflow_queue(now=NOW, assigned_to="investigator.demo")
    assert len(mine) == 4


# -- assignments (API + audit) ------------------------------------------------
def test_assign_reassign_unassign_are_audit_logged(client):
    resp = client.patch("/cases/CASE-1005/assignment",
                        json={"assigned_to": "analyst.two",
                              "reason": "rapid-movement queue"})
    assert resp.status_code == 200
    assert resp.json()["assigned_to"] == "analyst.two"

    resp = client.patch("/cases/CASE-1005/assignment",
                        json={"assigned_to": "analyst.three"})
    assert resp.json()["assigned_to"] == "analyst.three"

    resp = client.patch("/cases/CASE-1005/assignment",
                        json={"assigned_to": None, "reason": "on leave"})
    assert resp.status_code == 200
    assert resp.json()["assigned_to"] is None

    audit = client.get("/cases/CASE-1005/audit").json()
    actions = [(e["action"], e["details"]) for e in audit
               if e["action"].startswith("CASE_")]
    assert actions[-3:] == [
        ("CASE_ASSIGNED", {"from": None, "to": "analyst.two",
                           "reason": "rapid-movement queue"}),
        ("CASE_ASSIGNED", {"from": "analyst.two", "to": "analyst.three",
                           "reason": ""}),
        ("CASE_UNASSIGNED", {"from": "analyst.three", "to": None,
                             "reason": "on leave"}),
    ]


def test_assignment_rejections(client):
    # Same assignee again: conflict, not audit noise.
    assert client.patch("/cases/CASE-1001/assignment",
                        json={"assigned_to": "investigator.demo"}).status_code == 409
    # Already unassigned.
    assert client.patch("/cases/CASE-1005/assignment",
                        json={"assigned_to": None}).status_code == 409
    # Blank assignee is not an unassign.
    assert client.patch("/cases/CASE-1005/assignment",
                        json={"assigned_to": "  "}).status_code == 422
    # Missing field must not silently unassign.
    assert client.patch("/cases/CASE-1001/assignment",
                        json={"reason": "oops"}).status_code == 422
    # Closed cases cannot be assigned; unknown cases 404.
    assert client.patch("/cases/CASE-1006/assignment",
                        json={"assigned_to": "analyst.two"}).status_code == 409
    assert client.patch("/cases/CASE-9999/assignment",
                        json={"assigned_to": "analyst.two"}).status_code == 404


def test_assignment_moves_case_between_queue_filters(client):
    assert client.get("/workflow/queue",
                      params={"unassigned_only": True}).json()[0]["case"]["id"] \
        == "CASE-1005"
    client.patch("/cases/CASE-1005/assignment",
                 json={"assigned_to": "analyst.two"})
    assert client.get("/workflow/queue",
                      params={"unassigned_only": True}).json() == []
    mine = client.get("/workflow/queue",
                      params={"assigned_to": "analyst.two"}).json()
    assert [i["case"]["id"] for i in mine] == ["CASE-1005"]
    assert "UNASSIGNED" not in mine[0]["flags"]


# -- workload ------------------------------------------------------------------
def test_workload_unassigned_bucket_first(client):
    entries = client.get("/workflow/workload").json()
    assert entries[0]["assigned_to"] is None
    assert entries[0]["total_open"] == 1          # CASE-1005
    demo = next(e for e in entries if e["assigned_to"] == "investigator.demo")
    assert demo["total_open"] == 4                # closed CASE-1006 excluded
    assert demo["escalated"] == 1
    assert demo["critical"] == 1
    # Seed cases are from Nov 2026: every open one is breached by now.
    assert demo["breached"] == 4
    assert entries[0]["breached"] == 1


def test_fresh_case_is_on_track_in_queue(client):
    created = client.post("/cases", json={
        "title": "Fresh alert", "subject": "Test Subject (fictional)",
        "subject_account": "ACCT-FIC-00001", "alert_type": "OTHER",
        "risk_level": "LOW",
    }).json()
    queue = client.get("/workflow/queue").json()
    item = next(i for i in queue if i["case"]["id"] == created["id"])
    assert item["sla"]["state"] == "ON_TRACK"
    assert item["flags"] == ["UNASSIGNED", "NO_EVIDENCE_NOTES"]
    # Breached seeds all rank ahead of the fresh on-track case.
    assert queue[-1]["case"]["id"] == created["id"]


# -- search ----------------------------------------------------------------------
def test_search_ranks_best_match_first(client):
    hits = client.get("/cases/search", params={"q": "sanctions"}).json()
    assert hits[0]["case"]["id"] == "CASE-1003"
    assert "title" in hits[0]["matched_fields"]
    assert hits[0]["score"] > 0
    assert hits[0]["snippet"]


def test_search_by_id_and_account(client):
    hits = client.get("/cases/search", params={"q": "CASE-1003"}).json()
    assert hits[0]["case"]["id"] == "CASE-1003"
    assert "id" in hits[0]["matched_fields"]
    hits = client.get("/cases/search", params={"q": "ACCT-FIC-00877"}).json()
    assert hits[0]["case"]["id"] == "CASE-1002"
    assert "subject_account" in hits[0]["matched_fields"]


def test_search_covers_notes_transactions_and_documents(client):
    # "beneficiary" appears in CASE-1002's title, description, transaction.
    hits = client.get("/cases/search", params={"q": "beneficiary"}).json()
    assert hits[0]["case"]["id"] == "CASE-1002"
    assert "transaction" in hits[0]["matched_fields"]
    # The evidence note on CASE-1002 says supporting documents were requested.
    hits = client.get("/cases/search",
                      params={"q": "supporting documents requested"}).json()
    assert hits[0]["case"]["id"] == "CASE-1002"
    assert "evidence_note" in hits[0]["matched_fields"]
    # "teller" only appears in CASE-1001's seed document / transaction note.
    hits = client.get("/cases/search", params={"q": "teller memo"}).json()
    assert hits[0]["case"]["id"] == "CASE-1001"
    assert "document" in hits[0]["matched_fields"]


def test_search_filters_and_empty_results(client):
    hits = client.get("/cases/search",
                      params={"q": "fictional", "status": "CLOSED"}).json()
    assert [h["case"]["id"] for h in hits] == ["CASE-1006"]
    hits = client.get("/cases/search",
                      params={"q": "fictional", "unassigned_only": True}).json()
    assert [h["case"]["id"] for h in hits] == ["CASE-1005"]
    assert client.get("/cases/search", params={"q": "zzzzqq"}).json() == []
    assert client.get("/cases/search", params={"q": "  "}).status_code == 422


def test_search_route_is_not_shadowed_by_case_id(client):
    # /cases/search must reach the search handler, not GET /cases/{id}.
    resp = client.get("/cases/search", params={"q": "wire"})
    assert resp.status_code == 200
    assert resp.json()[0]["case"]["id"] == "CASE-1002"
