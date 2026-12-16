"""Run with python -m benchmarks.extraction from the project root."""

from tempfile import TemporaryDirectory
from pathlib import Path
from time import perf_counter

import pymupdf

from core.config import Config
from engines.extraction import iter_extraction_batches
from engines.ingestion import ingest_documents


def generate(path: Path, number: int) -> None:
    """Synthetic native text without tables or scanned content."""
    with pymupdf.open() as pdf:
        for n in range(1, 501):
            page = pdf.new_page()
            page.insert_text((48, 60), f"Report {number} page {n}\n" + "\n".join(
                f"Account {i}   2025-12-31   Revenue USD {i * n}.00   Approved"
                for i in range(1, 13)
            ))
        pdf.save(path)


def main() -> None:
    """Include scheduling and shutdown in timing. Exclude generation and ingestion."""
    scratch = Path("data/processed")
    scratch.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=scratch) as tmp:
        root = Path(tmp)
        paths = [root / f"{n}.pdf" for n in (1, 2)]
        for n, path in enumerate(paths, 1):
            generate(path, n)
        config = Config(upload_dir=root / "uploads", max_workers=4, extraction_batch_size=32)
        inputs = ingest_documents(paths, config=config)
        assert not inputs.errors and inputs.total_pages == 1000, inputs.errors
        times = []
        for parallel in (False, True):
            cfg = config.model_copy(update={"extraction_parallel": parallel})
            count = partial = failed = 0
            start = perf_counter()
            for batch in iter_extraction_batches(inputs.documents, config=cfg):
                stats = batch.stats
                partial += stats.partial_pages
                failed += stats.failed_pages
                for page in batch.pages:
                    index, offset = divmod(count, 500)
                    assert page.document_id == inputs.documents[index].document_id
                    assert page.page_number == offset + 1
                    if page.status == "processed":
                        assert page.text.startswith(f"Report {index+1} page {offset+1}\n")
                    count += 1
            elapsed = perf_counter() - start
            times.append(elapsed)
            assert count == inputs.total_pages
            print(f"documents=2 pages={count} workers={cfg.max_workers if parallel else 1} "
                  f"batch={cfg.extraction_batch_size} elapsed={elapsed:.3f}s "
                  f"pages/s={count/elapsed:.2f} partial={partial} failed={failed}", flush=True)
        print(f"speedup={times[0]/times[1]:.3f}x")


if __name__ == "__main__":
    main()
