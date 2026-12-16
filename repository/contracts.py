"""Planned read-only integration surface. No SQLite reader in Sprint 0."""

from collections.abc import Iterator
from typing import Protocol

from core.models import (
    ChunkRecord,
    DocumentRecord,
    FactRecord,
    PageRecord,
    ProcessingCoverage,
    ProcessingError,
    TableRecord,
)


class CollectionReader(Protocol):
    """A reader bound to one database and collection, with lazy record access."""

    @property
    def collection_id(self) -> str: ...

    def iter_documents(self) -> Iterator[DocumentRecord]: ...

    def iter_pages(self, *, document_id: str | None = None) -> Iterator[PageRecord]: ...

    def get_page(self, document_id: str, page_number: int) -> PageRecord: ...

    def iter_tables(self, *, document_id: str | None = None) -> Iterator[TableRecord]: ...

    def iter_facts(self, *, document_id: str | None = None) -> Iterator[FactRecord]: ...

    def iter_chunks(self, *, document_id: str | None = None) -> Iterator[ChunkRecord]: ...

    def iter_errors(self) -> Iterator[ProcessingError]: ...

    def get_coverage(self) -> ProcessingCoverage: ...
