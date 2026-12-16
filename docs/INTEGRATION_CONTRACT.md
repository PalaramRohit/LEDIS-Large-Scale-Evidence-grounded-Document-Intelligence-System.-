# Developer B integration contract

## Available in Sprint 0

Import the validated records from `core.models`, configuration from `core.config`
and the reader protocol from `repository.contracts`. The only implemented database
operation is `repository.database.initialize_database(config=None) -> Path`.
It initializes the schema and closes its connection. Model construction and
JSON serialization work without the database.

```python
from core.models import FactRecord

fact = FactRecord(
    collection_id="demo",
    document_id="report",
    page_number=7,
    fact_id="f1",
    evidence_text="Limit 1,200.00 USD except renewals.",
    raw_value="1,200.00",
    normalized_value="1200.00",
    unit="USD",
    condition="except renewals",
    extraction_method="deterministic",
)
assert fact.entity is None
assert fact.verification_status == "unverified"
assert FactRecord.model_validate_json(fact.model_dump_json()) == fact
```

## PDF ingestion

Sprint 1 exposes `ingest_documents(file_paths, *, collection_id=None, config=None)`
in `engines.ingestion`. Pass a string, Path or iterable of either. Omit the ID
to generate a new one. A blank ID raises ValueError before processing. Settings
default to `Config.from_env()`. The returned `IngestionResult` is specific to
this stage. The database and full pipeline are untouched.

```python
import json
from pathlib import Path
from engines.ingestion import ingest_documents

batch = ingest_documents(["report.pdf", Path("annex.pdf")], collection_id="review")
print(batch.collection_id, batch.total_pages)
for record in batch.documents:
    stored_pdf = Path(record.source_path)
    info = json.loads(stored_pdf.with_name("metadata.json").read_text(encoding="utf-8"))
    print(record.document_id, stored_pdf, record.page_count, info["original_filename"])
for path, existing_id in batch.duplicates:
    print("Duplicate", path, existing_id)
for error in batch.errors:
    print(error.error_id, error.message)
```

For a single file use `ingest_documents(Path("report.pdf"))`. Each output tuple
preserves input order. Pass `batch.documents` directly to the extraction
stage. Each DocumentRecord has a positive page count and an absolute stored
PDF path. The derived `total_pages` property sums newly accepted pages only.

The document ID is the lowercase SHA-256 hex digest of the original bytes.
Uploads use `<upload_dir>/<sha256(collection_id UTF-8)>/<document_id>/`.
The engine publishes `source.pdf` and `metadata.json` together. The JSON stores
collection_id, document_id, original_filename, size_bytes, page_count and
pdf_metadata (the standard PyMuPDF metadata dictionary). Use a private local
upload directory. Filenames and metadata are untrusted display data.

The first accepted copy wins. Later identical inputs, including across calls
with the same ID and upload root, appear in `duplicates` as (input path,
document ID) pairs. They leave the original manifest intact. Each additional
distinct filename is stored in a separate `name-<hash>.json` file with an
`original_filename` field beside the PDF. Different collections store
independent copies. Count each (collection_id, document_id) once for coverage.

### Retry after interruption

Keep the collection ID and upload root. After ingestion stops, recover the
published inputs even if the original paths or the batch result are gone.

```python
from engines.ingestion import recover_documents

records = recover_documents("review")  # Pass config= if ingestion used overrides.
for record in records:
    print(record.document_id, record.source_path, record.page_count)
```

`recover_documents(collection_id, *, config=None)` returns a tuple of validated
DocumentRecord values in document ID order, one per stored PDF. It checks
the stored bytes and manifest and raises on a missing collection or damaged
snapshot. Temporary staging directories are ignored. Recovery makes no new
acceptances. Use the recovered set in place of earlier batches for that
collection. The future coordinator must check page outcomes to select unfinished
work. Retry inputs that never reached publication from the original files.

Rejected inputs produce collection-scoped ProcessingError records with stage
`ingestion`, a unique error ID and a message identifying the zero-based input
index, path and reason. No document or page key exists for these failures.
The engine rejects empty files, non-PDFs, PDFs requiring a password or parser
repair, and zero-page documents. Inspection reads the catalog and metadata.
Damage inside individual page streams may only surface during extraction.

## Parallel extraction

Import the following functions from `engines.extraction`. They use
`Config.from_env()` when config is omitted. Keep process creation inside
the main guard of an importable Python script on Windows and Linux.

```python
from contextlib import closing
from engines.ingestion import ingest_documents, recover_documents
from engines.extraction import iter_extraction_batches


def main():
    inputs = ingest_documents(["report.pdf", "annex.pdf"], collection_id="review")
    for issue in inputs.errors:
        print(issue.message)
    # Include previously published PDFs when resuming the same collection.
    documents = recover_documents(inputs.collection_id) if inputs.duplicates else inputs.documents
    with closing(iter_extraction_batches(documents)) as batches:
        for batch in batches:
            print(batch.stats, batch.duration_seconds)
            for page in batch.pages:
                print(page.document_id, page.page_number, page.extraction_method)
            for table in batch.tables:
                print(table.table_id, table.page_number, len(table.rows))
            for issue in batch.errors:
                print(issue.document_id, issue.page_number, issue.stage, issue.message)


if __name__ == "__main__":
    main()
```

| Interface | Return value and cost |
| --- | --- |
| `iter_extraction_batches(documents, *, config=None)` | Iterator of ExtractionResult batches. Consume and persist each before requesting more. Each duration measures the worker's batch time. |
| `extract_documents(documents, *, config=None)` | One ExtractionResult holding the entire collection in memory. Wall time includes scheduling and shutdown. |
| `extract_page(document, page_number, *, config=None)` | One ExtractionResult for a single local retry. Requires a valid 1-based number. |

Both collection interfaces take an iterable of DocumentRecord values from
ingestion or recovery. They preserve input order, then ascending original page
number. Repeated identical records are skipped. Conflicting records with the
same collection and document IDs raise ValueError. A missing or zero page
count produces a document error without inventing a page. Use validated,
unchanged snapshots. Recovery checks stored checksums before extraction.

### Results and retries

ExtractionResult contains tuples `pages`, `tables`, `errors` of the shared
PageRecord, TableRecord and ProcessingError types, and `duration_seconds`.
The derived properties `stats` and `partial_pages` are available in Python.
Join each page to errors by the full citation key. Preserve the error records
along with all available evidence.

| Outcome | Stored status | Meaning |
| --- | --- | --- |
| Successful | processed | No extraction error, including a legitimate blank page |
| Partial | processed | Page has a stage error, for example OCR or table failure with available native text |
| Failed | failed | Page text unavailable due to a document, worker, native or required OCR failure |

The disjoint counts `successful_pages`, `partial_pages` and `failed_pages` sum
to the number of returned pages. Partial pages are a subset of processed pages
in the shared contract. Method counts include `native_pages`, `ocr_pages` and
`blank_pages`. A mixed page counts toward both native and OCR if OCR succeeds.
`ocr_failures` includes disabled or unavailable OCR on a candidate page.
The method is `native`, `ocr`, `native+ocr`, `blank` or null on failure.

Errors use stages `document`, `worker`, `native`, `tables` and `ocr`. Failed
workers yield an error for every page in their range. Replace the page and
its related records together on retry. Error IDs are deterministic by citation
and stage, table IDs by citation and table position. No SQLite writes occur here.

### Detection and resource settings

Use the corresponding `LEDIS_` variables in [.env.example](../.env.example).

| Config field | Default | Effect |
| --- | --- | --- |
| extraction_parallel | true | Set false or max_workers to 1 for sequential execution |
| max_workers | Up to 4 CPUs | Process count, capped at 61 on Windows |
| extraction_batch_size | 32 | Maximum pages per job, with at most two jobs per worker in flight |
| ocr_enabled | true | Enable recognition on candidate pages |
| ocr_min_chars | 20 | Fewer native alphanumeric characters trigger OCR if an image is present |
| ocr_image_fraction | 0.35 | Trigger OCR when summed visible image areas reach this fraction of the page |
| ocr_dpi | 300 | Grayscale render resolution |
| ocr_max_pixels | 16000000 | Reject oversized OCR renders before allocation |
| ocr_timeout_seconds | 30 | Per-page Tesseract timeout |
| tesseract_cmd / ocr_language | Local Windows virtual environment or PATH / eng | Override the executable with LEDIS_TESSERACT_CMD |

PyMuPDF text is preserved verbatim. OCR adds lines after matching native
lines by whitespace-normalized equality and occurrence count. OCR can still
misread numbers or duplicate differently wrapped text. An empty page without
images, text or vector marks needs no OCR. Vector outlines without readable
text can trigger OCR. Logos, photos and overlapping images can trigger false
positives. An empty OCR response produces an explicit error.

pdfplumber uses default line-based table detection in page order. Empty
strings and null cells remain distinct. Merged cells, borderless tables and
complex layouts can be missed or segmented incorrectly. OCR supplies text
only. Scanned table structure is not reconstructed.

## Deterministic fact preservation

Import these functions from `engines.fact_preservation`.

```python
def extract_facts(pages, tables=(), *, config=None) -> FactExtractionResult: ...
def iter_fact_batches(batches, *, config=None) -> Iterator[FactExtractionResult]: ...
```

Pass iterables of PageRecord and TableRecord from the same extraction batch.
Both functions accept the shared Config for pipeline compatibility. The rules
are fixed, local and independent of configuration. No API key is needed.

```python
from decimal import Decimal
from core.models import FactRecord, PageRecord
from engines.fact_preservation import extract_facts

page = PageRecord(collection_id="run", document_id="budget", page_number=7,
                  status="processed", text="Revenue: ₹1,250 crore")
result = extract_facts([page])
fact, = result.facts
assert isinstance(fact, FactRecord)
assert fact.metric == "Revenue" and fact.unit == "INR"
assert fact.raw_value == "₹1,250 crore"
assert Decimal(fact.normalized_value) == Decimal("12500000000")
assert fact.verification_status == "unverified"
pos = result.locations[fact.fact_id]
assert page.text[pos.start:pos.end] == fact.raw_value
```

### Incremental consumption

The following consumer runs inside a guarded main function, after ingestion
or recovery. It keeps both extraction and fact errors visible to the caller.

```python
from contextlib import closing
from engines.extraction import iter_extraction_batches
from engines.fact_preservation import extract_facts

def process_fact_batches(documents, config):
    with closing(iter_extraction_batches(documents, config=config)) as batches:
        for batch in batches:
            result = extract_facts(batch.pages, batch.tables, config=config)
            for error in (*batch.errors, *result.errors):
                print(error.stage, error.document_id, error.page_number, error.message)
            yield result
```

Alternatively, `iter_fact_batches(batches)` yields one result for each
ExtractionResult when the caller already handles upstream errors. Keep a
page and its tables together. There is no deduplication across calls.
Exact repeated inputs with the same source key are processed once per call.
Different versions of the same page or table key raise ValueError. Choose
the current retry result before calling the engine.

FactExtractionResult includes `facts`, `locations`, `errors`, `stats` and
`duration_seconds`. Stats report unique pages and tables, validated candidates,
duplicates_suppressed, facts_extracted and errors. Counts describe this batch
only. Candidate-level normalization or validation exceptions produce
ProcessingError records with stage `fact_preservation` and position details.
Keep these separate from Sprint 2 page outcomes. A failed page may still
have usable table cells. An empty result cannot establish absence of facts.

### Value conventions

Each record keeps its original `raw_value` and `extraction_method="deterministic"`.
Verification stays `unverified`. The string in `normalized_value` must be
interpreted together with `unit` and `condition`.

| Expression | Normalized value | Unit | Interpretation |
| --- | --- | --- | --- |
| ₹1,250 crore | 12500000000 | INR | One crore is ten million |
| USD 2.5 million | 2500000 | USD | Base currency units |
| (GBP 12.30) | -12.30 | GBP | Accounting negative in monetary context |
| 18.5% | 18.5 | % | Percentage, not a fraction |
| 2 percentage points | 2 | pp | Absolute change in percentage points |
| 250 basis points | 250 | bps | No conversion |
| at least 25 MW | 25 | MW | Lower threshold, condition is `at least` |
| must not exceed 5% | 5 | % | Upper limit, condition is `must not exceed` |
| USD 500,000 to USD 1 million | 500000..1000000 | USD | Each endpoint has its own magnitude |
| €1.234,56 | null | EUR | Unsupported decimal convention, preserve the complete token |
| within 30 days | 30 | days | Duration limit, condition is `within` |
| 5–10 km | 5..10 | km | Two endpoints in source order |
| 31 December 2025 | 2025-12-31 | date | ISO calendar date |
| 03/04/2025 | null | date | Ambiguous day and month |
| FY2024–25 | FY2024–25 | period | No inferred start or end date |

Grouping marks are removed and explicit magnitudes are applied by shifting
the Decimal exponent, including lakh (10⁵) and crore (10⁷). INR, USD, EUR and
GBP codes and common symbols are supported. Bare `$` remains `$` because its
currency is ambiguous. Currency conversion is never performed. Other units
include kg, km, MW, kWh and tonnes. Case distinguishes `mW` from `MW` and
`mWh` from `MWh`. Durations retain their source time unit. The abbreviation
`cr` means crore. A standalone monetary amount in parentheses, a monetary
cell, or an explicit accounting label such as `Loss:` supports a negative
interpretation. Prose asides and conflicting signs retain a null value.

Inspect `condition` **before** using a scalar. It preserves explicit comparison,
deadline and approximation markers. A qualified value is not an exact
observation. Numeric and date ranges use `start..end`. A trailing scale in
`USD 10–12 million` applies to both short endpoints. A repeated currency
prefix, a grouped first number, or a first number with more than three
integer digits keeps its own scale. An unmarked short second endpoint
after a scaled first one, as in `USD 10 million to 12`, is ambiguous and
keeps a null value. Ambiguous dates,
invalid calendar dates and mixed-unit ranges can have a null normalized value.
Year and reporting-period labels use `year` and `period`. No fiscal calendar
is assumed. Explicit prose metric labels are recognized from a small vocabulary.
Unsupported fields, including entity, remain null.

### Evidence and identity

Fact IDs identify **source occurrences**. They are deterministic UUID5 hex
strings derived from the collection, document, page, table ID and cell
coordinates where applicable, character offsets and exact raw expression.
Repeated occurrences at distinct offsets remain distinct. Metric, period,
unit, normalized value and surrounding evidence are outside that key.
For example, correcting the header above an unchanged `5` from `USD million`
to `EUR billion` can change its interpretation while preserving the ID.
Changing an offset or the matched expression can produce a new ID.

On retry, the coordinator must replace the current page's complete fact set
for `(collection_id, document_id, page_number)` in one transaction. Include
the page's tables in extraction. Replace changed rows even when IDs match,
remove obsolete rows even when the new set is empty, and replace associated
locations and current fact-stage errors. Invalidate stale verification and
dependent results when evidence or interpretation changes. Do not append
retry outputs, ignore key conflicts, or sum overlapping batch counts.
The caller chooses the authoritative page version before replacement.

Processed text is scanned line by line. Evidence is the
verbatim line or source cell. When matching a single-value cell to a longer
native line, the longer line is retained. Table row labels and column headings
can supply a metric, period or unit, including declarations such as
`Revenue (INR crore)` or a leading `Amounts in INR crore` row.
For dimension columns such as `Company` or `Region`, measure names come
from column headings. A year-shaped measure under a reporting period
remains a measure. A year header itself never inherits a monetary scale.

`locations[fact_id]` records zero-based, end-exclusive Python character offsets
`start` and `end` in PageRecord.text or the original table cell. Table positions
include `table_id`, 1-based `row` and `column`, and optional `unit_source`.
For a suppressed native occurrence, `native_span` preserves the page-text
offset pair as well. Use these references to inspect the original labels.
The location index is a stage result outside the shared FactRecord and SQL
schema. Retain it separately if exact offsets are needed after handoff.

### Overlap rules and limitations

PyMuPDF can return a table's text in PageRecord.text while pdfplumber returns
the same cells in TableRecord.rows. For example, a value of `12.50` in a row
can also appear as a line on the same page. These two representations do not
by themselves establish two independent facts.

Suppression requires a matching complete labeled row on the same original
page, either as one line or a sequence of one line per nonempty cell. Matching
normalizes whitespace and pipe separators for comparison only. The expression,
normalized value, unit and qualifier must agree, with no conflict in explicit
metrics or periods. A period inherited from a table heading requires matching
period evidence within the aligned native row before suppressing an amount.
One-to-one matches retain the table record and native span.
Repeated rows, conflicting values, isolated amounts and multiple plausible
matches are preserved. A scale inherited from a header can therefore leave two
candidates when page text alone cannot establish that scale.

A flattened row such as `Revenue 100 200` can look like one space-grouped
number. When a unique matching row proves two complete value cells, keep
each table fact with its own native span. Count the single combined native
candidate once in `duplicates_suppressed`. When the split is ambiguous,
retain the native candidate with null normalization and no inferred link.
A genuine grouped number in a single cell keeps its normal interpretation.
Without matching table evidence the parser cannot reliably infer cell breaks.

Rules target English terms, decimal points, Indian or international grouping
and common numeric or English month dates. They cannot reliably resolve
locale-dependent notation, OCR substitutions, complex merged headers, or
expressions split across prose lines. Identifier filters are heuristic.
Labeled section, page, account and phone numbers and some code patterns are
excluded. Unlabeled 10–18 digit integers without metric or unit context are
also skipped. These filters can miss real values or retain distractors.
Extraction counts do not measure completeness or truth.

## Planned pipeline

```python
from collections.abc import Iterable
from pathlib import Path

from core.config import Config
from core.models import PipelineResult

def process_documents(
    file_paths: Iterable[str | Path],
    *,
    collection_id: str | None = None,
    config: Config | None = None,
) -> PipelineResult: ...

def resume_collection(
    collection_id: str,
    *,
    retry_failed: bool = True,
    retry_partial: bool = False,
    config: Config | None = None,
) -> PipelineResult: ...
```

`core.pipeline.process_documents` uses `Config.from_env()` when `config` is
omitted. Each invocation creates a new collection, atomically registering the
collection, ingested documents, and initial ingestion errors in one SQLite
transaction. Omit `collection_id` to generate one; a supplied ID must be unused
in both SQLite and `upload_dir` to avoid mixing runs. Keep the same database
configuration when opening `CollectionReader`.

`core.pipeline.resume_collection` recovers validated upload snapshots via
`recover_documents`, inspects persisted page outcomes and extraction-stage
errors, and selectively re-extracts only pending pages (`status is None`),
failed pages (when `retry_failed=True`), and partial pages (when
`retry_partial=True`) without reparsing already-clean pages, returning the
updated `PipelineResult`.

The result contains only `collection_id`, `coverage` and `error_count`. Error
count is the number of error records across all scopes. A single failed page
may have multiple errors. Inspect coverage and errors before presenting results.

Deferred limitations:
- `P2-02`: `FactLocation` character offsets and table cell coordinates remain
  stage-level outputs in `FactExtractionResult.locations` and are not persisted
  in SQLite (`schema.sql` has no locations table).

## Record reference

Records are frozen Pydantic v2 models. Unknown fields are rejected. IDs are
opaque nonblank strings. Document, table, fact, chunk and error IDs are each
unique within their collection and record type. Do not derive identity from
a filename. All records except the coverage summary include `collection_id`.

**Citation key** is `(collection_id, document_id, page_number)`. Page, table,
fact and chunk records always include all three fields. The page number is a
strict integer starting at 1 in the original file, independent of printed
labels, extraction order, missing pages or the position in a search result.
Split multi-page tables and chunks into page-specific records.

| Model | Other fields and meaning |
| --- | --- |
| DocumentRecord | `document_id`, `source_path` string and optional nonnegative `page_count`. Null means unknown. |
| PageRecord | `status` is `processed` or `failed`. `text` defaults to an empty string. `extraction_method` is optional. A blank page can be processed successfully. |
| TableRecord | `table_id`, `extraction_method`, `rows` as ordered nonempty rows of strings or null cells. JSON uses nested arrays. Preserve original cell content and order. |
| FactRecord | `fact_id`, verbatim `evidence_text`, original `raw_value`, `extraction_method`, `verification_status` and optional fields below. |
| ChunkRecord | `chunk_id`, nonblank `text` and `chunk_index`, a zero-based ordinal within the page. Use the citation key for display. |
| ProcessingError | `error_id`, `stage`, `message` and optional `document_id`, `page_number`. A page requires a document. Omit both for collection-wide errors. |
| ProcessingCoverage | Nonnegative integer counts for discovery and page outcomes, defined below. |
| PipelineResult | Collection ID, `coverage` as ProcessingCoverage and nonnegative `error_count`. No record arrays. |

### Fact interpretation

`normalized_value`, `unit`, `metric`, `entity`, `period` and `condition` are
optional strings defaulting to null. Keep unknown context null. Preserve
exceptions and qualifiers in evidence even if no structure can be inferred.
Normalized values use strings for decimal precision, date formats and codes.
Parse with Decimal only when the value and context establish a number.

`extraction_method` is an open string, for example `deterministic` or `llm`.
Both use the same evidence fields. Verification defaults to `unverified` and
can be `verified` or `rejected`. Extraction alone does not verify a fact.
Use original page evidence to check answers and exclude rejected facts from
supporting evidence.

### Coverage

- `documents_total` counts registered inputs. `documents_without_page_count`
  counts documents whose size remains unknown.
- `pages_total` sums known document lengths. `pages_processed` and
  `pages_failed` count distinct, mutually exclusive recorded page outcomes.
- `pages_pending` is a Python property equal to total minus processed minus
  failed. It is derived and omitted from serialized JSON.
- If total is zero, no page success percentage is defined. If any document
  has unknown size, label a percentage as applying to known pages only.
  Processing coverage cannot establish fact recall or evidence accuracy.

### Sprint 6 calculation rules

Use the latest persisted outcome per (collection_id, document_id, page_number).
When replacing a page after retry, retire its superseded extraction errors
in the same transaction. Historical failures must not mark a successful retry
partial. Join current errors on all three fields and restrict this calculation
to the extraction stages `document`, `worker`, `native`, `tables` and `ocr`.
Document-only errors have no page key. Report them separately.

1. Count failed page records once, regardless of error count.
2. Count processed pages with at least one matching extraction error as partial.
   Use EXISTS or distinct page keys so multiple errors do not increase the count.
3. Count the other processed pages, including confirmed blank pages, as fully
   successful. The shared `pages_processed` count includes both full and partial.
4. Derive pending pages from known totals minus processed and failed pages.
   Sum known lengths once per document, excluding repeated copies and retries.
5. Report full and partial counts alongside ProcessingCoverage. For a positive
   known total, full success rate is full / total, processed rate is
   (full + partial) / total and attempted rate is (full + partial + failed) / total.
   Never add partial pages to `pages_processed` a second time.

For example, one fully successful page, one partial page with two errors and
one failed page give two processed pages out of three and one full success.

## Repository access

Type consumers against `CollectionReader`. Developer A will provide a concrete
reader bound to a database and collection. No factory or SQL reader is implemented
yet. The following consumer can be written and tested with fixtures today.

```python
from collections.abc import Iterator
from repository.contracts import CollectionReader

def citation_texts(reader: CollectionReader) -> Iterator[tuple[str, int, str]]:
    for page in reader.iter_pages():
        if page.status == "processed":
            yield page.document_id, page.page_number, page.text
```

| Reader member | Planned behavior |
| --- | --- |
| `collection_id` | Bound collection ID, matching the pipeline result |
| `iter_documents()` | Stream DocumentRecord values including discovery failures |
| `iter_pages()` | Stream PageRecord values including failed pages |
| `get_page(document_id, page_number)` | Retrieve one PageRecord for verification, raising KeyError for an absent record |
| `iter_tables()` | Stream TableRecord values with decoded rows |
| `iter_facts()` | Stream FactRecord values including verification status |
| `iter_chunks()` | Stream ChunkRecord values for indexing |
| `iter_errors()` | Stream ProcessingError values at every scope |
| `get_coverage()` | Return a ProcessingCoverage snapshot |

Page, table, fact and chunk iterators accept an optional keyword
`document_id=` filter. Keep the collection ID, document ID, page number and
chunk ID with each index entry. Fetch the original page for a search hit and
display its document and page number. Avoid loading the full corpus into a list.
