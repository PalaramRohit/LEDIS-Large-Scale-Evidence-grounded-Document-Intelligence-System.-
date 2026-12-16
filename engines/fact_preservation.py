"""Deterministic, page-local fact preservation for one extraction batch."""

import json
import re
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from time import perf_counter
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid5

from core.config import Config
from core.models import Contract, FactRecord, PageRecord, PageSource, ProcessingError, TableRecord
from engines import fact_rules as rules

if TYPE_CHECKING:
    from engines.extraction import ExtractionResult


class FactLocation(Contract):
    """Zero-based half-open character spans and optional 1-based table coordinates."""

    start: int
    end: int
    table_id: str | None = None
    row: int | None = None
    column: int | None = None
    unit_source: str | None = None
    native_span: tuple[int, int] | None = None


class FactStats(Contract):
    """Counts for this batch only. These do not measure recall."""

    pages: int
    tables: int
    candidates: int
    duplicates_suppressed: int
    facts_extracted: int
    errors: int


class FactExtractionResult(Contract):
    """Facts and a coordinate index keyed by fact ID, ready for incremental use."""

    facts: tuple[FactRecord, ...]
    locations: dict[str, FactLocation]
    errors: tuple[ProcessingError, ...]
    stats: FactStats
    duration_seconds: float


_METRIC = re.compile(
    r"\b(revenue|expenditure|net profit|profit|loss|sales|income|expenses|cost|"
    r"turnover|interest rate|margin|tax|balance|capacity|distance|weight)"
    r"\s*(?:(?:was|is|of|at)\s+|[:=]\s*)?$", re.I
)
_GENERIC = re.compile(r"metric|item|particulars|description|amount|value|period|year|date|unit|name", re.I)
_DIMENSION = re.compile(r"(?:company|entity|region|department|segment|country|product|name)(?: name)?", re.I)
_TIME_COLUMN = re.compile(r"fy|year|period|fiscal year|financial year|reporting period", re.I)
_PARENS = re.compile(r"\(([^()]++)\)\s*$")
_UNIT_PREFIX = re.compile(r"^(?:(?:amounts?|figures?|values?|units?)\s+)?in\s+", re.I)
_SEP = re.compile(r"[\s|]+")
_WORD = re.compile(r"[^\s|]+")
_SPACE_GROUP = re.compile(r"\d\s+\d")
_LINES = re.compile(r"[^\r\n]+")
_LONG_ID = re.compile(r"\d{10,18}")


def _key(source: PageSource) -> tuple[str, str, int]:
    return source.collection_id, source.document_id, source.page_number


def _identifier(*parts: object) -> str:
    return uuid5(NAMESPACE_URL, json.dumps(parts, ensure_ascii=True)).hex


def _canonical(text: str) -> str:
    return _SEP.sub(" ", text).strip()


def _declaration(label: str) -> re.Match | None:
    """Accept only an entire unit declaration or one explicitly in parentheses."""
    suffix = _PARENS.search(label)
    content = suffix[1] if suffix else label
    content = _UNIT_PREFIX.sub("", content.strip())
    return rules.DECLARATION.fullmatch(content) if content else None


def _label(text: str) -> str | None:
    value = _PARENS.sub("", text).strip() if _declaration(text) else text.strip()
    if (not any(char.isalpha() for char in value) or _GENERIC.fullmatch(value)
            or rules.PERIOD.fullmatch(value) or _declaration(value)
            or rules.TOKEN.fullmatch(value)):
        return None
    return value


@dataclass(frozen=True)
class _Cell:
    row: int
    column: int
    metric: str | None
    period: str | None
    declaration: re.Match | None


@dataclass
class _Candidate:
    fact: FactRecord
    location: FactLocation

    def signature(self) -> tuple:
        fact = self.fact
        return (_canonical(fact.raw_value), fact.normalized_value, fact.unit, fact.condition)


@dataclass
class _Line:
    key: str
    candidates: list[_Candidate]
    start: int


def _cell_spans(line: _Line, cells: list[str], candidates: list[_Candidate]) -> dict:
    """Map complete cell values to native spans after whole-row alignment."""
    words = list(_WORD.finditer(line.candidates[0].fact.evidence_text))
    by_column = {c.location.column: c for c in candidates}
    spans = {}
    cursor = 0
    for column, cell in enumerate(cells, 1):
        width = len(_WORD.findall(cell))
        if not width:
            continue
        start = line.start + words[cursor].start()
        cursor += width
        end = line.start + words[cursor - 1].end()
        candidate = by_column.get(column)
        spans[start] = (end, candidate if candidate and candidate.fact.raw_value == cell else None)
    return spans


def _split_groups(line: _Line, cells: list[str], candidates: list[_Candidate],
                  splits: dict, unique: bool) -> None:
    """Reject space-grouped numbers spanning distinct cells of an aligned row."""
    spans = None
    for native in line.candidates:
        if not _SPACE_GROUP.search(native.fact.raw_value):
            continue
        if spans is None:
            spans = _cell_spans(line, cells, candidates)
            boundaries = list(spans)
        start, end = native.location.start, native.location.end
        next_cell = bisect_right(boundaries, start)
        if next_cell == len(boundaries) or boundaries[next_cell] >= end:
            continue
        parts = []
        while start in spans:
            stop, candidate = spans[start]
            if not candidate or stop > end:
                break
            parts.append((candidate, (start, stop)))
            if stop == end:
                break
            start = stop + 1
        fid = native.fact.fact_id
        if unique and fid not in splits and len(parts) > 1 and parts[-1][1][1] == end:
            splits[fid] = parts
        else:
            splits[fid] = None


@dataclass
class _PageIndex:
    """Index complete lines and reject ambiguous occurrences without pairwise searches."""

    lines: list[_Line] = field(default_factory=list)
    positions: dict[str, int | None] = field(default_factory=dict)
    grouped: dict[str, list[_Line]] = field(default_factory=dict)
    ambiguous_layouts: set[tuple[str, ...]] = field(default_factory=set)

    def add(self, line: _Line) -> None:
        if line.key:
            if any(_SPACE_GROUP.search(c.fact.raw_value) for c in line.candidates):
                self.grouped.setdefault(line.key, []).append(line)
            self.positions[line.key] = None if line.key in self.positions else len(self.lines)
            self.lines.append(line)

    def match_row(self, cells: list[str], candidates: list[_Candidate], splits: dict) -> list[_Candidate]:
        # A naked number is never sufficient evidence of a shared occurrence.
        tokens = [_canonical(cell) for cell in cells if cell.strip()]
        if len(tokens) < 2:
            return []
        key = " ".join(tokens)
        full = self.positions.get(key)
        start = self.positions.get(tokens[0])
        vertical = self.lines[start:start + len(tokens)] if start is not None else []
        separate = [line.key for line in vertical] == tokens
        unique = full is not None and not separate and not (tokens[0] in self.positions and start is None)
        if key in self.grouped and tuple(tokens) not in self.ambiguous_layouts:
            for line in self.grouped[key]:
                _split_groups(line, cells, candidates, splits, unique)
            if not unique:
                self.ambiguous_layouts.add(tuple(tokens))
        if not any(c.isalpha() for c in tokens[0]):
            return []
        if key in self.positions:
            if not unique:
                return []
            return self.lines[full].candidates
        return [c for line in vertical for c in line.candidates] if separate else []


def _unique(candidates: list[_Candidate]) -> dict:
    by_value = {}
    for candidate in candidates:
        key = candidate.signature()
        by_value[key] = None if key in by_value else candidate
    return by_value


def _link(native: list[_Candidate], cells: list[_Candidate], links: dict) -> None:
    """Propose one-to-one matches. A second possible table target cancels the link."""
    indexed = _unique(native)
    periods = {c.fact.period for c in native if c.fact.period}
    for key, table in _unique(cells).items():
        page = indexed.get(key)
        if not page or not table:
            continue
        # A column header alone cannot establish the period of a native
        # occurrence. An explicit period in this same matched row can.
        if table.fact.period and not page.fact.period and periods != {table.fact.period}:
            continue
        if any(a and b and a != b for a, b in (
            (page.fact.metric, table.fact.metric), (page.fact.period, table.fact.period)
        )):
            continue
        fid = page.fact.fact_id
        links[fid] = None if fid in links else (page, table)


class _Collector:
    """Accumulate only the current extraction batch, keeping errors with the citation."""

    def __init__(self) -> None:
        self.errors: list[ProcessingError] = []
        self.candidates: list[_Candidate] = []
        self.links: dict[str, tuple[_Candidate, _Candidate] | None] = {}
        self.splits: dict[str, list[tuple[_Candidate, tuple[int, int]]] | None] = {}

    def error(self, source: PageSource, position: tuple, exc: Exception) -> None:
        self.errors.append(ProcessingError(
            collection_id=source.collection_id, document_id=source.document_id,
            page_number=source.page_number, stage="fact_preservation",
            error_id=_identifier("fact-error", _key(source), position),
            message=f"{position}: {type(exc).__name__}: {exc}",
        ))

    def scan(self, source: PageSource, text: str, offset: int = 0,
             cell: _Cell | None = None) -> list[_Candidate]:
        found = []
        table_id = source.table_id if isinstance(source, TableRecord) else None
        for match in rules.TOKEN.finditer(text):
            if match["skip"]:
                continue
            start, end = offset + match.start(), offset + match.end()
            position = (table_id, cell.row if cell else None, cell.column if cell else None,
                        start, end)
            try:
                declaration = cell.declaration if cell else None
                value, unit = rules.normalize(match, declaration)
                metric = cell.metric if cell else None
                if not cell:
                    label = _METRIC.search(text, max(0, match.start() - 72), match.start())
                    metric = label[1] if label else None
                if unit == "year" and (metric or (cell and cell.period)) and not match["number2"]:
                    # A four-digit measure under an explicit label is not a date.
                    unit = None
                if _LONG_ID.fullmatch(match[0]) and not (metric or declaration):
                    continue
                temporal = unit in ("date", "year", "period")
                period = cell.period if cell and not temporal else None
                if unit in ("year", "period"):
                    period = match["period"] or value
                qualifiers = [q for q in (match["qualifier"], match["suffix"]) if q]
                fact = FactRecord(
                    collection_id=source.collection_id, document_id=source.document_id,
                    page_number=source.page_number,
                    fact_id=_identifier("deterministic", _key(source), position, match[0]),
                    evidence_text=text, raw_value=match[0], normalized_value=value, unit=unit,
                    metric=metric if unit not in ("period", "year") else None,
                    period=period, condition=" ".join(qualifiers) or None,
                    extraction_method="deterministic",
                )
                location = FactLocation(
                    start=start, end=end, table_id=table_id, row=position[1], column=position[2],
                    unit_source=declaration[0] if declaration and not temporal else None,
                )
                found.append(_Candidate(fact, location))
            except Exception as exc:
                self.error(source, position, exc)
        self.candidates.extend(found)
        return found

    def page(self, page: PageRecord) -> _PageIndex:
        index = _PageIndex()
        for line in _LINES.finditer(page.text):
            index.add(_Line(_canonical(line[0]), self.scan(page, line[0], line.start()), line.start()))
        return index

    def table(self, table: TableRecord, index: _PageIndex | None) -> None:
        if not table.rows:
            self.error(table, (table.table_id,), ValueError("Missing table rows"))
            return
        headers = table.rows[0] if isinstance(table.rows[0], (list, tuple)) else ()
        first = headers[0] if headers and isinstance(headers[0], str) else ""
        global_unit = _declaration(first) if not _label(first) else None
        header_number = 1
        if global_unit and not any(headers[1:]) and len(table.rows) > 1:
            headers = table.rows[1] if isinstance(table.rows[1], (list, tuple)) else ()
            header_number = 2
        for r, row in enumerate(table.rows, start=1):
            if not isinstance(row, (tuple, list)) or not row:
                self.error(table, (table.table_id, r), ValueError("Invalid row"))
                continue
            values = [v.strip() if isinstance(v, str) else "" for v in row]
            label = values[0]
            if r > header_number and (
                (_GENERIC.fullmatch(label) and any(
                    rules.PERIOD.fullmatch(_PARENS.sub("", v).strip()) for v in values[1:]))
                or (_DIMENSION.fullmatch(label) and any(_label(v) for v in values[1:]))
            ):
                headers, header_number = row, r
            if r > header_number and rules.PERIOD.fullmatch(label) and not any(values[1:]):
                # A standalone period starts a new section of the same table.
                headers, header_number = (label,) * len(headers), r
            headings = [v.strip() if isinstance(v, str) else "" for v in headers]
            is_header = r == header_number and (
                not label or _GENERIC.fullmatch(label) or _DIMENSION.fullmatch(label)
                or _TIME_COLUMN.fullmatch(label)
            )
            periods = {
                i: v for i, v in enumerate(values) if rules.PERIOD.fullmatch(v)
                and (not v.isdecimal() or is_header or i == 0
                     or (i < len(headings) and _TIME_COLUMN.fullmatch(headings[i])))
            }
            row_periods = list(periods.values())
            row_period = row_periods[0] if len(row_periods) == 1 else None
            dimension = headings and _DIMENSION.fullmatch(headings[0])
            row_metric = None if dimension or is_header else _label(label)
            row_unit = _declaration(label)
            candidates = []
            for c, raw in enumerate(row, start=1):
                if raw is None:
                    continue
                if not isinstance(raw, str):
                    self.error(table, (table.table_id, r, c), ValueError("Invalid cell type"))
                    continue
                header = headings[c-1] if r > header_number and c <= len(headings) else ""
                if rules.ID_LABEL.fullmatch(header) or (c > 1 and rules.ID_LABEL.fullmatch(label)):
                    continue
                column_unit = _declaration(header)
                heading = _PARENS.sub("", header).strip() if column_unit else header
                period = heading if rules.PERIOD.fullmatch(heading) else row_period
                metric = (row_metric if c > 1 else None) or _label(header)
                if c-1 in periods or is_header:
                    cell = _Cell(r, c, None, None, None)
                else:
                    cell = _Cell(r, c, metric, period, row_unit or column_unit or global_unit)
                candidates.extend(self.scan(table, raw, cell=cell))
            if index and candidates:
                native = index.match_row(values, candidates, self.splits)
                _link(native, candidates, self.links)


def extract_facts(
    pages: Iterable[PageRecord], tables: Iterable[TableRecord] = (), *, config: Config | None = None,
) -> FactExtractionResult:
    """Extract one complete batch. Config is reserved for the shared pipeline interface."""
    start = perf_counter()
    collector = _Collector()
    indexes: dict[tuple, _PageIndex] = {}
    seen = {}
    for page in pages:
        key = _key(page)
        if key in seen:
            if seen[key] != page:
                raise ValueError(f"Conflicting page inputs for {key}")
            continue
        seen[key] = page
        indexes[key] = collector.page(page)
    table_count = 0
    for table in tables:
        key = (*_key(table), table.table_id)
        if key in seen:
            if seen[key] != table:
                raise ValueError(f"Conflicting table inputs for {key}")
            continue
        seen[key] = table
        collector.table(table, indexes.get(_key(table)))
        table_count += 1
    suppressed = set()
    for native in collector.candidates:
        fid = native.fact.fact_id
        if fid not in collector.splits:
            continue
        parts = collector.splits[fid]
        if not parts or fid in collector.links:
            # Competing layouts or incomplete cells cannot justify a scalar or a link.
            collector.links.pop(fid, None)
            native.fact = native.fact.model_copy(update={"normalized_value": None})
            continue
        suppressed.add(fid)
        for part, span in parts:
            part.location = part.location.model_copy(update={"native_span": span})
    for pair in collector.links.values():
        if pair is None:
            continue
        page, table = pair
        suppressed.add(page.fact.fact_id)
        # Keep an exact prose line when it contains both the value and extra context.
        if (table.fact.evidence_text == table.fact.raw_value
                and table.fact.raw_value == page.fact.raw_value):
            table.fact = table.fact.model_copy(update={"evidence_text": page.fact.evidence_text})
        table.location = table.location.model_copy(update={
            "native_span": (page.location.start, page.location.end),
        })
    kept = [c for c in collector.candidates if c.fact.fact_id not in suppressed]
    stats = FactStats(
        pages=len(indexes), tables=table_count, candidates=len(collector.candidates),
        duplicates_suppressed=len(suppressed), facts_extracted=len(kept), errors=len(collector.errors),
    )
    return FactExtractionResult(
        facts=tuple(c.fact for c in kept), locations={c.fact.fact_id: c.location for c in kept},
        errors=tuple(collector.errors), stats=stats, duration_seconds=perf_counter() - start,
    )


def iter_fact_batches(
    batches: Iterable["ExtractionResult"], *, config: Config | None = None,
) -> Iterator[FactExtractionResult]:
    """Consume Sprint 2 batches lazily. Extraction errors stay on the upstream batch."""
    for batch in batches:
        yield extract_facts(batch.pages, batch.tables, config=config)
