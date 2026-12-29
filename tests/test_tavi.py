"""Tests for the Project Tavi projection (``serialize/tavi.py``).

Covers the compiled-model envelope, the core dimensions on a fact, the
abstract-concept split into heading objects, calculation link properties, and
the gap report — the record of what a real filing carries that Tavi has nowhere
to put, which is the substantive output of the projection.

Several expectations here were set by diffing this projection against the
compiled model Arelle's XbrlModel plugin writes for the same filing: the
period literal, the entity SQName, fact language, root sources, nillable, the
pure and shares datatypes, and hypercube headings.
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
from xbrlkit.deserialize import from_tavi_json, from_tavi_report
from xbrlkit.namespaces import HOLON_VOCAB, TAVI_REPORT_BASE
from xbrlkit.serialize import to_tavi, to_tavi_report
from xbrlkit.serialize.tavi import (
  DOCTYPE_COMPILED,
  ITEM_TYPE_DATATYPES,
  RESERVED_NAMESPACES,
  ROOT_SOURCE,
)

US_GAAP = "http://fasb.org/us-gaap/2024-01-31"
DEI = "http://xbrl.sec.gov/dei/2024"
STANDARD = "http://www.xbrl.org/2003/role/label"


def _model() -> XbrlModel:
  """A minimal filing: a header, a hypercube, three concepts, two dei facts."""
  concepts = {
    "us-gaap:AssetsAbstract": Concept(
      qname="us-gaap:AssetsAbstract",
      namespace=US_GAAP,
      name="AssetsAbstract",
      is_abstract=True,
      labels=[Label(value="Assets [Abstract]", role=STANDARD)],
    ),
    "us-gaap:SegmentTable": Concept(
      qname="us-gaap:SegmentTable",
      namespace=US_GAAP,
      name="SegmentTable",
      is_abstract=True,
      is_hypercube_item=True,
    ),
    "us-gaap:Assets": Concept(
      qname="us-gaap:Assets",
      namespace=US_GAAP,
      name="Assets",
      period_type="instant",
      balance="debit",
      is_numeric=True,
      item_type="monetaryItemType",
      nillable=True,
      labels=[Label(value="Assets", role=STANDARD)],
    ),
    "us-gaap:Cash": Concept(
      qname="us-gaap:Cash",
      namespace=US_GAAP,
      name="Cash",
      period_type="instant",
      balance="debit",
      is_numeric=True,
      item_type="monetaryItemType",
      labels=[Label(value="Cash", role="http://www.xbrl.org/2003/role/terseLabel")],
    ),
    "us-gaap:SharesOutstanding": Concept(
      qname="us-gaap:SharesOutstanding",
      namespace=US_GAAP,
      name="SharesOutstanding",
      period_type="instant",
      is_numeric=True,
      item_type="sharesItemType",
    ),
    "dei:EntityRegistrantName": Concept(
      qname="dei:EntityRegistrantName",
      namespace=DEI,
      name="EntityRegistrantName",
      period_type="duration",
      item_type="normalizedStringItemType",
      is_text_fact=True,
    ),
    "dei:EntityShellCompany": Concept(
      qname="dei:EntityShellCompany",
      namespace=DEI,
      name="EntityShellCompany",
      period_type="duration",
      item_type="yesNoItemType",
      item_type_qname="dei:yesNoItemType",
      item_type_namespace=DEI,
      base_xsd_type="string",
    ),
  }
  periods = [
    Period(
      id="p-instant",
      period_type="instant",
      end=date(2024, 12, 31),
      calendar_year=2024,
      calendar_quarter="FY",
      calendar_period_key="2024",
    ),
    Period(
      id="p-duration",
      period_type="duration",
      start=date(2024, 1, 1),
      end=date(2024, 12, 31),
      duration_type="annual",
      calendar_year=2024,
      calendar_quarter="FY",
      calendar_period_key="2024",
    ),
  ]
  facts = [
    XbrlFact(
      id="f1",
      concept_qname="us-gaap:Assets",
      period_id="p-instant",
      unit_id="u-usd",
      entity_cik="0001234567",
      value_str="1000",
      numeric_value=1000.0,
      decimals="-3",
    ),
    XbrlFact(
      id="f2",
      concept_qname="us-gaap:Cash",
      period_id="p-instant",
      unit_id="u-usd",
      entity_cik="0001234567",
      numeric_value=400.0,
      decimals="-3",
      dims=[
        DimQualifier(
          axis_qname="us-gaap:SegmentAxis", member_qname="us-gaap:NorthAmerica"
        )
      ],
    ),
    XbrlFact(
      id="f3",
      concept_qname="us-gaap:SharesOutstanding",
      period_id="p-duration",
      unit_id="u-shares",
      entity_cik="0001234567",
      numeric_value=50.0,
      decimals="INF",
    ),
    XbrlFact(
      id="f4",
      concept_qname="dei:EntityRegistrantName",
      period_id="p-duration",
      entity_cik="0001234567",
      value_str="Acme Corp",
      value_kind="text",
      language="en-US",
    ),
    XbrlFact(
      id="f5",
      concept_qname="dei:EntityShellCompany",
      period_id="p-duration",
      entity_cik="0001234567",
      value_str="false",
      value_kind="text",
      language="en-US",
    ),
    XbrlFact(
      id="f6",
      concept_qname="us-gaap:Assets",
      period_id="p-duration",
      unit_id="u-usd",
      entity_cik="0001234567",
      is_nil=True,
    ),
  ]
  dim = "http://xbrl.org/int/dim/arcrole"
  networks = [
    Network(
      role_uri="http://example.com/role/Segments",
      definition="Segments",
      kind="definition",
      arcs=[
        Arc(
          from_qname="us-gaap:CashAbstract",
          to_qname="us-gaap:SegmentTable",
          arcrole=f"{dim}/all",
          is_root=True,
        ),
        Arc(
          from_qname="us-gaap:SegmentTable",
          to_qname="us-gaap:SegmentAxis",
          arcrole=f"{dim}/hypercube-dimension",
        ),
        Arc(
          from_qname="us-gaap:SegmentAxis",
          to_qname="us-gaap:SegmentDomain",
          arcrole=f"{dim}/dimension-domain",
        ),
        Arc(
          from_qname="us-gaap:SegmentDomain",
          to_qname="us-gaap:NorthAmerica",
          arcrole=f"{dim}/domain-member",
        ),
      ],
    ),
    Network(
      role_uri="http://example.com/role/BalanceSheet",
      definition="Balance Sheet",
      kind="presentation",
      arcs=[
        Arc(
          from_qname="us-gaap:AssetsAbstract",
          to_qname="us-gaap:Assets",
          arcrole="http://www.xbrl.org/2003/arcrole/parent-child",
          order=1.0,
          is_root=True,
        ),
        Arc(
          from_qname="us-gaap:AssetsAbstract",
          to_qname="us-gaap:SegmentTable",
          arcrole="http://www.xbrl.org/2003/arcrole/parent-child",
          order=2.0,
          is_root=True,
        ),
      ],
    ),
    Network(
      role_uri="http://example.com/role/BalanceSheet",
      definition="Balance Sheet",
      kind="calculation",
      arcs=[
        Arc(
          from_qname="us-gaap:Assets",
          to_qname="us-gaap:Cash",
          arcrole="http://www.xbrl.org/2003/arcrole/summation-item",
          order=1.0,
          weight=1.0,
          is_root=True,
        )
      ],
    ),
  ]
  return XbrlModel(
    filing=FilingMeta(
      accession="0000000000-24-000001",
      cik="0001234567",
      form="10-K",
      filing_date=date(2025, 2, 14),
      taxonomy_namespaces=[US_GAAP],
    ),
    entity=EntityIdentity(cik="0001234567", name="Acme Corp"),
    concepts=concepts,
    periods=periods,
    units=[
      Unit(id="u-usd", measure="iso4217:USD"),
      Unit(id="u-shares", measure="xbrli:shares"),
    ],
    facts=facts,
    networks=networks,
  )


def _document() -> dict[str, Any]:
  document, _ = to_tavi_report(_model())
  return document


def _fact(document: dict[str, Any], concept: str) -> dict[str, Any]:
  return next(
    f
    for f in document["xbrlModel"]["facts"]
    if f["factDimensions"]["xbrl:concept"] == concept
  )


def test_compiled_model_envelope() -> None:
  """documentInfo declares a compiled model and binds the reserved prefixes."""
  info = _document()["documentInfo"]
  assert info["documentType"] == DOCTYPE_COMPILED
  namespaces = info["namespaces"]
  for prefix, uri in RESERVED_NAMESPACES.items():
    assert namespaces[prefix] == uri
  # A compiled model must not carry a documentNamespacePrefix (section 4.2.1).
  assert "documentNamespacePrefix" not in info
  assert US_GAAP in namespaces.values()
  # The entity scheme is bound, because the entity SQName uses it.
  assert namespaces["cik"] == "http://www.sec.gov/CIK"


def test_model_is_a_report() -> None:
  model = _document()["xbrlModel"]
  assert model["modelType"] == "xbrl:report"
  assert {"property": "xbrl:reportFilingDate", "value": "2025-02-14"} in model[
    "properties"
  ]


def test_abstract_concepts_become_headings() -> None:
  """Section 5.3: no reportable value, still on the concept dimension."""
  model = _document()["xbrlModel"]
  assert {"name": "us-gaap:AssetsAbstract"} in model["headings"]
  assert all(c["name"] != "us-gaap:AssetsAbstract" for c in model["concepts"])


def test_hypercube_is_a_heading_so_presentation_arcs_resolve() -> None:
  """The presentation tree hangs axes and line items under the Table element.

  The hypercube's dimensional meaning became a cube under another name; the
  element itself must still exist, or every arc touching it dangles. Every
  relationship endpoint in the model resolves to an object.
  """
  model = _document()["xbrlModel"]
  assert {"name": "us-gaap:SegmentTable"} in model["headings"]
  defined = {ROOT_SOURCE}
  for key in ("concepts", "headings", "members", "dimensions", "domainClasses"):
    defined |= {obj["name"] for obj in model.get(key, [])}
  for network in model["networks"]:
    for relationship in network["relationships"]:
      assert relationship["source"] in defined
      assert relationship["target"] in defined


def test_concept_carries_datatype_period_type_balance_and_nillable() -> None:
  model = _document()["xbrlModel"]
  assets = next(c for c in model["concepts"] if c["name"] == "us-gaap:Assets")
  assert assets["dataType"] == "xbrlr:monetary"
  assert assets["periodType"] == "instant"
  assert assets["nillable"] is True
  assert {"property": "xbrla:balance", "value": "debit"} in assets["properties"]
  # nillable defaults to false (section 5.2), so it is written only when true.
  cash = next(c for c in model["concepts"] if c["name"] == "us-gaap:Cash")
  assert "nillable" not in cash


def test_fact_carries_the_four_core_dimensions() -> None:
  """The near-identity mapping: factDimensions is a flat map (section 8.5).

  The period is an xs:dateTime interval with an exclusive end, the entity is
  scheme + identifier, and the value is the reported lexical string — the same
  three literals the OIM projection writes for this fact.
  """
  assets = _document()["xbrlModel"]["facts"][0]
  assert assets["factDimensions"] == {
    "xbrl:concept": "us-gaap:Assets",
    "xbrl:period": "2025-01-01T00:00:00",
    "xbrl:entity": "cik:0001234567",
    "xbrl:unit": "iso4217:USD",
  }
  assert assets["factValues"] == [{"value": "1000", "decimals": -3}]


def test_numeric_value_without_a_lexical_form_is_still_a_string() -> None:
  cash = _fact(_document(), "us-gaap:Cash")
  assert cash["factValues"][0]["value"] == "400"


def test_taxonomy_dimension_is_a_peer_of_the_core_dimensions() -> None:
  cash = _fact(_document(), "us-gaap:Cash")
  assert cash["factDimensions"]["us-gaap:SegmentAxis"] == "us-gaap:NorthAmerica"


def test_duration_period_is_an_iso_interval_of_datetimes() -> None:
  shares = _fact(_document(), "us-gaap:SharesOutstanding")
  assert (
    shares["factDimensions"]["xbrl:period"] == "2024-01-01T00:00:00/2025-01-01T00:00:00"
  )
  # decimals INF means infinitely precise, which Tavi expresses by omission.
  assert "decimals" not in shares["factValues"][0]


def test_text_fact_carries_its_language_in_lower_case() -> None:
  """Section 8.3: the language dimension applies to text facts, and only them."""
  document = _document()
  name = _fact(document, "dei:EntityRegistrantName")
  assert name["factDimensions"]["xbrl:language"] == "en-us"
  assert name["factValues"] == [{"value": "Acme Corp", "language": "en-us"}]
  # yesNoItemType is not a text fact, so the tag the filing carried is not one.
  shell = _fact(document, "dei:EntityShellCompany")
  assert "xbrl:language" not in shell["factDimensions"]
  assert "language" not in shell["factValues"][0]


def test_nil_fact_has_no_fact_value() -> None:
  # The fixture's facts carry no parser hash, so each is named by its own id.
  nil = next(f for f in _document()["xbrlModel"]["facts"] if f["name"] == "rpt:f6")
  assert nil["factDimensions"]["xbrl:concept"] == "us-gaap:Assets"
  assert "factValues" not in nil


def test_entity_sqname_keeps_the_scheme() -> None:
  """Section 8.1: the SQName includes the scheme and the identifier."""
  assert _document()["xbrlModel"]["entities"] == [{"name": "cik:0001234567"}]


def _ledger_model() -> XbrlModel:
  """The same model re-homed on an entity that is not an EDGAR filer."""
  return _model().model_copy(
    update={
      "entity": EntityIdentity(
        cik="ent_01K3ZQ", scheme="http://robosystems.ai/entity", name="Acme LLC"
      )
    }
  )


def test_non_sec_entity_binds_its_own_scheme_under_entity() -> None:
  """Section 8.1 again: the prefix follows the scheme, not the SEC.

  A model built from a ledger's own report has no CIK. Its entity is still
  scheme + identifier — written ``entity:<id>`` under the scheme it declares,
  with no ``cik`` binding at all.
  """
  document, _ = to_tavi_report(_ledger_model())
  namespaces = document["documentInfo"]["namespaces"]
  assert namespaces["entity"] == "http://robosystems.ai/entity"
  assert "cik" not in namespaces
  assert document["xbrlModel"]["entities"] == [{"name": "entity:ent_01K3ZQ"}]
  assert all(
    fact["factDimensions"]["xbrl:entity"] == "entity:ent_01K3ZQ"
    for fact in document["xbrlModel"]["facts"]
  )


def test_entity_name_is_a_label_on_the_entity() -> None:
  """The entity's name is a label object pointing at the entity (5.14).

  A reader holding the compiled model and nothing else — no ``dei`` facts, no
  EDGAR header — still needs a name to put on the report.
  """
  labels = [
    entry
    for entry in _document()["xbrlModel"]["labels"]
    if entry["forObject"] == "cik:0001234567"
  ]
  assert labels == [
    {
      "forObject": "cik:0001234567",
      "labelType": "xbrl:label",
      "value": "Acme Corp",
      "language": "en-US",
    }
  ]


def test_entity_without_a_name_has_no_label() -> None:
  model = _model().model_copy(update={"entity": EntityIdentity(cik="0001234567")})
  document, _ = to_tavi_report(model)
  assert not [
    entry
    for entry in document["xbrlModel"]["labels"]
    if entry["forObject"] == "cik:0001234567"
  ]


def test_description_reads_the_filing_unless_one_is_supplied() -> None:
  assert (
    _document()["documentInfo"]["description"]
    == "10-K 0000000000-24-000001 (CIK 0001234567) projected from XBRL by xbrlkit"
  )
  document, _ = to_tavi_report(
    _ledger_model(), description="RoboLedger report r1 g2 (Acme LLC)"
  )
  assert document["documentInfo"]["description"] == (
    "RoboLedger report r1 g2 (Acme LLC)"
  )
  assert (
    json.loads(to_tavi(_ledger_model(), description="custom"))["documentInfo"][
      "description"
    ]
    == "custom"
  )


def test_calculation_relationship_carries_weight_only() -> None:
  """Section 14.3.1: weight is required; reconciliation is a flag, not asserted."""
  networks = _document()["xbrlModel"]["networks"]
  calc = next(n for n in networks if n["relationshipTypeName"] == "xbrl:summation-item")
  body = [r for r in calc["relationships"] if r["source"] != ROOT_SOURCE]
  assert body[0]["properties"] == [{"property": "xbrl:weight", "value": 1.0}]


def test_network_roots_are_anchored_to_the_root_source() -> None:
  """Section 10.4: a root is the target of a relationship from xbrl:rootSource."""
  networks = _document()["xbrlModel"]["networks"]
  pres = next(n for n in networks if n["relationshipTypeName"] == "xbrl:parent-child")
  assert pres["relationships"][0] == {
    "source": ROOT_SOURCE,
    "target": "us-gaap:AssetsAbstract",
    "order": 1.0,
  }
  assert "roots" not in pres


def test_extended_link_roles_become_groups_that_carry_their_cubes() -> None:
  """A role is a group (section 10.1); it carries its networks and its cube."""
  model = _document()["xbrlModel"]
  groups = {g["groupURI"]: g["name"] for g in model["groups"]}
  assert set(groups) == {
    "http://example.com/role/BalanceSheet",
    "http://example.com/role/Segments",
  }
  by_group: dict[str, set[str]] = {}
  for content in model["groupContents"]:
    by_group.setdefault(content["groupName"], set()).add(content["forObject"])
  assert len(by_group[groups["http://example.com/role/BalanceSheet"]]) == 2
  assert by_group[groups["http://example.com/role/Segments"]] == {"rpt:cube-0"}
  # A group carries only name and groupURI; its readable name is a label.
  assert all(set(g) == {"name", "groupURI"} for g in model["groups"])


def test_group_definition_is_a_label_with_the_filing_language() -> None:
  """The ELR definition is a labelObject, as the specification's examples show.

  It was previously written as an `xbrl:groupDescription` property, which no
  property type in the model defines. A label requires a language, and the
  definition has none, so it takes the one the filing's text facts carry.
  """
  model = _document()["xbrlModel"]
  group_name = model["groups"][0]["name"]
  label = next(entry for entry in model["labels"] if entry["forObject"] == group_name)
  assert label == {
    "forObject": group_name,
    "labelType": "xbrl:label",
    "value": "Balance Sheet",
    "language": "en-US",
  }
  assert all("language" in entry for entry in model["labels"])


def test_network_documentation_is_a_second_label_on_the_group() -> None:
  """A role's longer reading rides as an ``xbrl:documentation`` label.

  A producer whose definition is a composed sort key keeps the role's own
  name in ``documentation``; a network without one adds no label.
  """
  model = _model()
  networks = [
    n.model_copy(update={"documentation": "Consolidated Balance Sheets"})
    if n.role_uri == "http://example.com/role/BalanceSheet"
    else n
    for n in model.networks
  ]
  document, _ = to_tavi_report(model.model_copy(update={"networks": networks}))
  xbrl_model = document["xbrlModel"]
  group_name = next(
    g["name"]
    for g in xbrl_model["groups"]
    if g["groupURI"] == "http://example.com/role/BalanceSheet"
  )
  labels = {
    entry["labelType"]: entry["value"]
    for entry in xbrl_model["labels"]
    if entry["forObject"] == group_name
  }
  assert labels == {
    "xbrl:label": "Balance Sheet",
    "xbrl:documentation": "Consolidated Balance Sheets",
  }
  plain = _document()["xbrlModel"]
  assert not [
    entry for entry in plain["labels"] if entry["labelType"] == "xbrl:documentation"
  ]


def test_shares_map_to_the_accounting_module() -> None:
  """No core datatype types a share count; the xbrla module does."""
  document, gaps = to_tavi_report(_model())
  assert gaps.item_types_without_builtin == {}
  shares = next(
    c
    for c in document["xbrlModel"]["concepts"]
    if c["name"].endswith("SharesOutstanding")
  )
  assert shares["dataType"] == "xbrla:sharesType"
  assert _fact(document, "us-gaap:SharesOutstanding")["factDimensions"][
    "xbrl:unit"
  ] == ("xbrla:shares")
  assert {"name": "xbrla:shares", "dataType": "xbrla:sharesType"} in document[
    "xbrlModel"
  ]["units"]


def test_pure_is_a_datatype_and_a_currency_unit_is_monetary() -> None:
  """xbrlr:pure is the unit; the datatype it measures is xbrlr:pureType."""
  assert ITEM_TYPE_DATATYPES["pureItemType"] == "xbrlr:pureType"
  units = _document()["xbrlModel"]["units"]
  assert {"name": "iso4217:USD", "dataType": "xbrlr:monetary"} in units


def test_taxonomy_defined_item_type_becomes_a_datatype_object() -> None:
  """Section 11.1: an item type with no built-in keeps its own name and base."""
  document, gaps = to_tavi_report(_model())
  model = document["xbrlModel"]
  assert {"name": "dei:yesNoItemType", "baseType": "xs:string"} in model["dataTypes"]
  shell = next(c for c in model["concepts"] if c["name"] == "dei:EntityShellCompany")
  assert shell["dataType"] == "dei:yesNoItemType"
  assert document["documentInfo"]["namespaces"]["dei"] == DEI
  assert gaps.custom_datatypes == {"dei:yesNoItemType": 1}
  assert gaps.item_types_unmapped_here == {}


def test_gap_report_records_dropped_period_semantics() -> None:
  """xbrl:period is a bare interval — the calendar placement has no home."""
  _, gaps = to_tavi_report(_model())
  dropped = gaps.dropped_period_semantics
  assert len(dropped) == 2
  annual = next(d for d in dropped if d["duration_type"] == "annual")
  assert annual["calendar_period_key"] == "2024"
  assert annual["period"] == "2024-01-01T00:00:00/2025-01-01T00:00:00"


def test_label_roles_map_to_the_core_model_label_types() -> None:
  """The standard role is xbrl:label, and the negated family exists in Tavi."""
  labels = _document()["xbrlModel"]["labels"]
  assets = next(entry for entry in labels if entry["forObject"] == "us-gaap:Assets")
  assert assets["labelType"] == "xbrl:label"
  cash = next(entry for entry in labels if entry["forObject"] == "us-gaap:Cash")
  assert cash["labelType"] == "xbrl:terseLabel"
  _, gaps = to_tavi_report(_model())
  assert gaps.unmapped_label_roles == {}


def test_gap_report_carries_the_spec_ambiguities() -> None:
  _, gaps = to_tavi_report(_model())
  ids = {a["id"] for a in gaps.to_dict()["against_the_model"]["spec_ambiguities"]}
  assert {
    "xs-namespace-scheme",
    "shares-datatype-in-unpublished-module",
    "duplicate-label-uris",
    "reconciliation-required-but-unused",
    "period-literal-form",
    "language-case",
    "factLocation-allowed-objects",
  } <= ids
  entries = gaps.to_dict()["against_the_model"]["spec_ambiguities"]
  assert all(isinstance(a["arises"], bool) for a in entries)


# -- where a fact sits (sections 14.3.7, 11.2) -----------------------------------


def _properties(fact: dict[str, object]) -> dict[str, object]:
  return {p["property"]: p["value"] for p in fact.get("properties", [])}  # type: ignore[union-attr]


def test_a_fact_in_one_section_carries_the_drafts_fact_location() -> None:
  """The draft's core ``xbrl:factLocation`` names one group per fact, so a
  fact that belongs to exactly one section carries it and nothing of ours."""
  document, _ = to_tavi_report(_model())
  xbrl_model = document["xbrlModel"]
  groups = {g["name"] for g in xbrl_model["groups"]}
  located = [
    _properties(f) for f in xbrl_model["facts"] if "xbrl:factLocation" in _properties(f)
  ]
  assert located
  for props in located:
    assert props["xbrl:factLocation"] in groups
    assert "rs:groups" not in props


def test_a_fact_in_several_sections_carries_a_comma_delimited_qname_set() -> None:
  """``xbrl:factLocation`` is single-valued, so a fact in more than one
  section carries ``rs:groups``: a ``xbrlr:QNameSet`` whose JSON delimiter is a
  comma (section 11.2.2), declared only when some fact needs it."""
  document, _ = to_tavi_report(_model())
  xbrl_model = document["xbrlModel"]
  groups = {g["name"] for g in xbrl_model["groups"]}
  stated = [
    _properties(f)["rs:groups"]
    for f in xbrl_model["facts"]
    if "rs:groups" in _properties(f)
  ]
  declared = {t["name"]: t for t in xbrl_model.get("propertyTypes", [])}
  if not stated:
    assert "rs:groups" not in declared
    return
  assert declared["rs:groups"]["dataType"] == "xbrlr:QNameSet"
  for value in stated:
    names = str(value).split(",")
    assert len(names) > 1
    assert " " not in str(value)
    assert set(names) <= groups


def test_the_gap_report_says_which_ambiguities_this_filing_raised() -> None:
  """Label roles and language case depend on what the filing carries."""
  model = _model()
  _, gaps = to_tavi_report(model)
  arises = {
    a["id"]: a["arises"]
    for a in gaps.to_dict()["against_the_model"]["spec_ambiguities"]
  }
  assert arises["xs-namespace-scheme"] is True
  assert arises["duplicate-label-uris"] is False
  for fact in model.facts:
    if fact.value_kind == "text":
      fact.language = "en-US"
      break
  _, gaps = to_tavi_report(model)
  assert gaps.ambiguities_arising["language-case"] is True


def test_serialization_is_deterministic_and_valid_json() -> None:
  first = to_tavi(_model())
  second = to_tavi(_model())
  assert first == second
  assert json.loads(first)["documentInfo"]["documentType"] == DOCTYPE_COMPILED


def test_hypercube_becomes_a_cube_with_its_axis() -> None:
  """The `all` and `hypercube-dimension` arcs rebuild into a cubeObject."""
  model = _document()["xbrlModel"]
  cube = next(c for c in model["cubes"] if c["name"] == "rpt:cube-0")
  by_dimension = {d["dimension"]: d for d in cube["cubeDimensions"]}
  # Section 5.10.2: the concept dimension must be present, and is left open.
  assert by_dimension["xbrl:concept"] == {"dimension": "xbrl:concept"}
  # Core dimensions are optional so facts that omit one still fall inside —
  # including language, which only text facts carry.
  assert by_dimension["xbrl:period"]["optional"] is True
  assert by_dimension["xbrl:language"]["optional"] is True
  assert by_dimension["us-gaap:SegmentAxis"]["domainNetwork"] == "rpt:domain-0"


def test_axis_domain_and_member_leave_the_concept_list() -> None:
  """In Tavi they are dimension, domain class and member objects, not concepts."""
  model = _document()["xbrlModel"]
  names = {c["name"] for c in model["concepts"]} | {
    h["name"] for h in model["headings"]
  }
  assert "us-gaap:SegmentAxis" not in names
  assert "us-gaap:SegmentDomain" not in names
  assert "us-gaap:NorthAmerica" not in names
  assert {"name": "us-gaap:SegmentAxis", "domainClass": "us-gaap:SegmentDomain"} in (
    model["dimensions"]
  )
  assert {"name": "us-gaap:SegmentDomain"} in model["domainClasses"]
  assert {
    "name": "us-gaap:NorthAmerica",
    "domainClasses": ["us-gaap:SegmentDomain"],
  } in model["members"]


def test_members_keep_their_domain_outside_a_cube() -> None:
  model = _model()
  definition = next(n for n in model.networks if n.kind == "definition")
  _, _, domain, member = definition.arcs
  nested = Arc(
    from_qname=member.to_qname,
    to_qname="us-gaap:Canada",
    arcrole=member.arcrole,
  )
  for name in ("NorthAmerica", "Canada"):
    qname = f"us-gaap:{name}"
    model.concepts[qname] = Concept(
      qname=qname, namespace=US_GAAP, name=name, is_domain_member=True
    )

  definition.arcs = [domain]
  for role in (None, "http://example.com/role/SegmentMembers"):
    domain.target_role = role
    model.networks = [
      definition,
      Network(
        role_uri=role or definition.role_uri, kind="definition", arcs=[member, nested]
      ),
    ]
    document, _ = to_tavi_report(model)
    report = document["xbrlModel"]
    assert not report.get("domainNetworks")
    assert report["members"] == [
      {"name": "us-gaap:Canada", "domainClasses": ["us-gaap:SegmentDomain"]},
      {"name": "us-gaap:NorthAmerica", "domainClasses": ["us-gaap:SegmentDomain"]},
    ]


DIM = "http://xbrl.org/int/dim/arcrole"


def _with_shared_element(*, in_cube: bool) -> XbrlModel:
  """NorthAmerica is a member on SegmentAxis and the domain of OtherAxis."""
  model = _model()
  definition = next(n for n in model.networks if n.kind == "definition")
  for name in ("NorthAmerica", "Canada"):
    qname = f"us-gaap:{name}"
    model.concepts[qname] = Concept(
      qname=qname, namespace=US_GAAP, name=name, is_domain_member=True
    )
  pairs = [
    ("SegmentTable", "OtherAxis", "hypercube-dimension"),
    ("OtherAxis", "NorthAmerica", "dimension-domain"),
    ("NorthAmerica", "Canada", "domain-member"),
    ("OtherAxis", "NorthAmerica", "dimension-default"),
  ]
  definition.arcs += [
    Arc(
      from_qname=f"us-gaap:{source}",
      to_qname=f"us-gaap:{target}",
      arcrole=f"{DIM}/{arcrole}",
    )
    for source, target, arcrole in pairs
    if in_cube or arcrole != "hypercube-dimension"
  ]
  return model


def _object_names(report: dict[str, Any]) -> list[str]:
  return [
    str(obj["name"])
    for value in report.values()
    if isinstance(value, list)
    for obj in value
    if isinstance(obj, dict) and "name" in obj
  ]


@pytest.mark.parametrize("in_cube", [True, False])
def test_an_element_that_is_a_domain_and_a_member_is_written_once(
  in_cube: bool,
) -> None:
  """Section 3.3: two objects cannot share a name (oimte:duplicateObjects)."""
  document, gaps = to_tavi_report(_with_shared_element(in_cube=in_cube))
  report = document["xbrlModel"]
  names = _object_names(report)
  assert len(names) == len(set(names))
  assert gaps.ambiguities_arising["domain-also-member"] is True

  # It stays a member, of its own class too, and the class gets a name of ours.
  members = {m["name"]: m.get("domainClasses") for m in report["members"]}
  assert members["us-gaap:NorthAmerica"] == [
    "rpt:domain-class-0",
    "us-gaap:SegmentDomain",
  ]
  assert "rpt:domain-class-0" in members["us-gaap:Canada"]
  assert {
    "name": "rpt:domain-class-0",
    "allowedDomainItem": "xbrl:memberObject",
    "properties": [{"property": "rs:domainElement", "value": "us-gaap:NorthAmerica"}],
  } in report["domainClasses"]
  assert "rs:domainElement" in {p["name"] for p in report["propertyTypes"]}
  assert "rs" in document["documentInfo"]["namespaces"]
  axes = {d["name"]: d["domainClass"] for d in report["dimensions"]}
  assert axes == {
    "us-gaap:OtherAxis": "rpt:domain-class-0",
    "us-gaap:SegmentAxis": "us-gaap:SegmentDomain",
  }


def test_a_shared_element_keeps_both_domain_networks_valid() -> None:
  """Section 5.8.3: every root is a domain class and no target is one."""
  document, _ = to_tavi_report(_with_shared_element(in_cube=True))
  report = document["xbrlModel"]
  classes = {c["name"] for c in report["domainClasses"]}
  networks = {n["root"]: n["relationships"] for n in report["domainNetworks"]}
  assert networks.keys() == classes
  targets = {r["target"] for arcs in networks.values() for r in arcs}
  assert targets.isdisjoint(classes)
  assert networks["rpt:domain-class-0"] == [
    {"source": "rpt:domain-class-0", "target": "us-gaap:NorthAmerica"},
    {"source": "us-gaap:NorthAmerica", "target": "us-gaap:Canada"},
  ]


def test_a_shared_element_reads_back_as_the_axis_domain() -> None:
  model = _with_shared_element(in_cube=True)
  back = from_tavi_json(to_tavi(model))

  def arcs(source: XbrlModel, arcrole: str) -> set[tuple[str, str]]:
    return {
      (arc.from_qname, arc.to_qname)
      for network in source.networks
      if network.kind == "definition"
      for arc in network.arcs
      if arc.arcrole == f"{DIM}/{arcrole}"
    }

  for arcrole in ("dimension-domain", "domain-member", "dimension-default"):
    assert arcs(back, arcrole) == arcs(model, arcrole), arcrole
  assert not [q for q in back.concepts if q.startswith("rpt:")]


@pytest.mark.parametrize(
  "local", ["domain-class-0", "cube-0", "domain-0", "group-0", "Report", "Own"]
)
def test_a_fact_id_does_not_repeat_a_name(local: str) -> None:
  """Section 3.3, for the names this emitter gives and for a concept's own."""
  model = _with_shared_element(in_cube=True)
  model.concepts["rpt:Own"] = Concept(
    qname="rpt:Own", namespace="http://example.com/own", name="Own"
  )
  model.facts[0].id = local
  document, gaps = to_tavi_report(model)
  report = document["xbrlModel"]
  names = [report["name"], *_object_names(report)]
  assert len(names) == len(set(names))
  assert gaps.renamed_facts == 1


@pytest.mark.parametrize("kind", ["concept", "unit", "datatype", "alias", "no-qname"])
def test_an_added_domain_class_takes_a_free_name(kind: str) -> None:
  model = _with_shared_element(in_cube=True)
  own = "rpt:domain-class-0"
  if kind == "concept":
    model.concepts[own] = Concept(
      qname=own, namespace="http://example.com/own", name="own"
    )
  elif kind == "unit":
    model.units.append(Unit(id="u-own", measure=own))
  else:
    model.concepts["us-gaap:Cash"].item_type = "domain-class-0"
    # The written name takes the report prefix, whatever the filing's own is.
    model.concepts["us-gaap:Cash"].item_type_qname = {
      "datatype": own,
      "alias": "other:domain-class-0",
      "no-qname": None,
    }[kind]
    model.concepts[
      "us-gaap:Cash"
    ].item_type_namespace = f"{TAVI_REPORT_BASE}/{model.filing.accession}"
    model.concepts["us-gaap:Cash"].base_xsd_type = "decimal"
  report = to_tavi_report(model)[0]["xbrlModel"]
  names = _object_names(report)
  assert own in names
  assert len(names) == len(set(names))
  assert "rpt:domain-class-1" in {c["name"] for c in report["domainClasses"]}


def test_a_filing_may_use_the_rs_prefix_itself() -> None:
  model = _with_shared_element(in_cube=True)
  model.concepts["rs:Own"] = Concept(
    qname="rs:Own", namespace="http://example.com/own", name="Own"
  )
  document, _ = to_tavi_report(model)
  namespaces = document["documentInfo"]["namespaces"]
  assert namespaces["rs"] == "http://example.com/own"
  assert namespaces["rs1"] == HOLON_VOCAB
  assert "rs1:domainElement" in {
    p["name"] for p in document["xbrlModel"]["propertyTypes"]
  }
  back = from_tavi_json(json.dumps(document, default=str))
  assert ("us-gaap:OtherAxis", "us-gaap:NorthAmerica") in {
    (arc.from_qname, arc.to_qname) for n in back.networks for arc in n.arcs
  }


@pytest.mark.parametrize("local", ["domain-class-sales", "domain-class-0"])
def test_a_filings_own_domain_is_read_back_whatever_its_name(local: str) -> None:
  """The reader goes by the property on the class, not by how it is named."""
  own = f"rpt:{local}"
  model = _model()
  for network in model.networks:
    for arc in network.arcs:
      if arc.from_qname == "us-gaap:SegmentDomain":
        arc.from_qname = own
      if arc.to_qname == "us-gaap:SegmentDomain":
        arc.to_qname = own
  back = from_tavi_json(to_tavi(model))
  arcs = {(a.from_qname, a.to_qname) for n in back.networks for a in n.arcs}
  assert {("us-gaap:SegmentAxis", own), (own, "us-gaap:NorthAmerica")} <= arcs
  assert back.concepts[own].is_domain_member


def test_no_class_is_named_when_no_element_is_shared() -> None:
  document, gaps = to_tavi_report(_model())
  assert document["xbrlModel"]["domainClasses"] == [{"name": "us-gaap:SegmentDomain"}]
  assert gaps.ambiguities_arising["domain-also-member"] is False


def test_missing_domain_class_ambiguity() -> None:
  def arises(model: XbrlModel) -> bool:
    _, gaps = to_tavi_report(model)
    entries = gaps.to_dict()["against_the_model"]["spec_ambiguities"]
    return {a["id"]: a["arises"] for a in entries}["missing-domain-class"]

  model = _model()
  assert arises(model) is False

  # The axis appears only on a context.
  model.networks = []
  model.concepts["us-gaap:SegmentAxis"] = Concept(
    qname="us-gaap:SegmentAxis",
    namespace=US_GAAP,
    name="SegmentAxis",
    is_dimension_item=True,
  )
  assert arises(model) is True

  # A typed axis in a cube has no dimension-domain arc either.
  model = _model()
  definition = next(n for n in model.networks if n.kind == "definition")
  definition.arcs = definition.arcs[:2]
  assert arises(model) is True


def test_member_with_facts_keeps_its_datatype() -> None:
  model = _model()
  model.concepts["us-gaap:Assets"].is_domain_member = True
  # A context names it as a member too, so its own facts are what keep it.
  model.facts[1].dims.append(
    DimQualifier(axis_qname="us-gaap:SegmentAxis", member_qname="us-gaap:Assets")
  )
  document, _ = to_tavi_report(model)
  report = document["xbrlModel"]
  concepts = {c["name"]: c for c in report["concepts"]}
  assert concepts["us-gaap:Assets"]["dataType"] == "xbrlr:monetary"
  assert all(m["name"] != "us-gaap:Assets" for m in report["members"])


def test_only_a_context_makes_a_member_outside_every_domain() -> None:
  """A holon written before #167 marks line items and headers as members."""
  model = _model()
  acme = "http://acme.example/2024"
  executives = ("FirstOfficerMember", "SecondOfficerMember")
  for name in executives:
    model.concepts[f"acme:{name}"] = Concept(
      qname=f"acme:{name}",
      namespace=acme,
      name=name,
      is_abstract=True,
      is_domain_member=True,
    )
    model.facts[1].dims.append(
      DimQualifier(axis_qname="ecd:IndividualAxis", member_qname=f"acme:{name}")
    )
  # Neither has a fact of its own, and no context names either.
  model.concepts["us-gaap:Liabilities"] = Concept(
    qname="us-gaap:Liabilities",
    namespace=US_GAAP,
    name="Liabilities",
    period_type="instant",
    is_numeric=True,
    item_type="monetaryItemType",
    is_domain_member=True,
  )
  model.concepts["us-gaap:AssetsAbstract"].is_domain_member = True

  document, _ = to_tavi_report(model)
  report = document["xbrlModel"]
  members = {m["name"]: m for m in report["members"]}
  for name in executives:
    assert members[f"acme:{name}"] == {"name": f"acme:{name}"}
  assert members.keys().isdisjoint({"us-gaap:Liabilities", "us-gaap:AssetsAbstract"})
  concepts = {c["name"]: c for c in report["concepts"]}
  assert concepts["us-gaap:Liabilities"]["dataType"] == "xbrlr:monetary"
  assert "us-gaap:AssetsAbstract" in {h["name"] for h in report["headings"]}


def test_one_hypercube_in_two_roles_is_two_cubes() -> None:
  """A filing reuses one Table element across sections with different axes.

  Keyed on the element alone, every section's axes and members were unioned
  into one cube. Cubes are per (role, hypercube); domain networks per axis.
  """
  model = _model()
  dim = "http://xbrl.org/int/dim/arcrole"
  model.networks.append(
    Network(
      role_uri="http://example.com/role/Regions",
      definition="Regions",
      kind="definition",
      arcs=[
        Arc(
          from_qname="us-gaap:CashAbstract",
          to_qname="us-gaap:SegmentTable",
          arcrole=f"{dim}/all",
        ),
        Arc(
          from_qname="us-gaap:SegmentTable",
          to_qname="us-gaap:RegionAxis",
          arcrole=f"{dim}/hypercube-dimension",
        ),
        Arc(
          from_qname="us-gaap:RegionAxis",
          to_qname="us-gaap:RegionDomain",
          arcrole=f"{dim}/dimension-domain",
        ),
        Arc(
          from_qname="us-gaap:RegionDomain",
          to_qname="us-gaap:Europe",
          arcrole=f"{dim}/domain-member",
        ),
      ],
    )
  )
  document, _ = to_tavi_report(model)
  cubes = {
    c["name"]: {d["dimension"] for d in c["cubeDimensions"]}
    for c in document["xbrlModel"]["cubes"]
  }
  assert "us-gaap:SegmentAxis" in cubes["rpt:cube-0"]
  assert "us-gaap:RegionAxis" not in cubes["rpt:cube-0"]
  assert "us-gaap:RegionAxis" in cubes["rpt:cube-1"]
  assert "us-gaap:SegmentAxis" not in cubes["rpt:cube-1"]
  groups = {g["groupURI"]: g["name"] for g in document["xbrlModel"]["groups"]}
  assert {
    "groupName": groups["http://example.com/role/Regions"],
    "forObject": "rpt:cube-1",
  } in (document["xbrlModel"]["groupContents"])


def test_traversal_follows_target_role_into_another_section() -> None:
  """xbrldt:targetRole moves the next hop to another role; members live there."""
  model = _model()
  dim = "http://xbrl.org/int/dim/arcrole"
  definition = next(n for n in model.networks if n.kind == "definition")
  dimension_domain = next(
    a for a in definition.arcs if a.arcrole == f"{dim}/dimension-domain"
  )
  dimension_domain.target_role = "http://example.com/role/SegmentMembers"
  definition.arcs = [a for a in definition.arcs if a.arcrole != f"{dim}/domain-member"]
  model.networks.append(
    Network(
      role_uri="http://example.com/role/SegmentMembers",
      kind="definition",
      arcs=[
        Arc(
          from_qname="us-gaap:SegmentDomain",
          to_qname="us-gaap:NorthAmerica",
          arcrole=f"{dim}/domain-member",
        ),
        Arc(
          from_qname="us-gaap:SegmentDomain",
          to_qname="us-gaap:Asia",
          arcrole=f"{dim}/domain-member",
        ),
      ],
    )
  )
  document, _ = to_tavi_report(model)
  network = document["xbrlModel"]["domainNetworks"][0]
  assert {r["target"] for r in network["relationships"]} == {
    "us-gaap:NorthAmerica",
    "us-gaap:Asia",
  }


def test_domain_network_is_rooted_at_the_domain_class() -> None:
  """Section 5.10.1: the domain's root must match the dimension's domainClass."""
  network = _document()["xbrlModel"]["domainNetworks"][0]
  assert network["root"] == "us-gaap:SegmentDomain"
  assert network["relationships"] == [
    {"source": "us-gaap:SegmentDomain", "target": "us-gaap:NorthAmerica"}
  ]


def test_every_fact_now_falls_inside_a_cube() -> None:
  """Section 8.5.2.5 — the open cube catches the undimensioned facts."""
  _, gaps = to_tavi_report(_model())
  assert gaps.dimensional_facts == 1
  assert gaps.facts_without_cube == 0


def test_explicit_out_path_is_honoured_exactly(tmp_path: Any) -> None:
  """`-o` with one format writes that path, as it did before --format existed."""
  from xbrlkit.cli import _write_outputs

  target = tmp_path / "custom-name.json"
  _write_outputs(_model(), target, "holon", named=True)
  assert target.exists()
  assert not (tmp_path / "custom-name.json.holon.jsonld").exists()


def test_both_formats_derive_a_shared_stem(tmp_path: Any) -> None:
  """Two documents from one parse cannot share a name, so the stem is derived."""
  from xbrlkit.cli import _write_outputs

  _write_outputs(_model(), tmp_path / "acme.holon.jsonld", "both", named=True)
  assert (tmp_path / "acme.holon.jsonld").exists()
  assert (tmp_path / "acme.tavi.json").exists()
  assert (tmp_path / "acme.tavi.gaps.json").exists()


# -- fact names and provenance (sections 8.3.1, 5.13, 11.6) -----------------------


def test_a_fact_that_came_through_arelle_is_named_by_position() -> None:
  """A parsed fact carries the parser's hash and keeps the positional name, so
  a filing's document is byte-identical to what it was before producer ids."""
  model = _model()
  for fact in model.facts:
    fact.source_hash = "d41d8cd98f00b204e9800998ecf8427e"
  document, _ = to_tavi_report(model)
  names = [f["name"] for f in document["xbrlModel"]["facts"]]
  assert names[:2] == ["rpt:f-0", "rpt:f-1"]


def test_a_producers_fact_id_is_the_facts_name() -> None:
  document, gaps = to_tavi_report(_model())
  names = [f["name"] for f in document["xbrlModel"]["facts"]]
  assert names[:2] == ["rpt:f1", "rpt:f2"]
  assert gaps.renamed_facts == 0


def test_an_id_that_is_not_a_local_name_is_cleaned_and_a_repeat_suffixed() -> None:
  model = _model()
  model.facts[0].id = "src:trial balance#assets"
  model.facts[1].id = "f3"  # the third fact's id
  document, gaps = to_tavi_report(model)
  names = [f["name"] for f in document["xbrlModel"]["facts"]]
  assert names[0] == "rpt:src-trial-balance-assets"
  assert names[1] == "rpt:f3"
  assert names[2] == "rpt:f3-2"
  assert len(set(names)) == len(names)
  assert gaps.renamed_facts == 2


def test_provenance_is_written_as_declared_properties() -> None:
  from xbrlkit.model import FactProvenance

  model = _model()
  model.facts[0].provenance = FactProvenance(
    source="src:trial-balance#assets",
    kind="trial_balance_line",
    content_hash="sha256:0f0f",
    attributed_to="https://example.com/agents/close-bot",
  )
  document, _ = to_tavi_report(model)
  xbrl_model = document["xbrlModel"]
  assert [
    p
    for p in xbrl_model["facts"][0]["properties"]
    if p["property"] not in ("rs:groups", "xbrl:factLocation")
  ] == [
    {"property": "prov:hadPrimarySource", "value": "src:trial-balance#assets"},
    {"property": "rs:sourceKind", "value": "trial_balance_line"},
    {"property": "rs:contentHash", "value": "sha256:0f0f"},
    {
      "property": "prov:wasAttributedTo",
      "value": "https://example.com/agents/close-bot",
    },
  ]
  assert all(
    p["property"] in ("rs:groups", "xbrl:factLocation")
    for p in xbrl_model["facts"][1].get("properties", [])
  )
  declared = {p["name"]: p for p in xbrl_model["propertyTypes"]}
  assert declared["prov:hadPrimarySource"]["dataType"] == "xs:anyURI"
  assert declared["rs:sourceKind"]["allowedObjects"] == ["xbrl:factObject"]
  assert all(p["definitional"] is False for p in declared.values())
  namespaces = document["documentInfo"]["namespaces"]
  assert namespaces["prov"] == "http://www.w3.org/ns/prov#"
  assert namespaces["rs"] == "https://robosystems.ai/vocab/"


def test_a_model_without_provenance_declares_nothing_for_it() -> None:
  document, _ = to_tavi_report(_model())
  declared = [t["name"] for t in document["xbrlModel"].get("propertyTypes", [])]
  assert not any(
    name.startswith("prov:") or name.startswith("rs:source") for name in declared
  )
  assert "prov" not in document["documentInfo"]["namespaces"]
  assert all(
    p["property"] in ("rs:groups", "xbrl:factLocation")
    for f in document["xbrlModel"]["facts"]
    for p in f.get("properties", [])
  )


# -- the group tree (section 12.1) ---------------------------------------------

PARENT_CHILD = "http://www.xbrl.org/2003/arcrole/parent-child"
BS_ROLE = "http://example.com/role/BalanceSheet"
BS_PAREN_ROLE = "http://example.com/role/BalanceSheetParenthetical"
NOTE_ROLE = "http://example.com/role/Leases"
TABLES_ROLE = "http://example.com/role/LeasesTables"
DETAILS_ROLE = "http://example.com/role/LeasesDetails"
DRAWER_ROLE = "http://example.com/role/Leases_1"


def _titled(role: str, definition: str, child: str) -> Network:
  return Network(
    role_uri=role,
    definition=definition,
    kind="presentation",
    arcs=[
      Arc(
        from_qname="us-gaap:AssetsAbstract",
        to_qname=child,
        arcrole=PARENT_CHILD,
        order=1.0,
        is_root=True,
      )
    ],
  )


def _family_model() -> XbrlModel:
  """A filing whose role titles spell out its sections, EDGAR style: a
  statement with a parenthetical, a note with its tables and a details
  table, and a second drawer of the note's own arcs."""
  return _model().model_copy(
    update={
      "networks": [
        _titled(
          BS_ROLE, "0000002 - Statement - Consolidated Balance Sheets", "us-gaap:Assets"
        ),
        _titled(
          BS_PAREN_ROLE,
          "0000003 - Statement - Consolidated Balance Sheets (Parenthetical)",
          "us-gaap:SharesOutstanding",
        ),
        _titled(NOTE_ROLE, "0000010 - Disclosure - Leases", "us-gaap:Cash"),
        _titled(TABLES_ROLE, "0000020 - Disclosure - Leases (Tables)", "us-gaap:Cash"),
        _titled(
          DETAILS_ROLE,
          "0000030 - Disclosure - Leases - Lease cost (Details)",
          "us-gaap:Cash",
        ),
        _titled(DRAWER_ROLE, "0000010 - Disclosure - Leases", "us-gaap:Assets"),
      ]
    }
  )


def _tree(document: dict[str, Any]) -> dict[str, Any]:
  return document["xbrlModel"]["groupTree"]


def test_group_tree_places_each_section_under_its_family() -> None:
  """Section 12.1: one tree per model, rooted at xbrl:rootSource, each
  statement over its parenthetical and each note over its tables and
  details, in EDGAR order; a second drawer of a section sits under it."""
  document, _ = to_tavi_report(_family_model())
  groups = {g["groupURI"]: g["name"] for g in document["xbrlModel"]["groups"]}
  tree = _tree(document)
  assert tree["name"] == "rpt:ReportGroupTree"
  assert tree["relationships"] == [
    {"source": ROOT_SOURCE, "target": groups[BS_ROLE], "order": 1.0},
    {"source": ROOT_SOURCE, "target": groups[NOTE_ROLE], "order": 2.0},
    {"source": groups[BS_ROLE], "target": groups[BS_PAREN_ROLE], "order": 1.0},
    {"source": groups[NOTE_ROLE], "target": groups[TABLES_ROLE], "order": 1.0},
    {"source": groups[NOTE_ROLE], "target": groups[DETAILS_ROLE], "order": 2.0},
    {"source": groups[NOTE_ROLE], "target": groups[DRAWER_ROLE], "order": 3.0},
  ]
  # Every target is a group (section 12.1.2); every group with a
  # presentation tree is placed exactly once.
  targets = [r["target"] for r in tree["relationships"]]
  assert sorted(targets) == sorted(groups.values())
  assert len(targets) == len(set(targets))


def test_a_role_without_a_title_is_still_a_section_in_order() -> None:
  """A filing with no EDGAR titles still has an order worth stating: each
  presented role is a top-level section. A role that carries only a cube is
  scaffolding and takes no place."""
  document = _document()
  groups = {g["groupURI"]: g["name"] for g in document["xbrlModel"]["groups"]}
  assert _tree(document)["relationships"] == [
    {
      "source": ROOT_SOURCE,
      "target": groups["http://example.com/role/BalanceSheet"],
      "order": 1.0,
    }
  ]


def test_a_model_with_no_sections_omits_the_tree() -> None:
  """Section 14.1.5: a model that needs no prescribed ordering omits it."""
  document, _ = to_tavi_report(_model().model_copy(update={"networks": []}))
  assert "groupTree" not in document["xbrlModel"]


def test_the_tree_is_a_fixed_point_through_the_reader() -> None:
  """The reader has no slot for the tree and says so; it reads the sections
  back from the role titles, which for an EDGAR filing is the same tree, so
  writing the model it read gives the tree back unchanged."""
  text = to_tavi(_family_model())
  got, gaps = from_tavi_report(text)
  assert "the group tree (sections are re-read from the role titles)" in gaps.missing
  again, _ = to_tavi_report(got)
  assert _tree(again) == _tree(json.loads(text))
  # A document without a tree loses nothing on that count.
  _, plain = from_tavi_report(to_tavi(_model().model_copy(update={"networks": []})))
  assert "group tree" not in " ".join(plain.missing)
  assert from_tavi_json(text).networks
