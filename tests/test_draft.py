"""A report drafted a table at a time, against a taxonomy and without one:
what a table adds, what the check then says column by column, and the same
draft driven through the server's tools."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from xbrlkit.author import (
  ConceptRow,
  EntityRow,
  FactRow,
  LineRow,
  ReportRows,
  SectionRow,
  SumRow,
  build_report,
)
from xbrlkit.check import check_report
from xbrlkit.deserialize import from_holon_json
from xbrlkit.draft import (
  Column,
  DraftError,
  DraftHeader,
  ReportDraft,
  RoleSection,
  Row,
  Table,
)
from xbrlkit.holon import validate_holon
from xbrlkit.holon.workbook import to_workbook
from xbrlkit.information_block import (
  DIM_ALL,
  DIM_DIMENSION_DEFAULT,
  DIM_DIMENSION_DOMAIN,
  DIM_DOMAIN_MEMBER,
  DIM_HYPERCUBE_DIMENSION,
)
from xbrlkit.model import Arc, Concept, EntityIdentity, FilingMeta, Network, XbrlModel
from xbrlkit.serialize import to_holon

JUNE = date(2026, 6, 30)
TX = "https://example.com/taxonomy/gov/2026"
ROLE = "https://example.com/role/net-position"
UNIT_AXIS = "tx:UnitAxis"
FUND_AXIS = "tx:FundAxis"
PARENT_CHILD = "http://www.xbrl.org/2003/arcrole/parent-child"


def _concept(name: str, **flags: object) -> Concept:
  numeric = not flags.get("is_abstract", False)
  return Concept(
    qname=f"tx:{name}",
    namespace=TX,
    name=name,
    is_numeric=numeric,
    item_type="monetaryItemType" if numeric else "stringItemType",
    period_type="instant" if numeric else "duration",
    **flags,  # type: ignore[arg-type]
  )


def _taxonomy() -> XbrlModel:
  """A statement of net position in three columns: two activities and the
  primary government they add up to, with a typed axis for a named fund."""
  abstract = {"is_abstract": True}
  concepts = [
    _concept("Statement", **abstract),
    _concept("Table", is_hypercube_item=True, **abstract),
    _concept("LineItems", **abstract),
    _concept("UnitAxis", is_dimension_item=True, **abstract),
    _concept("FundAxis", is_dimension_item=True, **abstract),
    _concept("UnitDomain", is_domain_member=True, **abstract),
    _concept("Primary", is_domain_member=True, **abstract),
    _concept("Governmental", is_domain_member=True, **abstract),
    _concept("Business", is_domain_member=True, **abstract),
    _concept("Cash", balance="debit"),
    _concept("Receivables", balance="debit"),
    _concept("Unused", balance="debit"),
    _concept("Assets", balance="debit"),
    _concept("Liabilities", balance="credit"),
    _concept("NetPosition", balance="credit"),
  ]

  def arcs(arcrole: str, pairs: list[tuple[str, str]]) -> list[Arc]:
    return [
      Arc(from_qname=f"tx:{a}", to_qname=f"tx:{b}", arcrole=arcrole, order=float(i))
      for i, (a, b) in enumerate(pairs, start=1)
    ]

  lines = ["Cash", "Receivables", "Unused", "Assets", "Liabilities", "NetPosition"]
  presentation = arcs(
    PARENT_CHILD,
    [
      ("Statement", "Table"),
      ("Table", "UnitAxis"),
      ("UnitAxis", "UnitDomain"),
      ("UnitDomain", "Primary"),
      ("Primary", "Governmental"),
      ("Primary", "Business"),
      ("Table", "FundAxis"),
      ("Table", "LineItems"),
      *(("LineItems", line) for line in lines),
    ],
  )
  presentation[0].is_root = True
  definition = [
    *arcs(DIM_ALL, [("LineItems", "Table")]),
    *arcs(DIM_HYPERCUBE_DIMENSION, [("Table", "UnitAxis"), ("Table", "FundAxis")]),
    *arcs(DIM_DIMENSION_DOMAIN, [("UnitAxis", "UnitDomain")]),
    *arcs(DIM_DIMENSION_DEFAULT, [("UnitAxis", "UnitDomain")]),
    *arcs(
      DIM_DOMAIN_MEMBER,
      [
        ("UnitDomain", "Primary"),
        ("Primary", "Governmental"),
        ("Primary", "Business"),
        *(("LineItems", line) for line in lines),
      ],
    ),
  ]
  name = "0002 - Statement - Statement of Net Position"
  return XbrlModel(
    filing=FilingMeta(accession="gov-taxonomy-2026", cik="taxonomy"),
    entity=EntityIdentity(cik="taxonomy", name="Taxonomy"),
    concepts={c.qname: c for c in concepts},
    networks=[
      Network(role_uri=ROLE, definition=name, kind="presentation", arcs=presentation),
      Network(role_uri=ROLE, definition=name, kind="definition", arcs=definition),
    ],
  )


SUMS = [
  SumRow(total="tx:Assets", term="tx:Cash"),
  SumRow(total="tx:Assets", term="tx:Receivables"),
  SumRow(total="tx:Assets", term="city:Deposits"),
  SumRow(total="tx:NetPosition", term="tx:Assets", group="Net position identity"),
  SumRow(
    total="tx:NetPosition",
    term="tx:Liabilities",
    weight=-1,
    group="Net position identity",
  ),
]
COLUMNS = [
  Column(dims={UNIT_AXIS: "tx:Governmental"}),
  Column(dims={UNIT_AXIS: "tx:Business"}),
  Column(dims={UNIT_AXIS: "tx:Primary"}),
]


def _draft() -> ReportDraft:
  draft = ReportDraft(
    DraftHeader(
      report_id="city-2026",
      entity=EntityRow(identifier="city", name="The City"),
      period_end=JUNE,
      form="ACFR",
      namespaces={"city": "https://example.com/city"},
      sum_members=True,
    ),
    _taxonomy(),
  )
  draft.declare(
    [
      ConceptRow(
        qname="city:Deposits", label="Deposits", period_type="instant", balance="debit"
      )
    ]
  )
  draft.adopt(
    RoleSection(
      role="net-position",
      lines=[LineRow(concept="city:Deposits", parent="tx:LineItems")],
      sums=SUMS,
    )
  )
  return draft


def _page(receivables_total: float = 50) -> Table:
  return Table(
    end=JUNE,
    scale=1000,
    source="acfr.pdf#page=3",
    columns=COLUMNS,
    rows=[
      Row(concept="tx:Cash", label="Cash", values=[100, 20, 120]),
      Row(
        concept="tx:Receivables",
        label="Receivables",
        values=[40, 10, receivables_total],
      ),
      Row(concept="city:Deposits", label="Deposits", values=[5, None, 5]),
      Row(concept="tx:Assets", label="Total assets", values=[145, 30, 175]),
      Row(concept="tx:Liabilities", label="Total liabilities", values=[45, 10, 55]),
      Row(concept="tx:NetPosition", label="Net position", values=[100, 20, 120]),
    ],
  )


def test_a_page_becomes_facts_with_their_column_scale_and_source() -> None:
  draft = _draft()
  receipt = draft.add_table(_page())
  assert receipt == {"batch": 1, "added": 17, "replaced": 0, "blank": 1}
  model = draft.build()
  cash = next(
    f
    for f in model.facts
    if f.concept_qname == "tx:Cash" and f.dims[0].member_qname == "tx:Business"
  )
  assert cash.numeric_value == 20_000
  assert cash.decimals == "-3"
  assert cash.provenance is not None
  assert cash.provenance.source == "acfr.pdf#page=3&label=Cash"
  # The taxonomy's concept, as the taxonomy defines it.
  assert model.concepts["tx:Cash"].balance == "debit"


def test_every_column_is_footed_and_members_add_up() -> None:
  draft = _draft()
  draft.add_table(_page())
  model = draft.build()
  verdict = draft.check(model)
  assert verdict.ok, [p.to_dict() for p in verdict.problems]
  # Total assets in three columns, and the identity in three.
  assert verdict.calculations_checked == verdict.calculations_footed == 6
  assert verdict.members_checked == verdict.members_summed == 6
  assert draft.unplaced(model) == []
  # The same report under the default check has nothing to foot: no fact is
  # without a breakdown.
  assert check_report(model).calculations_checked == 0


def test_a_misread_cell_is_named_by_its_column_and_fixed_by_sending_the_row() -> None:
  draft = _draft()
  draft.add_table(_page(receivables_total=59))
  problems = draft.check().problems
  assert {p.code for p in problems} == {"does_not_foot", "members_do_not_sum"}
  foot = next(p for p in problems if p.code == "does_not_foot")
  assert foot.detail["breakdown"] == {UNIT_AXIS: "tx:Primary"}
  assert foot.detail["difference"] == -9_000

  fix = Table(
    end=JUNE,
    scale=1000,
    columns=COLUMNS,
    rows=[Row(concept="tx:Receivables", values=[40, 10, 50])],
  )
  assert draft.add_table(fix)["replaced"] == 3
  assert draft.check().ok


def test_a_table_with_a_cell_it_cannot_place_adds_nothing() -> None:
  draft = _draft()
  with pytest.raises(DraftError) as raised:
    draft.add_table(
      Table(
        end=JUNE,
        columns=COLUMNS[:1],
        rows=[
          Row(concept="tx:Cash", values=[1]),
          Row(concept="tx:Nope", label="Mystery", values=[2]),
          Row(concept="tx:Cash", values=[1, 2]),
        ],
      )
    )
  assert len(raised.value.problems) == 2
  assert not draft.facts


def test_the_adopted_role_is_cut_to_what_the_report_states() -> None:
  draft = _draft()
  draft.add_table(_page())
  model = draft.build()
  assert "tx:Unused" not in model.concepts
  presentation = next(n for n in model.networks if n.kind == "presentation")
  shown = {a.to_qname for a in presentation.arcs}
  assert {"tx:Cash", "city:Deposits", "tx:Governmental", "tx:UnitAxis"} <= shown
  assert "tx:Unused" not in shown
  # The breakdown reaches the renderings: a sheet with a row per column.
  pytest.importorskip("openpyxl")
  from io import BytesIO

  from openpyxl import load_workbook

  sheet = load_workbook(BytesIO(to_workbook(model))).worksheets[1]
  cells = [row[0] for row in sheet.iter_rows(values_only=True) if row[0]]
  assert any("Governmental" in str(cell) for cell in cells)


def test_a_line_is_placed_under_a_subtotal_the_page_does_not_print() -> None:
  """A sum row whose total has no value still says where its term belongs:
  the arc reaches the model and the holon, and there is nothing to foot."""
  draft = _draft()
  draft.declare(
    [
      ConceptRow(
        qname="city:LiquidAssets",
        label="Cash and deposits",
        period_type="instant",
        balance="debit",
      )
    ]
  )
  draft.adopt(
    RoleSection(
      role="net-position",
      lines=[LineRow(concept="city:Deposits", parent="tx:LineItems")],
      sums=[
        *SUMS,
        SumRow(total="city:LiquidAssets", term="city:Deposits", group="placement"),
        SumRow(total="city:LiquidAssets", term="tx:Cash", group="placement"),
        # a term the report does not state is still left out
        SumRow(total="city:LiquidAssets", term="tx:Unused", group="placement"),
      ],
    )
  )
  draft.add_table(_page())
  model = draft.build()
  assert draft.check(model).ok, draft.check(model).problems
  placement = next(
    n
    for n in model.networks
    if n.kind == "calculation" and n.role_uri.endswith("placement")
  )
  assert {(a.from_qname, a.to_qname) for a in placement.arcs} == {
    ("city:LiquidAssets", "city:Deposits"),
    ("city:LiquidAssets", "tx:Cash"),
  }
  assert "city:LiquidAssets" in model.concepts
  assert not [f for f in model.facts if f.concept_qname == "city:LiquidAssets"]
  holon = to_holon(model)
  assert validate_holon(holon).conforms
  again = from_holon_json(holon)
  kept = {
    (a.from_qname, a.to_qname)
    for n in again.networks
    if n.kind == "calculation"
    for a in n.arcs
  }
  assert ("city:LiquidAssets", "city:Deposits") in kept
  # resuming the saved draft writes the same rows again
  resumed = ReportDraft.from_json(draft.to_json(), _taxonomy()).build()
  assert any(
    n.kind == "calculation" and n.role_uri.endswith("placement")
    for n in resumed.networks
  )


def test_a_report_stated_wholly_in_columns_reads_that_way_in_the_databook() -> None:
  from xbrlkit.holon.databook import to_databook

  draft = _draft()
  draft.add_table(_page())
  draft.add_table(
    Table(
      end=JUNE,
      dims={UNIT_AXIS: "tx:Governmental"},
      columns=[Column(concept="tx:Cash")],
      rows=[Row(typed_dims={FUND_AXIS: "General"}, values=[70_000])],
    )
  )
  book = to_databook(draft.build(), links=False, inline_rdf=False)
  table = [line for line in book.splitlines() if line.startswith("|")]
  # Parts before the whole they add up to, as the statement prints them.
  assert "| 2026-06-30 | Governmental | Business | Primary |" in table
  cells = {
    row.split("|")[1].replace("&nbsp;", "").strip(" *"): [
      c.strip() for c in row.split("|")[2:-1]
    ]
    for row in table
  }
  assert cells["Cash"] == ["100,000", "20,000", "120,000"]
  # A dash on the page is an empty cell, and a further breakdown a row beneath.
  assert cells["Deposits"] == ["5,000", "", "5,000"]
  assert cells["General"] == ["70,000", "", ""]
  # The reporter's own line sits above the total it adds into.
  labels = list(cells)
  assert labels.index("Deposits") < labels.index("Assets")
  assert "No consolidated value" not in book
  # The columns say so; nothing else does.
  assert "drawn by" not in book


def test_a_typed_axis_names_a_breakdown_the_taxonomy_leaves_open() -> None:
  draft = _draft()
  draft.add_table(
    Table(
      end=JUNE,
      dims={UNIT_AXIS: "tx:Governmental"},
      columns=[Column(concept="tx:Cash"), Column(concept="tx:Liabilities")],
      rows=[
        Row(label="General Fund", typed_dims={FUND_AXIS: "General"}, values=[70, 30]),
        Row(label="Capital Fund", typed_dims={FUND_AXIS: "Capital"}, values=[30, 15]),
      ],
    )
  )
  model = draft.build()
  assert draft.unplaced(model) == []
  funds = {d.typed_value for f in model.facts for d in f.dims if not d.is_explicit}
  assert funds == {"General", "Capital"}
  back = from_holon_json(to_holon(model))
  assert {d.typed_value for f in back.facts for d in f.dims if d.typed_value} == funds


def test_a_total_is_checked_against_the_named_breakdowns_beneath_it() -> None:
  def funds(general: float) -> Table:
    return Table(
      end=JUNE,
      dims={UNIT_AXIS: "tx:Governmental"},
      columns=[Column(concept="tx:Cash")],
      rows=[
        Row(label="General Fund", typed_dims={FUND_AXIS: "General"}, values=[general]),
        Row(label="Capital Fund", typed_dims={FUND_AXIS: "Capital"}, values=[30]),
        Row(label="Total", values=[100]),
      ],
    )

  draft = _draft()
  draft.add_table(funds(70))
  verdict = draft.check()
  assert verdict.ok and verdict.members_summed == 1

  draft.add_table(funds(75))
  problem = next(p for p in draft.check().problems)
  assert problem.code == "members_do_not_sum"
  assert problem.detail["axis"] == FUND_AXIS
  assert problem.detail["difference"] == -5
  assert problem.detail["breakdown"] == {UNIT_AXIS: "tx:Governmental"}


def test_members_add_up_only_on_the_axes_named() -> None:
  draft = _draft()
  draft.add_table(_page(receivables_total=59))
  codes = lambda: {p.code for p in draft.check().problems}  # noqa: E731
  assert "members_do_not_sum" in codes()
  draft.header.sum_members = [FUND_AXIS]
  assert codes() == {"does_not_foot"}
  draft.header.sum_members = [UNIT_AXIS]
  assert "members_do_not_sum" in codes()


def test_a_figure_stated_twice_differently_is_reported() -> None:
  draft = _draft()
  draft.add_table(_page())
  again = Table(
    end=JUNE,
    scale=1000,
    source="acfr.pdf#page=5",
    columns=COLUMNS,
    rows=[Row(concept="tx:NetPosition", label="Ending", values=[100, 20, 121])],
  )
  receipt = draft.add_table(again)
  assert receipt["replaced"] == 3
  assert receipt["changed"] == [
    {
      "concept": "tx:NetPosition",
      "end": "2026-06-30",
      "breakdown": {UNIT_AXIS: "tx:Primary"},
      "was": 120_000,
      "now": 121_000,
      "was_source": "acfr.pdf#page=3&label=Net%20position",
    }
  ]


def test_a_draft_saves_and_resumes_and_its_holon_conforms() -> None:
  draft = _draft()
  draft.add_table(_page())
  again = ReportDraft.from_json(draft.to_json(), _taxonomy())
  model = again.build()
  assert again.check(model).ok
  assert len(model.facts) == 17
  holon = to_holon(model)
  assert validate_holon(holon).conforms
  assert len(from_holon_json(holon).facts) == 17


def test_removing_a_batch_takes_back_one_table() -> None:
  draft = _draft()
  draft.add_table(_page())
  extra = draft.add_table(
    Table(
      end=date(2025, 6, 30),
      columns=COLUMNS[:1],
      rows=[Row(concept="tx:Cash", values=[9])],
    )
  )
  assert draft.remove_batch(extra["batch"]) == 1
  assert len(draft.facts) == 17


def test_a_draft_without_a_taxonomy_takes_sections_line_by_line() -> None:
  draft = ReportDraft(
    DraftHeader(
      report_id="acme-2026-06",
      entity=EntityRow(identifier="acme", name="Acme"),
      namespaces={"acme": "https://example.com/acme"},
    )
  )
  draft.declare(
    [
      ConceptRow(qname="acme:Kpis", abstract=True),
      ConceptRow(qname="acme:Total", period_type="instant"),
      ConceptRow(qname="acme:A", period_type="instant"),
      ConceptRow(qname="acme:B", period_type="instant"),
    ]
  )
  draft.add_section(
    SectionRow(
      name="Totals",
      head="acme:Kpis",
      lines=[
        LineRow(concept="acme:Total"),
        LineRow(concept="acme:A", parent="acme:Total", weight=1),
        LineRow(concept="acme:B", parent="acme:Total", weight=1),
      ],
    )
  )
  draft.add_table(
    Table(
      columns=[Column(end=JUNE), Column(end=date(2025, 6, 30))],
      rows=[
        Row(concept="acme:Total", values=[10, 7]),
        Row(concept="acme:A", values=[6, 4]),
        Row(concept="acme:B", values=[4, 3]),
      ],
    )
  )
  verdict = draft.check()
  assert verdict.ok
  assert verdict.calculations_footed == 2


def test_rows_take_a_taxonomy_typed_values_and_grouped_sums() -> None:
  # The same additions through ``build_report`` alone, for a caller that
  # sends a report whole.
  model = build_report(
    ReportRows(
      report_id="whole",
      entity=EntityRow(identifier="city", name="The City"),
      reporting_style="authored-package",
      sections=[
        SectionRow(
          name="Net position",
          head="tx:Statement",
          lines=[
            LineRow(concept=f"tx:{n}") for n in ("Assets", "Liabilities", "NetPosition")
          ],
          sums=[
            SumRow(total="tx:NetPosition", term="tx:Assets", group="Identity"),
            SumRow(
              total="tx:NetPosition", term="tx:Liabilities", weight=-1, group="Identity"
            ),
          ],
        )
      ],
      facts=[
        FactRow(
          concept=f"tx:{n}",
          value=v,
          end=JUNE,
          unit="USD",
          typed_dims={FUND_AXIS: "General"},
        )
        for n, v in (("Assets", 9), ("Liabilities", 4), ("NetPosition", 5))
      ],
    ),
    known=_taxonomy().concepts,
  )
  assert model.concepts["tx:Assets"].balance == "debit"
  assert check_report(model).calculations_checked == 0
  verdict = check_report(model, dimensional=True)
  assert verdict.ok and verdict.calculations_footed == 1


@pytest.mark.asyncio
async def test_the_server_drafts_checks_and_exports_a_report(tmp_path: Path) -> None:
  pytest.importorskip("mcp")
  from mcp.client import Client

  from xbrlkit.serve import FilingSession, build_server

  taxonomy = tmp_path / "gov-taxonomy.json"
  taxonomy.write_text(_taxonomy().model_dump_json(), encoding="utf-8")
  session = FilingSession()

  async def call(client: Client, name: str, **arguments: object) -> dict:
    result = await client.call_tool(name, arguments)
    return json.loads(result.content[0].text)

  try:
    async with Client(build_server(session, tmp_path, graph_tools=False)) as client:
      loaded = await call(client, "load_filing", source=str(taxonomy), filing_id="gov")
      assert loaded.get("loaded") == "gov", loaded
      started = await call(
        client,
        "start_report",
        report_id="city-2026",
        entity_name="The City",
        period_end="2026-06-30",
        form="ACFR",
        taxonomy="gov",
        namespaces={"city": "https://example.com/city"},
        sum_members=True,
      )
      assert started["taxonomy"] == "gov", started
      section = await call(
        client,
        "add_section",
        role="net-position",
        concepts=[
          {"qname": "city:Deposits", "period_type": "instant", "balance": "debit"}
        ],
        lines=[{"concept": "city:Deposits", "parent": "tx:LineItems"}],
        sums=[s.model_dump() for s in SUMS],
      )
      axes = {a["axis"]: a for a in section["section"]["axes"]}
      assert axes[UNIT_AXIS]["members"] == [
        "tx:Primary",
        "tx:Governmental",
        "tx:Business",
      ]
      assert axes[FUND_AXIS]["typed"] is True

      page = _page(receivables_total=59).model_dump(mode="json")
      added = await call(client, "add_facts", table=page)
      assert added["added"] == 17, added
      assert {p["code"] for p in added["problems"]} == {
        "does_not_foot",
        "members_do_not_sum",
      }
      fixed = await call(
        client,
        "add_facts",
        table={
          "end": "2026-06-30",
          "scale": 1000,
          "columns": page["columns"],
          "rows": [{"concept": "tx:Receivables", "values": [40, 10, 50]}],
        },
      )
      assert fixed["replaced"] == 3 and fixed["check"]["ok"], fixed

      refused = await call(
        client,
        "add_facts",
        table={
          "end": "2026-06-30",
          "columns": [{}],
          "rows": [{"concept": "tx:Nope", "values": [1]}],
        },
      )
      assert refused["added"] == 0 and refused["refused"], refused

      # The draft reads like any loaded filing, and exports as one.
      block = await call(
        client, "information_block", block="net-position", filing="city-2026"
      )
      assert any(row.get("members") for row in block["rows"]), block
      verdict = await call(client, "check_report", filing="city-2026", sum_members=True)
      assert verdict["ok"] and verdict["calculations_footed"] == 6, verdict
      exported = await call(client, "export_filing", format="holon", filing="city-2026")
      assert Path(exported["path"]).is_file(), exported
  finally:
    session.close()

  # A second server finds the saved draft and goes on with it.
  session = FilingSession()
  try:
    async with Client(build_server(session, tmp_path, graph_tools=False)) as client:
      await call(client, "load_filing", source=str(taxonomy), filing_id="gov")
      resumed = await call(
        client,
        "start_report",
        report_id="city-2026",
        taxonomy="gov",
        resume=True,
        namespaces={"extra": "https://example.com/extra"},
        sum_axes=[UNIT_AXIS],
      )
      assert resumed["facts"] == 17 and resumed["check"]["ok"], resumed
      header = session.drafts["city-2026"].header
      assert header.namespaces["extra"] and header.sum_members == [UNIT_AXIS]
  finally:
    session.close()
