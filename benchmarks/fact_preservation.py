"""Run python -m benchmarks.fact_preservation for a synthetic, in-memory check."""

import json
from collections import Counter
from pathlib import Path
from time import perf_counter

from core.models import PageRecord, TableRecord
from engines.fact_preservation import extract_facts


def fixture_scores() -> None:
    """Score lexical matches and exact context with source associations separately."""
    fixture = Path(__file__).resolve().parents[1] / "tests" / "fact_truth.json"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    page = PageRecord(collection_id="test", document_id="budget", page_number=7,
                      status="processed", text=data["text"])
    result = extract_facts([page])
    expected = Counter(map(tuple, data["expected"]))
    actual = Counter((f.raw_value, f.normalized_value, f.unit, f.condition)
                     for f in result.facts)
    correct = (expected & actual).total()
    print(f"prose fixture: matched={correct} emitted={actual.total()} expected={expected.total()} "
          f"precision={correct / max(1, actual.total()):.2%} recall={correct / expected.total():.2%}")
    matched = emitted = total = errors = 0
    for case in data["context_cases"]:
        src = dict(collection_id="test", document_id="budget", page_number=7)
        pages = [PageRecord(**src, text=case["text"], status="processed")] if case["text"] else []
        tables = [TableRecord(**src, table_id="grid", rows=case["rows"],
                              extraction_method="fixture")] if "rows" in case else []
        result = extract_facts(pages, tables)
        observed = Counter()
        for fact in result.facts:
            record = fact.model_dump() | result.locations[fact.fact_id].model_dump(mode="json")
            observed[json.dumps([record[key] for key in data["context_fields"]])] += 1
        target = Counter(map(json.dumps, case["expected"]))
        matched += (observed & target).total()
        emitted += observed.total()
        total += target.total()
        errors += len(result.errors)
    print(f"context fixture: matched={matched} emitted={emitted} expected={total} errors={errors}")


def main() -> None:
    """Measure only fact extraction, excluding PDF parsing and fixture generation."""
    fixture_scores()
    count = duplicates = errors = 0
    elapsed = 0.0
    for first in range(1, 1001, 25):
        pages, tables = [], []
        for n in range(first, first + 25):
            src = dict(collection_id="benchmark", document_id="report", page_number=n)
            rows = [("Revenue", f"USD {n} million"), ("Expenditure", f"USD {n} million")]
            text = "\n".join(" | ".join(row) for row in rows)
            text += ("\nFY2024-25\nMargin: 18.5%\nDeadline: 31 March 2026"
                     "\nCapacity: at least 25 MW\nDuration: 10-20 days\nSpread: 250 basis points")
            pages.append(PageRecord(**src, text=text, status="processed"))
            tables.append(TableRecord(**src, table_id=f"t{n}", rows=rows, extraction_method="fixture"))
        start = perf_counter()
        result = extract_facts(pages, tables)
        elapsed += perf_counter() - start
        count += result.stats.facts_extracted
        duplicates += result.stats.duplicates_suppressed
        errors += len(result.errors)
    print(f"pages=1000 batch=25 seconds={elapsed:.3f} facts={count} "
          f"duplicates_suppressed={duplicates} errors={errors}")


if __name__ == "__main__":
    main()
