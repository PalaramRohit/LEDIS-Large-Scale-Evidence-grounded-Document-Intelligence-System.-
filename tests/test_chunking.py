"""Targeted tests for page-local chunking."""

from pydantic import ValidationError
import pytest

from core.config import Config
from core.models import PageRecord
from engines.chunking import chunk_page, chunk_pages


def _page(text: str, *, page_number: int = 1, document_id: str = "doc1",
          status: str = "processed") -> PageRecord:
    return PageRecord(
        collection_id="col1",
        document_id=document_id,
        page_number=page_number,
        status=status,
        text=text,
        extraction_method="native" if status == "processed" else None,
    )


def test_empty_blank_and_failed_pages_produce_no_chunks():
    cfg = Config()
    assert chunk_page(_page(""), config=cfg).chunks == ()
    assert chunk_page(_page("   \n\t  "), config=cfg).chunks == ()
    assert chunk_page(_page("some text", status="failed"), config=cfg).chunks == ()


def test_short_page_single_chunk_and_exact_offsets():
    text = "Revenue was USD 120 million in FY2024."
    res = chunk_page(_page(text))
    assert len(res.chunks) == 1
    chunk = res.chunks[0]
    assert chunk.chunk_index == 0
    assert chunk.text == text
    span = res.locations[chunk.chunk_id]
    assert text[span.start:span.end] == chunk.text


def test_long_page_respects_size_overlap_and_deterministic_ids():
    text = ("Alpha beta gamma delta epsilon. " * 100).strip()
    cfg = Config(chunk_size=1200, chunk_overlap=150)
    res1 = chunk_pages([_page(text)], config=cfg)
    res2 = chunk_pages([_page(text)], config=cfg)

    assert len(res1.chunks) >= 3
    assert [c.chunk_id for c in res1.chunks] == [c.chunk_id for c in res2.chunks]
    assert [c.chunk_index for c in res1.chunks] == list(range(len(res1.chunks)))

    for prev, nxt in zip(res1.chunks, res1.chunks[1:]):
        assert len(prev.text) <= cfg.chunk_size
        assert len(nxt.text) <= cfg.chunk_size
        s_prev = res1.locations[prev.chunk_id]
        s_nxt = res1.locations[nxt.chunk_id]
        assert text[s_prev.start:s_prev.end] == prev.text
        assert text[s_nxt.start:s_nxt.end] == nxt.text
        assert s_prev.end - s_nxt.start == cfg.chunk_overlap


def test_never_combines_pages_or_documents_and_handles_no_whitespace():
    p1 = _page("Page one text.", page_number=1, document_id="d1")
    p2 = _page("Page two text.", page_number=2, document_id="d1")
    p3 = _page("X" * 2500, page_number=1, document_id="d2")
    res = chunk_pages([p1, p2, p3])
    assert [(c.document_id, c.page_number, c.chunk_index) for c in res.chunks[:2]] == [
        ("d1", 1, 0),
        ("d1", 2, 0),
    ]
    d2_chunks = [c for c in res.chunks if c.document_id == "d2"]
    assert len(d2_chunks) == 3
    assert all(len(c.text) <= 1200 for c in d2_chunks)


def test_duplicate_and_conflicting_pages():
    p = _page("Same text", page_number=1)
    assert len(chunk_pages([p, p]).chunks) == 1
    p_conflict = _page("Different text", page_number=1)
    with pytest.raises(ValueError, match="Conflicting PageRecord"):
        chunk_pages([p, p_conflict])


def test_invalid_chunk_config_rejected():
    with pytest.raises(ValidationError):
        Config(chunk_size=100, chunk_overlap=100)
    with pytest.raises(ValidationError):
        Config(chunk_size=0, chunk_overlap=0)
