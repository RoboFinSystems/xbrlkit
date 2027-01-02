"""``is_domain_member`` means a dimension member, not any primary item (#167).

In XDT every primary item may stand in a domain, so Arelle's ``isDomainMember``
is true of a line item and of a presentation header. Copied into the model, it
had the holon write ``elementType: member`` for all of them. The model now marks
a concept only where the filing uses it as a dimension member: on a fact's
context, or in a dimension's domain in its definition linkbase.

The synthetic filing loads offline: a small schema with its own presentation
and definition linkbases.
"""

from __future__ import annotations

import json

import pytest

from xbrlkit.deserialize.holon import from_holon_json
from xbrlkit.deserialize.tavi import from_tavi_json
from xbrlkit.model import FilingMeta, XbrlModel
from xbrlkit.parse import close, load_model, to_xbrl_model
from xbrlkit.serialize import to_holon, to_tavi
from xbrlkit.serialize.clawdog import to_clawdog
from xbrlkit.serialize.lpg import to_graph_tables
from xbrlkit.serve import tools
from xbrlkit.serve.session import FilingSession
from tests.test_parse_contexts import HEAD, _fact


def _element(name: str, group: str = "xbrli:item", *, abstract: bool = False) -> str:
  kind = "xbrli:stringItemType" if abstract else "xbrli:monetaryItemType"
  flag = ' abstract="true"' if abstract else ""
  return (
    f'<xs:element name="{name}" id="t_{name}" type="{kind}" '
    f'substitutionGroup="{group}"{flag} nillable="true" '
    'xbrli:periodType="duration"/>'
  )


ELEMENTS = [
  _element("IncomeHeader", abstract=True),
  _element("Revenue"),
  _element("Costs"),
  _element("Untagged"),
  _element("SegTable", "xbrldt:hypercubeItem", abstract=True),
  _element("SegAxis", "xbrldt:dimensionItem", abstract=True),
  _element("RegionAxis", "xbrldt:dimensionItem", abstract=True),
  _element("SegDomain", abstract=True),
  _element("UsedMember", abstract=True),
  _element("DeclaredMember", abstract=True),
  _element("NestedMember", abstract=True),
  _element("DefaultMember", abstract=True),
  # on a fact's context and in no linkbase at all
  _element("NorthMember", abstract=True),
]

SCHEMA = f"""<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
    xmlns:xbrli="http://www.xbrl.org/2003/instance"
    xmlns:link="http://www.xbrl.org/2003/linkbase"
    xmlns:xlink="http://www.w3.org/1999/xlink"
    xmlns:xbrldt="http://xbrl.org/2005/xbrldt" xmlns:t="http://example.com/t"
    targetNamespace="http://example.com/t" elementFormDefault="qualified">
  <xs:annotation><xs:appinfo>
    <link:linkbaseRef xlink:type="simple" xlink:href="t_pre.xml"
        xlink:arcrole="http://www.w3.org/1999/xlink/properties/linkbase"/>
    <link:linkbaseRef xlink:type="simple" xlink:href="t_def.xml"
        xlink:arcrole="http://www.w3.org/1999/xlink/properties/linkbase"/>
    <link:roleType roleURI="http://example.com/role/Income" id="Income">
      <link:definition>0001 - Statement - Income</link:definition>
      <link:usedOn>link:presentationLink</link:usedOn>
      <link:usedOn>link:definitionLink</link:usedOn>
    </link:roleType>
  </xs:appinfo></xs:annotation>
  <xs:import namespace="http://www.xbrl.org/2003/instance"
      schemaLocation="http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd"/>
  <xs:import namespace="http://xbrl.org/2005/xbrldt"
      schemaLocation="http://www.xbrl.org/2005/xbrldt-2005.xsd"/>
  {"".join(ELEMENTS)}
</xs:schema>
"""


def _linkbase(kind: str, arcs: list[tuple[str, str, str]]) -> str:
  """A linkbase of one role: ``(arcrole, from, to)`` arcs between ``t:`` names."""
  names = sorted({name for _, a, b in arcs for name in (a, b)})
  locators = "".join(
    f'<link:loc xlink:type="locator" xlink:href="t.xsd#t_{n}" xlink:label="{n}"/>'
    for n in names
  )
  body = "".join(
    f'<link:{kind}Arc xlink:type="arc" xlink:arcrole="{arcrole}" '
    f'xlink:from="{a}" xlink:to="{b}" order="{i}"/>'
    for i, (arcrole, a, b) in enumerate(arcs, 1)
  )
  return (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" '
    'xmlns:xlink="http://www.w3.org/1999/xlink">'
    f'<link:{kind}Link xlink:type="extended" '
    'xlink:role="http://example.com/role/Income">'
    f"{locators}{body}</link:{kind}Link></link:linkbase>"
  )


PARENT_CHILD = "http://www.xbrl.org/2003/arcrole/parent-child"
DIM = "http://xbrl.org/int/dim/arcrole/"

PRESENTATION = _linkbase(
  "presentation",
  [
    (PARENT_CHILD, "IncomeHeader", "Revenue"),
    (PARENT_CHILD, "IncomeHeader", "Costs"),
    (PARENT_CHILD, "IncomeHeader", "Untagged"),
    (PARENT_CHILD, "IncomeHeader", "RegionAxis"),
  ],
)
DEFINITION = _linkbase(
  "definition",
  [
    (DIM + "all", "IncomeHeader", "SegTable"),
    (DIM + "domain-member", "IncomeHeader", "Revenue"),
    (DIM + "domain-member", "IncomeHeader", "Costs"),
    (DIM + "hypercube-dimension", "SegTable", "SegAxis"),
    (DIM + "dimension-domain", "SegAxis", "SegDomain"),
    (DIM + "dimension-default", "SegAxis", "DefaultMember"),
    (DIM + "domain-member", "SegDomain", "UsedMember"),
    (DIM + "domain-member", "SegDomain", "DeclaredMember"),
    (DIM + "domain-member", "DeclaredMember", "NestedMember"),
  ],
)


def _context(context_id: str, members: dict[str, str]) -> str:
  inner = "".join(
    f'<xbrldi:explicitMember dimension="{axis}">{member}</xbrldi:explicitMember>'
    for axis, member in members.items()
  )
  segment = f"<xbrli:segment>{inner}</xbrli:segment>" if inner else ""
  return (
    f'<xbrli:context id="{context_id}" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">'
    '<xbrli:entity><xbrli:identifier scheme="http://example.com/id">ACME'
    f"</xbrli:identifier>{segment}</xbrli:entity><xbrli:period>"
    "<xbrli:startDate>2022-10-01</xbrli:startDate>"
    "<xbrli:endDate>2022-12-31</xbrli:endDate></xbrli:period></xbrli:context>\n"
  )


BODY = (
  _context("Q", {})
  + _context("Used", {"t:SegAxis": "t:UsedMember"})
  + _context("North", {"t:RegionAxis": "t:NorthMember"})
  + _fact("Revenue", "Q", 10)
  + _fact("Costs", "Q", 3)
  + _fact("Revenue", "Used", 4)
  + _fact("Revenue", "North", 2)
)

LINE_ITEMS = ["t:Revenue", "t:Costs", "t:Untagged"]
MEMBERS = [
  "t:SegDomain",
  "t:UsedMember",
  "t:DeclaredMember",
  "t:NestedMember",
  "t:DefaultMember",
  "t:NorthMember",
]
EXPECTED_TYPES = {
  "t:IncomeHeader": "abstract",
  **dict.fromkeys(LINE_ITEMS, "concept"),
  **dict.fromkeys(MEMBERS, "member"),
  "t:SegAxis": "axis",
  "t:RegionAxis": "axis",
  "t:SegTable": "hypercube",
}


@pytest.fixture(scope="module")
def model(tmp_path_factory: pytest.TempPathFactory) -> XbrlModel:
  folder = tmp_path_factory.mktemp("domain_member")
  (folder / "t.xsd").write_text(SCHEMA)
  (folder / "t_pre.xml").write_text(PRESENTATION)
  (folder / "t_def.xml").write_text(DEFINITION)
  instance = folder / "i.xml"
  instance.write_text(HEAD + BODY + "</xbrli:xbrl>\n")
  mx = load_model(str(instance), cache_dir=folder / "cache", offline=True)
  try:
    return to_xbrl_model(mx, FilingMeta(accession="acc", cik="0000000042"))
  finally:
    close(mx.modelManager.cntlr)


def _holon_types(model: XbrlModel) -> dict[str, str]:
  found: dict[str, str] = {}

  def walk(value: object) -> None:
    if isinstance(value, dict):
      if isinstance(value.get("elementType"), str):
        found[str(value["internalId"])] = value["elementType"]
      for child in value.values():
        walk(child)
    elif isinstance(value, list):
      for child in value:
        walk(child)

  walk(json.loads(to_holon(model)))
  return found


@pytest.mark.parametrize("qname", LINE_ITEMS)
def test_a_line_item_is_not_a_domain_member(model: XbrlModel, qname: str):
  assert not model.concepts[qname].is_domain_member


def test_a_presentation_header_is_abstract_and_not_a_member(model: XbrlModel):
  header = model.concepts["t:IncomeHeader"]
  assert header.is_abstract and not header.is_domain_member


@pytest.mark.parametrize("qname", MEMBERS)
def test_a_dimension_member_is_still_a_member(model: XbrlModel, qname: str):
  # on a fact's context, or a domain, member or default in the definition linkbase
  assert model.concepts[qname].is_domain_member


def test_each_dimensional_relationship_is_read_once(model: XbrlModel):
  """Arelle also files a role's dimensional arcs together under its own name
  for the group, ``XBRL-dimensions``. Read as one more definition network it
  gave the model, the holon and the property graph each of them twice."""
  arcs = [a for n in model.networks if n.kind == "definition" for a in n.arcs]
  assert {a.arcrole.rsplit("/", 1)[-1] for a in arcs} == {
    "all",
    "hypercube-dimension",
    "dimension-domain",
    "dimension-default",
    "domain-member",
  }
  assert len(arcs) == 9
  written = [
    node
    for node in _nodes(json.loads(to_holon(model)))
    if node.get("associationType") == "definition"
  ]
  assert len(written) == 9
  assert all(str(node["arcrole"]).startswith("http://") for node in written)
  rows = to_graph_tables(model).nodes["Association"]
  assert sum(1 for row in rows if "/int/dim/" in row["arcrole"]) == 9
  assert not [row for row in rows if "://" not in row["arcrole"]]


def _nodes(value: object) -> list[dict]:
  found: list[dict] = []
  if isinstance(value, dict):
    found.append(value)
    for child in value.values():
      found.extend(_nodes(child))
  elif isinstance(value, list):
    for child in value:
      found.extend(_nodes(child))
  return found


def test_the_holon_writes_each_element_type(model: XbrlModel):
  types = _holon_types(model)
  assert {q: types[q] for q in EXPECTED_TYPES} == EXPECTED_TYPES


def test_the_element_types_survive_a_holon_round_trip(model: XbrlModel):
  types = _holon_types(from_holon_json(to_holon(model)))
  assert {q: types[q] for q in EXPECTED_TYPES} == EXPECTED_TYPES


def test_a_tavi_round_trip_keeps_line_items_headers_and_members(model: XbrlModel):
  back = from_tavi_json(to_tavi(model))
  for qname in LINE_ITEMS:
    assert not back.concepts[qname].is_domain_member, qname
  header = back.concepts["t:IncomeHeader"]
  assert header.is_abstract and not header.is_domain_member
  for qname in MEMBERS:
    assert back.concepts[qname].is_domain_member, qname
  for qname in ("t:SegAxis", "t:RegionAxis"):
    assert back.concepts[qname].is_dimension_item, qname


def test_tavi_writes_the_axis_and_member_used_only_on_a_context(model: XbrlModel):
  document = json.loads(to_tavi(model))["xbrlModel"]
  assert {"name": "t:RegionAxis"} in document["dimensions"]
  assert {"name": "t:NorthMember"} in document["members"]
  headings = {h["name"] for h in document["headings"]}
  assert headings.isdisjoint({"t:RegionAxis", "t:NorthMember"})


def test_tavi_writes_the_default_in_its_domain_without_adding_an_arc(model: XbrlModel):
  document = json.loads(to_tavi(model))["xbrlModel"]
  default = "t:DefaultMember"
  assert {"name": default, "domainClasses": ["t:SegDomain"]} in document["members"]
  assert default not in {h["name"] for h in document["headings"]}
  for network in document["domainNetworks"]:
    assert default not in {r["target"] for r in network["relationships"]}


def test_the_lpg_and_clawdog_flags_match_the_model(model: XbrlModel):
  elements = {
    row["qname"]: row["is_domain_member"]
    for row in to_graph_tables(model).nodes["Element"]
  }
  nodes = {}

  def walk(value: object) -> None:
    if isinstance(value, dict):
      if "lg:isDomainMember" in value:
        nodes[value.get("lg:qname")] = value["lg:isDomainMember"]
      for child in value.values():
        walk(child)
    elif isinstance(value, list):
      for child in value:
        walk(child)

  walk(json.loads(to_clawdog(model)))
  for qname in ("t:Revenue", "t:IncomeHeader"):
    assert not elements[qname] and not nodes[qname], qname
  assert elements["t:UsedMember"] and nodes["t:UsedMember"]


def test_a_section_that_lists_no_member_takes_any_member_of_its_axis(
  model: XbrlModel,
):
  # RegionAxis is presented with no member beneath it and sits in no cube; the
  # line items beside it are not members, so they do not close the section
  lf = FilingSession().put("acme", model, "memory")
  block = tools.information_block(lf, "http://example.com/role/Income")
  revenue = next(r for r in block["rows"] if r["concept"] == "t:Revenue")
  assert "t:NorthMember" in revenue["members"]


def test_fact_grid_explains_an_untagged_line_item_as_untagged(model: XbrlModel):
  lf = FilingSession().put("acme", model, "memory")
  got = tools.fact_grid(lf, ["t:Untagged"])
  assert got["excluded"][0]["reason"].startswith("in this filing's taxonomy")


def test_a_holon_published_with_member_everywhere_still_reads(model: XbrlModel):
  document = json.loads(to_holon(model))

  def walk(value: object) -> None:
    if isinstance(value, dict):
      if value.get("elementType") in ("concept", "abstract"):
        value["elementType"] = "member"
      for child in value.values():
        walk(child)
    elif isinstance(value, list):
      for child in value:
        walk(child)

  walk(document)
  old = from_holon_json(json.dumps(document))

  assert old.concepts["t:Revenue"].is_domain_member
  assert old.concepts["t:IncomeHeader"].is_abstract
  assert len(old.facts) == len(model.facts)
  lf = FilingSession().put("old", old, "memory")
  rows = tools.fact_grid(lf, ["t:Revenue"])["rows"]
  assert [r["value"] for r in rows] == [10.0]


# A dimension default is a member; what hangs under it elsewhere is not.
#
# A default must be a member of its dimension's domain (XBRL Dimensions 2.7.1),
# so its descendants are reached from the domain. A ``domain-member`` tree under
# the default in a link role that declares no domain is a primary-item
# hierarchy, and its line items are not dimension members.
#
# ``fact_grid`` also has to say what an untagged concept is: a declared member
# is usually abstract, and is not a presentation header.

DEFAULT_ROLES = ("Income", "Defaults")

DEFAULT_ELEMENTS = [
  _element("IncomeHeader", abstract=True),
  _element("Revenue"),
  _element("Sales"),
  _element("Fees"),
  _element("SegAxis", "xbrldt:dimensionItem", abstract=True),
  _element("SegDomain", abstract=True),
  _element("DefaultMember", abstract=True),
  _element("BelowDefaultMember", abstract=True),
]

_DEFAULT_ROLE_TYPES = "".join(
  f'<link:roleType roleURI="http://example.com/role/{role}" id="{role}">'
  f"<link:definition>000{i} - Statement - {role}</link:definition>"
  "<link:usedOn>link:definitionLink</link:usedOn></link:roleType>"
  for i, role in enumerate(DEFAULT_ROLES, 1)
)

DEFAULT_SCHEMA = f"""<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
    xmlns:xbrli="http://www.xbrl.org/2003/instance"
    xmlns:link="http://www.xbrl.org/2003/linkbase"
    xmlns:xlink="http://www.w3.org/1999/xlink"
    xmlns:xbrldt="http://xbrl.org/2005/xbrldt" xmlns:t="http://example.com/t"
    targetNamespace="http://example.com/t" elementFormDefault="qualified">
  <xs:annotation><xs:appinfo>
    <link:linkbaseRef xlink:type="simple" xlink:href="t_def.xml"
        xlink:arcrole="http://www.w3.org/1999/xlink/properties/linkbase"/>
    {_DEFAULT_ROLE_TYPES}
  </xs:appinfo></xs:annotation>
  <xs:import namespace="http://www.xbrl.org/2003/instance"
      schemaLocation="http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd"/>
  <xs:import namespace="http://xbrl.org/2005/xbrldt"
      schemaLocation="http://www.xbrl.org/2005/xbrldt-2005.xsd"/>
  {"".join(DEFAULT_ELEMENTS)}
</xs:schema>
"""


def _definition_link(role: str, arcs: list[tuple[str, str, str]]) -> str:
  names = sorted({name for _, a, b in arcs for name in (a, b)})
  locators = "".join(
    f'<link:loc xlink:type="locator" xlink:href="t.xsd#t_{n}" xlink:label="{n}"/>'
    for n in names
  )
  body = "".join(
    f'<link:definitionArc xlink:type="arc" xlink:arcrole="{DIM}{arcrole}" '
    f'xlink:from="{a}" xlink:to="{b}" order="{i}"/>'
    for i, (arcrole, a, b) in enumerate(arcs, 1)
  )
  return (
    '<link:definitionLink xlink:type="extended" '
    f'xlink:role="http://example.com/role/{role}">'
    f"{locators}{body}</link:definitionLink>"
  )


DEFAULT_DEFINITION = (
  '<?xml version="1.0" encoding="UTF-8"?>'
  '<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" '
  'xmlns:xlink="http://www.w3.org/1999/xlink">'
  + _definition_link(
    "Income",
    [
      ("dimension-domain", "SegAxis", "SegDomain"),
      ("domain-member", "SegDomain", "DefaultMember"),
      ("domain-member", "DefaultMember", "BelowDefaultMember"),
      ("domain-member", "IncomeHeader", "Revenue"),
    ],
  )
  + _definition_link(
    "Defaults",
    [
      ("dimension-default", "SegAxis", "DefaultMember"),
      ("domain-member", "DefaultMember", "Sales"),
      ("domain-member", "DefaultMember", "Fees"),
    ],
  )
  + "</link:linkbase>"
)

DEFAULT_BODY = _context("Q", {}) + _fact("Revenue", "Q", 10)


@pytest.fixture(scope="module")
def default_model(tmp_path_factory: pytest.TempPathFactory) -> XbrlModel:
  folder = tmp_path_factory.mktemp("domain_member_review")
  (folder / "t.xsd").write_text(DEFAULT_SCHEMA)
  (folder / "t_def.xml").write_text(DEFAULT_DEFINITION)
  instance = folder / "i.xml"
  instance.write_text(HEAD + DEFAULT_BODY + "</xbrli:xbrl>\n")
  mx = load_model(str(instance), cache_dir=folder / "cache", offline=True)
  try:
    return to_xbrl_model(mx, FilingMeta(accession="acc", cik="0000000042"))
  finally:
    close(mx.modelManager.cntlr)


@pytest.mark.parametrize("qname", ["t:Sales", "t:Fees"])
def test_a_line_item_under_the_default_in_another_role_is_not_a_member(
  default_model: XbrlModel, qname: str
):
  assert not default_model.concepts[qname].is_domain_member


@pytest.mark.parametrize(
  "qname", ["t:SegDomain", "t:DefaultMember", "t:BelowDefaultMember"]
)
def test_the_default_and_its_domain_are_members(default_model: XbrlModel, qname: str):
  assert default_model.concepts[qname].is_domain_member


def _reason(model: XbrlModel, qname: str) -> str:
  lf = FilingSession().put("acme", model, "memory")
  (excluded,) = tools.fact_grid(lf, [qname])["excluded"]
  return excluded["reason"]


def test_fact_grid_calls_a_declared_abstract_member_a_domain_member(
  default_model: XbrlModel,
):
  assert default_model.concepts["t:DefaultMember"].is_abstract
  assert _reason(default_model, "t:DefaultMember") == (
    "a domain member — it qualifies other facts, it does not carry one"
  )


def test_fact_grid_calls_an_abstract_header_a_presentation_header(
  default_model: XbrlModel,
):
  assert _reason(default_model, "t:IncomeHeader") == (
    "abstract — a presentation header, not a reported value"
  )
