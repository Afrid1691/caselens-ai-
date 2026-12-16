"""Feature 4 — document ingestion: upload / parse / chunk / index.

Uploaded documents must behave exactly like the canned seed documents:
chunked with stable citation ids, retrievable by the copilot, cited in
summaries and disposition drafts, and every upload audit-logged.
"""

import pytest

from case_portal.ingestion import (MAX_CHUNK_CHARS, IngestionError, chunk_text,
                                   parse_document)

CASE = "CASE-1002"  # unusual-wire case; one canned document on file


def upload(client, case_id=CASE, filename="wire-memo.txt", body=None, **form):
    if body is None:
        body = (
            "The beneficiary confirmed the wire was a property deposit for a "
            "relative.\n\n"
            "A signed purchase agreement was provided and the deposit amount "
            "matches the wire exactly."
        )
    return client.post(
        f"/cases/{case_id}/documents/upload",
        files={"file": (filename, body.encode(), "text/plain")},
        data=form,
    )


# -- parsing ---------------------------------------------------------------
def test_parse_txt_normalizes_whitespace():
    text = parse_document("memo.txt", b"First  line.\r\n\r\n\r\nSecond line.  ")
    assert text == "First line.\n\nSecond line."


def test_parse_markdown_strips_markup():
    text = parse_document("notes.md", b"# Heading\n\nThe **wire** was [explained](http://x).")
    assert "Heading" in text and "**" not in text and "explained" in text


def test_parse_csv_labels_cells_with_headers():
    text = parse_document("txns.csv", b"date,amount\n2026-11-08,24500\n")
    assert "date: 2026-11-08" in text and "amount: 24500" in text


def test_parse_json_flattens_values():
    text = parse_document("report.json", b'{"match": {"score": 0.87}, "status": "unconfirmed"}')
    assert "score: 0.87" in text and "status: unconfirmed" in text


@pytest.mark.parametrize("filename,raw", [
    ("scan.pdf", b"%PDF-1.4 binary"),
    ("empty.txt", b""),
    ("blank.txt", b"   \n\n  "),
    ("bad.json", b"{not json"),
    ("binary.txt", b"\xff\xfe\x00\x01"),
])
def test_parse_rejects_unusable_uploads(filename, raw):
    with pytest.raises(IngestionError):
        parse_document(filename, raw)


def test_parse_rejects_oversized_upload():
    with pytest.raises(IngestionError):
        parse_document("big.txt", b"x" * 1_000_001)


# -- chunking ---------------------------------------------------------------
def test_chunk_text_keeps_paragraphs_whole():
    assert chunk_text("One paragraph.\n\nSecond paragraph.") == [
        "One paragraph.", "Second paragraph.",
    ]


def test_chunk_text_windows_long_paragraphs_with_overlap():
    paragraph = " ".join(f"word{i}" for i in range(400))
    chunks = chunk_text(paragraph)
    assert len(chunks) > 1
    assert all(len(c) <= MAX_CHUNK_CHARS for c in chunks)
    # Overlap: the end of one window repeats at the start of the next.
    assert chunks[0].split()[-1] in chunks[1].split()
    # Nothing is lost: every word appears in some chunk.
    seen = set()
    for chunk in chunks:
        seen.update(chunk.split())
    assert seen == {f"word{i}" for i in range(400)}


# -- upload endpoint ---------------------------------------------------------
def test_upload_attaches_document_with_chunks(client):
    response = upload(client, title="Wire explanation memo")
    assert response.status_code == 201
    doc = response.json()
    assert doc["id"] == "DOC-UPL-0001"
    assert doc["origin"] == "upload"
    assert doc["title"] == "Wire explanation memo"
    assert doc["chunk_count"] == 2

    docs = client.get(f"/cases/{CASE}/documents").json()
    assert {d["id"] for d in docs} == {"DOC-1002-A", "DOC-UPL-0001"}

    chunks = client.get(f"/cases/{CASE}/documents/DOC-UPL-0001/chunks").json()
    assert [c["chunk_id"] for c in chunks] == ["DOC-UPL-0001#1", "DOC-UPL-0001#2"]
    assert "purchase agreement" in chunks[1]["text"]


def test_upload_to_missing_case_is_404(client):
    assert upload(client, case_id="CASE-9999").status_code == 404


def test_upload_unsupported_type_is_422(client):
    assert upload(client, filename="scan.pdf").status_code == 422


def test_duplicate_upload_is_409(client):
    assert upload(client).status_code == 201
    assert upload(client).status_code == 409


def test_chunks_for_unknown_document_is_404(client):
    assert client.get(f"/cases/{CASE}/documents/DOC-NOPE/chunks").status_code == 404


# -- copilot + disposition see uploaded evidence -----------------------------
def test_copilot_answers_from_uploaded_document_with_citation(client):
    upload(client)
    answer = client.post(
        f"/cases/{CASE}/copilot/ask",
        json={"question": "Was a purchase agreement provided for the deposit?"},
    ).json()
    refs = [c["ref"] for c in answer["citations"]]
    assert "DOC-UPL-0001#2" in refs


def test_summary_counts_and_cites_uploaded_document(client):
    upload(client)
    summary = client.get(f"/cases/{CASE}/copilot/summary").json()
    assert "Case documents: 2" in summary["key_facts"]
    refs = [c["ref"] for c in summary["citations"]]
    assert "DOC-UPL-0001#1" in refs and "DOC-1002-A#1" in refs


def test_disposition_draft_cites_uploaded_document(client):
    upload(client)
    draft = client.post(f"/cases/{CASE}/disposition/draft").json()
    refs = [c["ref"] for c in draft["citations"]]
    assert any(ref.startswith("DOC-UPL-0001#") for ref in refs)
    assert "DOC-UPL-0001" in draft["narrative"]["evidence_reviewed"]


# -- audit trail ---------------------------------------------------------------
def test_upload_is_audit_logged(client):
    upload(client)
    entries = client.get(f"/cases/{CASE}/audit").json()
    uploads = [e for e in entries if e["action"] == "DOCUMENT_UPLOADED"]
    assert len(uploads) == 1
    assert uploads[0]["details"]["document_id"] == "DOC-UPL-0001"
    assert uploads[0]["details"]["chunk_count"] == 2
    assert uploads[0]["details"]["filename"] == "wire-memo.txt"
