"""A member the filing names and its taxonomy never declares (xbrlkit #157).

NSE results filings name explicit members their taxonomy has no concept for
(``in-bse-fin:FourReportableSegmentRevenue02Member`` on an axis whose members
are ``ReportableSegments1Member`` to ``7``). Arelle resolves no concept for
such a member, so the fact kept its axis and lost its member: four segment
rows read as one. The parse now keeps the member as the filing wrote it,
registers a minimal concept for it (qname, namespace and name, marked
``is_undeclared``), and counts those facts by axis in ``parse_report``. An
information block takes such a member on an axis it holds (#158 review).

The synthetic instances load offline against a small schema that declares two
axes (one explicit, one typed) and one member of each explicit axis. The last
two tests read the same pattern against the real 2020 Ind AS taxonomy and skip
unless that archive is in the cache (``xbrlkit cache taxonomy add <zip>``).
No NSE filing is in this repo.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from xbrlkit.config import Config
from xbrlkit.model import Concept, FilingMeta, XbrlModel
from xbrlkit.parse import close, load_model, nse_registry, taxonomy_cache, to_xbrl_model
from xbrlkit.parse.taxonomy_resolver import registry_packages
from tests.test_parse_contexts import HEAD, _fact

SCHEMA = """<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
    xmlns:xbrli="http://www.xbrl.org/2003/instance"
    xmlns:xbrldt="http://xbrl.org/2005/xbrldt" xmlns:t="http://example.com/t"
    targetNamespace="http://example.com/t" elementFormDefault="qualified">
  <xs:import namespace="http://www.xbrl.org/2003/instance"
      schemaLocation="http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd"/>
  <xs:import namespace="http://xbrl.org/2005/xbrldt"
      schemaLocation="http://www.xbrl.org/2005/xbrldt-2005.xsd"/>
  <xs:element name="Revenue" id="t_Revenue" type="xbrli:monetaryItemType"
      substitutionGroup="xbrli:item" nillable="true" xbrli:periodType="duration"/>
  <xs:element name="Costs" id="t_Costs" type="xbrli:monetaryItemType"
      substitutionGroup="xbrli:item" nillable="true" xbrli:periodType="duration"/>
  <xs:element name="SegAxis" id="t_SegAxis" type="xbrli:stringItemType"
      substitutionGroup="xbrldt:dimensionItem" abstract="true" nillable="true"
      xbrli:periodType="duration"/>
  <xs:element name="RegionAxis" id="t_RegionAxis" type="xbrli:stringItemType"
      substitutionGroup="xbrldt:dimensionItem" abstract="true" nillable="true"
      xbrli:periodType="duration"/>
  <xs:element name="CodeAxis" id="t_CodeAxis" type="xbrli:stringItemType"
      substitutionGroup="xbrldt:dimensionItem" abstract="true" nillable="true"
      xbrli:periodType="duration" xbrldt:typedDomainRef="#t_Code"/>
  <xs:element name="Code" id="t_Code" type="xs:string"/>
  <xs:element name="SegOneMember" id="t_SegOneMember" type="xbrli:stringItemType"
      substitutionGroup="xbrli:item" abstract="true" nillable="true"
      xbrli:periodType="duration"/>
  <xs:element name="NorthMember" id="t_NorthMember" type="xbrli:stringItemType"
      substitutionGroup="xbrli:item" abstract="true" nillable="true"
      xbrli:periodType="duration"/>
</xs:schema>
"""

IDENTIFIER = '<xbrli:identifier scheme="http://example.com/id">ACME</xbrli:identifier>'
PERIOD = (
  "<xbrli:period><xbrli:startDate>2022-10-01</xbrli:startDate>"
  "<xbrli:endDate>2022-12-31</xbrli:endDate></xbrli:period>"
)


def _dim_context(
  context_id: str,
  explicit: dict[str, str] | None = None,
  typed: dict[str, str] | None = None,
  holder: str = "segment",
) -> str:
  """A declared context qualified by explicit (axis -> member) and typed
  (axis -> value) dimensions, inside ``<xbrli:segment>`` or ``<xbrli:scenario>``."""
  inner = "".join(
    f'<xbrldi:explicitMember dimension="{axis}">{member}</xbrldi:explicitMember>'
    for axis, member in (explicit or {}).items()
  ) + "".join(
    f'<xbrldi:typedMember dimension="{axis}"><t:Code>{value}</t:Code>'
    "</xbrldi:typedMember>"
    for axis, value in (typed or {}).items()
  )
  qualifier = f"<xbrli:{holder}>{inner}</xbrli:{holder}>"
  # a segment sits inside the entity, a scenario after the period
  entity, period = IDENTIFIER, PERIOD
  if holder == "segment":
    entity = f"<xbrli:entity>{IDENTIFIER}{qualifier}</xbrli:entity>"
  else:
    entity = f"<xbrli:entity>{IDENTIFIER}</xbrli:entity>"
    period = PERIOD + qualifier
  return (
    f'<xbrli:context id="{context_id}" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">'
    f"{entity}{period}</xbrli:context>\n"
  )


def _parse(tmp_path: Path, body: str) -> XbrlModel:
  (tmp_path / "t.xsd").write_text(SCHEMA)
  instance = tmp_path / "i.xml"
  instance.write_text(HEAD + body + "</xbrli:xbrl>\n")
  mx = load_model(str(instance), cache_dir=tmp_path / "cache", offline=True)
  try:
    return to_xbrl_model(mx, FilingMeta(accession="acc", cik="0000000042"))
  finally:
    close(mx.modelManager.cntlr)


def _dims(model: XbrlModel, concept: str = "t:Revenue") -> list[list[tuple]]:
  return [
    [(d.axis_qname, d.member_qname, d.typed_value, d.is_explicit) for d in f.dims]
    for f in model.facts
    if f.concept_qname == concept
  ]


def _element_types(model: XbrlModel) -> dict[str, str]:
  """Each concept's ``rs:elementType`` in the holon graph, by qname."""
  from rdflib import RDF

  from xbrlkit.serialize._kernel.jsonld import RS
  from xbrlkit.serialize.graph import build_holon_graph

  graph = build_holon_graph(model)
  return {
    str(graph.value(s, RS.internalId)): str(graph.value(s, RS.elementType))
    for s in graph.subjects(RDF.type, RS.Element)
  }


def _round_trips(model: XbrlModel) -> list[XbrlModel]:
  """The model read back from its holon and from its Tavi JSON."""
  from xbrlkit.deserialize.holon import from_holon_json
  from xbrlkit.deserialize.tavi import from_tavi_json
  from xbrlkit.serialize import to_holon, to_tavi

  return [from_holon_json(to_holon(model)), from_tavi_json(to_tavi(model))]


UNDECLARED = (
  _dim_context("Seg2", {"t:SegAxis": "t:SegTwoMember"})
  + _fact("Revenue", "Seg2", 4)
  + _fact("Costs", "Seg2", 1)
)


def test_an_undeclared_explicit_member_keeps_its_qname_and_is_counted(tmp_path: Path):
  model = _parse(tmp_path, UNDECLARED)

  # the member as the filing wrote it, on both facts of the context
  assert _dims(model) == [[("t:SegAxis", "t:SegTwoMember", None, True)]]
  assert _dims(model, "t:Costs") == [[("t:SegAxis", "t:SegTwoMember", None, True)]]
  assert model.parse_report is not None
  assert model.parse_report.undeclared_member_facts == 2
  assert [
    (u.axis, u.facts, u.members) for u in model.parse_report.undeclared_members
  ] == [("t:SegAxis", 2, ["t:SegTwoMember"])]
  # nothing else is reported: the facts are in the model, none dropped or rebuilt
  assert model.parse_report.dropped == []
  assert model.parse_report.recovered_contexts == []
  assert len(model.facts) == 2


def test_the_registered_concept_holds_only_what_the_filing_states(tmp_path: Path):
  model = _parse(tmp_path, UNDECLARED)

  concept = model.concepts["t:SegTwoMember"]
  # qname, namespace and name come from the filed qname; nothing else is set
  assert (concept.qname, concept.namespace, concept.name) == (
    "t:SegTwoMember",
    "http://example.com/t",
    "SegTwoMember",
  )
  assert concept == Concept(
    qname="t:SegTwoMember",
    namespace="http://example.com/t",
    name="SegTwoMember",
    is_undeclared=True,
    is_domain_member=True,
  )
  assert concept.labels == [] and concept.pref_label is None
  assert concept.period_type is None and concept.item_type is None
  # a filing names it as an explicit member, so its role is member (#164); it
  # is not abstract: the taxonomy never said so
  assert concept.is_domain_member and not concept.is_abstract
  # the holon says member, and so does the model after a holon or Tavi round trip
  assert _element_types(model)["t:SegTwoMember"] == "member"
  for back in _round_trips(model):
    assert back.concepts["t:SegTwoMember"].is_domain_member
    assert back.concepts["t:SegTwoMember"].is_undeclared
    assert not back.concepts["t:SegTwoMember"].is_abstract
    assert _element_types(back)["t:SegTwoMember"] == "member"
  # a declared member keeps what the taxonomy says about it
  (tmp_path / "d").mkdir()
  declared = _parse(
    tmp_path / "d",
    _dim_context("Seg1", {"t:SegAxis": "t:SegOneMember"}) + _fact("Revenue", "Seg1", 7),
  ).concepts["t:SegOneMember"]
  assert declared.is_abstract and declared.period_type == "duration"


def test_a_declared_member_is_not_counted(
  tmp_path: Path, caplog: pytest.LogCaptureFixture
):
  body = _dim_context("Seg1", {"t:SegAxis": "t:SegOneMember"}) + _fact(
    "Revenue", "Seg1", 7
  )
  with caplog.at_level(logging.WARNING, logger="xbrlkit.parse.to_model"):
    model = _parse(tmp_path, body)

  assert _dims(model) == [[("t:SegAxis", "t:SegOneMember", None, True)]]
  assert "t:SegOneMember" in model.concepts
  assert model.parse_report is None
  assert caplog.text == ""


def test_a_typed_dimension_and_a_declared_member_behave_as_before(tmp_path: Path):
  body = (
    _dim_context("Typed", typed={"t:CodeAxis": "A-17"})
    + _dim_context(
      "Both",
      {"t:RegionAxis": "t:NorthMember"},
      {"t:CodeAxis": "B-2"},
      holder="scenario",
    )
    + _fact("Revenue", "Typed", 1)
    + _fact("Revenue", "Both", 2)
  )
  model = _parse(tmp_path, body)

  by_value = {f.value_str: f for f in model.facts}
  typed = by_value["1"].dims
  assert [
    (d.axis_qname, d.member_qname, d.typed_value, d.is_explicit) for d in typed
  ] == [("t:CodeAxis", None, "A-17", False)]
  both = {d.axis_qname: d for d in by_value["2"].dims}
  assert both["t:RegionAxis"].member_qname == "t:NorthMember"
  assert (
    both["t:RegionAxis"].is_explicit and both["t:RegionAxis"].axis_type == "scenario"
  )
  assert both["t:CodeAxis"].member_qname is None
  assert both["t:CodeAxis"].typed_value == "B-2"
  # a typed dimension has no member to declare: nothing is counted
  assert model.parse_report is None


def test_the_count_is_by_axis_and_counts_a_fact_once(tmp_path: Path):
  body = (
    _dim_context("Seg2", {"t:SegAxis": "t:SegTwoMember"})
    + _dim_context("Seg3", {"t:SegAxis": "t:SegThreeMember"})
    + _dim_context("Seg1", {"t:SegAxis": "t:SegOneMember"})  # declared
    + _dim_context(
      "Two",
      {"t:SegAxis": "t:SegTwoMember", "t:RegionAxis": "t:EastMember"},
    )
    + _fact("Revenue", "Seg2", 2)
    + _fact("Revenue", "Seg3", 3)
    + _fact("Revenue", "Seg1", 1)
    + _fact("Revenue", "Two", 9)
  )
  model = _parse(tmp_path, body)

  report = model.parse_report
  assert report is not None
  # four facts, one declared: three are counted, the last under two axes
  assert report.undeclared_member_facts == 3
  by_axis = {u.axis: u for u in report.undeclared_members}
  assert set(by_axis) == {"t:SegAxis", "t:RegionAxis"}
  assert by_axis["t:SegAxis"].facts == 3
  assert by_axis["t:SegAxis"].members == ["t:SegTwoMember", "t:SegThreeMember"]
  assert by_axis["t:RegionAxis"].facts == 1
  assert by_axis["t:RegionAxis"].members == ["t:EastMember"]
  # every member is kept as filed, the declared one too
  kept = {
    f.value_str: {d.axis_qname: d.member_qname for d in f.dims} for f in model.facts
  }
  assert kept["1"] == {"t:SegAxis": "t:SegOneMember"}
  assert kept["9"] == {"t:SegAxis": "t:SegTwoMember", "t:RegionAxis": "t:EastMember"}


def test_the_load_warning_and_describe_filing_say_it(
  tmp_path: Path, caplog: pytest.LogCaptureFixture
):
  from xbrlkit.config import Config
  from xbrlkit.serve import tools
  from xbrlkit.serve.session import FilingSession

  (tmp_path / "t.xsd").write_text(SCHEMA)
  instance = tmp_path / "i.xml"
  instance.write_text(HEAD + UNDECLARED + "</xbrli:xbrl>\n")
  session = FilingSession(Config(cache_dir=tmp_path / "cache", arelle_offline=True))
  with caplog.at_level(logging.WARNING, logger="xbrlkit.parse.to_model"):
    loaded = session.load(str(instance))

  assert "2 fact(s) placed under undeclared member(s) (t:SegAxis: 2)" in caplog.text
  for payload in (tools.load_receipt(loaded), tools.describe_filing(loaded)):
    report = payload["parse_report"]
    assert report["facts_under_undeclared_members"] == 2
    assert report["undeclared_members"] == [
      {
        "axis": "t:SegAxis",
        "facts": 2,
        "members": ["t:SegTwoMember"],
        "member_count": 1,
      }
    ]
    assert "taxonomy" in report["note"] and "no label" in report["note"]
  # fact_grid reads the member as a qname with no label
  grid = tools.fact_grid(loaded, ["Revenue"], include_dimensions=True)
  assert [r["dims"] for r in grid["rows"]] == [
    [{"axis": "t:SegAxis", "member": "t:SegTwoMember"}]
  ]


def test_the_member_travels_through_holon_and_tavi(tmp_path: Path):
  from xbrlkit.deserialize.holon import from_holon_json
  from xbrlkit.deserialize.tavi import from_tavi_json
  from xbrlkit.serialize import to_holon, to_tavi

  model = _parse(tmp_path, UNDECLARED)

  for back in (from_holon_json(to_holon(model)), from_tavi_json(to_tavi(model))):
    assert _dims(back) == [[("t:SegAxis", "t:SegTwoMember", None, True)]]


def test_the_lpg_writes_the_dimension_and_the_member_element(tmp_path: Path):
  from xbrlkit.serialize import to_graph_tables

  tables = to_graph_tables(_parse(tmp_path, UNDECLARED))

  # the LPG finds a member through its concept: the minimal one is enough
  assert [
    (d["axis"], d["member"], d["is_explicit"]) for d in tables.nodes["Dimension"]
  ] == [("SegAxis", "SegTwoMember", True)]
  elements = {e["qname"]: e for e in tables.nodes["Element"]}
  assert elements["t:SegTwoMember"]["name"] == "SegTwoMember"
  assert elements["t:SegTwoMember"]["uri"] == "http://example.com/t#SegTwoMember"


def test_the_lpg_keeps_the_member_after_holon_and_tavi(tmp_path: Path):
  from xbrlkit.deserialize.holon import from_holon_json
  from xbrlkit.deserialize.tavi import from_tavi_json
  from xbrlkit.serialize import to_graph_tables, to_holon, to_tavi

  model = _parse(tmp_path, UNDECLARED)

  for back in (from_holon_json(to_holon(model)), from_tavi_json(to_tavi(model))):
    tables = to_graph_tables(back)
    assert [
      (d["axis"], d["member"], d["is_explicit"]) for d in tables.nodes["Dimension"]
    ] == [("SegAxis", "SegTwoMember", True)]
    elements = {e["qname"]: e for e in tables.nodes["Element"]}
    assert elements["t:SegTwoMember"]["name"] == "SegTwoMember"
    assert elements["t:SegTwoMember"]["uri"] == "http://example.com/t#SegTwoMember"


# Review of #158: the minimal concept is marked, the mark travels, and an
# information block takes such a member on an axis it holds.

MARKED_AND_DECLARED = (
  _dim_context("Seg2", {"t:SegAxis": "t:SegTwoMember"})
  + _dim_context("Seg1", {"t:SegAxis": "t:SegOneMember"})
  + _fact("Revenue", "Seg2", 4)
  + _fact("Revenue", "Seg1", 7)
)


def test_only_the_minimal_concept_is_marked_undeclared(tmp_path: Path):
  model = _parse(tmp_path, MARKED_AND_DECLARED)

  assert model.concepts["t:SegTwoMember"].is_undeclared is True
  # a declared member, and every other concept the taxonomy gives, is never marked
  assert model.concepts["t:SegOneMember"].is_undeclared is False
  assert [q for q, c in model.concepts.items() if c.is_undeclared] == ["t:SegTwoMember"]


def test_the_mark_survives_holon_and_tavi(tmp_path: Path):
  from xbrlkit.deserialize.holon import from_holon_json
  from xbrlkit.deserialize.tavi import from_tavi_json
  from xbrlkit.serialize import to_holon, to_tavi

  model = _parse(tmp_path, MARKED_AND_DECLARED)

  for back in (from_holon_json(to_holon(model)), from_tavi_json(to_tavi(model))):
    assert [q for q, c in back.concepts.items() if c.is_undeclared] == [
      "t:SegTwoMember"
    ]
    assert back.concepts["t:SegOneMember"].is_undeclared is False


def test_the_member_count_stands_beside_the_sample(
  tmp_path: Path, caplog: pytest.LogCaptureFixture
):
  from xbrlkit.config import Config
  from xbrlkit.serve import tools
  from xbrlkit.serve.session import FilingSession

  names = ["Two", "Three", "Four", "Five", "Six", "Seven"]
  body = "".join(
    _dim_context(f"S{n}", {"t:SegAxis": f"t:Seg{n}Member"}) for n in names
  ) + "".join(_fact("Revenue", f"S{n}", i) for i, n in enumerate(names, 1))
  model = _parse(tmp_path, body)

  assert model.parse_report is not None
  (group,) = model.parse_report.undeclared_members
  # six members on the axis; the sample keeps five of them, the count all six
  assert group.facts == 6
  assert group.members == [f"t:Seg{n}Member" for n in names[:5]]
  assert group.member_count == 6

  (tmp_path / "s").mkdir()
  (tmp_path / "s" / "t.xsd").write_text(SCHEMA)
  instance = tmp_path / "s" / "i.xml"
  instance.write_text(HEAD + body + "</xbrli:xbrl>\n")
  session = FilingSession(
    Config(cache_dir=tmp_path / "s" / "cache", arelle_offline=True)
  )
  loaded = session.load(str(instance))
  report = tools.describe_filing(loaded)["parse_report"]
  assert report["undeclared_members"][0]["member_count"] == 6
  assert len(report["undeclared_members"][0]["members"]) == 5


def test_a_block_takes_an_undeclared_member_only_on_an_axis_it_holds():
  from tests.test_information_block import (
    COST_ROLE,
    GEO_AXIS,
    MATURITY_ROLE,
    SEGMENT_AXIS,
    _breakdown,
    _model,
    _presents,
    _with,
  )
  from xbrlkit.information_block import fact_membership, plan_blocks
  from xbrlkit.model import DimQualifier

  base = _model()
  member = "acme:FourSegmentRevenue02Member"
  concepts = dict(base.concepts)
  concepts[member] = Concept(
    qname=member,
    namespace="http://acme.example/20241231",
    name="FourSegmentRevenue02Member",
    is_undeclared=True,
  )
  on_geo = _breakdown("geo", "us-gaap:OperatingLeaseCost", member, "D-2024")
  on_geo.dims = [DimQualifier(axis_qname=GEO_AXIS, member_qname=member)]
  m = _with(
    base.model_copy(update={"concepts": concepts}),
    # the maturities section presents the segment axis and lists one member
    [
      _presents(
        MATURITY_ROLE,
        "us-gaap:LesseeOperatingLeaseLiabilityPaymentsDue",
        ["acme:WidgetsMember"],
      )
    ],
    [
      # the lease-cost cube holds the segment axis
      _breakdown("cube", "us-gaap:OperatingLeaseCost", member, "D-2024"),
      # the maturities presentation holds it, and is closed to other members
      _breakdown(
        "pres",
        "us-gaap:LesseeOperatingLeaseLiabilityPaymentsDueNextTwelveMonths",
        member,
      ),
      # geography is an axis of neither section
      on_geo,
    ],
  )
  membership = fact_membership(m, plan_blocks(m))

  assert "cube" in {f.id for f in membership[COST_ROLE]}
  assert "pres" in {f.id for f in membership[MATURITY_ROLE]}
  assert "geo" not in {f.id for facts in membership.values() for f in facts}
  # the cube's own axis, for the record: the segment axis, not geography
  cost = next(b for b in plan_blocks(m) if b.role_uri == COST_ROLE)
  assert [a.qname for a in cost.axes] == [SEGMENT_AXIS]


# The pattern of BAJAJHIND (quarter ended 30 Sep 2020), written against the real
# 2020 Ind AS taxonomy: it declares ReportableSegments1Member to 7Member on
# ReportableSegmentsAxis, and the filing names four members it never declares.
# Values are BAJAJHIND's quarter (Jul-Sep 2020) column; the contexts use this
# module's stand-in quarter PERIOD.
_NS = "http://www.bseindia.com/xbrl/fin/2020-03-31/in-bse-fin"
_SEGMENTS = {
  "OneReportableSegmentRevenue01Member": 584_600_000,
  "OneReportableSegmentRevenue02Member": 4_100_000,
  "OneReportableSegmentRevenue03Member": 34_600_000,
  "OneReportableSegmentRevenue04Member": 15_191_600_000,
}


def _bajaj_model(tmp_path: Path, config: Config) -> XbrlModel:
  """The BAJAJHIND-shaped instance parsed against the cached 2020 taxonomy;
  skips when that taxonomy is not in the cache."""
  taxonomy = next(
    t
    for t in nse_registry.TAXONOMIES
    if "Ind-AS_entry_point_2020-03-31.xsd" in t.schema_refs
  )
  if not taxonomy_cache.is_cached(taxonomy, config):
    pytest.skip(f"{taxonomy.title} is not in the cache")
  contexts = "".join(
    _dim_context(
      f"Seg{n}",
      {"in-bse-fin:ReportableSegmentsAxis": f"in-bse-fin:{member}"},
      holder="scenario",
    )
    for n, member in enumerate(_SEGMENTS, 1)
  )
  facts = "".join(
    f'<in-bse-fin:SegmentRevenue contextRef="Seg{n}" unitRef="INR" decimals="-5">'
    f"{value}.00</in-bse-fin:SegmentRevenue>\n"
    for n, value in enumerate(_SEGMENTS.values(), 1)
  )
  instance = tmp_path / "filing.xml"
  instance.write_text(
    HEAD.replace('xmlns:t="http://example.com/t"', f'xmlns:in-bse-fin="{_NS}"').replace(
      'xlink:href="t.xsd"', 'xlink:href="Ind-AS_entry_point_2020-03-31.xsd"'
    )
    + contexts
    + facts
    + "</xbrli:xbrl>\n",
    encoding="utf-8",
  )
  with registry_packages(instance, config=config) as resolved:
    mx = load_model(
      instance,
      tmp_path / "arelle",
      offline=True,
      packages=resolved.packages,
      config=config,
    )
    try:
      return to_xbrl_model(mx, FilingMeta(accession="acc", cik="0000000042"))
    finally:
      close(mx.modelManager.cntlr)


def test_real_taxonomy_segment_block_admits_the_four_rows(tmp_path: Path):
  from xbrlkit.serve import tools
  from xbrlkit.serve.session import FilingSession

  config = Config(arelle_offline=True, taxonomy_fetch=False)
  model = _bajaj_model(tmp_path, config)
  loaded = FilingSession(config).put("bajaj", model, "synthetic")

  # [300100] Segment information
  block = tools.information_block(loaded, "SegmentInformation")
  rows = [r for r in block["rows"] if r["concept"] == "in-bse-fin:SegmentRevenue"]
  # the 2020 taxonomy presents SegmentRevenue twice in this section; each row
  # shows the four segments, and none is collapsed or cut
  assert [r["depth"] for r in rows] == [3, 2]
  for row in rows:
    assert "values" not in row and "members_omitted" not in row
    assert {
      member: list(by_period.values()) for member, by_period in row["members"].items()
    } == {f"in-bse-fin:{member}": [float(value)] for member, value in _SEGMENTS.items()}


def test_real_taxonomy_four_segment_rows_stay_four(tmp_path: Path):
  from xbrlkit.serve import tools
  from xbrlkit.serve.session import FilingSession

  config = Config(arelle_offline=True, taxonomy_fetch=False)
  model = _bajaj_model(tmp_path, config)
  loaded = FilingSession(config).put("bajaj", model, "synthetic")
  grid = tools.fact_grid(loaded, ["SegmentRevenue"], include_dimensions=True)
  assert [(r["dims"][0]["member"], r["value"]) for r in grid["rows"]] == [
    (f"in-bse-fin:{member}", float(value)) for member, value in _SEGMENTS.items()
  ]
  assert model.parse_report is not None
  assert model.parse_report.undeclared_member_facts == 4
  assert [(u.axis, u.facts) for u in model.parse_report.undeclared_members] == [
    ("in-bse-fin:ReportableSegmentsAxis", 4)
  ]


# #164: the member's role, a member the parse cannot read at all, and what
# fact_grid says of an undeclared member.

# The prefix `nope` is declared nowhere in the instance, so Arelle reads no
# qname for the member: the dimension is explicit and its member is None.
UNREADABLE = (
  '<xbrli:context id="Bad" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">'
  f"<xbrli:entity>{IDENTIFIER}<xbrli:segment>"
  '<xbrldi:explicitMember dimension="t:SegAxis">nope:Thing</xbrldi:explicitMember>'
  f"</xbrli:segment></xbrli:entity>{PERIOD}</xbrli:context>\n"
)


def test_an_unreadable_explicit_member_is_counted_under_its_axis(tmp_path: Path):
  model = _parse(tmp_path, UNREADABLE + _fact("Revenue", "Bad", 5))

  # the fact keeps its axis and no member, as before
  assert _dims(model) == [[("t:SegAxis", None, None, True)]]
  report = model.parse_report
  assert report is not None
  assert report.undeclared_member_facts == 1
  (group,) = report.undeclared_members
  assert (group.axis, group.facts, group.members, group.member_count) == (
    "t:SegAxis",
    1,
    [],
    0,
  )
  assert group.unreadable == 1
  assert len(model.facts) == 1 and report.dropped == []


def test_an_unreadable_member_stands_beside_an_undeclared_one(tmp_path: Path):
  body = (
    UNREADABLE
    + _dim_context("Seg2", {"t:SegAxis": "t:SegTwoMember"})
    + _fact("Revenue", "Bad", 5)
    + _fact("Revenue", "Seg2", 4)
    + _fact("Costs", "Seg2", 1)
  )
  model = _parse(tmp_path, body)

  report = model.parse_report
  assert report is not None
  assert report.undeclared_member_facts == 3
  (group,) = report.undeclared_members
  assert (group.axis, group.facts, group.unreadable) == ("t:SegAxis", 3, 1)
  # the sample and the count hold named members only
  assert (group.members, group.member_count) == (["t:SegTwoMember"], 1)


def test_an_unreadable_member_is_named_in_the_warning_receipt_and_description(
  tmp_path: Path, caplog: pytest.LogCaptureFixture
):
  from xbrlkit.serve import tools
  from xbrlkit.serve.session import FilingSession

  (tmp_path / "t.xsd").write_text(SCHEMA)
  instance = tmp_path / "i.xml"
  instance.write_text(
    HEAD
    + UNREADABLE
    + _dim_context("Seg2", {"t:SegAxis": "t:SegTwoMember"})
    + _fact("Revenue", "Bad", 5)
    + _fact("Revenue", "Seg2", 4)
    + "</xbrli:xbrl>\n"
  )
  session = FilingSession(Config(cache_dir=tmp_path / "cache", arelle_offline=True))
  with caplog.at_level(logging.WARNING, logger="xbrlkit.parse.to_model"):
    loaded = session.load(str(instance))

  assert (
    "2 fact(s) placed under undeclared member(s) "
    "(t:SegAxis: 2, 1 with a member that could not be read)"
  ) in caplog.text
  for payload in (tools.load_receipt(loaded), tools.describe_filing(loaded)):
    report = payload["parse_report"]
    assert report["facts_under_undeclared_members"] == 2
    assert report["undeclared_members"] == [
      {
        "axis": "t:SegAxis",
        "facts": 2,
        "members": ["t:SegTwoMember"],
        "member_count": 1,
        "unreadable": 1,
      }
    ]
    assert "could not be read" in report["note"]


def test_a_readable_member_adds_no_unreadable_count(tmp_path: Path):
  model = _parse(tmp_path, UNDECLARED)

  assert model.parse_report is not None
  assert [u.unreadable for u in model.parse_report.undeclared_members] == [0]


def test_fact_grid_says_an_undeclared_member_is_undeclared(tmp_path: Path):
  from xbrlkit.serve import tools
  from xbrlkit.serve.session import FilingSession

  model = _parse(tmp_path, UNDECLARED)
  loaded = FilingSession(Config(arelle_offline=True)).put("acme", model, "synthetic")

  out = tools.fact_grid(loaded, ["t:SegTwoMember"])
  (excluded,) = out["excluded"]
  assert excluded["concept"] == "t:SegTwoMember" and excluded["facts"] == 0
  # its own reason: the filing names it, no taxonomy declares it
  assert "undeclared" in excluded["reason"]
  assert "no taxonomy declares it" in excluded["reason"]
  assert "member" in excluded["try"]
  # not the words for a member the taxonomy declares
  assert not excluded["reason"].startswith("a domain member")


def test_the_undeclared_reason_comes_before_the_domain_member_one():
  from xbrlkit.serve.tools import _never_tagged

  both = Concept(
    qname="t:SegTwoMember",
    namespace="http://example.com/t",
    name="SegTwoMember",
    is_undeclared=True,
    is_domain_member=True,
  )
  declared = both.model_copy(update={"is_undeclared": False})
  assert "no taxonomy declares it" in _never_tagged(both)["reason"]
  assert "no taxonomy declares it" not in _never_tagged(declared)["reason"]
  assert _never_tagged(declared)["reason"].startswith("a domain member")
  # a declared member is a member even when abstract, as most are
  abstract = both.model_copy(update={"is_abstract": True, "is_undeclared": False})
  assert _never_tagged(abstract)["reason"].startswith("a domain member")
  # an abstract concept that is no member is a header
  header = abstract.model_copy(update={"is_domain_member": False})
  assert _never_tagged(header)["reason"].startswith("abstract")


def _block_with_undeclared(flag: bool):
  """The lease-cost block of the information-block fixture, with a segment
  breakdown under a member no domain lists, the member's role set or not."""
  from tests.test_information_block import _breakdown, _model, _with
  from xbrlkit.serve import LoadedFiling, build_text

  base = _model()
  member = "acme:FourSegmentRevenue02Member"
  concepts = dict(base.concepts)
  concepts[member] = Concept(
    qname=member,
    namespace="http://acme.example/20241231",
    name="FourSegmentRevenue02Member",
    is_undeclared=True,
    is_domain_member=flag,
  )
  m = _with(
    base.model_copy(update={"concepts": concepts}),
    facts=[_breakdown("und", "us-gaap:OperatingLeaseCost", member, "D-2024")],
  )
  text, sections = build_text(m, html=None)
  return LoadedFiling(id="acme", source="memory", model=m, text=text, sections=sections)


def test_information_block_and_fact_grid_answer_the_same_with_the_role_set():
  from xbrlkit.serve import tools

  answers = []
  for flag in (False, True):
    loaded = _block_with_undeclared(flag)
    block = tools.information_block(loaded, "LeasesLeaseCostDetails")
    grid = tools.fact_grid(loaded, ["OperatingLeaseCost"], include_dimensions=True)
    answers.append((block, grid))

  assert answers[0] == answers[1]
  block, grid = answers[1]
  # the undeclared breakdown is in both
  assert "acme:FourSegmentRevenue02Member" in str(block["rows"])
  assert "acme:FourSegmentRevenue02Member" in str(grid["rows"])


def test_a_block_admits_an_undeclared_member_with_the_role_set():
  from tests.test_information_block import COST_ROLE, _breakdown, _model, _with
  from xbrlkit.information_block import fact_membership, plan_blocks

  base = _model()
  member = "acme:FourSegmentRevenue02Member"
  concepts = dict(base.concepts)
  concepts[member] = Concept(
    qname=member,
    namespace="http://acme.example/20241231",
    name="FourSegmentRevenue02Member",
    is_undeclared=True,
    is_domain_member=True,
  )
  m = _with(
    base.model_copy(update={"concepts": concepts}),
    facts=[_breakdown("und", "us-gaap:OperatingLeaseCost", member, "D-2024")],
  )
  assert "und" in {f.id for f in fact_membership(m, plan_blocks(m))[COST_ROLE]}
