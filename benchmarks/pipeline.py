"""Run python -m benchmarks.pipeline to measure end-to-end pipeline time and coordinator memory."""

from pathlib import Path
import tempfile
from time import perf_counter
import tracemalloc

import pymupdf

from core.config import Config
from core.pipeline import process_documents
from repository.sqlite import SqliteCollectionReader


def _generate_pdf(path: Path, pages: int) -> None:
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


def main() -> None:
    """Measure end-to-end process_documents (ingestion, extraction, facts, chunks, SQLite)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pdfs = [root / "doc1.pdf", root / "doc2.pdf"]
        for pdf in pdfs:
            _generate_pdf(pdf, 100)

        cfg = Config(
            database_path=root / "ledis.sqlite3",
            upload_dir=root / "uploads",
            processed_dir=root / "processed",
            index_dir=root / "indexes",
            extraction_parallel=True,
            ocr_enabled=False,
        )

        tracemalloc.start()
        start = perf_counter()
        result = process_documents(pdfs, collection_id="benchmark_e2e", config=cfg)
        elapsed = perf_counter() - start
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        reader = SqliteCollectionReader("benchmark_e2e", config=cfg)
        fact_count = sum(1 for _ in reader.iter_facts())
        chunk_count = sum(1 for _ in reader.iter_chunks())
        pages = result.coverage.pages_processed
        print(
            f"pages={pages} seconds={elapsed:.3f} pages_per_sec={pages / elapsed:.2f} "
            f"facts={fact_count} chunks={chunk_count} errors={result.error_count} "
            f"coordinator_peak_kib={peak_bytes / 1024:.1f}"
        )


if __name__ == "__main__":
    main()
