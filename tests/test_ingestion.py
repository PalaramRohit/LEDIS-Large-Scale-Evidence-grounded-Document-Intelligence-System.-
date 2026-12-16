"""Exercise ingestion against real generated PDF files in isolated collections."""

import hashlib
import json
import multiprocessing
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pymupdf
import pytest

from core.config import Config
from core.models import DocumentRecord, ProcessingError
from engines.ingestion import ingest_documents, recover_documents


@pytest.fixture
def config(tmp_path):
    return Config(upload_dir=tmp_path / "uploads")


def make_pdf(path, pages=1, locked=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as pdf:
        for _ in range(pages):
            pdf.new_page()
        pdf.set_metadata({"title": "Annual report", "author": "Team"})
        kwargs = {}
        if locked:
            kwargs.update(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                          owner_pw="owner", user_pw="reader")
        pdf.save(path, **kwargs)
    return path


def test_single_snapshot(tmp_path, config, monkeypatch):
    source = make_pdf(tmp_path / "Annual Report.PDF", 3)
    original = source.read_bytes()
    modified = source.stat().st_mtime_ns
    monkeypatch.setattr(pymupdf.Document, "load_page", lambda *args: pytest.fail("loaded page"))
    result = ingest_documents(str(source), config=config)
    assert result.collection_id and not result.errors and not result.duplicates
    doc, = result.documents
    assert isinstance(doc, DocumentRecord)
    assert doc.document_id == hashlib.sha256(original).hexdigest()
    assert doc.page_count == result.total_pages == 3
    stored = Path(doc.source_path)
    assert stored != source
    assert stored.read_bytes() == original == source.read_bytes()
    assert source.stat().st_mtime_ns == modified
    info = json.loads(stored.with_name("metadata.json").read_text(encoding="utf-8"))
    assert info["original_filename"] == source.name
    assert info["size_bytes"] == len(original)
    assert info["page_count"] == 3
    assert info["pdf_metadata"]["title"] == "Annual report"
    assert info["pdf_metadata"]["author"] == "Team"


def test_same_name_different_content(tmp_path, config):
    sources = [make_pdf(tmp_path / str(n) / "same.pdf", n) for n in (1, 2)]
    result = ingest_documents(iter(sources), config=config)
    assert not result.errors and not result.duplicates
    assert result.total_pages == 3
    assert len({doc.source_path for doc in result.documents}) == 2
    for doc, src in zip(result.documents, sources, strict=True):
        assert Path(doc.source_path).read_bytes() == src.read_bytes()


@pytest.mark.parametrize("case,reason", [
    ("missing", "FileNotFoundError"), ("extension", "extension"),
    ("fake", "header"), ("corrupt", "Corrupt"), ("empty", "Empty"),
    ("locked", "Password"), ("directory", "regular"), ("denied", "PermissionError"),
    ("truncated", "Corrupt"),
])
def test_invalid(case, reason, tmp_path, config, monkeypatch):
    src = tmp_path / "bad.pdf"
    if case == "extension":
        src = make_pdf(src.with_suffix(".txt"))
    elif case == "fake":
        src.write_bytes(b"not a document")
    elif case == "corrupt":
        src.write_bytes(b"%PDF-1.7\ninvalid junk")
    elif case == "empty":
        src.touch()
    elif case == "locked":
        make_pdf(src, locked=True)
    elif case == "directory":
        src.mkdir()
    elif case == "truncated":
        make_pdf(src)
        src.write_bytes(src.read_bytes().split(b"\nxref")[0])
    elif case == "denied":
        make_pdf(src)
        original = Path.open

        def deny_source(self, *args, **kwargs):
            if self == src:
                raise PermissionError("denied")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", deny_source)
    result = ingest_documents(src, config=config)
    error, = result.errors
    assert isinstance(error, ProcessingError)
    assert error.stage == "ingestion" and error.document_id is None
    assert reason in error.message and str(src) in error.message
    assert not result.documents and result.total_pages == 0
    assert not any(f.is_file() for f in config.upload_dir.rglob("*"))


def test_duplicate_and_isolation(tmp_path, config):
    first = make_pdf(tmp_path / "a.pdf", 2)
    second = tmp_path / "b.pdf"
    second.write_bytes(first.read_bytes())
    batch = ingest_documents([first, second], config=config, collection_id="A")
    doc, = batch.documents
    assert not batch.errors and batch.total_pages == 2
    assert batch.duplicates == ((str(second), doc.document_id),)
    repeat = ingest_documents(second, config=config, collection_id="A")
    assert repeat.duplicates == batch.duplicates and repeat.total_pages == 0
    other = ingest_documents(first, config=config, collection_id="a")
    copy, = other.documents
    assert doc.document_id == copy.document_id
    assert doc.source_path != copy.source_path
    assert len(list(config.upload_dir.rglob("*.pdf"))) == 2


def test_mixed_batch_and_safe_destination(tmp_path, config):
    good = make_pdf(tmp_path / "a.pdf")
    result = ingest_documents([tmp_path / "none.pdf", good, good, tmp_path / "bad.txt"],
                              collection_id="../../escape/CON", config=config)
    assert len(result.errors) == len({e.error_id for e in result.errors}) == 2
    assert result.total_pages == len(result.duplicates) == 1
    doc, = result.documents
    assert doc.collection_id == "../../escape/CON"
    assert Path(doc.source_path).resolve().is_relative_to(config.upload_dir)
    assert "escape" not in Path(doc.source_path).parts


def test_existing_damaged_destination_is_never_overwritten(tmp_path, config):
    source = make_pdf(tmp_path / "a.pdf")
    doc, = ingest_documents(source, config=config, collection_id="A").documents
    stored = Path(doc.source_path)
    stored.write_bytes(b"damaged")
    result = ingest_documents(source, config=config, collection_id="A")
    assert result.errors and not result.duplicates
    assert stored.read_bytes() == b"damaged"


def test_publish_failure_leaves_no_partial_document(tmp_path, config, monkeypatch):
    source = make_pdf(tmp_path / "source.pdf")
    original = source.read_bytes()

    def fail_publish(self, target):
        raise PermissionError("publication denied")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail_publish)
        result = ingest_documents(source, config=config, collection_id="retry")
    assert not result.documents and "publication denied" in result.errors[0].message
    collection_dir, = config.upload_dir.iterdir()
    assert not list(collection_dir.iterdir())
    assert source.read_bytes() == original
    assert ingest_documents(source, config=config, collection_id="retry").total_pages == 1


def _worker_read(record):
    """Open the stored snapshot in a fresh interpreter with no inherited handles."""
    with pymupdf.open(record.source_path) as pdf:
        return pdf.page_count


def test_recovery_after_interruption(tmp_path, config):
    source = make_pdf(tmp_path / "input.pdf", 3)
    initial = ingest_documents(source, collection_id="run", config=config)
    retry = ingest_documents([source, source], collection_id="run", config=config)
    assert len(retry.duplicates) == 2 and retry.total_pages == 0
    assert not retry.errors and not retry.documents
    source.rename(tmp_path / "moved.pdf")
    recovered = recover_documents("run", config=config)
    assert recovered == initial.documents
    record, = recovered
    assert Path(record.source_path).is_absolute()
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        assert pool.submit(_worker_read, record).result(timeout=30) == 3
    Path(record.source_path).write_bytes((tmp_path / "moved.pdf").read_bytes() + b"\n")
    with pytest.raises(ValueError, match="checksum"):
        recover_documents("run", config=config)


def test_concurrent_publication(tmp_path, config, monkeypatch):
    sources = [tmp_path / f"report-{i}.pdf" for i in range(4)]
    data = make_pdf(sources[0], 2).read_bytes()
    for path in sources[1:]:
        path.write_bytes(data)
    barrier = Barrier(len(sources))
    rename = Path.rename

    def racing_rename(self, target):
        barrier.wait(timeout=15)  # All callers saw an absent destination.
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", racing_rename)
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        results = list(pool.map(
            lambda src: ingest_documents(src, collection_id="race", config=config), sources
        ))
    assert not any(result.errors for result in results)
    assert sum(result.total_pages for result in results) == 2
    assert sum(len(result.duplicates) for result in results) == 3
    doc, = recover_documents("race", config=config)
    assert [d for result in results for d in result.documents] == [doc]
    pdf = Path(doc.source_path)
    assert list(pdf.parent.parent.iterdir()) == [pdf.parent]
    assert pdf.read_bytes() == data and all(p.read_bytes() == data for p in sources)
    names = {json.loads(p.read_text(encoding="utf-8"))["original_filename"]
             for p in pdf.parent.glob("*.json")}
    assert names == {p.name for p in sources}
