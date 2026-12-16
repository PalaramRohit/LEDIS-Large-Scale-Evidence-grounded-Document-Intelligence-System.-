"""Run python -m benchmarks.scalability to measure Sprint 6 scale, table, and OCR workloads."""

import io
from pathlib import Path
import shutil
import tempfile
from time import perf_counter
import tracemalloc

from PIL import Image, ImageDraw
import pymupdf

from core.config import Config
from core.pipeline import process_documents
from repository.sqlite import SqliteCollectionReader


def _db_size_mib(db_path: Path) -> float:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{db_path}{suffix}")
        if p.is_file():
            total += p.stat().st_size
    return total / (1024 * 1024)


def _gen_native(path: Path, pages: int) -> None:
    doc = pymupdf.open()
    try:
        for n in range(1, pages + 1):
            page = doc.new_page()
            page.insert_text(
                (72, 72),
                f"Page {n} FY2024-25\n"
                f"Revenue: USD {n} million\n"
                f"Margin: 18.5%\n"
                f"Capacity: at least 25 MW\n"
                f"Deadline: 31 March 2026",
            )
        doc.save(path)
    finally:
        doc.close()


def _gen_table_heavy(path: Path, pages: int) -> None:
    doc = pymupdf.open()
    try:
        x0, x1, x2 = 72, 240, 460
        ys = [90, 120, 150, 180, 210]
        for n in range(1, pages + 1):
            page = doc.new_page()
            for y in ys:
                page.draw_line((x0, y), (x2, y))
            for x in (x0, x1, x2):
                page.draw_line((x, ys[0]), (x, ys[-1]))
            rows = [
                ("Metric", "FY2024 (USD million)"),
                ("Revenue", str(100 + n)),
                ("Expenses", str(50 + n)),
                ("Net Income", str(50)),
            ]
            for idx, (c0, c1) in enumerate(rows):
                page.insert_text((x0 + 8, ys[idx] + 20), c0)
                page.insert_text((x1 + 8, ys[idx] + 20), c1)
        doc.save(path)
    finally:
        doc.close()


def _gen_ocr(path: Path, pages: int) -> None:
    img = Image.new("L", (900, 220), color=255)
    draw = ImageDraw.Draw(img)
    draw.text((40, 40), "ACCOUNT TOTAL USD 742", fill=0)
    draw.text((40, 100), "MARGIN 18.5%", fill=0)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png = buf.getvalue()

    doc = pymupdf.open()
    try:
        for _ in range(pages):
            page = doc.new_page()
            page.insert_image(pymupdf.Rect(50, 50, 540, 220), stream=png)
        doc.save(path)
    finally:
        doc.close()


def _run_case(label: str, pdfs: list[Path], *, ocr_enabled: bool, parallel: bool) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = Config(
            database_path=root / "ledis.sqlite3",
            upload_dir=root / "uploads",
            processed_dir=root / "processed",
            index_dir=root / "indexes",
            extraction_parallel=parallel,
            ocr_enabled=ocr_enabled,
        )
        tracemalloc.start()
        start = perf_counter()
        res = process_documents(pdfs, collection_id=label, config=cfg)
        elapsed = perf_counter() - start
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        reader = SqliteCollectionReader(label, config=cfg)
        facts = sum(1 for _ in reader.iter_facts())
        tables = sum(1 for _ in reader.iter_tables())
        chunks = sum(1 for _ in reader.iter_chunks())
        db_mib = _db_size_mib(cfg.database_path)
        pages = res.coverage.pages_processed
        print(
            f"{label}: pages={pages} failed={res.coverage.pages_failed} "
            f"seconds={elapsed:.3f} pages_per_sec={pages / max(elapsed, 1e-6):.2f} "
            f"tables={tables} facts={facts} chunks={chunks} "
            f"coordinator_peak_kib={peak_bytes / 1024:.1f} db_mib={db_mib:.2f}"
        )


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for total in (200, 1000, 5000):
            per_doc = total // 2
            pdfs = [root / f"native_{total}_1.pdf", root / f"native_{total}_2.pdf"]
            for p in pdfs:
                _gen_native(p, per_doc)
            _run_case(f"native_{total}", pdfs, ocr_enabled=False, parallel=True)

        table_pdf = root / "tables_200.pdf"
        _gen_table_heavy(table_pdf, 200)
        _run_case("table_heavy_200", [table_pdf], ocr_enabled=False, parallel=True)

        cfg = Config()
        if shutil.which(cfg.tesseract_cmd) or Path(cfg.tesseract_cmd).is_file():
            ocr_pdf = root / "ocr_20.pdf"
            _gen_ocr(ocr_pdf, 20)
            _run_case("ocr_20", [ocr_pdf], ocr_enabled=True, parallel=True)
        else:
            print("ocr_20: skipped (Tesseract unavailable)")


if __name__ == "__main__":
    main()
