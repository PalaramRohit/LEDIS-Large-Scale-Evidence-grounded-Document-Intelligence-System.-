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
```

The import path is `core.pipeline.process_documents`. Calling it currently raises
`NotImplementedError` without opening files. The planned synchronous call will
use `Config.from_env()` when config is omitted. Each invocation creates a new
collection. Omit the ID to generate one. A supplied ID must be unused to avoid
mixing runs. Keep the same database configuration when opening the reader.

The result contains only `collection_id`, `coverage` and `error_count`. Error
count is the number of error records across all scopes. A single failed page
may have multiple errors. Inspect coverage and errors before presenting results.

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
