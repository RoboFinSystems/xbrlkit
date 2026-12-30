"""The filing's period end and fiscal year, read from an NSE filing's own facts.

NSE and BSE filings carry no ``dei`` cover page; they state the same things
under their own taxonomy's names. The instances are synthetic and load offline.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from xbrlkit.deserialize.holon import from_holon_json
from xbrlkit.model import FilingMeta
from xbrlkit.parse import close, load_model, to_xbrl_model
from xbrlkit.serialize import to_holon
from xbrlkit.serve import tools

ITEMS = {
  "Revenue": "monetaryItemType",
  "DateOfStartOfReportingPeriod": "dateItemType",
  "DateOfEndOfReportingPeriod": "dateItemType",
  "DateOfEndOfFinancialYear": "dateItemType",
  "ReportingQuarter": "stringItemType",
}


def _schema(prefix: str, namespace: str, items: dict[str, str]) -> str:
  elements = "".join(
    f'<xs:element name="{name}" id="x_{name}" type="xbrli:{kind}"'
    ' substitutionGroup="xbrli:item" nillable="true" xbrli:periodType="duration"/>\n'
    for name, kind in items.items()
  )
  return (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"'
    ' xmlns:xbrli="http://www.xbrl.org/2003/instance"'
    ' xmlns:xbrldt="http://xbrl.org/2005/xbrldt"'
    f' xmlns:{prefix}="{namespace}" targetNamespace="{namespace}"'
    ' elementFormDefault="qualified">\n'
    '<xs:import namespace="http://www.xbrl.org/2003/instance"'
    ' schemaLocation="http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd"/>\n'
    '<xs:import namespace="http://xbrl.org/2005/xbrldt"'
    ' schemaLocation="http://www.xbrl.org/2005/xbrldt-2005.xsd"/>\n'
    f"{elements}"
    '<xs:element name="SegmentAxis" id="x_SegmentAxis" type="xbrli:stringItemType"'
    ' substitutionGroup="xbrldt:dimensionItem" abstract="true" nillable="true"'
    ' xbrli:periodType="duration"/>\n'
    '<xs:element name="NorthMember" id="x_NorthMember" type="xbrli:stringItemType"'
    ' substitutionGroup="xbrli:item" abstract="true" nillable="true"'
    ' xbrli:periodType="duration"/>\n'
    "</xs:schema>\n"
  )


def _head(prefix: str, namespace: str) -> str:
  return (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"'
    ' xmlns:link="http://www.xbrl.org/2003/linkbase"'
    ' xmlns:xlink="http://www.w3.org/1999/xlink"'
    ' xmlns:xbrldi="http://xbrl.org/2006/xbrldi"'
    ' xmlns:iso4217="http://www.xbrl.org/2003/iso4217"'
    f' xmlns:{prefix}="{namespace}">\n'
    '<link:schemaRef xlink:type="simple" xlink:href="t.xsd"/>\n'
    '<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>\n'
  )


def _context(context_id: str, start: str, end: str, member: str = "") -> str:
  segment = (
    "<xbrli:segment><xbrldi:explicitMember"
    f' dimension="t:SegmentAxis">{member}</xbrldi:explicitMember></xbrli:segment>'
    if member
    else ""
  )
  return (
    f'<xbrli:context id="{context_id}"><xbrli:entity>'
    '<xbrli:identifier scheme="http://example.com/id">ACME</xbrli:identifier>'
    f"{segment}</xbrli:entity><xbrli:period><xbrli:startDate>{start}"
    f"</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate></xbrli:period>"
    "</xbrli:context>\n"
  )


def _text(name: str, context_id: str, value: str, prefix: str = "t") -> str:
  return f'<{prefix}:{name} contextRef="{context_id}">{value}</{prefix}:{name}>\n'


def _dates(context_id: str, start: str, end: str) -> str:
  return _text("DateOfStartOfReportingPeriod", context_id, start) + _text(
    "DateOfEndOfReportingPeriod", context_id, end
  )


def _cover(quarter: str, year_end: str = "2026-03-31") -> str:
  return _text("DateOfEndOfFinancialYear", "OneD", year_end) + _text(
    "ReportingQuarter", "OneD", quarter
  )


REVENUE = '<t:Revenue contextRef="OneD" unitRef="INR" decimals="0">100</t:Revenue>\n'

QUARTER = _context("OneD", "2025-07-01", "2025-09-30") + _dates(
  "OneD", "2025-07-01", "2025-09-30"
)
YEAR_TO_DATE = _context("FourD", "2025-04-01", "2025-09-30") + _dates(
  "FourD", "2025-04-01", "2025-09-30"
)
SECOND_QUARTER = QUARTER + YEAR_TO_DATE + _cover("Second quarter") + REVENUE


def _write(folder: Path, body: str, prefix: str = "t", extra: str = "") -> Path:
  namespace = "http://example.com/t"
  items = ITEMS
  if prefix == "dei":
    namespace = "http://xbrl.sec.gov/dei/2025"
    items = {
      **ITEMS,
      "DocumentFiscalYearFocus": "stringItemType",
      "DocumentFiscalPeriodFocus": "stringItemType",
      "CurrentFiscalYearEndDate": "gMonthDayItemType",
      "DocumentPeriodEndDate": "dateItemType",
    }
    body = body.replace("<t:", "<dei:").replace("</t:", "</dei:")
  (folder / "t.xsd").write_text(_schema(prefix, namespace, items), encoding="utf-8")
  path = folder / "i.xml"
  path.write_text(
    _head(prefix, namespace) + body + extra + "</xbrli:xbrl>\n", encoding="utf-8"
  )
  return path


def _filing(
  tmp_path: Path, body: str, filing: FilingMeta | None = None, **kwargs: str
) -> FilingMeta:
  mx = load_model(
    str(_write(tmp_path, body, **kwargs)), cache_dir=tmp_path / "cache", offline=True
  )
  try:
    meta = filing or FilingMeta(accession="acc", cik="0000000042")
    return to_xbrl_model(mx, meta).filing
  finally:
    close(mx.modelManager.cntlr)


def _stated(
  filing: FilingMeta,
) -> tuple[date | None, str | None, str | None, str | None]:
  return (
    filing.report_date,
    filing.fiscal_year_focus,
    filing.fiscal_period_focus,
    filing.fiscal_year_end_month,
  )


def _load(tmp_path: Path, body: str, **kwargs: str):
  from xbrlkit.config import Config
  from xbrlkit.serve.session import FilingSession

  session = FilingSession(Config(cache_dir=tmp_path / "cache", arelle_offline=True))
  return session.load(str(_write(tmp_path, body, **kwargs)))


def test_a_quarterly_filing(tmp_path: Path):
  assert _stated(_filing(tmp_path, SECOND_QUARTER)) == (
    date(2025, 9, 30),
    "2026",
    "Q2",
    "03",
  )


@pytest.mark.parametrize(
  ("quarter", "expected"),
  [
    ("First quarter", "Q1"),
    ("Second quarter", "Q2"),
    ("Third quarter", "Q3"),
    ("Fourth quarter", "Q4"),
    ("Half yearly", "Q2"),
    ("Yearly", "FY"),
    (" yearly ", "FY"),
    ("Fifth quarter", None),
  ],
)
def test_the_reporting_quarter_names_the_fiscal_period(
  tmp_path: Path, quarter: str, expected: str | None
):
  filing = _filing(tmp_path, QUARTER + _cover(quarter) + REVENUE)
  assert filing.fiscal_period_focus == expected


def test_an_annual_filing(tmp_path: Path):
  body = (
    _context("OneD", "2025-04-01", "2026-03-31")
    + _dates("OneD", "2025-04-01", "2026-03-31")
    + _cover("Yearly")
    + REVENUE
  )
  assert _stated(_filing(tmp_path, body)) == (date(2026, 3, 31), "2026", "FY", "03")


def test_a_calendar_fiscal_year(tmp_path: Path):
  body = QUARTER + _cover("Third quarter", year_end="2025-12-31") + REVENUE
  assert _stated(_filing(tmp_path, body)) == (date(2025, 9, 30), "2025", "Q3", "12")


def test_missing_facts_leave_their_fields_empty(tmp_path: Path):
  only_dates = _filing(tmp_path, QUARTER + REVENUE)
  assert _stated(only_dates) == (date(2025, 9, 30), None, None, None)

  no_cover = _filing(tmp_path, _context("OneD", "2025-07-01", "2025-09-30") + REVENUE)
  assert _stated(no_cover) == (None, None, None, None)


def test_unreadable_values_leave_their_fields_empty(tmp_path: Path):
  nil = (
    '<t:DateOfEndOfFinancialYear contextRef="OneD" xsi:nil="true"'
    ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"/>\n'
    + _text("ReportingQuarter", "OneD", "")
  )
  assert _stated(_filing(tmp_path, QUARTER + nil + REVENUE)) == (
    date(2025, 9, 30),
    None,
    None,
    None,
  )


def test_the_reported_column_wins_when_period_ends_differ(tmp_path: Path):
  later = _context("FourD", "2025-04-01", "2025-12-31") + _dates(
    "FourD", "2025-04-01", "2025-12-31"
  )
  filing = _filing(tmp_path, later + QUARTER + REVENUE)
  assert filing.report_date == date(2025, 9, 30)


def test_other_contexts_must_agree(tmp_path: Path):
  first = _context("A", "2025-07-01", "2025-09-30")
  second = _context("B", "2025-10-01", "2025-12-31")
  revenue = REVENUE.replace("OneD", "A")
  agree = _text("DateOfEndOfReportingPeriod", "A", "2025-09-30") + _text(
    "DateOfEndOfReportingPeriod", "B", "2025-09-30"
  )
  assert _filing(tmp_path, first + second + agree + revenue).report_date == date(
    2025, 9, 30
  )
  differ = agree.replace(">2025-09-30</", ">2025-12-31</", 1)
  assert _filing(tmp_path, first + second + differ + revenue).report_date is None


def test_two_values_in_the_reported_column_fill_nothing(tmp_path: Path):
  body = QUARTER + _cover("Second quarter") + _cover("Third quarter") + REVENUE
  filing = _filing(tmp_path, body)
  assert filing.fiscal_period_focus is None
  assert filing.fiscal_year_focus == "2026"


def test_a_dimensioned_fact_is_not_the_filings_period(tmp_path: Path):
  body = (
    _context("OneD", "2025-07-01", "2025-09-30")
    + _context("SegmentD", "2025-07-01", "2025-09-30", member="t:NorthMember")
    + _dates("SegmentD", "2025-07-01", "2025-09-30")
    + _text("DateOfEndOfFinancialYear", "SegmentD", "2026-03-31")
    + _text("ReportingQuarter", "SegmentD", "Second quarter")
    + REVENUE
  )
  assert _stated(_filing(tmp_path, body)) == (None, None, None, None)


def test_an_undeclared_context_still_states_them(tmp_path: Path):
  """Older results filings never declare ``OneD``; the parse rebuilds it."""
  body = (
    _context("DetailD", "2025-07-01", "2025-09-30")
    + _dates("OneD", "2025-07-01", "2025-09-30")
    + _cover("Half yearly")
    + REVENUE
  )
  assert _stated(_filing(tmp_path, body)) == (date(2025, 9, 30), "2026", "Q2", "03")


def test_what_another_source_set_is_kept(tmp_path: Path):
  given = FilingMeta(
    accession="acc",
    cik="0000000042",
    report_date=date(2020, 1, 31),
    fiscal_year_focus="2019",
    fiscal_period_focus="FY",
    fiscal_year_end_month="01",
  )
  assert _stated(_filing(tmp_path, SECOND_QUARTER, filing=given)) == _stated(given)


def test_dei_facts_win(tmp_path: Path):
  dei = (
    _text("DocumentFiscalYearFocus", "OneD", "2019", "dei")
    + _text("DocumentFiscalPeriodFocus", "OneD", "FY", "dei")
    + _text("CurrentFiscalYearEndDate", "OneD", "--01-31", "dei")
    + _text("DocumentPeriodEndDate", "OneD", "2020-01-31", "dei")
  )
  # The period end is left to the reader of the cover page, not taken from here.
  assert _stated(_filing(tmp_path, SECOND_QUARTER, prefix="dei", extra=dei)) == (
    None,
    "2019",
    "FY",
    "01",
  )


def _member_context(prefix: str) -> str:
  context = _context("North", "2025-07-01", "2025-09-30", f"{prefix}:NorthMember")
  return context.replace("t:SegmentAxis", f"{prefix}:SegmentAxis")


@pytest.mark.parametrize(
  "dei",
  [
    _text("DocumentPeriodEndDate", "OneD", "", "dei"),
    _text("DocumentPeriodEndDate", "OneD", "not a date", "dei"),
    _member_context("dei")
    + _text("DocumentPeriodEndDate", "North", "2020-01-31", "dei"),
  ],
  ids=["empty", "unreadable", "dimensioned"],
)
def test_a_dei_period_end_that_states_nothing_is_passed_over(tmp_path: Path, dei: str):
  loaded = _load(tmp_path, SECOND_QUARTER, prefix="dei", extra=dei)
  assert "dei:DocumentPeriodEndDate" in {f.concept_qname for f in loaded.model.facts}
  assert loaded.model.filing.report_date == date(2025, 9, 30)


def test_a_dei_period_end_is_the_one_shown(tmp_path: Path):
  dei = _text("DocumentPeriodEndDate", "OneD", "2020-01-31", "dei")
  loaded = _load(tmp_path, SECOND_QUARTER, prefix="dei", extra=dei)
  assert loaded.model.filing.report_date == date(2020, 1, 31)


def test_the_receipt_and_describe_filing_show_them(tmp_path: Path):
  loaded = _load(tmp_path, SECOND_QUARTER)
  for payload in (tools.load_receipt(loaded), tools.describe_filing(loaded)):
    filing = payload["filing"]
    assert filing["period_end"] == "2025-09-30"
    assert filing["fiscal_year"] == "2026"
    assert filing["fiscal_period"] == "Q2"
    assert filing["fiscal_year_end_month"] == "03"
    assert filing["form"] is None
    assert "FY2025-26" in filing["fiscal_year_note"]


def test_no_note_without_a_stated_financial_year(tmp_path: Path):
  filing = tools.describe_filing(_load(tmp_path, QUARTER + REVENUE))["filing"]
  assert filing["fiscal_year"] is None
  assert "fiscal_year_note" not in filing


def test_a_dei_filing_gets_no_note(tmp_path: Path):
  body = (
    _context("OneD", "2025-07-01", "2025-09-30")
    + _text("DocumentFiscalYearFocus", "OneD", "2025", "dei")
    + REVENUE
  )
  filing = tools.describe_filing(_load(tmp_path, body, prefix="dei"))["filing"]
  assert filing["fiscal_year"] == "2025"
  assert "fiscal_year_note" not in filing


def test_they_travel_through_a_holon(tmp_path: Path):
  model = _load(tmp_path, SECOND_QUARTER).model
  again = from_holon_json(to_holon(model)).filing
  assert (
    again.fiscal_year_focus,
    again.fiscal_period_focus,
    again.fiscal_year_end_month,
  ) == ("2026", "Q2", "03")


def _column(context_id: str, start: str, end: str) -> str:
  return _context(context_id, start, end) + _dates(context_id, start, end)


def _half_yearly(start: str, end: str, year_end: str = "2026-03-31") -> str:
  return _column("OneD", start, end) + _cover("Half yearly", year_end) + REVENUE


@pytest.mark.parametrize(
  ("start", "end", "year_end", "expected"),
  [
    ("2025-04-01", "2025-06-30", "2026-03-31", "Q1"),
    ("2025-07-01", "2025-09-30", "2026-03-31", "Q2"),
    ("2025-10-01", "2025-12-31", "2026-03-31", "Q3"),
    ("2026-01-01", "2026-03-31", "2026-03-31", "Q4"),
    ("2025-04-01", "2025-09-30", "2026-03-31", "H1"),
    ("2025-10-01", "2026-03-31", "2026-03-31", "H2"),
    # A financial year that ends in December.
    ("2025-01-01", "2025-06-30", "2025-12-31", "H1"),
    ("2025-07-01", "2025-12-31", "2025-12-31", "H2"),
    ("2025-07-01", "2025-09-30", "2025-12-31", "Q3"),
    # One that ends in June.
    ("2025-07-01", "2025-12-31", "2026-06-30", "H1"),
    # One that ends with February, in and beside a leap year.
    ("2023-03-01", "2023-08-31", "2024-02-29", "H1"),
    ("2023-09-01", "2024-02-29", "2024-02-29", "H2"),
    ("2024-03-01", "2024-08-31", "2025-02-28", "H1"),
    ("2024-12-01", "2025-02-28", "2025-02-28", "Q4"),
  ],
)
def test_a_half_yearly_period_is_named_by_its_dates(
  tmp_path: Path, start: str, end: str, year_end: str, expected: str
):
  filing = _filing(tmp_path, _half_yearly(start, end, year_end))
  assert filing.fiscal_period_focus == expected


@pytest.mark.parametrize(
  ("days", "expected"),
  [
    (83, None),
    (84, "Q2"),
    (98, "Q2"),
    (99, None),
    (175, None),
    (176, "H1"),
    (190, "H1"),
    (191, None),
  ],
)
def test_how_far_a_period_length_may_be_off(
  tmp_path: Path, days: int, expected: str | None
):
  end = date(2025, 9, 30)
  start = end - timedelta(days=days - 1)
  filing = _filing(tmp_path, _half_yearly(start.isoformat(), end.isoformat()))
  assert filing.fiscal_period_focus == expected


@pytest.mark.parametrize(
  ("start", "end", "year_end", "expected"),
  [
    ("2025-10-01", "2026-03-31", "2026-03-23", None),
    ("2025-10-01", "2026-03-31", "2026-03-24", "H2"),
    ("2025-10-01", "2026-03-31", "2026-04-07", "H2"),
    ("2025-10-01", "2026-03-31", "2026-04-08", None),
    ("2025-07-01", "2025-09-30", "2026-03-24", None),
    ("2025-07-01", "2025-09-30", "2026-03-25", "Q2"),
    ("2025-07-01", "2025-09-30", "2026-04-08", "Q2"),
    ("2025-07-01", "2025-09-30", "2026-04-09", None),
  ],
)
def test_how_far_a_period_end_may_be_off(
  tmp_path: Path, start: str, end: str, year_end: str, expected: str | None
):
  filing = _filing(tmp_path, _half_yearly(start, end, year_end))
  assert filing.fiscal_period_focus == expected


@pytest.mark.parametrize(
  ("start", "end"),
  [
    ("2025-09-01", "2025-09-30"),
    ("2025-04-01", "2025-12-31"),
    ("2024-10-01", "2025-09-30"),
    # Six months that end neither with the year nor half way through it.
    ("2025-07-01", "2025-12-31"),
    # A quarter that ends between two quarter ends.
    ("2025-06-01", "2025-08-31"),
    # Six months and a quarter of other years.
    ("2026-04-01", "2026-09-30"),
    ("2024-07-01", "2024-09-30"),
  ],
  ids=["month", "nine-months", "year", "december", "august", "later", "earlier"],
)
def test_a_period_of_another_length_or_place_is_not_named(
  tmp_path: Path, start: str, end: str
):
  filing = _filing(tmp_path, _half_yearly(start, end))
  assert filing.fiscal_period_focus is None


def test_the_year_to_date_beside_it_does_not_change_a_half_yearly_quarter(
  tmp_path: Path,
):
  body = QUARTER + YEAR_TO_DATE + _cover("Half yearly") + REVENUE
  assert _filing(tmp_path, body).fiscal_period_focus == "Q2"


_START = _text("DateOfStartOfReportingPeriod", "OneD", "2025-07-01")
_END = _text("DateOfEndOfReportingPeriod", "OneD", "2025-09-30")


@pytest.mark.parametrize(
  "dates",
  [
    _END,
    _START,
    _START + _END + _text("DateOfStartOfReportingPeriod", "OneD", "2025-04-01"),
    _START + _END + _text("DateOfEndOfReportingPeriod", "OneD", "2025-12-31"),
    _text("DateOfStartOfReportingPeriod", "OneD", "not a date") + _END,
  ],
  ids=["no-start", "no-end", "two-starts", "two-ends", "unreadable"],
)
def test_the_reported_column_is_not_completed_from_another(tmp_path: Path, dates: str):
  body = (
    _context("OneD", "2025-07-01", "2025-09-30")
    + dates
    + YEAR_TO_DATE
    + _cover("Half yearly")
    + REVENUE
  )
  assert _filing(tmp_path, body).fiscal_period_focus is None


@pytest.mark.parametrize(
  ("second", "expected"),
  [
    (_column("B", "2025-07-01", "2025-09-30"), "Q2"),
    (_column("B", "2025-04-01", "2025-09-30"), None),
    (
      _context("B", "2025-07-01", "2025-09-30")
      + _text("DateOfEndOfReportingPeriod", "B", "2025-09-30"),
      None,
    ),
  ],
  ids=["agree", "differ", "half-stated"],
)
def test_without_a_reported_column_the_periods_must_agree(
  tmp_path: Path, second: str, expected: str | None
):
  body = (
    _column("A", "2025-07-01", "2025-09-30")
    + second
    + _text("DateOfEndOfFinancialYear", "A", "2026-03-31")
    + _text("ReportingQuarter", "A", "Half yearly")
    + REVENUE.replace("OneD", "A")
  )
  assert _filing(tmp_path, body).fiscal_period_focus == expected


def test_a_dimensioned_date_does_not_count_for_the_length(tmp_path: Path):
  body = (
    _context("OneD", "2025-07-01", "2025-09-30")
    + _END
    + _context("SegmentD", "2025-07-01", "2025-09-30", member="t:NorthMember")
    + _dates("SegmentD", "2025-07-01", "2025-09-30")
    + _cover("Half yearly")
    + REVENUE
  )
  assert _filing(tmp_path, body).fiscal_period_focus is None


def test_a_half_year_without_a_financial_year_end_is_not_named(tmp_path: Path):
  body = (
    _column("OneD", "2025-04-01", "2025-09-30")
    + _text("ReportingQuarter", "OneD", "Half yearly")
    + REVENUE
  )
  assert _filing(tmp_path, body).fiscal_period_focus is None


def test_a_named_quarter_keeps_its_words(tmp_path: Path):
  body = (
    _column("OneD", "2025-04-01", "2025-09-30") + _cover("Second quarter") + REVENUE
  )
  assert _filing(tmp_path, body).fiscal_period_focus == "Q2"


@pytest.mark.parametrize(
  ("start", "end", "period", "explained"),
  [
    ("2025-04-01", "2025-09-30", "H1", True),
    ("2025-10-01", "2026-03-31", "H2", True),
    ("2025-07-01", "2025-09-30", "Q2", False),
  ],
)
def test_the_note_explains_a_half_year_only_when_there_is_one(
  tmp_path: Path, start: str, end: str, period: str, explained: bool
):
  loaded = _load(tmp_path, _half_yearly(start, end))
  filing = tools.describe_filing(loaded)["filing"]
  assert filing["fiscal_period"] == period
  assert "FY2025-26" in filing["fiscal_year_note"]
  assert ("H1" in filing["fiscal_year_note"]) is explained
  assert ("H2" in filing["fiscal_year_note"]) is explained
