"""Regression cases from the Sprint 3 pre-commit review."""

import json
from pathlib import Path
from time import perf_counter

import pytest

from core.models import PageRecord, TableRecord
from engines.fact_preservation import extract_facts

SOURCE = dict(collection_id="run", document_id="doc", page_number=4)


def collect(text="", rows=None):
    pages = [PageRecord(**SOURCE, text=text, status="processed")] if text else []
    tables = [TableRecord(**SOURCE, table_id="grid", rows=rows,
                          extraction_method="pdfplumber")] if rows else []
    result = extract_facts(pages, tables)
    assert not result.errors
    for fact in result.facts:
        pos = result.locations[fact.fact_id]
        source = rows[pos.row-1][pos.column-1] if pos.table_id else text
        assert source[pos.start:pos.end] == fact.raw_value
        if pos.native_span:
            assert text[slice(*pos.native_span)].split() == fact.raw_value.split()
    return result


def test_context_and_evidence_ground_truth():
    truth = json.loads(Path(__file__).with_name("fact_truth.json").read_text(encoding="utf-8"))
    for case in truth["context_cases"]:
        result = collect(case["text"], case.get("rows"))
        actual = []
        for fact in result.facts:
            location = result.locations[fact.fact_id]
            record = fact.model_dump() | location.model_dump(mode="json")
            actual.append([record[key] for key in truth["context_fields"]])
        assert actual == case["expected"]


@pytest.mark.parametrize("raw,value", [
    ("USD 500,000 to USD 1 million", "500000..1000000"),
    ("from USD 3 million to USD 500,000", "3000000..500000"),
    ("₹1,250.75 crore to ₹500", "12507500000..500"),
    ("USD 10–12 million", "10000000..12000000"),
    ("10 to 12 million USD", "10000000..12000000"),
    ("USD 500000 to 1 million", "500000..1000000"),
    ("USD 10 million to 12", None),
    ("500,000 to 1 million", "500000..1000000"),
    ("USD 1 million - USD 2", "1000000..2"),
    ("10 to 20 kg", "10..20"),
])
def test_endpoint_scales(raw, value):
    fact, = collect(raw).facts
    assert fact.normalized_value == value


@pytest.mark.parametrize("phrase", ["must not exceed", "not greater than", "no fewer than",
                                     "must not be greater than", "cannot exceed", "not to exceed",
                                     "did not exceed", "not less than", "greater than", "exceeds"])
def test_complete_comparison(phrase):
    fact, = collect(f"Rate {phrase} 5%").facts
    assert fact.condition == phrase
    assert fact.raw_value == f"{phrase} 5%"


@pytest.mark.parametrize("text,expected", [
    ("Section 2.1 12% increase", "12%"),
    ("Page 1 2025-12-31", "2025-12-31"),
    ("ID: 1234 45%", "45%"),
    ("Page 1 of 5 12 kg", "12 kg"),
    ("Phone: +1 (415) 555-0123 15%", "15%"),
    ("Account: 1234 5678 9101 12%", "12%"),
    ("Tel +91 98765 43210 30 days", "30 days"),
])
def test_id_does_not_hide_neighbor(text, expected):
    fact, = collect(text).facts
    assert fact.raw_value == expected


@pytest.mark.parametrize("raw", ["The approved budget (USD 500) was fully spent.",
                                  "The contract value (USD 500) is unchanged.",
                                  "+USD -25", "--25", "(+USD 25)", "USD (+25)"])
def test_ambiguous_signs(raw):
    fact, = collect(raw).facts
    assert fact.normalized_value is None


def test_accounting_and_signed_controls():
    for raw in ("(USD 500)", "Loss: (USD 500)", "USD (500)", "USD -500", "-USD 500"):
        fact, = collect(raw).facts
        assert fact.normalized_value == "-500"
    fact, = collect(rows=[["Company", "Revenue (USD million)"], ["Acme", "(5)"]]).facts
    assert fact.normalized_value == "-5000000"


@pytest.mark.parametrize("dimension", ["Company", "Region", "Entity", "Department"])
def test_column_metrics(dimension):
    rows = [[dimension, "Revenue (USD million)", "Expenses (USD million)"], ["Acme", "5", "8"]]
    result = collect(rows=rows)
    assert [(f.metric, f.normalized_value) for f in result.facts] == [
        ("Revenue", "5000000"), ("Expenses", "8000000")]
    assert all(f.entity is None for f in result.facts)


def test_year_shaped_data_and_period_headers():
    rows = [["Metric", "FY2025"], ["Revenue", "2000"]]
    amount = collect(rows=rows).facts[-1]
    assert (amount.metric, amount.period, amount.unit) == ("Revenue", "FY2025", None)
    rows = [["Amounts in USD million", None], ["Metric", "2025"], ["Sales", "1"]]
    year, sales = collect(rows=rows).facts
    assert (year.unit, year.normalized_value, year.period) == ("year", "2025", "2025")
    assert (sales.metric, sales.normalized_value, sales.period) == ("Sales", "1000000", "2025")
    assert collect("Revenue: 2025").facts[0].metric == "Revenue"


def test_repeated_period_header_replaces_previous():
    rows = [["Metric", "FY2025"], ["Revenue", "100"], ["Metric", "FY2026"], ["Revenue", "110"]]
    assert [f.period for f in collect(rows=rows).facts if f.metric == "Revenue"] == ["FY2025", "FY2026"]
    rows = [["Company", "Sales (USD million)"], ["Acme", "5"],
            ["Company", "Sales (USD billion)"], ["Beta", "5"]]
    assert [f.normalized_value for f in collect(rows=rows).facts] == ["5000000", "5000000000"]


@pytest.mark.parametrize("native", ["FY2024\nRevenue USD 100", "FY2024\nRevenue\nUSD 100",
                                    "Revenue USD 100"])
def test_no_suppression_when_period_is_unproven(native):
    result = collect(native, [["Metric", "FY2025"], ["Revenue", "USD 100"]])
    assert result.stats.duplicates_suppressed == 0
    assert len([f for f in result.facts if f.unit == "USD"]) == 2


def test_repeated_vertical_label_prevents_unsafe_horizontal_link():
    native = "Revenue USD 100\nRevenue\nUSD 100\nRevenue\nUSD 110"
    result = collect(native, [["Revenue", "USD 100"]])
    assert len(result.facts) == 4 and not result.stats.duplicates_suppressed


def test_unit_case_and_currency_boundaries():
    assert [(f.unit, f.normalized_value) for f in collect("USD 20 EUR 30").facts] == [
        ("USD", "20"), ("EUR", "30")]
    assert [f.unit for f in collect("5 mW vs 5 MW").facts] == ["mW", "MW"]
    assert [f.unit for f in collect("5 mWh vs 5 MWh").facts] == ["mWh", "MWh"]
    assert [f.unit for f in collect("USD 20 EUR .50").facts] == ["USD", "EUR"]
    assert collect("₹1.25 cr").facts[0].normalized_value == "12500000"
    assert collect("1.25 Cr INR").facts[0].normalized_value == "12500000"


@pytest.mark.parametrize("text", ["€1.234,56", "1,2,3", "1,2,34 INR", "1.250,00 EUR", "1 234,56 EUR"])
def test_bad_grouping_never_yields_a_fragment(text):
    fact, = collect(text).facts
    assert fact.raw_value == text and fact.normalized_value is None


def test_malformed_groups_scaling():
    def elapsed(n):
        start = perf_counter()
        result = collect("1" + ",23" * n + "X; 5 kg")
        assert [f.normalized_value for f in result.facts if f.normalized_value] == ["5"]
        return perf_counter() - start

    small = min(elapsed(500) for _ in range(2))
    # Eight times the input. A generous floor absorbs timer jitter on fast machines.
    assert min(elapsed(4000) for _ in range(2)) < max(0.1, 20 * small)


@pytest.mark.parametrize("values", [("100", "200"), ("100", "100"), ("100", "200", "300")])
def test_flattened_cells_keep_both_sources(values):
    text = "Title\nRevenue " + " ".join(values)
    rows = [["Metric", *[f"FY{2024+i}" for i in range(len(values))]], ["Revenue", *values]]
    result = collect(text, rows)
    amounts = [f for f in result.facts if f.unit != "period"]
    assert [f.normalized_value for f in amounts] == list(values)
    for i, fact in enumerate(amounts):
        pos = result.locations[fact.fact_id]
        assert (pos.row, pos.column, pos.native_span) == (2, i+2, (14+i*4, 17+i*4))
        assert fact.period == f"FY{2024+i}"


def test_real_space_grouping_inside_cell_is_not_split():
    result = collect("Revenue 100 200", [["Revenue", "100 200"]])
    fact, = result.facts
    assert fact.normalized_value == "100200"


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_cell_boundaries_keep_native_evidence(reverse):
    rows = [["Revenue", "100 200"], ["Revenue", "100", "200"]]
    result = collect("Revenue 100 200", rows[::-1] if reverse else rows)
    assert len(result.facts) == 4
    assert not result.stats.duplicates_suppressed
    assert result.facts[0].normalized_value is None
    assert all(pos.native_span is None for pos in result.locations.values())


def test_join_starting_inside_label_cell_cannot_create_a_value():
    result = collect("Revenue 100 200", [["Revenue 100", "200"]])
    assert [f.normalized_value for f in result.facts] == [None, "100", "200"]


def test_fact_id_is_occurrence_based_for_retry():
    def amount(metric, heading):
        return collect(rows=[["Metric", heading], [metric, "5"]]).facts[-1]

    old = amount("Revenue", "FY2024 (USD million)")
    new = amount("Expense", "FY2025 (EUR billion)")
    assert old.fact_id == new.fact_id
    assert (old.normalized_value, new.normalized_value) == ("5000000", "5000000000")
