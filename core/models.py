"""Validated, immutable records shared by the processing and intelligence layers."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

# Test for meaningful content without stripping whitespace from source evidence.
NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]
PageNumber = Annotated[int, Field(strict=True, ge=1)]
Count = Annotated[int, Field(strict=True, ge=0)]


class Contract(BaseModel):
    """Reject misspelled fields and invalid changes after validation."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class DocumentRecord(Contract):
    """A source file. A missing count means page discovery failed or is pending."""

    collection_id: NonBlank
    document_id: NonBlank
    source_path: NonBlank
    page_count: Count | None = None


class PageSource(Contract):
    """Stable citation coordinates within a collection."""

    collection_id: NonBlank
    document_id: NonBlank
    page_number: PageNumber


class PageRecord(PageSource):
    """One original page, including failed attempts and valid blank pages."""

    status: Literal["processed", "failed"]
    text: str = ""
    extraction_method: NonBlank | None = None


class TableRecord(PageSource):
    """One page-local table, with rows in source order and null for missing cells."""

    table_id: NonBlank
    rows: Annotated[tuple[tuple[str | None, ...], ...], Field(min_length=1)]
    extraction_method: NonBlank

    @model_validator(mode="after")
    def validate_rows(self) -> Self:
        if any(not row for row in self.rows):
            raise ValueError("Each row needs at least one cell")
        return self


class FactRecord(PageSource):
    """Verbatim evidence plus optional, explicitly supported interpretation."""

    fact_id: NonBlank
    evidence_text: NonBlank
    raw_value: NonBlank
    normalized_value: NonBlank | None = None
    unit: NonBlank | None = None
    metric: NonBlank | None = None
    entity: NonBlank | None = None
    period: NonBlank | None = None
    condition: NonBlank | None = None
    extraction_method: NonBlank
    verification_status: Literal["unverified", "verified", "rejected"] = "unverified"


class ChunkRecord(PageSource):
    """A nonempty retrieval unit contained within a single original page."""

    chunk_id: NonBlank
    chunk_index: Count
    text: NonBlank


class ProcessingError(Contract):
    """A failure scoped to a collection, document or original page."""

    collection_id: NonBlank
    error_id: NonBlank
    document_id: NonBlank | None = None
    page_number: PageNumber | None = None
    stage: NonBlank
    message: NonBlank

    @model_validator(mode="after")
    def validate_location(self) -> Self:
        if self.page_number is not None and self.document_id is None:
            raise ValueError("A page error requires a document_id")
        return self


class ProcessingCoverage(Contract):
    """Snapshot of discovery and processing outcomes, independent of fact recall."""

    documents_total: Count
    documents_without_page_count: Count
    pages_total: Count
    pages_processed: Count
    pages_failed: Count

    @model_validator(mode="after")
    def validate_counts(self) -> Self:
        if self.documents_without_page_count > self.documents_total:
            raise ValueError("Unknown page counts exceed the document count")
        if self.documents_without_page_count == self.documents_total and self.pages_total:
            raise ValueError("No documents with known page counts")
        if self.pages_processed + self.pages_failed > self.pages_total:
            raise ValueError("Page outcomes exceed discovered pages")
        return self

    @property
    def pages_pending(self) -> int:
        """Discovered pages that have no recorded outcome yet."""
        return self.pages_total - self.pages_processed - self.pages_failed


class PipelineResult(Contract):
    """Lightweight handoff. Read evidence and error details from the repository."""

    collection_id: NonBlank
    coverage: ProcessingCoverage
    error_count: Count
