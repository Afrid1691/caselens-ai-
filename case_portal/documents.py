"""Case documents for the demo-mode RAG copilot (Features 2 + 4).

The canned documents below are fictional and invented for this portfolio
project. Since Feature 4 an investigator can also upload documents to a
case (see ``ingestion.py``); uploaded documents are parsed, chunked, and
indexed through this same retrieval surface, so the copilot cites seed and
uploaded evidence identically. Demo mode still makes no external calls.

Documents are split into paragraph chunks. Each chunk carries a stable
citation id (``DOC-xxxx-#n``) so every copilot claim can point at the exact
passage it came from.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

STOPWORDS = frozenset(
    """
    a an the and or of to in on at for with by from as is are was were be been
    it its this that these those he she they we you i my his her their our your
    not no do does did have has had will would can could should may might
    """.split()
)


@dataclass(frozen=True)
class CaseDocument:
    """One document attached to a case — canned seed evidence, or an
    investigator upload ingested in Feature 4 (``origin="upload"``)."""

    id: str
    case_id: str
    title: str
    source: str
    date: str  # ISO date
    body: str
    origin: str = "seed"  # "seed" | "upload"
    filename: str = ""
    sha256: str = ""

    def chunks(self) -> list["DocumentChunk"]:
        from .ingestion import chunk_text

        return [
            DocumentChunk(
                document_id=self.id,
                chunk_id=f"{self.id}#{n + 1}",
                title=self.title,
                source=self.source,
                text=text,
            )
            for n, text in enumerate(chunk_text(self.body))
        ]


@dataclass(frozen=True)
class DocumentChunk:
    document_id: str
    chunk_id: str
    title: str
    source: str
    text: str


@dataclass(frozen=True)
class RetrievedChunk:
    chunk: DocumentChunk
    score: float


@dataclass
class DocumentIndex:
    """Token-overlap retriever over the canned documents of one case."""

    chunks: list[DocumentChunk] = field(default_factory=list)

    @classmethod
    def for_case(cls, case_id: str) -> "DocumentIndex":
        return cls.from_documents(documents_for_case(case_id))

    @classmethod
    def from_documents(cls, documents: list[CaseDocument]) -> "DocumentIndex":
        """Index seed + uploaded documents for one case (Feature 4)."""
        chunks: list[DocumentChunk] = []
        for doc in documents:
            chunks.extend(doc.chunks())
        return cls(chunks=chunks)

    def retrieve(self, query: str, top_k: int = 3) -> list[RetrievedChunk]:
        """Rank chunks by shared-token overlap with the query.

        Deterministic and dependency-free: tokenize, drop stopwords, score
        by the fraction of distinct query terms found in the chunk, with a
        small bonus for repeated term hits. Chunks with no overlap score 0
        and are never returned.
        """
        query_terms = _terms(query)
        if not query_terms:
            return []
        scored: list[RetrievedChunk] = []
        for chunk in self.chunks:
            chunk_terms = _terms(chunk.text)
            shared = query_terms & chunk_terms
            if not shared:
                continue
            coverage = len(shared) / len(query_terms)
            density = sum(chunk.text.lower().count(t) for t in shared) / max(
                len(chunk_terms), 1
            )
            scored.append(RetrievedChunk(chunk=chunk, score=round(coverage + density, 4)))
        scored.sort(key=lambda r: (-r.score, r.chunk.chunk_id))
        return scored[:top_k]


def _terms(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return {t for t in tokens if t not in STOPWORDS and len(t) > 1}


def documents_for_case(case_id: str) -> list[CaseDocument]:
    return [d for d in CASE_DOCUMENTS if d.case_id == case_id]


# ---------------------------------------------------------------------------
# Canned documents — all fictional, invented for demonstration.
# ---------------------------------------------------------------------------
CASE_DOCUMENTS: list[CaseDocument] = [
    CaseDocument(
        id="DOC-1001-A",
        case_id="CASE-1001",
        title="Branch teller memo — cash deposits",
        source="Harborview Credit Union (fictional), Branch 12",
        date="2026-11-10",
        body=(
            "On 2026-11-10 the subject made a cash deposit of $9,900 at Branch 19, "
            "twenty minutes after asking for a balance inquiry. The deposit was made "
            "in mixed bills and the subject declined a receipt.\n\n"
            "The same subject made similar cash deposits of $9,800 on 2026-11-02 at "
            "Branch 12 and $9,400 on 2026-11-05 at Branch 07. All three deposits fell "
            "just below the $10,000 reporting threshold and were made at different "
            "branches. No third party was present for any of the deposits."
        ),
    ),
    CaseDocument(
        id="DOC-1001-B",
        case_id="CASE-1001",
        title="Transaction monitoring report excerpt — rule R-114",
        source="Monitoring system (fictional)",
        date="2026-11-10",
        body=(
            "Rule R-114 (sub-threshold cash clustering) fired on account "
            "ACCT-FIC-00412 after six cash deposits between $9,200 and $9,900 were "
            "recorded over nine days. The deposits cluster tightly below the "
            "reporting threshold with no matching business purpose on file.\n\n"
            "Recommendation from the monitoring system: open a structuring review "
            "and request source-of-funds documentation before any further cash "
            "activity is cleared."
        ),
    ),
    CaseDocument(
        id="DOC-1002-A",
        case_id="CASE-1002",
        title="Customer call transcript excerpt — wire explanation",
        source="Contact centre (fictional)",
        date="2026-11-12",
        body=(
            "The customer stated the $24,500 wire sent on 2026-11-08 is a family "
            "property deposit for a relative's home purchase. The beneficiary was "
            "added to the account on the same morning the wire was sent.\n\n"
            "Supporting documents for the property purchase were requested during "
            "the call and have not yet been received. The account's two-year history "
            "before this wire shows only small domestic transfers."
        ),
    ),
    CaseDocument(
        id="DOC-1003-A",
        case_id="CASE-1003",
        title="Sanctions screening report excerpt",
        source="Screening system (fictional)",
        date="2026-11-06",
        body=(
            "Screening produced a fuzzy name match against a sanctions list entry "
            "with a match score of 0.87 on the name alone. The date of birth on the "
            "list entry differs by one digit and the nationality differs from the "
            "subject's record.\n\n"
            "The match is unconfirmed. No funds have been blocked and no account "
            "action has been taken pending enhanced review by a senior reviewer."
        ),
    ),
    CaseDocument(
        id="DOC-1004-A",
        case_id="CASE-1004",
        title="Online banking security incident note",
        source="Fraud operations (fictional)",
        date="2026-11-14",
        body=(
            "41 failed login attempts were recorded from rotating IP addresses, "
            "followed by a successful login. Within minutes the password and the "
            "contact email on the account were changed.\n\n"
            "The device fingerprint on the successful login does not match any prior "
            "session for this customer. Twelve minutes after the contact-email change, "
            "a $3,100 P2P transfer was sent to a newly added payee."
        ),
    ),
    CaseDocument(
        id="DOC-1005-A",
        case_id="CASE-1005",
        title="Funds-flow summary — same-day movement",
        source="Transaction monitoring (fictional)",
        date="2026-11-18",
        body=(
            "Three inbound transfers totalling $58,000 arrived on 2026-11-18 from "
            "Fictional Imports Inc. Within four hours, $57,500 was forwarded to two "
            "different external accounts, leaving a near-zero balance.\n\n"
            "The speed of the onward movement and the near-zero residual balance are "
            "consistent with pass-through activity. Source-of-funds documentation for "
            "the inbound transfers has not been provided."
        ),
    ),
    CaseDocument(
        id="DOC-1006-A",
        case_id="CASE-1006",
        title="Card fraud closure note",
        source="Card operations (fictional)",
        date="2026-11-03",
        body=(
            "A series of $1 authorization attempts was traced to a compromised card "
            "number. The customer confirmed no knowledge of the attempts.\n\n"
            "The card was reissued on 2026-11-03 and the case was closed with no "
            "customer loss."
        ),
    ),
]
