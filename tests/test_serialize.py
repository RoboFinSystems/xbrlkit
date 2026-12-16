"""Tests for the holon projection (``serialize/``).

Covers the presentation-network classifier, the model → ``holon.jsonld``
projection (three named graphs, an InformationBlock, facts grouped by
factSet), and a SHACL drift-guard over the exact bundle the holon serializes
from.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest

from xbrlkit.model import (
  Arc,
  Concept,
  DimQualifier,
  EntityIdentity,
  FilingMeta,
  Label,
  Network,
  Period,
  Unit,
  XbrlFact,
  XbrlModel,
)
from rdflib import RDF

from xbrlkit.serialize._kernel import context
from xbrlkit.serialize import (
  build_holon_graph,
  classify_network,
  root_qname,
  to_holon,
)
from xbrlkit.serialize._kernel.jsonld import RS, shacl_report


def _model() -> XbrlModel:
  """A minimal, hand-authored single-filing model: a two-line balance sheet."""
  filing = FilingMeta(
    accession="0000000000-24-000001",
    cik="0001234567",
    form="10-K",
    taxonomy_namespaces=["http://fasb.org/us-gaap/2024-01-31"],
  )
  entity = EntityIdentity(
    cik="0001234567",
    name="Acme Corp",
    legal_name="Acme Corporation",
    ein="12-3456789",
  )
  concepts = {
    "us-gaap:Assets": Concept(
      qname="us-gaap:Assets",
      namespace="http://fasb.org/us-gaap/2024-01-31",
      name="Assets",
      period_type="instant",
      balance="debit",
      is_numeric=True,
      item_type="monetaryItemType",
      substitution_group="xbrli:item",
      pref_label="Assets",
    ),
    "us-gaap:Cash": Concept(
      qname="us-gaap:Cash",
      namespace="http://fasb.org/us-gaap/2024-01-31",
      name="CashAndCashEquivalentsAtCarryingValue",
      period_type="instant",
      balance="debit",
      is_numeric=True,
      item_type="monetaryItemType",
      substitution_group="xbrli:item",
      pref_label="Cash",
    ),
  }
  periods = [Period(id="I-2024", period_type="instant", end=date(2024, 12, 31))]
  units = [Unit(id="usd", measure="iso4217:USD")]
  facts = [
    XbrlFact(
      id="f1",
      concept_qname="us-gaap:Assets",
      period_id="I-2024",
      unit_id="usd",
      entity_cik="0001234567",
      numeric_value=1000.0,
      decimals="-3",
      value_kind="numeric",
    ),
    XbrlFact(
      id="f2",
      concept_qname="us-gaap:Cash",
      period_id="I-2024",
      unit_id="usd",
      entity_cik="0001234567",
      numeric_value=250.0,
      decimals="-3",
      value_kind="numeric",
    ),
    # A text fact — must be shed by the numeric-only projection.
    XbrlFact(
      id="f3",
      concept_qname="dei:EntityRegistrantName",
      period_id="I-2024",
      entity_cik="0001234567",
      value_str="Acme Corp",
      value_kind="text",
    ),
  ]
  networks = [
    Network(
      role_uri="http://acme.com/role/BalanceSheet",
      definition="Consolidated Balance Sheets",
      kind="presentation",
      arcs=[Arc(from_qname="us-gaap:Assets", to_qname="us-gaap:Cash", order=1.0)],
    ),
    Network(
      role_uri="http://acme.com/role/BalanceSheet",
      definition="Consolidated Balance Sheets",
      kind="calculation",
      arcs=[
        Arc(from_qname="us-gaap:Assets", to_qname="us-gaap:Cash", order=1.0, weight=1.0)
      ],
    ),
  ]
  return XbrlModel(
    filing=filing,
    entity=entity,
    concepts=concepts,
    periods=periods,
    units=units,
    facts=facts,
    networks=networks,
  )


def _types(node: dict[str, Any]) -> list[str]:
  t = node.get("@type", [])
  return t if isinstance(t, list) else [t]


def _all_nodes(doc: dict[str, Any]) -> list[dict[str, Any]]:
  nodes: list[dict[str, Any]] = []
  for entry in doc.get("@graph", []):
    if isinstance(entry, dict) and "@graph" in entry:
      nodes.extend(entry["@graph"])
    elif isinstance(entry, dict):
      nodes.append(entry)
  return nodes


@pytest.mark.parametrize("family", ["IndAS", "Main", "Banking", "NBFC"])
@pytest.mark.parametrize(
  ("name", "kind"),
  [
    ("QuarterlyAndHalfYearlyFinancialResultFormat", "income_statement"),
    ("StatementOfAssetsAndLiabilities", "balance_sheet"),
  ],
)
def test_nse_statement_role(name: str, family: str, kind: str) -> None:
  role = f"http://www.sebi.gov.in/xbrl/role/{name}{family}"
  assert classify_network(role, None) == kind


def test_nse_role_must_match_in_full() -> None:
  role = "http://example.com/role/StatementOfAssetsAndLiabilitiesIndASDetails"
  assert classify_network(role, "Financial result and assets and liabilities") is None


def test_classify_network() -> None:
  assert classify_network("x", "Consolidated Balance Sheets") == "balance_sheet"
  assert (
    classify_network("x", "Consolidated Statements of Financial Position")
    == "balance_sheet"
  )
  assert classify_network("x", "Consolidated Statements of Operations") == (
    "income_statement"
  )
  assert (
    classify_network("x", "Statements of Comprehensive Income") == "income_statement"
  )
  assert classify_network("x", "Consolidated Statements of Cash Flows") == (
    "cash_flow_statement"
  )
  assert (
    classify_network("x", "Statement of Stockholders' Equity") == "equity_statement"
  )
  # Non-primary + parenthetical networks are skipped.
  assert classify_network("x", "Notes to the Financial Statements") is None
  assert classify_network("x", "Balance Sheet (Parenthetical)") is None
  # Role-URI fallback when the definition does not classify.
  assert classify_network("http://x/role/BalanceSheet", None) == "balance_sheet"


def test_to_holon_three_named_graphs() -> None:
  doc = json.loads(to_holon(_model()))
  assert "@graph" in doc

  ids = {
    entry.get("@id", "")
    for entry in doc["@graph"]
    if isinstance(entry, dict) and "@graph" in entry
  }
  assert any(i.endswith("#scene") for i in ids)
  assert any(i.endswith("#boundary") for i in ids)
  assert any(i.endswith("#projection") for i in ids)


def test_to_holon_information_block_and_facts() -> None:
  doc = json.loads(to_holon(_model()))
  nodes = _all_nodes(doc)

  ib_nodes = [n for n in nodes if "rs:InformationBlock" in _types(n)]
  assert ib_nodes, "expected at least one rs:InformationBlock"

  fact_nodes = [n for n in nodes if "rs:Fact" in _types(n)]
  # Full fidelity: all three facts survive — two numeric + one text (dei).
  assert len(fact_nodes) == 3
  numeric = [n for n in fact_nodes if "numericValue" in n]
  text = [n for n in fact_nodes if "stringValue" in n]
  assert len(numeric) == 2
  assert len(text) == 1
  # The two balance-sheet line items group into their section's factSet; the
  # dei text fact belongs to no presentation network, so it carries none.
  assert all("factSet" in n for n in numeric)


def test_holon_graph_shacl_conforms() -> None:
  # Drift-guard: the flat graph the holon serializes from must satisfy the rs:
  # structural topology (positive Fact/Association/Dimension shapes + banned
  # dialects), now including text facts and dimensional nodes.
  result = shacl_report(build_holon_graph(_model()))
  assert result.ran
  assert result.conforms, result.report


def _dim_model() -> XbrlModel:
  """A concept reported both consolidated and broken down by one segment axis."""
  filing = FilingMeta(accession="0000000000-24-000002", cik="0001234567", form="10-K")
  entity = EntityIdentity(cik="0001234567", name="Acme Corp")
  concepts = {
    "us-gaap:Revenues": Concept(
      qname="us-gaap:Revenues",
      namespace="http://fasb.org/us-gaap/2024-01-31",
      name="Revenues",
      period_type="duration",
      balance="credit",
      is_numeric=True,
      item_type="monetaryItemType",
      pref_label="Revenues",
    ),
  }
  periods = [
    Period(
      id="D-2024",
      period_type="duration",
      start=date(2024, 1, 1),
      end=date(2024, 12, 31),
      duration_type="annual",
    )
  ]
  units = [Unit(id="usd", measure="iso4217:USD")]
  segment = DimQualifier(
    axis_qname="us-gaap:StatementBusinessSegmentsAxis",
    member_qname="acme:WidgetsMember",
    is_explicit=True,
    axis_type="segment",
  )
  facts = [
    XbrlFact(
      id="fc",  # consolidated total (no dimensions)
      concept_qname="us-gaap:Revenues",
      period_id="D-2024",
      unit_id="usd",
      entity_cik="0001234567",
      numeric_value=1000.0,
      value_kind="numeric",
    ),
    XbrlFact(
      id="fd",  # one segment's breakdown (dimensional)
      concept_qname="us-gaap:Revenues",
      period_id="D-2024",
      unit_id="usd",
      entity_cik="0001234567",
      dims=[segment],
      numeric_value=600.0,
      value_kind="numeric",
    ),
  ]
  networks = [
    Network(
      role_uri="http://acme.com/role/Income",
      definition="Consolidated Statements of Operations",
      kind="presentation",
      arcs=[Arc(from_qname="us-gaap:Revenues", to_qname="us-gaap:Revenues", order=1.0)],
    )
  ]
  return XbrlModel(
    filing=filing,
    entity=entity,
    concepts=concepts,
    periods=periods,
    units=units,
    facts=facts,
    networks=networks,
  )


def test_structure_order_is_string_sorted() -> None:
  # A 7-digit filer statement vs a 6-digit ecd governance role: numerically
  # 9952153 > 995445, but as strings "9952153" < "995445", so the statement must
  # rank first — matching the SEC adapter's `ORDER BY number` (string) sort.
  concepts = {
    "us-gaap:Assets": Concept(
      qname="us-gaap:Assets", namespace="", name="Assets", is_numeric=True
    ),
    "ecd:Foo": Concept(qname="ecd:Foo", namespace="", name="Foo"),
  }
  networks = [
    Network(
      role_uri="http://x/role/Insider",
      definition="995445 - Disclosure - Insider Trading Arrangements",
      kind="presentation",
      arcs=[Arc(from_qname="ecd:Foo", to_qname="ecd:Foo", order=1.0)],
    ),
    Network(
      role_uri="http://x/role/BalanceSheet",
      definition="9952153 - Statement - Consolidated Balance Sheets",
      kind="presentation",
      arcs=[Arc(from_qname="us-gaap:Assets", to_qname="us-gaap:Assets", order=1.0)],
    ),
  ]
  model = XbrlModel(
    filing=FilingMeta(accession="0000000000-24-000009", cik="0000000001"),
    entity=EntityIdentity(cik="0000000001"),
    concepts=concepts,
    networks=networks,
  )
  graph = build_holon_graph(model)
  order = {
    str(graph.value(s, RS.structureName)): int(graph.value(s, RS.structureOrder))  # type: ignore[arg-type]
    for s in graph.subjects(RDF.type, RS.Structure)
  }
  bs = order["9952153 - Statement - Consolidated Balance Sheets"]
  insider = order["995445 - Disclosure - Insider Trading Arrangements"]
  assert bs < insider, f"statement (rank {bs}) must precede governance (rank {insider})"


def test_item_type_value_domain() -> None:
  # itemType is the value domain (orthogonal to elementType), so a consumer can
  # tell a rendered HTML disclosure (textBlock) from a number or a plain string.
  concepts = {
    "us-gaap:PolicyTextBlock": Concept(
      qname="us-gaap:PolicyTextBlock",
      namespace="",
      name="PolicyTextBlock",
      is_textblock=True,
    ),
    "us-gaap:Assets": Concept(
      qname="us-gaap:Assets",
      namespace="",
      name="Assets",
      is_numeric=True,
      item_type="monetaryItemType",
    ),
    "dei:EntityRegistrantName": Concept(
      qname="dei:EntityRegistrantName",
      namespace="",
      name="EntityRegistrantName",
      item_type="stringItemType",
    ),
    "us-gaap:EarningsPerShareBasic": Concept(
      qname="us-gaap:EarningsPerShareBasic",
      namespace="",
      name="EarningsPerShareBasic",
      is_numeric=True,
      item_type="perShareItemType",
    ),
    "us-gaap:SharesOutstanding": Concept(
      qname="us-gaap:SharesOutstanding",
      namespace="",
      name="SharesOutstanding",
      is_numeric=True,
      is_shares=True,
      item_type="sharesItemType",
    ),
  }
  model = XbrlModel(
    filing=FilingMeta(accession="0000000000-24-000010", cik="0000000001"),
    entity=EntityIdentity(cik="0000000001"),
    concepts=concepts,
  )
  graph = build_holon_graph(model)
  item = {
    str(graph.value(s, RS.internalId)): str(graph.value(s, RS.itemType))
    for s in graph.subjects(RDF.type, RS.Element)
  }
  assert item["us-gaap:PolicyTextBlock"] == "textBlock"
  assert item["us-gaap:Assets"] == "monetary"
  assert item["dei:EntityRegistrantName"] == "string"
  # Per-share and share counts must be distinguishable so a renderer opts them
  # out of statement rescaling (else EPS rounds to 0 in a scaled statement).
  assert item["us-gaap:EarningsPerShareBasic"] == "perShare"
  assert item["us-gaap:SharesOutstanding"] == "shares"


def test_report_node_carries_filing_metadata() -> None:
  # The holon must identify its filing (accession/form) via a Report node that
  # survives the partition into #scene — mirroring the SEC graph's Report node.
  model = _model()
  graph = build_holon_graph(model)
  reports = list(graph.subjects(RDF.type, RS.Report))
  assert len(reports) == 1
  assert str(graph.value(reports[0], RS.accessionNumber)) == "0000000000-24-000001"
  assert str(graph.value(reports[0], RS.form)) == "10-K"

  doc = json.loads(to_holon(model))
  scene = next(
    e["@graph"]
    for e in doc["@graph"]
    if isinstance(e, dict) and str(e.get("@id", "")).endswith("#scene")
  )
  assert any("rs:Report" in _types(n) for n in scene)


def test_dimensional_facts_emitted_and_partitioned() -> None:
  model = _dim_model()

  # SHACL: the dimensional node satisfies rs:DimensionShape.
  assert shacl_report(build_holon_graph(model)).conforms

  doc = json.loads(to_holon(model))
  nodes = _all_nodes(doc)

  dim_nodes = [n for n in nodes if "rs:Dimension" in _types(n)]
  assert len(dim_nodes) == 1, "one rs:Dimension for the single (axis, member)"
  assert "axis" in dim_nodes[0] and "member" in dim_nodes[0]
  assert dim_nodes[0].get("axisType") == "segment"

  fact_nodes = [n for n in nodes if "rs:Fact" in _types(n)]
  assert len(fact_nodes) == 2
  dimensional = [n for n in fact_nodes if "dimension" in n]
  assert len(dimensional) == 1, "only the breakdown fact carries rs:dimension"

  # The rs:Dimension node must land in the #scene graph (alongside its facts).
  scene = next(
    e["@graph"]
    for e in doc["@graph"]
    if isinstance(e, dict) and str(e.get("@id", "")).endswith("#scene")
  )
  assert any("rs:Dimension" in _types(n) for n in scene)


NEGATED_TERSE = "http://www.xbrl.org/2009/role/negatedTerseLabel"


def test_presentation_arc_preferred_label() -> None:
  """A presentation arc's preferred-label role and resolved string are emitted."""
  model = _model()
  model.concepts["us-gaap:Cash"].labels.append(
    Label(value="Less cash", role=NEGATED_TERSE, language="en-US")
  )
  model.networks[0].arcs[0].preferred_label = NEGATED_TERSE

  doc = json.loads(to_holon(model))
  pres = [
    n
    for n in _all_nodes(doc)
    if "rs:Association" in _types(n) and n.get("associationType") == "presentation"
  ]
  assert pres, "expected a presentation association"
  assert pres[0]["preferredLabelRole"] == NEGATED_TERSE
  assert pres[0]["preferredLabel"] == "Less cash"


def test_arc_without_preferred_label_emits_none() -> None:
  """Arcs with no preferred-label role carry neither property."""
  doc = json.loads(to_holon(_model()))
  for n in _all_nodes(doc):
    if "rs:Association" in _types(n):
      assert "preferredLabel" not in n
      assert "preferredLabelRole" not in n


def _holon_nodes(model: XbrlModel) -> list[dict[str, Any]]:
  doc = json.loads(to_holon(model))
  return [n for graph in doc["@graph"] for n in graph["@graph"] if "@type" in n]


def _typed(nodes: list[dict[str, Any]], term: str) -> list[dict[str, Any]]:
  return [n for n in nodes if term in _as_list(n["@type"])]


def _as_list(value: Any) -> list[Any]:
  return value if isinstance(value, list) else [value]


def _with_producer_ids(model: XbrlModel) -> XbrlModel:
  """The model as an authored report hands it over: its own structure and
  fact-set ids on one statement's networks, and each fact pinned to it."""
  statement = next(n.role_uri for n in model.networks if n.kind == "presentation")
  for network in model.networks:
    if network.role_uri == statement:
      network.structure_id = "struct_01"
      network.fact_set_id = "fs_01"
  for fact in model.facts:
    fact.structure_id = "struct_01"
  return model


def test_holon_slugs_the_role_when_the_producer_named_nothing() -> None:
  """A filing's structure is its role: the IRI is the role's slug and the
  internalId the role itself — unchanged by the producer-id path."""
  structures = _typed(_holon_nodes(_model()), "rs:Structure")
  assert structures
  for structure in structures:
    assert len(structure["@id"].rsplit("/", 1)[-1]) == 16
    assert structure["internalId"] == structure["roleUri"]


def test_holon_uses_the_producers_structure_and_fact_set_ids() -> None:
  """An authored report's other serializations already name its structures and
  fact sets; the holon names them the same way so the IRIs agree across every
  projection of the report — the structure, its associations, its Information
  Block, the fact set, and each fact's pin."""
  nodes = _holon_nodes(_with_producer_ids(_model()))
  root = _typed(nodes, "rs:Report")[0]["@id"]
  structure = next(
    n
    for n in _typed(nodes, "rs:Structure")
    if n["@id"] == f"{root}/structure/struct_01"
  )
  assert structure["internalId"] == "struct_01"
  assert structure["factSet"] == "https://robosystems.ai/factset/fs_01"
  block = next(
    n
    for n in _typed(nodes, "rs:InformationBlock")
    if n["@id"] == f"{root}/ib/struct_01"
  )
  assert block["structure"] == structure["@id"]
  assert block["factSet"] == "https://robosystems.ai/factset/fs_01"
  own = [
    a for a in _typed(nodes, "rs:Association") if a["role"] == structure["roleUri"]
  ]
  assert own
  assert all(a["@id"].startswith(f"{root}/association/struct_01/") for a in own)
  for fact in _typed(nodes, "rs:Fact"):
    assert fact["structure"] == structure["@id"]
    assert fact["factSet"] == "https://robosystems.ai/factset/fs_01"


def test_an_id_two_roles_claim_is_ignored() -> None:
  """A producer's mistake must not collapse two structures onto one IRI."""
  model = _model()
  first = model.networks[0]
  model.networks.append(
    Network(
      role_uri="http://acme.com/role/Elsewhere",
      definition="Elsewhere",
      kind="presentation",
      arcs=[Arc(from_qname=a.from_qname, to_qname=a.to_qname) for a in first.arcs],
    )
  )
  for network in model.networks:
    network.structure_id = "shared"
  structures = _typed(_holon_nodes(model), "rs:Structure")
  assert len(structures) == len({n.role_uri for n in model.networks})
  assert not any(n["@id"].endswith("/structure/shared") for n in structures)


def test_holon_serialization_is_deterministic() -> None:
  """Same model, same bytes — and every @graph array is @id-sorted, naturally."""
  from xbrlkit.serialize._kernel.holon import _natural

  model = _model()
  assert to_holon(model) == to_holon(model)
  doc = json.loads(to_holon(model))
  for entry in doc.get("@graph", []):
    if isinstance(entry, dict) and isinstance(entry.get("@graph"), list):
      ids = [n.get("@id", "") for n in entry["@graph"] if isinstance(n, dict)]
      assert ids == sorted(ids, key=_natural)


def test_natural_order_puts_arc_nine_before_arc_ten() -> None:
  """A plain string sort put ``…/10`` before ``…/2``; the index is numeric."""
  from xbrlkit.serialize._kernel.holon import _natural

  ids = [f"https://x/association/bs/presentation/{i}" for i in (10, 2, 9, 1, 11)]
  assert sorted(ids, key=_natural) == [
    f"https://x/association/bs/presentation/{i}" for i in (1, 2, 9, 10, 11)
  ]


def test_the_canonical_context_declares_each_term_once() -> None:
  """A repeated key in the context silently rebinds a term.

  `serialize/_kernel/` is a vendored fork and is excluded from ruff, so F601 —
  which is enabled and does catch this — never runs on it. That is how a second
  `"label"` key shipped in 0.7.0 and shadowed `rdfs:label` with `rs:label`,
  leaving one term meaning two predicates across two documents that both call
  themselves holons. Lint cannot reach the file; this can.
  """
  import ast
  from pathlib import Path

  source = Path(context.__file__).read_text()
  tree = ast.parse(source)
  for node in ast.walk(tree):
    if not isinstance(node, ast.Dict):
      continue
    keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
    duplicates = {k for k in keys if keys.count(k) > 1}
    assert not duplicates, f"repeated context keys: {sorted(duplicates)}"


def test_the_standard_label_term_does_not_shadow_rdfs_label() -> None:
  """`label` is `rdfs:label` — the platform's holon context binds it that way
  too, and the two must not disagree. XBRL's standard-role label is written
  under its own name."""
  assert context.CANONICAL_CONTEXT["label"] == "rdfs:label"
  assert context.CANONICAL_CONTEXT["standardLabel"]["@id"].endswith("standardLabel")


class _Arc:
  """Minimal stand-in for a presentation arc."""

  def __init__(self, parent: str, child: str) -> None:
    self.from_qname = parent
    self.to_qname = child


class TestRootQname:
  def test_the_root_is_the_parent_that_is_never_a_child(self) -> None:
    arcs = [_Arc("a:Root", "a:Total"), _Arc("a:Total", "a:Line")]
    assert root_qname(arcs) == "a:Root"

  def test_several_roots_are_ambiguous(self) -> None:
    """Nothing says which root speaks for the tree, so none does."""
    assert root_qname([_Arc("a:One", "a:X"), _Arc("a:Two", "a:Y")]) is None

  def test_no_arcs_is_no_root(self) -> None:
    assert root_qname([]) is None


class TestClassifyByRoot:
  """The language-independent fallback — why an ESEF filing classifies at all."""

  def test_a_swedish_definition_classifies_on_its_root(self) -> None:
    assert (
      classify_network(
        "http://cloetta.com/roles/RapportOEverFinansiellStaellning",
        "03 - Rapport över finansiell ställning",
        "ifrs-full:StatementOfFinancialPositionAbstract",
      )
      == "balance_sheet"
    )

  def test_a_spanish_definition_classifies_on_its_root(self) -> None:
    assert (
      classify_network(
        "http://www.bbva.es/role/EstadodeflujosdeefectivoStatement",
        "[0000005] Estado de flujos de efectivo, método indirecto (Statement)",
        "ifrs-full:StatementOfCashFlowsAbstract",
      )
      == "cash_flow_statement"
    )

  def test_the_namespace_does_not_matter(self) -> None:
    """One table of local names serves IFRS and US GAAP alike."""
    for ns in ("ifrs-full", "us-gaap", "acme"):
      assert (
        classify_network("x", "något på svenska", f"{ns}:StatementOfCashFlowsAbstract")
        == "cash_flow_statement"
      )

  def test_a_parenthetical_is_still_excluded_by_its_root(self) -> None:
    """The safety property: a parenthetical shares the statement's root.

    Only the definition separates them, so the root must never override it.
    """
    assert (
      classify_network(
        "x",
        "Consolidated Balance Sheets (Parenthetical)",
        "us-gaap:StatementOfFinancialPositionAbstract",
      )
      is None
    )

  def test_the_definition_wins_when_it_classifies(self) -> None:
    """The root is a last resort, not a correction."""
    assert (
      classify_network(
        "x", "Consolidated Statements of Cash Flows", "us-gaap:IncomeStatementAbstract"
      )
      == "cash_flow_statement"
    )

  def test_an_unknown_root_classifies_nothing(self) -> None:
    assert classify_network("x", "opaque", "us-gaap:CreditLossAbstract") is None

  def test_no_root_is_the_old_behaviour(self) -> None:
    assert classify_network("x", "Rapport över finansiell ställning") is None


class TestAuthoredReportFields:
  """The optional fields an authored report carries and a filing does not.

  serialization-waist phase 2. The contract is two-sided: a producer that sets
  them gets them written, and a filing that sets none must serialize exactly as
  it did before — which is why every assertion here has an absence twin.
  """

  @staticmethod
  def _graph(model):
    from xbrlkit.serialize import build_holon_graph

    return build_holon_graph(model)

  def test_a_filing_writes_none_of_them(self) -> None:
    """Nothing set, nothing written — the phase 2 gate, in miniature."""
    from xbrlkit.serialize._kernel.jsonld import RS

    g = self._graph(_model())
    for predicate in (RS.blockType, RS.contentType):
      assert not list(g.triples((None, predicate, None)))

  def test_a_block_type_reaches_the_structure(self) -> None:
    from xbrlkit.serialize._kernel.jsonld import RS

    model = _model()
    for net in model.networks:
      if net.kind == "presentation":
        net.block_type = "BalanceSheet"
    values = {
      str(o) for _, _, o in self._graph(model).triples((None, RS.blockType, None))
    }
    assert values == {"BalanceSheet"}

  def test_a_content_type_reaches_the_fact(self) -> None:
    from xbrlkit.serialize._kernel.jsonld import RS

    model = _model()
    model.facts[0].content_type = "text/markdown"
    values = {
      str(o) for _, _, o in self._graph(model).triples((None, RS.contentType, None))
    }
    assert values == {"text/markdown"}

  def test_a_structure_pin_reaches_the_fact(self) -> None:
    """A multi-FactSet report pins a fact to one section explicitly."""
    from xbrlkit.serialize._kernel.jsonld import RS

    model = _model()
    role = next(n.role_uri for n in model.networks if n.kind == "presentation")
    model.facts[0].structure_id = role
    pinned = list(self._graph(model).triples((None, RS.structure, None)))
    assert any("structure" in str(o) for _, _, o in pinned)

  def test_the_reporting_style_is_the_model_s_when_it_has_one(self) -> None:
    from xbrlkit.serialize._kernel.jsonld import RS

    model = _model()
    model.filing.reporting_style = "roboledger-authored"
    styles = {
      str(o) for _, _, o in self._graph(model).triples((None, RS.reportingStyle, None))
    }
    assert styles == {"roboledger-authored"}

  def test_a_filing_still_says_as_filed(self) -> None:
    from xbrlkit.serialize._kernel.jsonld import RS

    styles = {
      str(o)
      for _, _, o in self._graph(_model()).triples((None, RS.reportingStyle, None))
    }
    assert styles == {"sec-as-filed"}

  def test_report_meta_is_carried_but_not_interpreted(self) -> None:
    """Opaque by design — xbrlkit stores it and forms no opinion."""
    model = _model()
    model.filing.report_meta = {"status": "published", "supersedes": "r-1"}
    assert model.filing.report_meta["status"] == "published"

  def test_the_neutral_names_read_the_sec_ones(self) -> None:
    """Phase 3 depends on these names, not on `accession` meaning a report id."""
    model = _model()
    assert model.filing.report_id == model.filing.accession
    assert model.entity.identifier == model.entity.cik
