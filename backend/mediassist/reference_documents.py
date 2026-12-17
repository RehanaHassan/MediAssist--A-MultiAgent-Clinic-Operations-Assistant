"""Reference Documents and the search index every information answer is drawn from (story 59, ADR 0004).

A Reference Document goes through: extract text (PDF, Markdown or plain text) -> clean ->
chunk with overlap -> embed locally with multilingual-e5-small on the CPU -> store in
ChromaDB with its metadata (document id, title, source URL, source date, chunk index).

Only Reference Documents are ever indexed: `ReferenceDocumentService.upload` is the one
way in. Visit Notes never are (ADR 0004); they are reached only through the
patient-records MCP tools, which check who is asking.

`ReferenceIndex.retrieve(query, k)` returns the best passages with their metadata. The
embedding model is multilingual, so a Roman Urdu question finds English passages.
"""

import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy.orm import Session

from mediassist.activity_log import ActivityLog
from mediassist.appointments import Caller
from mediassist.models import ReferenceDocument
from mediassist.repositories import ReferenceDocumentRepository

EMBEDDING_MODEL = "intfloat/multilingual-e5-small"
COLLECTION = "reference_documents"
CHUNK_WORDS = 160  # e5-small reads at most 512 tokens; 160 words stays well inside that
OVERLAP_WORDS = 40
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
FILE_TYPES = {".pdf": "PDF", ".md": "Markdown", ".markdown": "Markdown", ".txt": "text"}
STARTER_DIR = Path(__file__).parent / "data" / "reference_documents"


class ReferenceDocumentError(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


# --- Text: extract, clean, chunk ------------------------------------------------------


def extract_text(filename: str, data: bytes) -> str:
    """The text of an uploaded file. Refuses other file types and files with no text."""
    suffix = Path(filename).suffix.lower()
    if suffix not in FILE_TYPES:
        raise ReferenceDocumentError("unsupported_file_type", "Upload a PDF, Markdown (.md) or text (.txt) file.")
    if suffix == ".pdf":
        text = _pdf_text(data)
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ReferenceDocumentError("unreadable_file", "The file is not UTF-8 text.") from None
        if suffix in (".md", ".markdown"):
            text = strip_markdown(text)
    text = clean(text)
    if not text:
        raise ReferenceDocumentError("no_text", "The file has no text to index. A scanned PDF needs a text layer.")
    return text


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(BytesIO(data))
        return "\n\n".join(page.extract_text() or "" for page in reader.pages)
    except (PdfReadError, ValueError, OSError):
        raise ReferenceDocumentError("unreadable_file", "The PDF could not be read.") from None


_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def split_front_matter(text: str) -> tuple[dict[str, str], str]:
    """`key: value` lines between leading `---` fences, and the text after them."""
    match = _FRONT_MATTER.match(text)
    if not match:
        return {}, text
    meta = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.strip()
    return meta, text[match.end() :]


def strip_markdown(text: str) -> str:
    """Plain text from Markdown: front matter, heading marks, emphasis, links and images removed."""
    _, text = split_front_matter(text)
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)  # images -> alt text
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)  # links -> link text
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*+]\s+", "- ", text, flags=re.MULTILINE)
    text = re.sub(r"(\*\*|__|`)", "", text)
    return text


def clean(text: str) -> str:
    """Normalise whitespace; keep paragraph breaks."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # words hyphenated across PDF lines
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def chunk(text: str, size: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS) -> list[str]:
    """Windows of `size` words, each starting `size - overlap` words after the last."""
    if not 0 <= overlap < size:
        raise ValueError("overlap must be smaller than size")
    words = text.split()
    if not words:
        return []
    step = size - overlap
    chunks = []
    for start in range(0, len(words), step):
        chunks.append(" ".join(words[start : start + size]))
        if start + size >= len(words):
            break
    return chunks


# --- Embeddings ------------------------------------------------------------------------


class Embedder(Protocol):
    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class E5Embedder:
    """multilingual-e5-small through Sentence Transformers, on the CPU. Loaded on first use,
    so the app starts without it; the first upload or search downloads it once (~470 MB)."""

    def __init__(self, model_name: str = EMBEDDING_MODEL):
        self.model_name = model_name
        self._model: Any = None

    def _encode(self, texts: list[str]) -> list[list[float]]:
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.model_name, device="cpu")
        return self._model.encode(texts, normalize_embeddings=True, convert_to_numpy=True).tolist()

    # e5 models expect these prefixes on what they embed.
    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return self._encode([f"passage: {t}" for t in texts])

    def embed_query(self, text: str) -> list[float]:
        return self._encode([f"query: {text}"])[0]


# --- The index -----------------------------------------------------------------------


@dataclass(frozen=True)
class Passage:
    text: str
    document_id: int
    title: str
    source_url: str
    source_date: date | None
    chunk_index: int
    score: float  # cosine similarity, higher is closer


class ReferenceIndex:
    """The ChromaDB collection of Reference Document chunks. Opened on first use."""

    def __init__(self, path: Path, embedder: Embedder):
        self.path = path
        self.embedder = embedder
        self._client: Any = None
        self._collection: Any = None

    @property
    def collection(self) -> Any:
        if self._collection is None:
            import chromadb
            from chromadb.config import Settings as ChromaSettings

            self.path.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(
                path=str(self.path), settings=ChromaSettings(anonymized_telemetry=False, allow_reset=True)
            )
            self._collection = self._client.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})
        return self._collection

    def index_document(self, document: ReferenceDocument, text: str) -> int:
        """Replace the document's chunks with chunks of `text`. Returns how many."""
        self.remove_document(document.id)
        chunks = chunk(text)
        if not chunks:
            return 0
        meta = {
            "document_id": document.id,
            "title": document.title,
            "source_url": document.source_url,
            "source_date": document.source_date.isoformat() if document.source_date else "",
        }
        self.collection.add(
            ids=[f"{document.id}:{i}" for i in range(len(chunks))],
            documents=chunks,
            embeddings=self.embedder.embed_passages(chunks),
            metadatas=[{**meta, "chunk_index": i} for i in range(len(chunks))],
        )
        return len(chunks)

    def remove_document(self, document_id: int) -> None:
        self.collection.delete(where={"document_id": document_id})

    def chunk_count(self, document_id: int) -> int:
        return len(self.collection.get(where={"document_id": document_id}, include=[])["ids"])

    def chunk_counts(self) -> dict[int, int]:
        counts: dict[int, int] = {}
        for meta in self.collection.get(include=["metadatas"])["metadatas"]:
            counts[meta["document_id"]] = counts.get(meta["document_id"], 0) + 1
        return counts

    def all_text(self) -> list[str]:
        """Every stored chunk (for checks that something is, or is not, in the index)."""
        return list(self.collection.get(include=["documents"])["documents"])

    def retrieve(self, query: str, k: int = 4) -> list[Passage]:
        """The `k` passages closest to `query`, best first."""
        query = query.strip()
        if not query or k < 1:
            return []
        total = self.collection.count()
        if total == 0:
            return []
        found = self.collection.query(
            query_embeddings=[self.embedder.embed_query(query)],
            n_results=min(k, total),
            include=["documents", "metadatas", "distances"],
        )
        return [
            _passage(text, meta, distance)
            for text, meta, distance in zip(found["documents"][0], found["metadatas"][0], found["distances"][0])
        ]

    def close(self) -> None:
        """Release the database files (Windows cannot delete them while open)."""
        if self._client is not None:
            try:
                self._client._system.stop()  # chromadb has no public close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass
            self._client = self._collection = None


def _passage(text: str, meta: Mapping[str, Any], distance: float) -> Passage:
    source_date = meta.get("source_date") or None
    return Passage(
        text=text,
        document_id=int(meta["document_id"]),
        title=str(meta["title"]),
        source_url=str(meta["source_url"]),
        source_date=date.fromisoformat(source_date) if source_date else None,
        chunk_index=int(meta["chunk_index"]),
        score=1.0 - float(distance),
    )


def _log(session: Session, caller: Caller | None, action: str, args: Mapping[str, object]) -> None:
    """One Activity Log entry; no caller means the set-up command (a system action)."""
    ActivityLog(session).record(caller.user_id if caller else None, caller.role if caller else None, action, args)


# --- The service ------------------------------------------------------------------------


@dataclass(frozen=True)
class Upload:
    title: str
    source_url: str
    source_date: date | None
    filename: str
    data: bytes


class ReferenceDocumentService:
    """List, upload and remove Reference Documents (Admin only: the REST layer checks the
    Role). The database row, the stored file and the index chunks change together.
    A `caller` of None is the set-up command loading the starter set."""

    def __init__(self, session: Session, index: ReferenceIndex, files_dir: Path):
        self.session = session
        self.index = index
        self.files_dir = files_dir

    def list(self) -> list[ReferenceDocument]:
        return sorted(ReferenceDocumentRepository(self.session).list(), key=lambda d: d.title.lower())

    def upload(self, caller: Caller | None, upload: Upload) -> tuple[ReferenceDocument, int]:
        """Store and index a new document. Returns it and its chunk count."""
        if len(upload.data) > MAX_UPLOAD_BYTES:
            raise ReferenceDocumentError("file_too_large", "The file is larger than 5 MB.", 413)
        text = extract_text(upload.filename, upload.data)
        document = ReferenceDocumentRepository(self.session).add(
            ReferenceDocument(
                title=upload.title, source_url=upload.source_url, source_date=upload.source_date, file_path=""
            )
        )
        self.session.flush()  # gives the document its id
        path = self.files_dir / f"{document.id}{Path(upload.filename).suffix.lower()}"
        try:
            self.files_dir.mkdir(parents=True, exist_ok=True)
            path.write_bytes(upload.data)
            document.file_path = path.name
            chunks = self.index.index_document(document, text)
            _log(
                self.session, caller, "upload_reference_document",
                {"document_id": document.id, "title": document.title, "chunks": chunks},
            )
            self.session.commit()
        except BaseException:
            self.session.rollback()
            self.index.remove_document(document.id)
            path.unlink(missing_ok=True)
            raise
        return document, chunks

    def remove(self, caller: Caller | None, document_id: int) -> None:
        """Delete the document, its file and every one of its chunks."""
        document = ReferenceDocumentRepository(self.session).get(document_id)
        if document is None:
            raise ReferenceDocumentError("document_not_found", "That Reference Document does not exist.", 404)
        self.index.remove_document(document.id)
        if document.file_path:
            (self.files_dir / document.file_path).unlink(missing_ok=True)
        _log(self.session, caller, "remove_reference_document", {"document_id": document.id, "title": document.title}
        )
        ReferenceDocumentRepository(self.session).delete(document)
        self.session.commit()

    def load_starter_documents(self, caller: Caller | None, directory: Path = STARTER_DIR) -> int:
        """Upload the starter set (Markdown with title/source_url/source_date front matter)
        that is not already there, matched by title. Returns how many were added."""
        existing = {d.title for d in self.list()}
        added = 0
        for path in sorted(directory.glob("*.md")):
            data = path.read_bytes()
            meta, _ = split_front_matter(data.decode("utf-8-sig"))
            title = meta.get("title") or path.stem
            if title in existing:
                continue
            source_date = meta.get("source_date")
            self.upload(
                caller,
                Upload(
                    title=title,
                    source_url=meta.get("source_url", ""),
                    source_date=date.fromisoformat(source_date) if source_date else None,
                    filename=path.name,
                    data=data,
                ),
            )
            added += 1
        return added


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m mediassist.reference_documents`: add the starter Reference Documents."""
    import argparse

    from mediassist.config import get_settings
    from mediassist.db import build_engine, build_session_factory, init_db

    parser = argparse.ArgumentParser(
        prog="python -m mediassist.reference_documents",
        description="Add the starter Reference Documents (clinic FAQ, policies, test preparation, "
        "medicine leaflets) to the search index. Documents already there are kept.",
    )
    parser.parse_args(argv)
    settings = get_settings()
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = build_engine(settings.database_url)
    init_db(engine)
    index = ReferenceIndex(settings.chroma_path, E5Embedder())
    try:
        with build_session_factory(engine)() as session:
            service = ReferenceDocumentService(session, index, settings.reference_documents_path)
            added = service.load_starter_documents(None)
            print(f"Reference Documents added: {added}. In the index: {len(service.list())}.")
    finally:
        index.close()
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
