"""Document ingestion (Feature 4): upload, parse, chunk, index.

An investigator can attach a document to a case; the portal parses it to
plain text, splits it into overlapping chunks with stable citation ids
(``DOC-UPL-0001#2``), and indexes those chunks alongside the canned demo
documents so the copilot can retrieve and cite them exactly like seed
evidence. Every upload is audit-logged by the store.

Demo mode stays fully offline and dependency-light: supported uploads are
text-shaped formats (``.txt``, ``.md``, ``.csv``, ``.json``) parsed with the
standard library only. Binary formats (PDF/DOCX) are rejected with a clear
error rather than silently mis-parsed — a real deployment would plug a
parser in behind :func:`parse_document` without changing the chunk/index
surface.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re

MAX_UPLOAD_BYTES = 1_000_000  # 1 MB — demo guardrail, keeps the index small
SUPPORTED_EXTENSIONS = frozenset({".txt", ".md", ".csv", ".json"})

# Chunking targets: paragraphs up to this many characters stay whole;
# longer paragraphs are windowed with overlap so a passage split across a
# boundary is still retrievable from either side.
MAX_CHUNK_CHARS = 600
CHUNK_OVERLAP_CHARS = 120


class IngestionError(ValueError):
    """Raised when an upload cannot be parsed into indexable text."""


def parse_document(filename: str, raw: bytes) -> str:
    """Parse an uploaded file into plain text, or raise IngestionError."""
    if not raw:
        raise IngestionError("Uploaded file is empty")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise IngestionError(
            f"Uploaded file is {len(raw)} bytes; the limit is {MAX_UPLOAD_BYTES}"
        )
    extension = _extension(filename)
    if extension not in SUPPORTED_EXTENSIONS:
        raise IngestionError(
            f"Unsupported file type '{extension or filename}'; "
            f"supported types: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise IngestionError("Uploaded file is not valid UTF-8 text") from None

    if extension == ".csv":
        text = _parse_csv(text)
    elif extension == ".json":
        text = _parse_json(text)
    elif extension == ".md":
        text = _strip_markdown(text)

    text = _normalize(text)
    if not text:
        raise IngestionError("No readable text could be extracted from the upload")
    return text


def chunk_text(text: str) -> list[str]:
    """Split text into citation-sized chunks.

    Paragraphs are the natural unit (that is how the canned documents are
    chunked); a paragraph longer than ``MAX_CHUNK_CHARS`` is split into
    overlapping windows at word boundaries so no passage is lost at a cut.
    """
    chunks: list[str] = []
    for paragraph in (p.strip() for p in text.split("\n\n")):
        if not paragraph:
            continue
        if len(paragraph) <= MAX_CHUNK_CHARS:
            chunks.append(paragraph)
        else:
            chunks.extend(_window(paragraph))
    return chunks


def content_hash(raw: bytes) -> str:
    """SHA-256 of the raw upload — used to reject duplicate attachments."""
    return hashlib.sha256(raw).hexdigest()


def _extension(filename: str) -> str:
    name = (filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _window(paragraph: str) -> list[str]:
    words = paragraph.split()
    windows: list[str] = []
    start = 0
    while start < len(words):
        end = start
        length = 0
        while end < len(words) and length + len(words[end]) + 1 <= MAX_CHUNK_CHARS:
            length += len(words[end]) + 1
            end += 1
        if end == start:  # one very long token — take it whole
            end = start + 1
        windows.append(" ".join(words[start:end]))
        if end >= len(words):
            break
        # Step back by roughly the overlap so boundary passages repeat.
        overlap_words = 0
        overlap_len = 0
        while overlap_len < CHUNK_OVERLAP_CHARS and end - overlap_words > start + 1:
            overlap_words += 1
            overlap_len += len(words[end - overlap_words]) + 1
        start = max(start + 1, end - overlap_words)
    return windows


def _parse_csv(text: str) -> str:
    rows = [row for row in csv.reader(io.StringIO(text)) if any(c.strip() for c in row)]
    if not rows:
        raise IngestionError("CSV upload contains no rows")
    header, *data = rows
    lines = []
    for row in data or [header]:
        cells = [
            f"{header[i].strip()}: {cell.strip()}"
            for i, cell in enumerate(row)
            if cell.strip() and i < len(header) and header[i].strip()
        ]
        lines.append("; ".join(cells) if cells else ", ".join(c.strip() for c in row))
    return "\n\n".join(lines)


def _parse_json(text: str) -> str:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IngestionError(f"JSON upload could not be parsed: {exc.msg}") from None
    lines: list[str] = []

    def walk(value, prefix: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{prefix}{key}: " if not isinstance(item, (dict, list)) else f"{prefix}{key}.")
        elif isinstance(value, list):
            for item in value:
                walk(item, prefix)
        elif value is not None and str(value).strip():
            lines.append(f"{prefix}{value}".strip())

    walk(payload, "")
    if not lines:
        raise IngestionError("JSON upload contains no readable values")
    return "\n\n".join(lines)


def _strip_markdown(text: str) -> str:
    text = re.sub(r"```[a-zA-Z0-9_-]*\n?", "", text)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(\*\*|__|\*|_|`)", "", text)
    return text
