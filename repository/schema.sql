-- Apply inside a single writer transaction with foreign keys enabled.
CREATE TABLE IF NOT EXISTS collections (
    collection_id TEXT PRIMARY KEY CHECK (length(trim(collection_id)) > 0),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
) STRICT;

CREATE TABLE IF NOT EXISTS documents (
    collection_id TEXT NOT NULL REFERENCES collections(collection_id),
    document_id TEXT NOT NULL,
    source_path TEXT NOT NULL,
    page_count INTEGER CHECK (page_count >= 0),
    PRIMARY KEY (collection_id, document_id)
) STRICT;

CREATE TABLE IF NOT EXISTS pages (
    collection_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    page_number INTEGER NOT NULL CHECK (page_number >= 1),
    status TEXT NOT NULL CHECK (status IN ('processed', 'failed')),
    text TEXT NOT NULL DEFAULT '',
    extraction_method TEXT,
    PRIMARY KEY (collection_id, document_id, page_number),
    FOREIGN KEY (collection_id, document_id)
        REFERENCES documents(collection_id, document_id)
) STRICT;

CREATE TABLE IF NOT EXISTS extracted_tables (
    collection_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    page_number INTEGER NOT NULL,
    table_id TEXT NOT NULL,
    rows_json TEXT NOT NULL CHECK (json_valid(rows_json)
        AND json_type(rows_json) = 'array' AND json_array_length(rows_json) > 0),
    extraction_method TEXT NOT NULL,
    PRIMARY KEY (collection_id, table_id),
    FOREIGN KEY (collection_id, document_id, page_number)
        REFERENCES pages(collection_id, document_id, page_number)
) STRICT;

CREATE TABLE IF NOT EXISTS facts (
    collection_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    page_number INTEGER NOT NULL,
    fact_id TEXT NOT NULL,
    evidence_text TEXT NOT NULL CHECK (length(evidence_text) > 0),
    raw_value TEXT NOT NULL CHECK (length(raw_value) > 0),
    normalized_value TEXT,
    unit TEXT,
    metric TEXT,
    entity TEXT,
    period TEXT,
    condition TEXT,
    extraction_method TEXT NOT NULL,
    verification_status TEXT NOT NULL DEFAULT 'unverified'
        CHECK (verification_status IN ('unverified', 'verified', 'rejected')),
    PRIMARY KEY (collection_id, fact_id),
    FOREIGN KEY (collection_id, document_id, page_number)
        REFERENCES pages(collection_id, document_id, page_number)
) STRICT;

CREATE TABLE IF NOT EXISTS chunks (
    collection_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    page_number INTEGER NOT NULL,
    chunk_id TEXT NOT NULL,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    text TEXT NOT NULL CHECK (length(text) > 0),
    PRIMARY KEY (collection_id, chunk_id),
    UNIQUE (collection_id, document_id, page_number, chunk_index),
    FOREIGN KEY (collection_id, document_id, page_number)
        REFERENCES pages(collection_id, document_id, page_number)
) STRICT;

CREATE TABLE IF NOT EXISTS processing_errors (
    collection_id TEXT NOT NULL REFERENCES collections(collection_id),
    error_id TEXT NOT NULL,
    document_id TEXT,
    page_number INTEGER CHECK (page_number >= 1),
    stage TEXT NOT NULL,
    message TEXT NOT NULL,
    PRIMARY KEY (collection_id, error_id),
    CHECK (page_number IS NULL OR document_id IS NOT NULL),
    -- The document FK still applies when the page is null.
    FOREIGN KEY (collection_id, document_id)
        REFERENCES documents(collection_id, document_id),
    FOREIGN KEY (collection_id, document_id, page_number)
        REFERENCES pages(collection_id, document_id, page_number)
) STRICT;

CREATE INDEX IF NOT EXISTS pages_by_status ON pages(collection_id, status);
CREATE INDEX IF NOT EXISTS tables_by_page
    ON extracted_tables(collection_id, document_id, page_number);
CREATE INDEX IF NOT EXISTS facts_by_page ON facts(collection_id, document_id, page_number);
CREATE INDEX IF NOT EXISTS facts_by_metric ON facts(collection_id, metric, period);
CREATE INDEX IF NOT EXISTS errors_by_page
    ON processing_errors(collection_id, document_id, page_number);
