"""Roll reports up to a framework: derive the subtotals a report does not state.

A framework is a tree of elements at the level reports compare: the totals of
a statement and the groups beneath them. Each report is a holon drafted
against the taxonomy the framework is built over. A line of a report reaches
an element one of three ways:

- it is tagged with the element, under the framework's prefix or, where the
  taxonomy has the same element, the taxonomy's: the report has stated it;
- it is tagged with a taxonomy concept the framework's bridge places in an
  element: it is a part of that element;
- it is a concept of the reporter's own that the report's own calculations
  place under an element: it is a part of that element.

An element's value is the one the report states. Where it states none, the
value is the sum of its parts and of the elements beneath it, and is marked
derived. Where a line that may belong to an element is not placed in it, the
element is left blank. Where a report states a total and also places lines in
it, the two are compared and a difference is reported. No number is changed.

  python roll_up.py --framework frameworks/rs-acfr a.holon.jsonld b.holon.jsonld
  python roll_up.py --framework frameworks/rs-acfr --write --out-dir out *.holon.jsonld

``--framework`` is a framework folder that holds a ``roll-up/v1.json``: the
packages to read and how the taxonomy states a column. ``--write`` saves each
report again with its derived subtotals added as facts, each marked
``derived``, in every column the report states. Needs xbrlkit and nothing else.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from xbrlkit.deserialize import from_holon_json
from xbrlkit.model import (
  Arc,
  Concept,
  FactProvenance,
  Label,
  Network,
  XbrlFact,
  XbrlModel,
)
from xbrlkit.serialize import to_holon

RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
LABEL_ROLE = "http://www.xbrl.org/2003/role/label"
PARENT_CHILD = "http://www.xbrl.org/2003/arcrole/parent-child"
SUMMATION = "http://www.xbrl.org/2003/arcrole/summation-item"


def _local(qname: str | None) -> str:
  return (qname or "").split(":", 1)[-1]


def _same_namespace(left: str | None, right: str) -> bool:
  return (left or "").rstrip("/#") == right.rstrip("/#")


@dataclass
class Framework:
  """A framework's packages and its roll-up settings, read as checked in."""

  config: dict[str, Any]
  elements: dict[str, dict[str, Any]]  # concept elements by local name
  order: list[str]  # statement order, then the elements no statement places
  depth: dict[str, int]
  children: dict[str, list[str]]  # the roll-up tree
  parent: dict[str, str]
  identities: dict[str, list[tuple[str, float]]]  # a total reached a second way
  part_of: dict[str, str]  # taxonomy concept -> the element it is a part of
  left_out: frozenset[str]  # taxonomy concepts the tree leaves out on purpose

  def label(self, name: str) -> str:
    return self.elements[name][RDFS_LABEL][0]["@value"]

  def cited(self, name: str) -> str:
    """An element as a report cites it: under the taxonomy's prefix where the
    taxonomy has it."""
    shared = name in self.config.get("source_named", [])
    return f"{self.config['source_prefix' if shared else 'prefix']}:{name}"

  def namespace_of(self, name: str) -> str:
    shared = name in self.config.get("source_named", [])
    return self.config["source_namespace" if shared else "namespace"]


def load_framework(root: Path) -> Framework:
  config = json.loads((root / "roll-up" / "v1.json").read_text(encoding="utf-8"))

  def graph(key: str) -> list[dict[str, Any]]:
    return json.loads((root / config[key]).read_text(encoding="utf-8"))["@graph"]

  elements = {
    _local(node["@id"]): node
    for node in graph("elements")
    if node.get("elementType") == "concept"
  }
  children: dict[str, list[str]] = defaultdict(list)
  parent: dict[str, str] = {}
  identities: dict[str, list[tuple[str, float]]] = {}
  for arc in graph("calculations"):
    if arc.get("@type") != "rs:Association":
      continue
    total, term = _local(arc["from"]["@id"]), _local(arc["to"]["@id"])
    if arc["role"] in config["tree_roles"]:
      children[total].append(term)
      parent[term] = total
    else:
      identities.setdefault(total, []).append((term, arc["weight"]))
  order: list[str] = []
  depth: dict[str, int] = {}
  for arc in graph("presentation"):
    if (
      arc.get("@type") == "rs:Association" and arc["role"] in config["statement_roles"]
    ):
      name = _local(arc["to"]["@id"])
      order.append(name)
      depth[name] = depth.get(_local(arc["from"]["@id"]), -1) + 1
  for name in elements:
    if name not in depth:
      order.append(name)
      depth[name] = 0
  part_of = {
    _local(node["@id"]): _local(node["skos:broadMatch"][0]["@id"])
    for node in graph("bridge")
  }
  return Framework(
    config=config,
    elements=elements,
    order=order,
    depth=depth,
    children=dict(children),
    parent=parent,
    identities=identities,
    part_of=part_of,
    left_out=frozenset(config.get("left_out", [])),
  )


@dataclass
class RollUp:
  """One report, one column."""

  value: dict[str, float] = field(default_factory=dict)
  derived: set[str] = field(default_factory=set)
  # element -> the stated value less what is placed in it
  differences: dict[str, float] = field(default_factory=dict)
  # element -> what the lines placed in it add to, and what they are
  placed_in: dict[str, tuple[float, list[str]]] = field(default_factory=dict)
  unmapped: list[str] = field(default_factory=list)  # lines no element holds
  coarse: list[str] = field(default_factory=list)  # own lines placed at a total
  # elements left blank because lines that may belong to them are not placed
  withheld: list[str] = field(default_factory=list)
  left_out: list[str] = field(default_factory=list)  # left out on purpose
  other_axes: int = 0  # facts on an axis the roll-up does not read
  decimals: int = 0
  unit_id: str | None = None
  # element -> the concept that stated it, and element -> (line, sign) placed in it
  stated_by: dict[str, str] = field(default_factory=dict)
  terms: dict[str, list[tuple[str, float]]] = field(default_factory=dict)
  # elements with a part stated on a typed axis: several values of one concept,
  # which a calculation cannot name one by one
  typed_parts: set[str] = field(default_factory=set)


class Report:
  """A holon's facts for the report date, with the report's own calculations."""

  def __init__(self, model: XbrlModel, framework: Framework):
    self.model = model
    self.framework = framework
    config = framework.config
    self.column_axis: str = config["column_axis"]
    self.columns_by_key: dict[str, str] = config["columns"]
    self.fixed_axes: dict[str, str] = config.get("fixed_axes", {})
    self.part_axes: set[str] = set(config.get("part_axes", []))
    self.member_elements: dict[str, dict[str, str]] = config.get("member_elements", {})
    self.date = model.filing.report_date or max(
      period.end for period in model.periods if period.end
    )
    spans = [
      p for p in model.periods if p.period_type == "duration" and p.end == self.date
    ]
    # the fiscal period: the longest one that ends on the report date
    fiscal = min(spans, key=lambda p: p.start or self.date, default=None)
    self.duration_id = fiscal.id if fiscal else None
    self.instant_id = next(
      (
        p.id for p in model.periods if p.period_type == "instant" and p.end == self.date
      ),
      None,
    )
    self.period_ids = {self.duration_id, self.instant_id} - {None}
    # derived subtotals that with_derived did not write, as (column, element)
    self.not_written: list[tuple[str, str]] = []
    # the report's own calculations: child -> [(parent, weight)]
    self.parents: dict[str, list[tuple[str, float]]] = defaultdict(list)
    self.kids: dict[str, list[str]] = defaultdict(list)
    for network in model.networks:
      if network.kind != "calculation":
        continue
      for arc in network.arcs:
        self.parents[arc.to_qname].append((arc.from_qname, arc.weight or 1.0))
        self.kids[arc.from_qname].append(arc.to_qname)

  def columns(self) -> list[str]:
    stated = {
      _local(dim.member_qname)
      for fact in self.model.facts
      for dim in fact.dims
      if _local(dim.axis_qname) == self.column_axis
    }
    return [key for key, member in self.columns_by_key.items() if member in stated]

  def _home(self, qname: str) -> tuple[str, bool, bool]:
    """(local name, in the framework's namespace, in the taxonomy's)."""
    concept = self.model.concepts.get(qname)
    if concept is None:
      return _local(qname), False, False
    config = self.framework.config
    return (
      concept.name,
      _same_namespace(concept.namespace, config["namespace"]),
      _same_namespace(concept.namespace, config["source_namespace"]),
    )

  def direct(self, qname: str) -> tuple[str, bool] | None:
    """(element, the line is the element) from the concept's own name."""
    name, ours, theirs = self._home(qname)
    if (ours or theirs) and name in self.framework.elements:
      return name, True
    if theirs and name in self.framework.part_of:
      return self.framework.part_of[name], False
    return None

  def placed(self, qname: str) -> tuple[str, float] | None:
    """The element a line is a part of, and the sign it adds with: from the
    bridge, or from the nearest total the report's own calculations put it
    under. Of several totals, the lowest in the tree."""
    direct = self.direct(qname)
    if direct:
      return direct[0], 1.0
    found: list[tuple[str, float]] = []
    seen: set[str] = set()
    frontier = [(qname, 1.0)]
    while frontier:
      node, sign = frontier.pop()
      for total, weight in self.parents.get(node, []):
        if total in seen:
          continue
        seen.add(total)
        above = self.direct(total)
        if above:
          found.append((above[0], sign * weight))
        else:
          frontier.append((total, sign * weight))
    if not found:
      return None
    return max(found, key=lambda item: self.framework.depth.get(item[0], 0))

  def roll_up(self, column: str) -> RollUp:
    framework, result = self.framework, RollUp()
    member = self.columns_by_key[column]
    lines: dict[str, float] = {}  # concept -> value, for plain lines
    stated: dict[str, float] = {}
    parts: dict[str, float] = defaultdict(float)
    terms: dict[str, list[tuple[str, float]]] = defaultdict(list)
    decimals: list[int] = []
    loose_periods: set[str] = set()  # statements with a line no element holds
    coarse_at: set[str] = set()  # totals an own line was placed at directly

    def unmapped(qname: str) -> None:
      result.unmapped.append(qname)
      concept = self.model.concepts.get(qname)
      if concept is not None and concept.period_type:
        loose_periods.add(concept.period_type)

    def add_part(element: str, qname: str, sign: float, value: float) -> None:
      parts[element] += sign * value
      terms[element].append((qname, sign))

    for fact in self.model.facts:
      if fact.period_id not in self.period_ids or fact.numeric_value is None:
        continue
      dims = {_local(d.axis_qname): d for d in fact.dims}
      entity = dims.pop(self.column_axis, None)
      if entity is None or _local(entity.member_qname) != member:
        continue
      if any(
        axis in dims and _local(dims[axis].member_qname) != fixed
        for axis, fixed in self.fixed_axes.items()
      ):
        continue
      for axis in self.fixed_axes:
        dims.pop(axis, None)
      is_part = any(dims.pop(axis, None) is not None for axis in list(self.part_axes))
      named: str | None = None
      for axis, members in self.member_elements.items():
        on_axis = dims.pop(axis, None)
        if on_axis is not None:
          named = members.get(_local(on_axis.member_qname), "")
      if dims:
        result.other_axes += 1
        continue
      result.unit_id = result.unit_id or fact.unit_id
      if fact.decimals and fact.decimals.lstrip("-").isdigit():
        decimals.append(int(fact.decimals))
      if named is not None:
        if named:
          # stated by a member, not by a concept of its own: there is no
          # concept to name as a term
          stated[named] = fact.numeric_value
        continue
      name, _ours, theirs = self._home(fact.concept_qname)
      if theirs and name in framework.left_out:
        result.left_out.append(fact.concept_qname)
        continue
      if is_part:
        # a reporter's own line on the taxonomy's custom-line concept
        place = self.placed(fact.concept_qname)
        if place:
          add_part(place[0], fact.concept_qname, place[1], fact.numeric_value)
          result.typed_parts.add(place[0])
        else:
          unmapped(fact.concept_qname)
        continue
      lines[fact.concept_qname] = fact.numeric_value
    result.decimals = min(decimals, default=0)

    covered: set[str] = set()

    def cover(qname: str) -> None:
      for kid in self.kids.get(qname, []):
        if kid not in covered:
          covered.add(kid)
          cover(kid)

    def printed_beneath(qname: str) -> list[str]:
      return [kid for kid in self.kids.get(qname, []) if kid in lines]

    # A line that is not an element but totals other printed lines is one of
    # two things. If every line beneath it finds an element, it is skipped and
    # they are counted, which keeps the detail. If not, it is counted and they
    # are not, so nothing is counted twice.
    for qname in lines:
      direct = self.direct(qname)
      if direct and direct[1]:
        continue
      beneath = printed_beneath(qname)
      if beneath and not all(self.placed(kid) for kid in beneath):
        cover(qname)
    for qname, amount in lines.items():
      direct = self.direct(qname)
      if direct and direct[1]:
        stated[direct[0]] = amount
        result.stated_by[direct[0]] = qname
        continue
      if qname in covered:
        continue
      beneath = printed_beneath(qname)
      if beneath and all(self.placed(kid) for kid in beneath):
        continue
      place = self.placed(qname)
      if place is None:
        unmapped(qname)
        continue
      element, sign = place
      add_part(element, qname, sign, amount)
      if direct is None and framework.children.get(element):
        result.coarse.append(f"{qname} -> {element}")
        coarse_at.add(element)

    # A page that rounds each cell on its own misses a total by up to half a
    # unit for each line added, so the allowance grows with the lines.
    unit = 10 ** (-result.decimals)
    shown: dict[str, float | None] = {}
    adds: dict[str, float | None] = {}

    def uncertain(element: str) -> bool:
      """Whether a line that may belong to this element is not placed in it:
      a line of its statement that no element holds, or an own line placed at
      a total above it. Its parts are then not known to be all of it."""
      if framework.elements[element]["periodType"] in loose_periods:
        return True
      above = framework.parent.get(element)
      while above:
        if above in coarse_at:
          return True
        above = framework.parent.get(above)
      return False

    def amount_of(element: str) -> float | None:
      """What the element adds to the total above it: its stated value, else
      the sum of what the report places in and beneath it."""
      if element in adds:
        return adds[element]
      kids = framework.children.get(element, [])
      known = [(kid, v) for kid in kids if (v := amount_of(kid)) is not None]
      has_below = bool(terms.get(element)) or bool(known)
      total = parts.get(element, 0.0) + sum(v for _, v in known)
      count = len(terms.get(element, [])) + len(known)
      if element in stated:
        adds[element] = shown[element] = stated[element]
        if (
          has_below
          and not uncertain(element)
          and abs(stated[element] - total) > unit * max(2.5, 0.5 * (count + 1))
        ):
          result.differences[element] = stated[element] - total
          result.placed_in[element] = (
            total,
            sorted({q for q, _ in terms.get(element, [])})
            + [framework.label(kid) for kid, _ in known],
          )
      elif has_below:
        adds[element] = total
        if uncertain(element):
          shown[element] = None
          result.withheld.append(element)
        else:
          shown[element] = total
          result.derived.add(element)
      else:
        adds[element] = shown[element] = None
      return adds[element]

    for element in framework.order:
      amount_of(element)
    # a total the tree did not reach, reached a second way
    for total, identity in framework.identities.items():
      if shown.get(total) is not None or total in result.withheld:
        continue
      have = [(shown.get(term), weight) for term, weight in identity]
      plus = [v for v, w in have if v is not None and w > 0]
      minus = [v for v, w in have if v is not None and w < 0]
      mixed = any(w < 0 for _, w in identity)
      if plus and (minus or not mixed):
        shown[total] = sum(plus) - sum(minus)
        result.derived.add(total)
    result.value = {name: v for name, v in shown.items() if v is not None}
    result.terms = {
      name: rows for name, rows in terms.items() if name in result.derived
    }
    result.unmapped = sorted(set(result.unmapped))
    result.coarse = sorted(set(result.coarse))
    result.left_out = sorted(set(result.left_out))
    return result

  def with_derived(self) -> tuple[XbrlModel, int]:
    """The report again, with every derived subtotal added as a fact of its
    element, marked derived, in each column the report states, and with the
    terms each one was added up from, so the report still foots."""
    model = self.model.model_copy(deep=True)
    framework, config = self.framework, self.framework.config
    wanted = {self.column_axis, *self.fixed_axes}
    template = next(
      (
        fact
        for fact in model.facts
        if wanted <= {_local(d.axis_qname) for d in fact.dims}
      ),
      None,
    )
    if template is None:
      return model, 0
    results = {column: self.roll_up(column) for column in self.columns()}
    derived = [
      name
      for name in framework.order
      if any(name in result.derived for result in results.values())
    ]
    if not derived:
      return model, 0
    # where an element's value is read: the concept that stated it in some
    # column, and the element's own concept where it is derived
    holders: dict[str, set[str]] = defaultdict(set)
    for result in results.values():
      for name, qname in result.stated_by.items():
        holders[name].add(qname)
      for name in result.derived:
        holders[name].add(framework.cited(name))

    # A concept the report's own sums already use as a term is stated in one
    # column and would be derived in another. Its lines are terms of the same
    # sum, so a derived value there would be counted twice: it is not written.
    own_terms = {
      arc.to_qname
      for network in self.model.networks
      if network.kind == "calculation"
      for arc in network.arcs
    }
    self.not_written = []
    count = 0
    for column, result in results.items():
      for element in derived:
        if element not in result.derived:
          continue
        if framework.cited(element) in own_terms:
          self.not_written.append((column, element))
          continue
        node = framework.elements[element]
        instant = node["periodType"] == "instant"
        period_id = self.instant_id if instant else self.duration_id
        if period_id is None:
          continue
        qname = framework.cited(element)
        if qname not in model.concepts:
          label = framework.label(element)
          model.concepts[qname] = Concept(
            qname=qname,
            namespace=framework.namespace_of(element),
            name=element,
            period_type=node["periodType"],
            balance=node.get("balance"),
            is_numeric=True,
            item_type="monetaryItemType",
            nillable=True,
            pref_label=label,
            labels=[Label(value=label, role=LABEL_ROLE, language="en")],
          )
        dims = []
        for dim in template.dims:
          axis = _local(dim.axis_qname)
          if axis == self.column_axis:
            prefix = (dim.member_qname or ":").split(":", 1)[0]
            dims.append(
              dim.model_copy(
                update={"member_qname": f"{prefix}:{self.columns_by_key[column]}"}
              )
            )
          elif axis in self.fixed_axes:
            dims.append(dim.model_copy())
        amount = round(result.value[element], max(result.decimals, 0) + 2)
        text = f"{amount:.2f}".rstrip("0").rstrip(".")
        key = f"{model.filing.accession}|{qname}|{period_id}|{column}"
        model.facts.append(
          XbrlFact(
            id="f-" + hashlib.sha256(key.encode()).hexdigest()[:24],
            concept_qname=qname,
            period_id=period_id,
            unit_id=result.unit_id or template.unit_id,
            entity_cik=template.entity_cik,
            entity_scheme=template.entity_scheme,
            entity_identifier=template.entity_identifier,
            dims=dims,
            value_str=text,
            numeric_value=float(text),
            decimals=str(result.decimals),
            value_kind="numeric",
            provenance=FactProvenance(
              source=config["derived_role"],
              kind="derived",
              attributed_to=f"{config['framework']} roll-up",
            ),
          )
        )
        count += 1

    # A derived element now has a value, so whatever names its terms has to
    # name all of them. The report's own rows that placed a line under it name
    # only that line: they are replaced by one calculation that names every
    # term the value was added up from.
    derived_qnames = {framework.cited(name) for name in derived} | {
      f"{config['prefix']}:{name}" for name in derived
    }
    for network in model.networks:
      if network.kind == "calculation":
        network.arcs = [a for a in network.arcs if a.from_qname not in derived_qnames]
    model.networks = [n for n in model.networks if n.kind != "calculation" or n.arcs]
    arcs: list[Arc] = []
    # Two kinds of derived value get no calculation, because one could not
    # name every term: a value with parts on a typed axis, and the total above
    # a value that was not written in some column.
    unnamed = {name for result in results.values() for name in result.typed_parts}
    unnamed |= {
      framework.parent[element]
      for _, element in self.not_written
      if element in framework.parent
    }
    for element in derived:
      if element in unnamed:
        continue
      total = framework.cited(element)
      rows: dict[str, float] = {}
      for result in results.values():
        if element in result.derived:
          for qname, sign in result.terms.get(element, []):
            rows[qname] = sign
      below = framework.children.get(element) or [
        term for term, _ in framework.identities.get(element, [])
      ]
      weights = dict(framework.identities.get(element, []))
      for kid in below:
        for holder in sorted(holders.get(kid, ())):
          rows[holder] = weights.get(kid, 1.0)
      rows.pop(total, None)
      for order, (term, sign) in enumerate(rows.items(), start=1):
        arcs.append(
          Arc(
            from_qname=total,
            to_qname=term,
            arcrole=SUMMATION,
            order=float(order),
            weight=sign,
            is_root=True,
          )
        )
    head = f"{config['prefix']}:DerivedSubtotalsAbstract"
    title = "Subtotals derived from the report's lines"
    model.concepts[head] = Concept(
      qname=head,
      namespace=config["namespace"],
      name="DerivedSubtotalsAbstract",
      period_type="duration",
      is_abstract=True,
      item_type="stringItemType",
      nillable=True,
      pref_label=f"{title} [Abstract]",
      labels=[Label(value=f"{title} [Abstract]", role=LABEL_ROLE, language="en")],
    )
    definition = f"{config['framework']}: subtotals derived from the report's lines"
    model.networks.append(
      Network(
        role_uri=config["derived_role"],
        definition=definition,
        kind="presentation",
        arcs=[
          Arc(
            from_qname=head,
            to_qname=framework.cited(name),
            arcrole=PARENT_CHILD,
            order=float(n),
            is_root=True,
          )
          for n, name in enumerate(derived, start=1)
        ],
      )
    )
    model.networks.append(
      Network(
        role_uri=config["derived_role"],
        definition=definition,
        kind="calculation",
        arcs=arcs,
      )
    )
    spaces = model.filing.taxonomy_namespaces
    if not any(_same_namespace(space, config["namespace"]) for space in spaces):
      spaces.append(config["namespace"])
    return model, count


def table(
  framework: Framework, names: list[str], results: list[RollUp], scale: float
) -> str:
  """One row per element, one column per report. ``*`` marks a derived value."""
  rows = [
    "| Element | " + " | ".join(names) + " |",
    "|---|" + "---:|" * len(names),
  ]
  for element in framework.order:
    if not any(element in result.value for result in results):
      continue
    cells = []
    for result in results:
      if element not in result.value:
        cells.append("")
        continue
      mark = "*" if element in result.derived else ""
      cells.append(f"{result.value[element] / scale:,.0f}{mark}")
    indent = "&nbsp;&nbsp;" * framework.depth[element]
    rows.append(f"| {indent}{framework.label(element)} | " + " | ".join(cells) + " |")
  return "\n".join(rows)


def notes_for(
  framework: Framework, name: str, result: RollUp, scale: float
) -> list[str]:
  notes = [
    f"{name}: {len(result.value)} of {len(framework.order)} elements have a value, "
    f"{len(result.derived)} derived."
  ]
  for element, gap in result.differences.items():
    total, lines = result.placed_in[element]
    more = ", ..." if len(lines) > 8 else ""
    notes.append(
      f"  stated {framework.label(element)!r} is "
      f"{result.value[element] / scale:,.1f}; what is placed in it adds to "
      f"{total / scale:,.1f}, a difference of {gap / scale:,.1f} "
      f"({', '.join(lines[:8])}{more})"
    )
  if result.unmapped:
    notes.append("  no element holds: " + ", ".join(result.unmapped))
  if result.coarse:
    notes.append("  placed at a total, not a group: " + ", ".join(result.coarse))
  if result.withheld:
    notes.append(
      "  left blank, because lines that may belong to them are not placed: "
      + ", ".join(framework.label(element) for element in result.withheld)
    )
  if result.left_out:
    notes.append(
      "  left out on purpose (gross, allowance or a total across sections): "
      + ", ".join(result.left_out)
    )
  if result.other_axes:
    notes.append(
      f"  {result.other_axes} values on other axes were not read "
      "(a breakdown the roll-up does not use, such as by function)"
    )
  return notes


def main() -> None:
  parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
  parser.add_argument("holons", nargs="+", type=Path)
  parser.add_argument(
    "--framework", type=Path, required=True, help="a framework folder with roll-up/"
  )
  parser.add_argument("--column", default=None, help="default: the framework's first")
  parser.add_argument("--scale", type=float, default=1e6, help="divide by (1e6)")
  parser.add_argument("--write", action="store_true", help="save with derived facts")
  parser.add_argument("--out-dir", type=Path, default=None)
  args = parser.parse_args()

  framework = load_framework(args.framework)
  columns = list(framework.config["columns"])
  column = args.column or columns[0]
  if column not in columns:
    parser.error(f"--column is one of {', '.join(columns)}")
  names: list[str] = []
  results: list[RollUp] = []
  notes: list[str] = []
  for path in args.holons:
    model = from_holon_json(path.read_text(encoding="utf-8"))
    report = Report(model, framework)
    name = model.entity.name or model.filing.accession or path.stem
    if column not in report.columns():
      notes.append(f"{name}: no {column} column")
      continue
    result = report.roll_up(column)
    names.append(name)
    results.append(result)
    notes += notes_for(framework, name, result, args.scale)
    if args.write:
      out_dir = args.out_dir or path.parent
      out_dir.mkdir(parents=True, exist_ok=True)
      updated, count = report.with_derived()
      stem = path.name.removesuffix(".holon.jsonld")
      target = out_dir / f"{stem}.{framework.config['framework']}.holon.jsonld"
      target.write_text(to_holon(updated), encoding="utf-8")
      notes.append(f"  wrote {target} with {count} derived facts")
      if report.not_written:
        notes.append(
          "  not written, because the report states them in another column "
          "and its own sums use them: "
          + ", ".join(
            f"{framework.label(element)} ({where})"
            for where, element in report.not_written
          )
        )
  print(
    f"{framework.config['framework']}, {column} column, divided by {args.scale:,.0f}. "
    "`*` = derived from the report's lines; blank = not available.\n"
  )
  print(table(framework, names, results, args.scale))
  print()
  print("\n".join(notes))


if __name__ == "__main__":
  main()
