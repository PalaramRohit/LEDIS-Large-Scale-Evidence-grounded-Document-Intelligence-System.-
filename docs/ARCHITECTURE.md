# LEDIS architecture

LEDIS is a single-server modular monolith. The Streamlit app will call Python
functions in the same codebase. No HTTP service or separate job infrastructure
is required.

## Boundaries and ownership

| Module | Owner | Role |
| --- | --- | --- |
| core | A, shared with B | Configuration, contracts, errors and pipeline signature |
| engines | A | PDF ingestion, extraction and deterministic facts. Chunking and coverage are planned |
| repository | A | SQLite bootstrap and the reader protocol for B |
| intelligence | B | Future hybrid retrieval, summarization, contradictions, Q&A, verification and numerical analytics |
| app.py | B | Future Streamlit dashboard |

Models and configuration import no engines or repository code. Keep orchestration
above the engines and storage layer. Intelligence should depend on the reader
protocol and shared records. The [contract](INTEGRATION_CONTRACT.md) defines
the public API and scope of this sprint. Ingestion runs independently today
and stores PDF snapshots and JSON metadata under the upload directory.
Extraction reads these snapshots and returns validated records to the caller.

## Extraction in Sprint 2

The coordinator splits each document into consecutive ranges and submits up to
two batches per worker, including completed batches awaiting earlier results.
It drains futures in submission order. A slow batch can delay delivery, but
later results cannot accumulate without bound. The coordinator retains one
document descriptor per unique citation source for duplicate detection.

Workers use the spawn start method. Each opens its own PyMuPDF and pdfplumber
handles per range. A process-local lock also serializes PyMuPDF use during
ingestion and local retries. Workers receive no database connection or API
key in the settings object. OCR uses a per-page external Tesseract process.
The pixel budget limits rendered image size and the timeout limits Tesseract
execution. Neither limits total PDF parser time or process memory.

Consume the iterator to completion, or close it to cancel queued jobs and
wait for active workers. A failed job produces a failed record and error for
each expected page. Retry with the original citation key. The coordinator
will handle persistence and decide which results to replace in a later sprint.

## Fact preservation in Sprint 3

Process the pages and tables from one extraction batch together. The
deterministic stage scans the page text and each table cell, preserves source
locations, and compares complete rows against a page-local line index.
The caller owns result consumption. No parser handles, network operations or
database connections are needed for fact extraction.

## Planned execution

1. The coordinator registers one collection per run and one document per input.
   Preserve a record and error when page discovery fails.
2. Schedule bounded page batches in a ProcessPoolExecutor using the configured
   worker count. Open native PDF handles inside workers. Convert zero-based
   library indices to original 1-based page numbers once at the adapter.
3. Return records and errors to the coordinator. It persists each page outcome
   and its related rows together. Retain failed page records and error details.
   Avoid queuing an entire collection of page text or images in memory.
4. Preserve verbatim facts and build page-local chunks. Chunk size and overlap
   are character counts. Never move a citation to a different page.
5. Aggregate coverage and return a small PipelineResult. Developer B can stream
   chunks into BM25 and FAISS indexes, combine ranks with RRF and look up original
   pages. Future external API calls use asyncio with bounded concurrency and
   timeouts. Keep API credentials in the coordinator.

## SQLite rules

- Use a local file per installation. The schema uses STRICT tables and JSON
  functions. SQLite 3.38+ with JSON support is the project baseline.
- Foreign keys are connection-local. Every repository connection must use the
  connection policy in `repository/database.py`. Raw SQLite connections outside
  this helper must enable foreign keys themselves.
- Only the coordinator writes. Schema initialization uses a process-local lock,
  a ten-second SQLite lock timeout and BEGIN IMMEDIATE inside the schema script.
  The transaction rolls back on failure. WAL permits concurrent readers.
  Future writes must share this lock and use short transactions. No worker may
  receive a SQLite connection or write directly.
- Primary keys scope document and artifact IDs to their collection. Child rows
  reference the full page key. Page-specific failures require an existing page
  row. Collection and document errors can be recorded before page extraction.
- Store table rows as JSON in `extracted_tables.rows_json`. Keep fact values
  as text to preserve precision and identifiers. Validate records with Pydantic
  before persistence. The future coordinator must also check page numbers
  against known document lengths and pair failed pages with errors.
- Derive coverage from document page counts and page outcomes. Avoid maintaining
  a second mutable count table. Indexes support source lookups, page status
  counts and metric/period queries.
- Initialization creates missing objects and preserves existing data. Schema
  changes will require explicit migrations. CRUD and migrations are out of scope.
