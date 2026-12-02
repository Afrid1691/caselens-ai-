"""Feature 2 tests: Investigator Copilot v1 — summary, red flags, RAG ask."""

from case_portal.copilot import build_summary, red_flag_checklist
from case_portal.documents import DocumentIndex, documents_for_case
from case_portal.store import CaseStore


# ------------------------------------------------------------------- documents
def test_documents_for_seed_case(client):
    docs = client.get("/cases/CASE-1001/documents").json()
    assert len(docs) == 2
    assert {d["id"] for d in docs} == {"DOC-1001-A", "DOC-1001-B"}
    assert all(d["case_id"] == "CASE-1001" for d in docs)


def test_documents_empty_for_case_without_canned_docs(client):
    client.post("/cases", json={
        "title": "New case", "subject": "Test (fictional)",
        "subject_account": "ACCT-FIC-09999", "alert_type": "OTHER",
        "risk_level": "LOW",
    })
    assert client.get("/cases/CASE-1007/documents").json() == []


def test_documents_missing_case_404(client):
    assert client.get("/cases/CASE-9999/documents").status_code == 404


def test_retriever_ranks_relevant_chunk_first():
    index = DocumentIndex.for_case("CASE-1001")
    hits = index.retrieve("cash deposits below the reporting threshold")
    assert hits
    assert hits[0].chunk.document_id in ("DOC-1001-A", "DOC-1001-B")
    assert hits[0].score > 0


def test_retriever_returns_nothing_for_unrelated_query():
    index = DocumentIndex.for_case("CASE-1001")
    assert index.retrieve("zebra quantum knitting") == []


# --------------------------------------------------------------------- summary
def test_summary_for_structuring_case(client):
    summary = client.get("/cases/CASE-1001/copilot/summary").json()
    assert summary["case_id"] == "CASE-1001"
    assert summary["mode"] == "demo"
    assert "Marcus Delaney" in summary["overview"]
    assert any("in $29,100.00" in f for f in summary["key_facts"])
    assert len(summary["timeline"]) == 4  # 3 transactions + 1 note
    flags = {f["id"] for f in summary["red_flags"]}
    assert "RF-STRUCTURING-CLUSTER" in flags
    assert "RF-STRUCTURING-BRANCHES" in flags
    top = summary["red_flags"][0]
    assert top["severity"] == "HIGH"
    assert top["citations"], "red flags must carry citations"
    assert all(c["ref"].startswith("TXN-") for c in top["citations"])
    assert summary["citations"], "summary must carry citations"


def test_summary_for_closed_low_risk_case_has_no_high_flags(client):
    summary = client.get("/cases/CASE-1006/copilot/summary").json()
    assert summary["case_id"] == "CASE-1006"
    assert all(f["severity"] != "HIGH" for f in summary["red_flags"])


def test_summary_for_sanctions_case_flags_unconfirmed_match(client):
    summary = client.get("/cases/CASE-1003/copilot/summary").json()
    flags = {f["id"] for f in summary["red_flags"]}
    assert "RF-SANCTIONS-FUZZY-MATCH" in flags


def test_summary_for_unassigned_case_flags_it(client):
    summary = client.get("/cases/CASE-1005/copilot/summary").json()
    flags = {f["id"] for f in summary["red_flags"]}
    assert "RF-RAPID-PASSTHROUGH" in flags
    assert "RF-UNASSIGNED" in flags
    assert "RF-NO-NOTES" in flags


def test_red_flag_checklist_is_sorted_high_first():
    store = CaseStore(seed=True)
    case = store.get_case("CASE-1001")
    flags = red_flag_checklist(case)
    severities = [f.severity for f in flags]
    assert severities == sorted(severities, key=lambda s: {"HIGH": 0, "MEDIUM": 1, "LOW": 2}[s])


def test_summary_missing_case_404(client):
    assert client.get("/cases/CASE-9999/copilot/summary").status_code == 404


# ------------------------------------------------------------------------- ask
def test_ask_returns_cited_answer_from_documents(client):
    resp = client.post("/cases/CASE-1001/copilot/ask",
                       json={"question": "Why were the cash deposits flagged?"})
    assert resp.status_code == 200
    answer = resp.json()
    assert answer["mode"] == "demo"
    assert answer["citations"], "ask answers must carry citations"
    assert all(c["source"] == "document" for c in answer["citations"])
    assert any(c["ref"].startswith("DOC-1001-") for c in answer["citations"])
    assert "9,900" in answer["answer"] or "$9,900" in answer["answer"]


def test_ask_falls_back_to_case_record(client):
    # A case with no canned documents: the copilot answers from the case
    # record itself (transactions / notes) instead of the document corpus.
    resp = client.post("/cases", json={
        "title": "Odd ledger entries", "subject": "Test (fictional)",
        "subject_account": "ACCT-FIC-09999", "alert_type": "OTHER",
        "risk_level": "LOW",
        "transactions": [{
            "id": "TXN-9991", "date": "2026-11-20", "amount": 42.00,
            "direction": "CREDIT", "counterparty": "Purple Ledger Ltd",
            "note": "Unusual purple ledger entry, no matching invoice",
        }],
    })
    assert resp.status_code == 201
    case_id = resp.json()["id"]
    resp = client.post(f"/cases/{case_id}/copilot/ask",
                       json={"question": "What is the purple ledger entry about?"})
    answer = resp.json()
    assert answer["citations"]
    assert any(c["ref"] == "TXN-9991" for c in answer["citations"])
    assert any(c["source"] == "transaction" for c in answer["citations"])


def test_ask_with_no_matching_evidence_says_so(client):
    resp = client.post("/cases/CASE-1002/copilot/ask",
                       json={"question": "What is the weather on Mars?"})
    answer = resp.json()
    assert answer["citations"] == []
    assert "no information" in answer["answer"]


def test_ask_empty_question_rejected(client):
    resp = client.post("/cases/CASE-1001/copilot/ask", json={"question": "   "})
    assert resp.status_code == 422


def test_ask_missing_case_404(client):
    resp = client.post("/cases/CASE-9999/copilot/ask",
                       json={"question": "What happened?"})
    assert resp.status_code == 404


# ------------------------------------------------------------ audit trail (F2)
def test_copilot_summary_generation_is_audited(client):
    client.get("/cases/CASE-1001/copilot/summary", headers={"X-Actor": "inv.demo"})
    trail = client.get("/cases/CASE-1001/audit").json()
    generated = [e for e in trail if e["action"] == "COPILOT_SUMMARY_GENERATED"]
    assert len(generated) == 1
    assert generated[0]["actor"] == "inv.demo"
    assert generated[0]["details"]["red_flag_count"] >= 2


def test_copilot_question_is_audited_with_question_text(client):
    client.post("/cases/CASE-1001/copilot/ask",
                json={"question": "Why were the cash deposits flagged?"})
    trail = client.get("/cases/CASE-1001/audit").json()
    asked = [e for e in trail if e["action"] == "COPILOT_QUESTION_ASKED"]
    assert len(asked) == 1
    assert asked[0]["details"]["question"] == "Why were the cash deposits flagged?"
    assert asked[0]["details"]["citation_count"] >= 1


def test_copilot_use_does_not_mutate_earlier_audit_entries(client):
    before = client.get("/audit").json()
    client.get("/cases/CASE-1001/copilot/summary")
    client.post("/cases/CASE-1001/copilot/ask", json={"question": "What happened?"})
    after = client.get("/audit").json()
    assert len(after) == len(before) + 2
    assert after[: len(before)] == before


def test_summary_builder_runs_directly_on_store_case():
    store = CaseStore(seed=True)
    case = store.get_case("CASE-1002")
    summary = build_summary(case)
    assert summary.case_id == "CASE-1002"
    assert any(f.id == "RF-NEW-BENEFICIARY-WIRE" for f in summary.red_flags)
    assert documents_for_case("CASE-1002")
