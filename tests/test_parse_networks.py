"""Which of a filing's base sets become networks.

A network relates concepts, so the formula linkbase's arcs are never one. And
a role the standard taxonomy declares only to forbid something is left out
unless asked for. Arelle's objects are stood in for by the few attributes the
parse reads.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from arelle import XbrlConst

from xbrlkit.parse import to_model as tm

FILING = "/tmp/pkg-2025/reports"
OWN = SimpleNamespace(
  filepath="/downloads/pkg.zip/pkg-2025/www.acme.example/acme_def.xml"
)
TAXONOMY = SimpleNamespace(filepath="/cache/https/www.esma.example/esef_cor-def.xml")

BLOCK = "https://www.esma.example/role/BlockDefaultUseOfLineItems"
TABLE = "https://www.sec.example/role/PayDisclosure"
STATEMENT = "http://www.acme.example/role/BalanceSheet"


class _Named(SimpleNamespace):
  def __str__(self) -> str:
    return self.text


class _Object:
  """An arc endpoint: hashable, as Arelle's are (roots are held in a set)."""

  def __init__(self, name: str, namespace: str, is_concept: bool, **kw: Any) -> None:
    self.qname = _Named(text=name, namespaceURI=namespace)
    self.is_concept = is_concept
    for key, value in kw.items():
      setattr(self, key, value)


def _concept(name: str, **kw: Any) -> _Object:
  return _Object(name, "urn:t", True, **kw)


def _resource(name: str) -> _Object:
  return _Object(name, "urn:f", False)


def _arc(frm: Any, to: Any, doc: Any = TAXONOMY, target_role: str | None = None) -> Any:
  return SimpleNamespace(
    fromModelObject=frm,
    toModelObject=to,
    modelDocument=doc,
    targetRole=target_role,
    order=1,
    weight=None,
    preferredLabel=None,
  )


class _Mx:
  def __init__(self, sets: dict[tuple[str, str], list[Any]]) -> None:
    self.baseSets = {(arcrole, role, None, None): None for arcrole, role in sets}
    self._sets = sets
    self.roleTypes: dict[str, Any] = {}
    self.modelDocument = SimpleNamespace(filepathdir=FILING)

  def relationshipSet(self, arcrole: str, role: str) -> Any:
    return SimpleNamespace(
      modelRelationships=self._sets[(arcrole, role)], rootConcepts=[]
    )


@pytest.fixture
def networks(monkeypatch: pytest.MonkeyPatch):
  registered: list[str] = []
  monkeypatch.setattr(
    tm, "_is_concept", lambda obj: bool(getattr(obj, "is_concept", False))
  )
  monkeypatch.setattr(
    tm, "_ensure_concept", lambda mx, concepts, ns, c: registered.append(str(c.qname))
  )

  def build(sets: dict[tuple[str, str], list[Any]], **kw: Any):
    registered.clear()
    made = tm._make_networks(_Mx(sets), {}, set(), **kw)  # type: ignore[arg-type]
    return made, registered

  return build


def _empty_table(doc: Any = TAXONOMY) -> dict[tuple[str, str], list[Any]]:
  """Line items tied to a hypercube whose one dimension has no domain."""
  items, cube, axis = (
    _concept("t:NullItems"),
    _concept("t:NullHypercube"),
    _concept("t:NullDimension"),
  )
  return {
    (XbrlConst.all, BLOCK): [_arc(items, cube, doc)],
    (XbrlConst.hypercubeDimension, BLOCK): [_arc(cube, axis, doc)],
    (XbrlConst.domainMember, BLOCK): [
      _arc(items, _concept("ifrs-full:Assets"), doc),
      _arc(items, _concept("ifrs-full:Revenue"), doc),
    ],
  }


def test_a_formula_arc_is_never_part_of_a_network(networks):
  formula = "http://xbrl.org/arcrole/2008/variable-set"
  sets = {
    (formula, "http://www.xbrl.org/2008/role/link"): [
      _arc(_resource("va:valueAssertion"), _resource("variable:factVariable"))
    ],
    (XbrlConst.parentChild, STATEMENT): [
      _arc(_concept("ifrs-full:AssetsAbstract"), _concept("ifrs-full:Assets"), OWN)
    ],
  }
  made, registered = networks(sets)
  assert [(n.kind, n.role_uri) for n in made] == [("presentation", STATEMENT)]
  # The assertion and its variable are not concepts, and are not taken for any.
  assert registered == ["ifrs-full:AssetsAbstract", "ifrs-full:Assets"]


@pytest.mark.parametrize(
  "group", ["XBRL-dimensions", "XBRL-formulae", "Table-rendering", "XBRL-footnotes"]
)
def test_arelle_s_name_for_a_group_of_base_sets_is_not_a_network(networks, group):
  """Arelle files a role's arcs a second time under a name of its own for the
  group. Read as an arcrole, it repeated every dimensional relationship."""
  items, member = _concept("t:Items"), _concept("t:Member")
  sets = {
    (group, STATEMENT): [_arc(items, member, OWN)],
    (XbrlConst.domainMember, STATEMENT): [_arc(items, member, OWN)],
  }
  made, registered = networks(sets)
  assert [(n.kind, [a.arcrole for a in n.arcs]) for n in made] == [
    ("definition", [XbrlConst.domainMember])
  ]
  assert registered == ["t:Items", "t:Member"]


def test_a_table_no_fact_can_be_reported_against_is_left_out(networks):
  made, registered = networks(_empty_table())
  assert made == []
  # Nor do the line items it lists arrive as concepts of the filing.
  assert registered == []


def test_it_is_kept_when_asked_for(networks):
  made, registered = networks(_empty_table(), validation_networks=True)
  assert {n.role_uri for n in made} == {BLOCK}
  assert sum(len(n.arcs) for n in made) == 4
  assert "ifrs-full:Assets" in registered


def test_the_same_table_written_by_the_filing_is_the_filing_s(networks):
  made, _ = networks(_empty_table(OWN))
  assert {n.role_uri for n in made} == {BLOCK}


def test_a_taxonomy_s_table_with_members_is_kept(networks):
  """The SEC's own disclosure tables are the taxonomy's and hold the filing's
  facts: a dimension with a domain can be reported against."""
  items, cube, axis = (
    _concept("ecd:PayLineItems"),
    _concept("ecd:PayTable"),
    _concept("ecd:ExecutiveAxis"),
  )
  sets = {
    (XbrlConst.all, TABLE): [_arc(items, cube)],
    (XbrlConst.hypercubeDimension, TABLE): [_arc(cube, axis)],
    (XbrlConst.dimensionDomain, TABLE): [
      _arc(axis, _concept("ecd:AllExecutivesMember"))
    ],
    (XbrlConst.domainMember, TABLE): [_arc(items, _concept("ecd:TotalPay"))],
  }
  made, _ = networks(sets)
  assert len(made) == 4 and {n.role_uri for n in made} == {TABLE}


@pytest.mark.parametrize("how", ["typed", "target_role"])
def test_a_dimension_that_needs_no_domain_here_is_reportable(networks, how):
  items, cube = _concept("t:Items"), _concept("t:Table")
  axis = _concept("t:Axis", isTypedDimension=how == "typed")
  sets = {
    (XbrlConst.all, TABLE): [_arc(items, cube)],
    (XbrlConst.hypercubeDimension, TABLE): [
      _arc(cube, axis, target_role="urn:role/axis" if how == "target_role" else None)
    ],
  }
  made, _ = networks(sets)
  assert len(made) == 2


def test_a_taxonomy_s_presentation_network_is_kept(networks):
  sets = {
    (XbrlConst.parentChild, TABLE): [
      _arc(_concept("cyd:DisclosureAbstract"), _concept("cyd:RiskManagementTextBlock"))
    ],
  }
  made, _ = networks(sets)
  assert [(n.kind, n.role_uri) for n in made] == [("presentation", TABLE)]


def test_a_role_with_a_presentation_network_is_never_only_a_prohibition(networks):
  sets = _empty_table()
  sets[(XbrlConst.parentChild, BLOCK)] = [
    _arc(_concept("t:NullItems"), _concept("ifrs-full:Assets"))
  ]
  made, _ = networks(sets)
  assert {n.kind for n in made} == {"definition", "presentation"}


def test_nothing_is_taken_for_the_taxonomy_s_when_the_filing_s_place_is_unknown(
  networks, monkeypatch
):
  sets = _empty_table()
  mx = _Mx(sets)
  mx.modelDocument = SimpleNamespace(filepathdir=None)
  assert tm._make_networks(mx, {}, set())  # type: ignore[arg-type]
