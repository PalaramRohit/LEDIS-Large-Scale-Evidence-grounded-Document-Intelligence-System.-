"""Inspect and publish PDF snapshots without reading page content."""

import hashlib
import json
import logging
import os
import re
import stat
from collections.abc import Iterable
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

import pymupdf

from core.config import Config
from core.models import Contract, DocumentRecord, NonBlank, ProcessingError

logger = logging.getLogger(__name__)
_PDF_LOCK = Lock()  # Serialize PyMuPDF access across ingestion threads.


class IngestionResult(Contract):
    """New records, rejected inputs and (input path, existing ID) pairs in input order."""

    collection_id: NonBlank
    documents: tuple[DocumentRecord, ...]
    errors: tuple[ProcessingError, ...]
    duplicates: tuple[tuple[str, str], ...]

    @property
    def total_pages(self) -> int:
        """Count only newly accepted pages."""
        return sum(doc.page_count or 0 for doc in self.documents)


def _snapshot(source: Path, target: Path) -> str:
    """Hash exactly the bytes staged for publication, in bounded blocks."""
    digest = hashlib.sha256()
    with source.open("rb") as reader, target.open("xb") as writer:
        before = os.fstat(reader.fileno())
        header = reader.read(1024)
        if not header:
            raise ValueError("Empty file")
        if b"%PDF-" not in header:
            raise ValueError("Missing PDF header")
        block = header
        while block:
            digest.update(block)
            writer.write(block)
            block = reader.read(1024 * 1024)
        after = source.stat()
        if (
            before.st_size != writer.tell()
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or not os.path.samestat(before, after)
        ):
            raise ValueError("Source changed during ingestion")
    return digest.hexdigest()


def _inspect(path: Path) -> tuple[int, dict]:
    """Read the PDF catalog and standard metadata without rendering pages."""
    try:
        with _PDF_LOCK, pymupdf.open(path) as pdf:
            if not pdf.is_pdf:
                raise ValueError("Invalid PDF format")
            if pdf.needs_pass:
                raise ValueError("Password-protected PDF")
            count = pdf.page_count
            metadata = dict(pdf.metadata or {})
            if pdf.is_repaired:
                raise ValueError("Corrupt PDF requiring repair")
            if count < 1:
                raise ValueError("PDF has no pages")
            return count, metadata
    except pymupdf.FileDataError:
        # Leave the handler before raising. Chaining this exception would retain
        # the failed open's file handle during Windows temporary file cleanup.
        pass
    raise ValueError("Corrupt PDF")


def _validate_snapshot(folder: Path, record: DocumentRecord) -> str:
    """Check a published PDF and manifest and return the first input name."""
    pdf = Path(record.source_path)
    manifest = folder / "metadata.json"
    for path in (folder, pdf, manifest):
        if path.resolve() != path:
            raise ValueError("Unsafe upload destination")
    if not pdf.is_file() or not manifest.is_file():
        raise ValueError("Incomplete stored document")
    with pdf.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != record.document_id:
            raise ValueError("Stored PDF checksum mismatch")
    info = json.loads(manifest.read_text(encoding="utf-8"))
    if (
        info["document_id"] != record.document_id
        or info["collection_id"] != record.collection_id
        or info["page_count"] != record.page_count
        or info["size_bytes"] != pdf.stat().st_size
        or not info["original_filename"]
        or not isinstance(info["pdf_metadata"], dict)
    ):
        raise ValueError("Stored metadata mismatch")
    return info["original_filename"]


def _existing(folder: Path, record: DocumentRecord, name: str, staged: Path) -> bool:
    """Accept only complete, matching snapshots as duplicates."""
    if not folder.exists():
        return False
    if name != _validate_snapshot(folder, record):
        # Immutable per-name sidecars avoid concurrent read-modify-write of metadata.
        alias = folder / ("name-" + hashlib.sha256(os.fsencode(name)).hexdigest() + ".json")
        pending = staged / "name.json"
        pending.write_text(json.dumps({"original_filename": name}), encoding="utf-8")
        pending.replace(alias)
    return True


def recover_documents(
    collection_id: str, *, config: Config | None = None,
) -> tuple[DocumentRecord, ...]:
    """Rebuild unique extraction inputs from a published collection, in ID order.

    Requires no original files. Raise on missing or inconsistent snapshots
    rather than returning a misleading partial collection.
    """
    if not isinstance(collection_id, str) or not collection_id.strip():
        raise ValueError("collection_id must be a nonblank string")
    root = (config or Config.from_env()).upload_dir
    folder = root / hashlib.sha256(collection_id.encode()).hexdigest()
    if folder.resolve() != folder:
        raise ValueError("Unsafe collection directory")
    records = []
    for final in sorted(folder.iterdir()):
        if not re.fullmatch("[0-9a-f]{64}", final.name):
            continue  # Ignore unpublished temporary directories.
        pdf = final / "source.pdf"
        if pdf.resolve() != pdf:
            raise ValueError("Unsafe upload destination")
        count, _ = _inspect(pdf)
        record = DocumentRecord(
            collection_id=collection_id, document_id=final.name,
            source_path=str(pdf), page_count=count,
        )
        _validate_snapshot(final, record)
        records.append(record)
    return tuple(records)


def _ingest_one(source: Path, collection: str, root: Path) -> tuple[DocumentRecord, bool]:
    """Publish PDF and manifest together. Return the record and duplicate flag."""
    if source.suffix.lower() != ".pdf":
        raise ValueError("Expected a .pdf extension")
    if not stat.S_ISREG(source.stat().st_mode):
        raise ValueError("Expected a regular PDF file")

    # Neither caller-controlled string becomes a filesystem component.
    folder = root / hashlib.sha256(collection.encode()).hexdigest()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.resolve() != folder:
        raise ValueError("Unsafe collection directory")

    with TemporaryDirectory(dir=folder) as temp:
        staged = Path(temp) / "document"
        staged.mkdir()
        pdf = staged / "source.pdf"
        digest = _snapshot(source, pdf)
        count, metadata = _inspect(pdf)
        final = folder / digest
        record = DocumentRecord(
            collection_id=collection, document_id=digest,
            source_path=str(final / "source.pdf"), page_count=count,
        )
        if _existing(final, record, source.name, staged):
            return record, True

        manifest = {
            "collection_id": collection,
            "document_id": digest,
            "original_filename": source.name,
            "size_bytes": pdf.stat().st_size,
            "page_count": count,
            "pdf_metadata": metadata,
        }
        (staged / "metadata.json").write_text(json.dumps(manifest), encoding="utf-8")
        try:
            staged.rename(final)
        except OSError:
            # Another coordinator may have published the same nonempty directory.
            if _existing(final, record, source.name, staged):
                return record, True
            raise
        return record, False


def ingest_documents(
    file_paths: str | Path | Iterable[str | Path],
    *,
    collection_id: str | None = None,
    config: Config | None = None,
) -> IngestionResult:
    """Accept one PDF or a batch. Reusing a collection skips previously stored PDFs."""
    collection = uuid4().hex if collection_id is None else collection_id
    if not isinstance(collection, str) or not collection.strip():
        raise ValueError("collection_id must be a nonblank string")
    root = (config or Config.from_env()).upload_dir
    paths = [file_paths] if isinstance(file_paths, (str, Path)) else file_paths
    documents: list[DocumentRecord] = []
    errors: list[ProcessingError] = []
    duplicates: list[tuple[str, str]] = []

    for index, item in enumerate(paths):
        context = {"collection_id": collection, "input_index": index}
        try:
            record, duplicate = _ingest_one(Path(item), collection, root)
        except Exception as exc:
            # Native parser failures vary by PDF. Isolate them at the input boundary.
            error = ProcessingError(
                collection_id=collection, error_id=uuid4().hex, stage="ingestion",
                message=f"Input {index} ({item!s}): {type(exc).__name__}: {exc}",
            )
            errors.append(error)
            logger.warning("PDF rejected", extra={
                **context, "error_id": error.error_id, "error_type": type(exc).__name__,
            })
            continue
        if duplicate:
            duplicates.append((str(item), record.document_id))
        else:
            documents.append(record)
        logger.info("PDF duplicate" if duplicate else "PDF accepted", extra={
            **context, "document_id": record.document_id, "page_count": record.page_count,
        })

    return IngestionResult(
        collection_id=collection, documents=tuple(documents),
        errors=tuple(errors), duplicates=tuple(duplicates),
    )
