"""Deterministic facts, evidence coordinates and conservative overlap handling."""

import json
from collections import Counter
from pathlib import Path

import pymupdf
import pytest

from core.config import Config
from core.models import FactRecord, PageRecord, TableRecord
from engines import fact_rules
from engines.extraction import iter_extraction_batches
from engines.fact_preservation import extract_facts, iter_fact_batches
from engines.ingestion import ingest_documents

SOURCE = dict(collection_id="test", document_id="budget", page_number=7)


def page(text, **changes):
    return PageRecord(**{**SOURCE, **changes}, text=text, status="processed")


def table(rows, table_id="t"):
    return TableRecord(**SOURCE, table_id=table_id, rows=rows, extraction_method="pdfplumber")


@pytest.mark.parametrize("raw,normalized,unit", [
    ("INR 12,34,56,789.95", "123456789.95", "INR"),
    ("1,234,567.890 USD", "1234567.890", "USD"),
    ("₹1,250 crore", "12500000000", "INR"),
    ("Rs. 2.05 lakh", "205000", "INR"),
    ("USD 2.5 million", "2500000", "USD"),
    ("EUR 2 billion", "2000000000", "EUR"),
    ("£3 trillion", "3000000000000", "GBP"),
    ("(GBP 12.30)", "-12.30", "GBP"),
    ("INR (2,500)", "-2500", "INR"),
    ("−€9\u202f876.50", "-9876.50", "EUR"),
    ("+20", "20", None),
    ("(42)", None, None),
    ("1.234567890123456789012345678901 million", "1234567.890123456789012345678901", None),
    ("12 thousand tonnes", "12000", "tonnes"),
    ("2.5\u00a0kg", "2.5", "kg"),
    ("55kWh", "55", "kWh"),
    ("45 percent", "45", "%"),
    ("1 percentage point", "1", "pp"),
    ("250 bps", "250", "bps"),
    ("2025", "2025", "year"),
    ("FY2024-25", "FY2024-25", "period"),
    ("Q2 FY 2025", "Q2 FY 2025", "period"),
    ("September 2025", "September 2025", "period"),
    ("2024-02-29", "2024-02-29", "date"),
    ("31/12/2025", "2025-12-31", "date"),
    ("Dec 31, 2025", "2025-12-31", "date"),
    ("03/04/2025", None, "date"),
    ("03/04/05", None, "date"),
    ("2025.12.31", "2025-12-31", "date"),
    ("FY25", "FY25", "period"),
    ("2025-02-29", None, "date"),
    ("1 April 2024 to 31 March 2025", "2024-04-01..2025-03-31", "date"),
    ("10%–20%", "10..20", "%"),
    ("₹5 crore to ₹10 crore", "50000000..100000000", "INR"),
    ("USD 10 to EUR 20", None, None),
])
def test_nonoverlapping_values(raw, normalized, unit):
    result = extract_facts([page(raw)])
    assert not result.errors
    fact, = result.facts
    assert (fact.raw_value, fact.normalized_value, fact.unit) == (raw, normalized, unit)
    assert fact.verification_status == "unverified" and fact.extraction_method == "deterministic"


@pytest.mark.parametrize("raw,condition,value", [
    ("at least 15%", "at least", "15"),
    ("at most 4.5 kg", "at most", "4.5"),
    ("more than 2 days", "more than", "2"),
    ("less than 2", "less than", "2"),
    ("≈₹50 lakh", "≈", "5000000"),
    ("≥ 100", "≥", "100"),
    ("by 2025-12-31", "by", "2025-12-31"),
    ("between 2 and 5 weeks", "between", "2..5"),
    ("30 days or less", "or less", "30"),
])
def test_qualifiers(raw, condition, value):
    fact, = extract_facts([page(raw)]).facts
    assert (fact.condition, fact.normalized_value, fact.raw_value) == (condition, value, raw)


def test_fixture_counts():
    truth = json.loads(Path(__file__).with_name("fact_truth.json").read_text(encoding="utf-8"))
    result = extract_facts([page(truth["text"])])
    actual = Counter((f.raw_value, f.normalized_value, f.unit, f.condition) for f in result.facts)
    expected = Counter(map(tuple, truth["expected"]))
    assert not result.errors
    assert actual == expected


def test_source_identity_and_original_offsets():
    text = "Note:\r\n  Observed 12.00; repeated 12.00.  \n"
    pages = [page(text), page(text, document_id="b"), page(text, page_number=8),
             page(text, collection_id="other")]
    result = extract_facts(pages)
    assert len(result.locations) == len(result.facts) == 8
    assert result.facts == extract_facts(pages).facts
    for fact in result.facts:
        pos = result.locations[fact.fact_id]
        assert text[pos.start:pos.end] == fact.raw_value
        assert fact.evidence_text == text.splitlines()[1]
        assert fact.entity is fact.metric is fact.period is fact.condition is None
        assert FactRecord.model_validate_json(fact.model_dump_json()) == fact


def test_table_period_unit_and_coordinates():
    rows = [["Metric", "FY2024 (INR crore)", "FY2025 (INR crore)"],
            ["Revenue", "450", "450"], ["Loss", None, "(25)"]]
    result = extract_facts([], [table(rows)])
    amounts = [f for f in result.facts if f.unit == "INR"]
    assert [(f.metric, f.period, f.normalized_value) for f in amounts] == [
        ("Revenue", "FY2024", "4500000000"), ("Revenue", "FY2025", "4500000000"),
        ("Loss", "FY2025", "-250000000")]
    for fact in amounts:
        pos = result.locations[fact.fact_id]
        assert pos.unit_source == "INR crore" and pos.table_id == "t"
        assert rows[pos.row-1][pos.column-1][pos.start:pos.end] == fact.raw_value


def test_period_in_row_and_explicit_unit_in_column():
    result = extract_facts([], [table([["Year", "Revenue (USD million)"], ["FY2025", "1.5"]])])
    amount, = [f for f in result.facts if f.unit == "USD"]
    assert (amount.metric, amount.period, amount.normalized_value) == ("Revenue", "FY2025", "1500000")


def test_global_table_declaration_and_identifier_column():
    rows = [["Amounts in INR crore", None, None], ["Metric", "Account number", "FY2025"],
            ["Sales", "123456", "45.5"]]
    result = extract_facts([], [table(rows)])
    assert [f.raw_value for f in result.facts] == ["FY2025", "45.5"]
    amount = result.facts[-1]
    assert (amount.unit, amount.normalized_value, amount.metric, amount.period) == (
        "INR", "455000000", "Sales", "FY2025")


def test_same_input_retry_does_not_create_duplicate_ids():
    source = page("Revenue | USD 45")
    grid = table([["Revenue", "USD 45"]])
    result = extract_facts([source, source], [grid, grid])
    fact, = result.facts
    assert fact.evidence_text == source.text
    assert len(result.locations) == 1 and result.stats.duplicates_suppressed == 1
    with pytest.raises(ValueError, match="Conflicting"):
        extract_facts([source, page("Revision 2")])


def test_long_nonnumeric_and_identifier_text():
    source = page("X" * 50000 + "-999\nCall +91-9876543210\nInvoice INV-5000\n"
                  "Page 4 of 16\nSection 2.1.3\nInterest rate: 3%")
    fact, = extract_facts([source]).facts
    assert (fact.raw_value, fact.metric) == ("3%", "Interest rate")


@pytest.mark.parametrize("separator", [" | ", "\n", "\t"])
def test_dedup_both_paths_preserved(separator):
    row = ["Revenue", "FY2025", "₹450 crore"]
    text = separator.join(row)
    result = extract_facts([page(text)], [table([row])])
    assert result.stats.duplicates_suppressed == 2
    assert len(result.facts) == 2
    fact, = [f for f in result.facts if f.unit == "INR"]
    assert (fact.metric, fact.period) == ("Revenue", "FY2025")
    loc = result.locations[fact.fact_id]
    assert (loc.table_id, loc.row, loc.column) == ("t", 1, 3)
    assert text[slice(*loc.native_span)] == fact.raw_value


def test_do_not_collapse_conflicts_or_ambiguous_matches():
    rows = [["Revenue", "₹100 crore"], ["Expenditure", "₹100 crore"], ["Revenue", "₹110 crore"]]
    text = "\n".join(" ".join(row) for row in rows)
    result = extract_facts([page(text)], [table(rows)])
    assert result.stats.duplicates_suppressed == 3
    assert [(f.metric, f.raw_value) for f in result.facts] == [tuple(r) for r in rows]
    assert len(extract_facts([page("₹100 crore")], [table(rows)]).facts) == 4
    assert len(extract_facts([page(text)], [table(rows, "A"), table(rows, "B")]).facts) == 9
    assert len(extract_facts([page(text + "\n" + text)], [table(rows)]).facts) == 9
    assert len(extract_facts([page(text, document_id="B")], [table(rows)]).facts) == 6


def test_partial_failure_and_malformed_cells(monkeypatch):
    original = fact_rules.normalize

    def fail_one(match, declaration):
        if match[0] == "13":
            raise ValueError("test rule failure")
        return original(match, declaration)

    monkeypatch.setattr(fact_rules, "normalize", fail_one)
    malformed = table([["Revenue", "15"]]).model_copy(update={
        "rows": (("Revenue", None, "", object(), "15"), ())})
    result = extract_facts([page("12; 13; 14")], [malformed])
    assert [f.raw_value for f in result.facts] == ["12", "14", "15"]
    assert result.stats.errors == 3
    assert all(e.page_number == 7 and e.stage == "fact_preservation" for e in result.errors)
    assert not extract_facts([page("")]).facts


def test_incremental_sprint_two_handoff(tmp_path):
    path = tmp_path / "facts.pdf"
    with pymupdf.open() as pdf:
        for line in ["Revenue: USD 10", "Revenue: USD 20"]:
            pdf.new_page().insert_text((40, 60), line)
        pdf.save(path)
    cfg = Config(upload_dir=tmp_path / "uploads", extraction_parallel=False, extraction_batch_size=1)
    inputs = ingest_documents(path, config=cfg)
    results = list(iter_fact_batches(iter_extraction_batches(inputs.documents, config=cfg)))
    assert [batch.facts[0].normalized_value for batch in results] == ["10", "20"]
    assert [batch.facts[0].page_number for batch in results] == [1, 2]
