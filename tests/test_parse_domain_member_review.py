"""A dimension default is a member; what hangs under it elsewhere is not (#167).

A default must be a member of its dimension's domain (XBRL Dimensions 2.7.1), so
its descendants are reached from the domain. A ``domain-member`` tree under the
default in a link role that declares no domain is a primary-item hierarchy, and
its line items are not dimension members.

``fact_grid`` also has to say what an untagged concept is: a declared member is
usually abstract, and is not a presentation header.
"""

from __future__ import annotations

import pytest

from xbrlkit.model import FilingMeta, XbrlModel
from xbrlkit.parse import close, load_model, to_xbrl_model
from xbrlkit.serve import tools
from xbrlkit.serve.session import FilingSession
from tests.test_parse_contexts import HEAD, _fact
from tests.test_parse_domain_member import DIM, _context, _element

ROLES = ("Income", "Defaults")

ELEMENTS = [
  _element("IncomeHeader", abstract=True),
  _element("Revenue"),
  _element("Sales"),
  _element("Fees"),
  _element("SegAxis", "xbrldt:dimensionItem", abstract=True),
  _element("SegDomain", abstract=True),
  _element("DefaultMember", abstract=True),
  _element("BelowDefaultMember", abstract=True),
]

_ROLE_TYPES = "".join(
  f'<link:roleType roleURI="http://example.com/role/{role}" id="{role}">'
  f"<link:definition>000{i} - Statement - {role}</link:definition>"
  "<link:usedOn>link:definitionLink</link:usedOn></link:roleType>"
  for i, role in enumerate(ROLES, 1)
)

SCHEMA = f"""<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
    xmlns:xbrli="http://www.xbrl.org/2003/instance"
    xmlns:link="http://www.xbrl.org/2003/linkbase"
    xmlns:xlink="http://www.w3.org/1999/xlink"
    xmlns:xbrldt="http://xbrl.org/2005/xbrldt" xmlns:t="http://example.com/t"
    targetNamespace="http://example.com/t" elementFormDefault="qualified">
  <xs:annotation><xs:appinfo>
    <link:linkbaseRef xlink:type="simple" xlink:href="t_def.xml"
        xlink:arcrole="http://www.w3.org/1999/xlink/properties/linkbase"/>
    {_ROLE_TYPES}
  </xs:appinfo></xs:annotation>
  <xs:import namespace="http://www.xbrl.org/2003/instance"
      schemaLocation="http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd"/>
  <xs:import namespace="http://xbrl.org/2005/xbrldt"
      schemaLocation="http://www.xbrl.org/2005/xbrldt-2005.xsd"/>
  {"".join(ELEMENTS)}
</xs:schema>
"""


def _link(role: str, arcs: list[tuple[str, str, str]]) -> str:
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


DEFINITION = (
  '<?xml version="1.0" encoding="UTF-8"?>'
  '<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" '
  'xmlns:xlink="http://www.w3.org/1999/xlink">'
  + _link(
    "Income",
    [
      ("dimension-domain", "SegAxis", "SegDomain"),
      ("domain-member", "SegDomain", "DefaultMember"),
      ("domain-member", "DefaultMember", "BelowDefaultMember"),
      ("domain-member", "IncomeHeader", "Revenue"),
    ],
  )
  + _link(
    "Defaults",
    [
      ("dimension-default", "SegAxis", "DefaultMember"),
      ("domain-member", "DefaultMember", "Sales"),
      ("domain-member", "DefaultMember", "Fees"),
    ],
  )
  + "</link:linkbase>"
)

BODY = _context("Q", {}) + _fact("Revenue", "Q", 10)


@pytest.fixture(scope="module")
def model(tmp_path_factory: pytest.TempPathFactory) -> XbrlModel:
  folder = tmp_path_factory.mktemp("domain_member_review")
  (folder / "t.xsd").write_text(SCHEMA)
  (folder / "t_def.xml").write_text(DEFINITION)
  instance = folder / "i.xml"
  instance.write_text(HEAD + BODY + "</xbrli:xbrl>\n")
  mx = load_model(str(instance), cache_dir=folder / "cache", offline=True)
  try:
    return to_xbrl_model(mx, FilingMeta(accession="acc", cik="0000000042"))
  finally:
    close(mx.modelManager.cntlr)


@pytest.mark.parametrize("qname", ["t:Sales", "t:Fees"])
def test_a_line_item_under_the_default_in_another_role_is_not_a_member(
  model: XbrlModel, qname: str
):
  assert not model.concepts[qname].is_domain_member


@pytest.mark.parametrize(
  "qname", ["t:SegDomain", "t:DefaultMember", "t:BelowDefaultMember"]
)
def test_the_default_and_its_domain_are_members(model: XbrlModel, qname: str):
  assert model.concepts[qname].is_domain_member


def _reason(model: XbrlModel, qname: str) -> str:
  lf = FilingSession().put("acme", model, "memory")
  (excluded,) = tools.fact_grid(lf, [qname])["excluded"]
  return excluded["reason"]


def test_fact_grid_calls_a_declared_abstract_member_a_domain_member(
  model: XbrlModel,
):
  assert model.concepts["t:DefaultMember"].is_abstract
  assert _reason(model, "t:DefaultMember") == (
    "a domain member — it qualifies other facts, it does not carry one"
  )


def test_fact_grid_calls_an_abstract_header_a_presentation_header(
  model: XbrlModel,
):
  assert _reason(model, "t:IncomeHeader") == (
    "abstract — a presentation header, not a reported value"
  )
