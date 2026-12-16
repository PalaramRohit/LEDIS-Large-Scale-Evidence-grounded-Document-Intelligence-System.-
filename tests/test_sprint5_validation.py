"""Sprint 5 validation: representative PDFs, failure recovery, OCR and coverage."""

from decimal import Decimal
import io
from pathlib import Path
import shutil

from PIL import Image, ImageDraw
import pymupdf
import pytest

import core.pipeline as pipeline_mod
from core.config import Config
from core.models import ProcessingError
from core.pipeline import process_documents, resume_collection
from engines import ocr as ocr_mod
from engines.coverage import summarize_coverage
from engines.ingestion import ingest_documents
from repository.sqlite import SqliteCollectionReader, SqliteRepository


def _png_bytes(lines: list[str], *, width: int = 900, height: int = 300) -> bytes:
    img = Image.new("L", (width, height), color=255)
    draw = ImageDraw.Draw(img)
    y = 40
    for line in lines:
        draw.text((40, y), line, fill=0)
        y += 50
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_representative_pdf(path) -> None:
    doc = pymupdf.open()
    try:
        # Page 1: native prose
        p1 = doc.new_page()
        p1.insert_text((72, 72), "Summary: Healthcare budget is INR 500 crore for FY2024-25.")

        # Page 2: bordered table detectable by pdfplumber
        p2 = doc.new_page()
        x0, x1, x2 = 72, 240, 460
        ys = [90, 120, 150, 180]
        for y in ys:
            p2.draw_line((x0, y), (x2, y))
        for x in (x0, x1, x2):
            p2.draw_line((x, ys[0]), (x, ys[-1]))
        p2.insert_text((x0 + 8, 110), "Metric")
        p2.insert_text((x1 + 8, 110), "FY2024 (USD million)")
        p2.insert_text((x0 + 8, 140), "Revenue")
        p2.insert_text((x1 + 8, 140), "125")
        p2.insert_text((x0 + 8, 170), "Expenses")
        p2.insert_text((x1 + 8, 170), "80")

        # Page 3: scan-only image page
        p3 = doc.new_page()
        p3.insert_image(pymupdf.Rect(50, 50, 540, 260), stream=_png_bytes(["ACCOUNT TOTAL USD 742"]))

        # Page 4: mixed native header + scanned image
        p4 = doc.new_page()
        p4.insert_text((72, 60), "Annexure A")
        p4.insert_image(pymupdf.Rect(50, 110, 540, 320), stream=_png_bytes(["Margin 18.5% on 31 December 2025"]))

        doc.save(path)
    finally:
        doc.close()


def test_representative_pdf_end_to_end_with_simulated_ocr(tmp_path, monkeypatch):
    pdf_path = tmp_path / "representative.pdf"
    _make_representative_pdf(pdf_path)

    def fake_recognize(page, config):
        if page.number == 2:
            return "ACCOUNT TOTAL USD 742"
        if page.number == 3:
            return "Annexure A\nMargin 18.5% on 31 December 2025"
        return ""

    monkeypatch.setattr(ocr_mod, "recognize", fake_recognize)

    cfg = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=True,
    )
    result = process_documents([pdf_path], collection_id="rep_sim", config=cfg)

    assert result.coverage.documents_total == 1
    assert result.coverage.pages_total == 4
    assert result.coverage.pages_processed == 4
    assert result.coverage.pages_failed == 0
    assert result.error_count == 0

    reader = SqliteCollectionReader("rep_sim", config=cfg)
    pages = {p.page_number: p for p in reader.iter_pages()}
    assert pages[1].extraction_method == "native"
    assert pages[3].extraction_method == "ocr"
    assert pages[4].extraction_method == "native+ocr"
    assert pages[4].text.count("Annexure A") == 1

    tables = list(reader.iter_tables())
    assert len(tables) == 1
    assert tables[0].page_number == 2
    assert tables[0].rows[1] == ("Revenue", "125")

    facts = list(reader.iter_facts())
    assert any(f.page_number == 1 and f.unit == "INR" and Decimal(f.normalized_value) == Decimal("5000000000") for f in facts)
    assert any(f.page_number == 2 and f.metric == "Revenue" and f.unit == "USD" and Decimal(f.normalized_value) == Decimal("125000000") for f in facts)
    assert any(f.page_number == 3 and f.unit == "USD" and Decimal(f.normalized_value) == Decimal("742") for f in facts)
    assert any(f.page_number == 4 and f.unit == "%" and f.normalized_value == "18.5" for f in facts)
    assert all(f.verification_status == "unverified" for f in facts)

    chunks = list(reader.iter_chunks())
    assert {c.page_number for c in chunks} == {1, 2, 3, 4}


def test_failure_and_resume_collection_retires_errors_without_reparsing_clean_pages(tmp_path, monkeypatch):
    pdf_path = tmp_path / "mixed_fail.pdf"
    _make_representative_pdf(pdf_path)

    cfg_no_ocr = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=False,
    )
    initial = process_documents([pdf_path], collection_id="retry_run", config=cfg_no_ocr)
    assert initial.coverage.pages_total == 4
    assert initial.coverage.pages_processed == 3  # p1, p2, p4 (p4 is partial)
    assert initial.coverage.pages_failed == 1     # p3 scan-only failed without OCR

    reader = SqliteCollectionReader("retry_run", config=cfg_no_ocr)
    summary_before = summarize_coverage(reader.iter_documents(), reader.iter_pages(), reader.iter_errors())
    assert summary_before.full_pages == 2
    assert summary_before.partial_pages == 1

    # Enable OCR and resume failed + partial pages; track which pages are re-extracted.
    called_pages: list[int] = []
    real_extract_page = pipeline_mod.extract_page

    def tracked_extract_page(doc, page_number, *, config=None):
        called_pages.append(page_number)
        return real_extract_page(doc, page_number, config=config)

    def fake_recognize(page, config):
        if page.number == 2:
            return "ACCOUNT TOTAL USD 742"
        if page.number == 3:
            return "Margin 18.5%"
        return ""

    monkeypatch.setattr(pipeline_mod, "extract_page", tracked_extract_page)
    monkeypatch.setattr(ocr_mod, "recognize", fake_recognize)

    cfg_ocr = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=True,
    )
    resumed = resume_collection("retry_run", retry_failed=True, retry_partial=True, config=cfg_ocr)

    # Only page 3 (failed) and page 4 (partial) should be re-extracted; pages 1 & 2 untouched.
    assert called_pages == [3, 4]
    assert resumed.coverage.pages_total == 4
    assert resumed.coverage.pages_processed == 4
    assert resumed.coverage.pages_failed == 0
    assert resumed.error_count == 0
    assert list(reader.iter_errors()) == []


def test_resume_interrupted_collection_processes_only_missing_pages(tmp_path):
    pdf_path = tmp_path / "two_pages.pdf"
    doc = pymupdf.open()
    try:
        doc.new_page().insert_text((72, 72), "Page 1 USD 10")
        doc.new_page().insert_text((72, 72), "Page 2 USD 20")
        doc.save(pdf_path)
    finally:
        doc.close()

    cfg = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=False,
    )
    ingested = ingest_documents([pdf_path], collection_id="interrupted", config=cfg)
    repo = SqliteRepository(cfg)
    repo.register_collection("interrupted", ingested.documents)
    # Persist only page 1 to simulate mid-run interruption.
    batch1 = pipeline_mod.extract_page(ingested.documents[0], 1, config=cfg)
    pipeline_mod._persist_batch(repo, batch1, cfg)

    reader = repo.reader("interrupted")
    assert reader.get_coverage().pages_pending == 1

    resumed = resume_collection("interrupted", config=cfg)
    assert resumed.coverage.pages_processed == 2
    assert resumed.coverage.pages_pending == 0


def test_register_collection_rolls_back_on_error(tmp_path):
    cfg = Config(database_path=tmp_path / "db" / "ledis.sqlite3")
    repo = SqliteRepository(cfg)
    bad_err = ProcessingError(
        collection_id="other_col",
        error_id="e1",
        stage="ingestion",
        message="mismatch",
    )
    with pytest.raises(ValueError, match="expected 'col_atomic'"):
        repo.register_collection("col_atomic", errors=[bad_err])
    assert not pipeline_mod._collection_exists(cfg.database_path, cfg.upload_dir, "col_atomic")


@pytest.mark.ocr_integration
def test_representative_pdf_with_real_tesseract(tmp_path):
    cfg = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=True,
    )
    if not (shutil.which(cfg.tesseract_cmd) or Path(cfg.tesseract_cmd).is_file()):
        pytest.skip("Tesseract executable unavailable")
    pdf_path = tmp_path / "real_ocr.pdf"
    _make_representative_pdf(pdf_path)
    result = process_documents([pdf_path], collection_id="real_ocr_col", config=cfg)
    assert result.coverage.pages_total == 4
    assert result.coverage.pages_processed == 4
    assert result.coverage.pages_failed == 0
