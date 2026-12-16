"""Page-local character chunking with deterministic IDs and source offsets."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator

from pydantic import Field

from core.config import Config
from core.models import ChunkRecord, Contract, Count, PageRecord

_NAMESPACE = uuid.UUID("c7f5a3e1-4b28-4d9a-8c1e-6f0a2b3d4e5f")


class ChunkSpan(Contract):
    """Zero-based, end-exclusive character offsets within PageRecord.text."""

    start: Count
    end: Count


class ChunkingResult(Contract):
    """Validated page-local chunks and their original page-text offsets."""

    chunks: tuple[ChunkRecord, ...] = ()
    locations: dict[str, ChunkSpan] = Field(default_factory=dict)


def _chunk_id(
    collection_id: str,
    document_id: str,
    page_number: int,
    chunk_index: int,
    start: int,
    end: int,
) -> str:
    key = f"{collection_id}\0{document_id}\0{page_number}\0{chunk_index}\0{start}\0{end}"
    return uuid.uuid5(_NAMESPACE, key).hex


def _validate_window(chunk_size: int, chunk_overlap: int) -> None:
    if chunk_size < 1:
        raise ValueError("chunk_size must be at least 1")
    if chunk_overlap < 0:
        raise ValueError("chunk_overlap must be nonnegative")
    if chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be smaller than chunk_size")


def _iter_spans(text: str, chunk_size: int, chunk_overlap: int) -> Iterator[tuple[int, int]]:
    length = len(text)
    if length == 0:
        return
    start = 0
    min_advance = chunk_overlap + 1
    while start < length:
        end = min(start + chunk_size, length)
        if end < length:
            # Prefer a whitespace break near the window end while guaranteeing forward progress.
            search_from = max(start + min_advance, end - min(120, chunk_size // 4))
            split_at = -1
            for idx in range(end, search_from - 1, -1):
                if idx < length and text[idx].isspace():
                    split_at = idx
                    break
            if split_at >= start + min_advance and text[start:split_at].strip():
                end = split_at
        if text[start:end].strip():
            yield start, end
        if end >= length:
            break
        next_start = end - chunk_overlap
        if next_start <= start:
            next_start = start + 1
        start = next_start


def chunk_page(
    page: PageRecord,
    *,
    config: Config | None = None,
) -> ChunkingResult:
    """Split a single processed PageRecord into page-local ChunkRecord items."""
    cfg = config or Config.from_env()
    _validate_window(cfg.chunk_size, cfg.chunk_overlap)
    if page.status != "processed" or not page.text.strip():
        return ChunkingResult()

    chunks: list[ChunkRecord] = []
    locations: dict[str, ChunkSpan] = {}
    for chunk_index, (start, end) in enumerate(
        _iter_spans(page.text, cfg.chunk_size, cfg.chunk_overlap)
    ):
        cid = _chunk_id(
            page.collection_id,
            page.document_id,
            page.page_number,
            chunk_index,
            start,
            end,
        )
        chunks.append(
            ChunkRecord(
                collection_id=page.collection_id,
                document_id=page.document_id,
                page_number=page.page_number,
                chunk_id=cid,
                chunk_index=chunk_index,
                text=page.text[start:end],
            )
        )
        locations[cid] = ChunkSpan(start=start, end=end)
    return ChunkingResult(chunks=tuple(chunks), locations=locations)


def chunk_pages(
    pages: Iterable[PageRecord],
    *,
    config: Config | None = None,
) -> ChunkingResult:
    """Chunk an iterable of PageRecord values without crossing page or document boundaries."""
    cfg = config or Config.from_env()
    _validate_window(cfg.chunk_size, cfg.chunk_overlap)

    seen: dict[tuple[str, str, int], PageRecord] = {}
    chunks: list[ChunkRecord] = []
    locations: dict[str, ChunkSpan] = {}

    for page in pages:
        key = (page.collection_id, page.document_id, page.page_number)
        previous = seen.get(key)
        if previous is not None:
            if previous != page:
                raise ValueError(f"Conflicting PageRecord versions for {key}")
            continue
        seen[key] = page
        result = chunk_page(page, config=cfg)
        chunks.extend(result.chunks)
        locations.update(result.locations)

    return ChunkingResult(chunks=tuple(chunks), locations=locations)
