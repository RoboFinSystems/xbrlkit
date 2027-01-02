"""A report built up a table at a time: the rows kept, the model rebuilt.

``build_report`` takes a whole report in one call. A report read out of a long
document does not arrive that way: it is read a page at a time, checked, and
corrected. A :class:`ReportDraft` holds what has been read so far as rows and
builds the model from them whenever it is asked, so there is one builder and a
draft is never more than the rows it was given. It can be saved and resumed.

Two things make a long statement practical. A :class:`Table` states what a
page shares once (the date, the unit, the scale, the source) and then gives
its columns and rows as the page prints them, so a cell is its row and its
column and nothing is repeated. And a draft may hold a taxonomy: a section
then adopts one of its roles, with the axes and line order the taxonomy
declares, and a concept the rows cite is the taxonomy's own.
"""

from __future__ import annotations

import json
import math
from datetime import date
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, Field

from .author import (
  PARENT_CHILD_ARCROLE,
  AuthoringError,
  ConceptRow,
  EntityRow,
  FactRow,
  LineRow,
  ReportRows,
  SectionRow,
  SumRow,
  _concepts,
  _fact,
  build_report,
  sum_arcs,
  sum_role,
)
from .check import CheckResult, check_report
from .locate import Box, fragment
from .information_block import (
  DIM_ALL,
  DIM_DOMAIN_MEMBER,
  InformationBlock,
  fact_membership,
  plan_blocks,
)
from .model import Arc, Concept, Network, XbrlModel

DRAFT_KIND = "xbrlkit-report-draft"
DRAFT_VERSION = 1


class DraftError(ValueError):
  """A change the draft cannot take. ``problems`` says why, one per cause."""

  def __init__(self, problems: list[str]) -> None:
    self.problems = problems
    shown = "; ".join(problems[:5])
    more = f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""
    super().__init__(f"{shown}{more}")


class DraftHeader(BaseModel):
  """What the report is, said once."""

  report_id: str
  entity: EntityRow
  period_end: date | None = None
  form: str | None = None
  reporting_style: str = "authored-package"
  attributed_to: str | None = None
  namespaces: dict[str, str] = Field(default_factory=dict)
  # Whether the check adds members up as well as footing each column: every
  # axis, or the axes named.
  sum_members: bool | list[str] = False


class Column(BaseModel):
  """One column of a table: what every cell in it shares."""

  concept: str | None = None
  end: date | None = None
  start: date | None = None
  dims: dict[str, str] = Field(default_factory=dict)
  typed_dims: dict[str, str] = Field(default_factory=dict)


class Row(BaseModel):
  """One printed line: its values in column order, ``None`` where the page
  shows a dash or nothing."""

  concept: str | None = None
  label: str | None = None
  values: list[float | str | None]
  dims: dict[str, str] = Field(default_factory=dict)
  typed_dims: dict[str, str] = Field(default_factory=dict)


class Table(BaseModel):
  """A page or a table as printed.

  A cell's concept is its row's, or its column's when the rows are a breakdown
  (a function, a fund) and the columns are the concepts. ``scale`` is what the
  page's numbers are multiplied by (``1000`` for "in thousands"); ``decimals``
  is the precision of the result and follows from the scale when left out.
  """

  end: date | None = None
  start: date | None = None
  unit: str | None = "USD"
  decimals: int | None = None
  scale: float = 1
  source: str | None = None
  # The page of the source document the table is printed on, from 1: the
  # document's own page count, not the number printed on the page.
  page: int | None = Field(default=None, ge=1)
  dims: dict[str, str] = Field(default_factory=dict)
  typed_dims: dict[str, str] = Field(default_factory=dict)
  columns: list[Column]
  rows: list[Row]


class RoleSection(BaseModel):
  """A section that adopts one role of the draft's taxonomy. ``lines`` are
  the reporter's own lines, each under a line of the role; ``sums`` are the
  totals to check, which a taxonomy without a calculation linkbase leaves out."""

  role: str
  lines: list[LineRow] = Field(default_factory=list)
  sums: list[SumRow] = Field(default_factory=list)


Key = tuple[Any, ...]


def _key(row: FactRow) -> Key:
  return (
    row.concept,
    row.start,
    row.end,
    row.unit,
    tuple(sorted(row.dims.items())),
    tuple(sorted(row.typed_dims.items())),
  )


def _merge(what: str, *layers: dict[str, str]) -> tuple[dict[str, str], str | None]:
  out: dict[str, str] = {}
  for layer in layers:
    for axis, value in layer.items():
      if axis in out and out[axis] != value:
        return out, f"{what} {axis!r} is given as {out[axis]!r} and as {value!r}"
      out[axis] = value
  return out, None


class ReportDraft:
  """The rows of a report in progress, and the model they make."""

  def __init__(
    self,
    header: DraftHeader,
    taxonomy: XbrlModel | None = None,
    taxonomy_source: str | None = None,
  ) -> None:
    self.header = header
    self.taxonomy = taxonomy
    self.taxonomy_source = taxonomy_source
    self.concepts: dict[str, ConceptRow] = {}
    self.sections: list[SectionRow] = []
    self.roles: list[RoleSection] = []
    self.facts: dict[Key, tuple[int, FactRow]] = {}
    self.batches = 0
    self._blocks: dict[str, InformationBlock] | None = None

  # -- the taxonomy -----------------------------------------------------------

  @property
  def known(self) -> dict[str, Concept]:
    return self.taxonomy.concepts if self.taxonomy is not None else {}

  def _taxonomy_blocks(self) -> dict[str, InformationBlock]:
    if self._blocks is None:
      model = self.taxonomy
      self._blocks = (
        {b.role_uri: b for b in plan_blocks(model)} if model is not None else {}
      )
    return self._blocks

  def find_role(self, role: str) -> InformationBlock:
    """The taxonomy role named by its URI, its id, or a part of its name
    that only one role has."""
    blocks = self._taxonomy_blocks()
    if not blocks:
      raise DraftError(["the draft has no taxonomy to take a role from"])
    if role in blocks:
      return blocks[role]
    by_id = [b for b in blocks.values() if b.id == role]
    if len(by_id) == 1:
      return by_id[0]
    wanted = role.lower()
    hits = [
      b for b in blocks.values() if wanted in f"{b.definition or ''} {b.name}".lower()
    ]
    if len(hits) == 1:
      return hits[0]
    if not hits:
      raise DraftError([f"the taxonomy has no role {role!r}"])
    names = ", ".join(b.id for b in hits[:8])
    raise DraftError([f"{role!r} matches {len(hits)} roles: {names}"])

  # -- changes ----------------------------------------------------------------

  def declare(self, concepts: list[ConceptRow]) -> None:
    """Concepts of the reporter's own. One the taxonomy has is refused: its
    definition is the taxonomy's."""
    problems = [
      f"{c.qname!r} is the taxonomy's concept; cite it without declaring it"
      for c in concepts
      if c.qname in self.known
    ]
    if problems:
      raise DraftError(problems)
    for concept in concepts:
      self.concepts[concept.qname] = concept

  def add_section(self, section: SectionRow) -> None:
    """A section given line by line. A second one of the same name replaces
    the first."""
    self._require(
      [line.concept for line in section.lines]
      + [q for s in section.sums for q in (s.total, s.term)]
      + ([section.head] if section.head else [])
    )
    self.sections = [s for s in self.sections if s.name != section.name]
    self.sections.append(section)

  def adopt(self, section: RoleSection) -> InformationBlock:
    """A section taken from the taxonomy. Adopting a role again replaces what
    was adopted before."""
    block = self.find_role(section.role)
    placed = block.concepts | {line.concept for line in section.lines}
    problems = [
      f"{line.concept!r} needs a `parent` that is a line of {block.id}"
      for line in section.lines
      if line.parent not in placed
    ]
    if problems:
      raise DraftError(problems)
    self._require(
      [line.concept for line in section.lines]
      + [q for s in section.sums for q in (s.total, s.term)]
    )
    resolved = section.model_copy(update={"role": block.role_uri})
    self.roles = [r for r in self.roles if r.role != block.role_uri]
    self.roles.append(resolved)
    return block

  def add_table(
    self, table: Table, boxes: dict[tuple[int, int], Box] | None = None
  ) -> dict[str, Any]:
    """Every cell of ``table`` as a fact, or none of them: a table with a
    cell that cannot be placed changes nothing. A cell at a coordinate the
    draft already holds replaces it, which is how a misread value is fixed.

    ``boxes`` are where the cells were found on the table's page, by row and
    column from 1 (``xbrlkit.locate``); each becomes part of its fact's
    source."""
    rows, blank, problems = self._cells(table, boxes or {})
    concepts = self._concept_map(rows)
    for position, row in enumerate(rows):
      _fact(self._rows([]), position, row, concepts, {}, {}, problems)
    if problems:
      raise DraftError(problems)
    self.batches += 1
    replaced = 0
    changed: list[dict[str, Any]] = []
    for row in rows:
      key = _key(row)
      held = self.facts.get(key)
      if held is not None:
        replaced += 1
        if held[1].value != row.value:
          changed.append(
            {
              "concept": row.concept,
              "end": row.end.isoformat(),
              "breakdown": {**row.dims, **row.typed_dims},
              "was": held[1].value,
              "now": row.value,
              "was_source": held[1].source,
            }
          )
      self.facts[key] = (self.batches, row)
    receipt: dict[str, Any] = {
      "batch": self.batches,
      "added": len(rows) - replaced,
      "replaced": replaced,
      "blank": blank,
    }
    if changed:
      # A correction, or two places in the document that disagree.
      receipt["changed"] = changed
    return receipt

  def remove_batch(self, batch: int) -> int:
    """Drop every fact a table added. Returns how many went."""
    keys = [key for key, (number, _) in self.facts.items() if number == batch]
    for key in keys:
      del self.facts[key]
    return len(keys)

  # -- the model --------------------------------------------------------------

  def rows(self) -> ReportRows:
    return self._rows([row for _, row in self.facts.values()])

  def build(self) -> XbrlModel:
    """The model the draft's rows make, with each adopted role's networks
    cut down to what the report states."""
    try:
      model = build_report(self.rows(), known=self.known)
    except AuthoringError as exc:
      raise DraftError(exc.problems) from exc
    for section in self.roles:
      self._graft(model, section)
    model.filing.taxonomy_namespaces = sorted(
      {c.namespace for c in model.concepts.values() if c.namespace}
    )
    return model

  def check(self, model: XbrlModel | None = None) -> CheckResult:
    """The verdict on the draft as it stands: every column footed, and
    members added up when the draft asks for it."""
    return check_report(
      model or self.build(),
      dimensional=True,
      sum_members=self.header.sum_members,
    )

  def unplaced(self, model: XbrlModel) -> list[dict[str, Any]]:
    """The facts no section takes: a concept no section lists, or a
    breakdown no section declares."""
    blocks = plan_blocks(model)
    held = {f.id for facts in fact_membership(model, blocks).values() for f in facts}
    return [
      {
        "concept": fact.concept_qname,
        "breakdown": {d.axis_qname: d.member_qname or d.typed_value for d in fact.dims},
      }
      for fact in model.facts
      if fact.id not in held
    ]

  # -- saving -----------------------------------------------------------------

  def to_json(self) -> str:
    return json.dumps(
      {
        "kind": DRAFT_KIND,
        "version": DRAFT_VERSION,
        "header": self.header.model_dump(mode="json"),
        "taxonomy_source": self.taxonomy_source,
        "concepts": [c.model_dump(mode="json") for c in self.concepts.values()],
        "sections": [s.model_dump(mode="json") for s in self.sections],
        "roles": [r.model_dump(mode="json") for r in self.roles],
        "batches": self.batches,
        "facts": [
          {"batch": batch, **row.model_dump(mode="json", exclude_defaults=True)}
          for batch, row in self.facts.values()
        ],
      },
      indent=1,
    )

  @classmethod
  def from_json(cls, text: str, taxonomy: XbrlModel | None = None) -> ReportDraft:
    data = json.loads(text)
    if data.get("kind") != DRAFT_KIND:
      raise DraftError(["not a report draft"])
    draft = cls(
      DraftHeader.model_validate(data["header"]), taxonomy, data.get("taxonomy_source")
    )
    for concept in data.get("concepts", []):
      draft.concepts[concept["qname"]] = ConceptRow.model_validate(concept)
    draft.sections = [SectionRow.model_validate(s) for s in data.get("sections", [])]
    draft.roles = [RoleSection.model_validate(r) for r in data.get("roles", [])]
    draft.batches = int(data.get("batches", 0))
    for entry in data.get("facts", []):
      batch = int(entry.pop("batch", 0))
      row = FactRow.model_validate(entry)
      draft.facts[_key(row)] = (batch, row)
    return draft

  # -- internals --------------------------------------------------------------

  def _rows(self, facts: list[FactRow]) -> ReportRows:
    header = self.header
    return ReportRows(
      report_id=header.report_id,
      entity=header.entity,
      reporting_style=header.reporting_style,
      period_end=header.period_end,
      form=header.form,
      attributed_to=header.attributed_to,
      namespaces=header.namespaces,
      concepts=list(self.concepts.values()),
      sections=self.sections,
      facts=facts,
    )

  def _require(self, qnames: list[str]) -> None:
    missing = sorted(
      {q for q in qnames if q not in self.concepts and q not in self.known}
    )
    if missing:
      raise DraftError(
        [f"undeclared concept(s): {', '.join(missing)} (declare them first)"]
      )

  def _concept_map(self, rows: list[FactRow]) -> dict[str, Concept]:
    concepts = _concepts(self._rows([]), [])
    for row in rows:
      for qname in (row.concept, *row.dims, *row.dims.values(), *row.typed_dims):
        if qname not in concepts and qname in self.known:
          concepts[qname] = self.known[qname]
    return concepts

  def _cells(
    self, table: Table, boxes: dict[tuple[int, int], Box]
  ) -> tuple[list[FactRow], int, list[str]]:
    problems: list[str] = []
    rows: list[FactRow] = []
    blank = 0
    decimals = table.decimals
    if decimals is None and table.scale > 0:
      power = math.log10(table.scale)
      if power == int(power):
        decimals = -int(power)
    for r, row in enumerate(table.rows, start=1):
      name = row.label or row.concept or f"row {r}"
      if len(row.values) != len(table.columns):
        problems.append(
          f"{name!r}: {len(row.values)} values for {len(table.columns)} columns"
        )
        continue
      for c, (column, value) in enumerate(zip(table.columns, row.values), start=1):
        if value is None:
          blank += 1
          continue
        where = f"{name!r} column {c}"
        concept = row.concept or column.concept
        if concept is None or (row.concept and column.concept):
          problems.append(f"{where}: give the concept on the row or on the column")
          continue
        dims, clash = _merge("axis", table.dims, column.dims, row.dims)
        typed, typed_clash = _merge(
          "typed axis", table.typed_dims, column.typed_dims, row.typed_dims
        )
        if clash or typed_clash:
          problems.append(f"{where}: {clash or typed_clash}")
          continue
        end = column.end or table.end
        if end is None:
          problems.append(f"{where}: no date; give `end` on the table or the column")
          continue
        # A column that dates itself states its own period whole.
        start = column.start if column.end else table.start
        scaled: float | str = value
        numeric = False
        if isinstance(value, (int, float)) and not isinstance(value, bool):
          scaled, numeric = value * table.scale, True
        source = table.source
        if source:
          # A box says where the value is; without one the row's printed
          # label is the nearest thing to a place.
          box = boxes.get((r, c))
          parts = []
          if table.page is not None:
            parts.append(fragment(table.page, box))
          if row.label and box is None:
            parts.append(f"label={quote(row.label, safe='')}")
          for part in parts:
            source = f"{source}{'&' if '#' in source else '#'}{part}"
        rows.append(
          FactRow(
            concept=concept,
            value=scaled,
            end=end,
            start=start,
            unit=table.unit if numeric else None,
            decimals=decimals if numeric else None,
            source=source,
            dims=dims,
            typed_dims=typed,
          )
        )
    return rows, blank, problems

  def _graft(self, model: XbrlModel, section: RoleSection) -> None:
    """Put one adopted role into ``model``: the taxonomy's own arcs, kept
    where they lead to something the report states, with the reporter's own
    lines and totals added."""
    taxonomy = self.taxonomy
    if taxonomy is None:
      return
    block = self.find_role(section.role)
    role = block.role_uri
    used: set[str] = {line.concept for line in section.lines}
    for fact in model.facts:
      used.add(fact.concept_qname)
      for qualifier in fact.dims:
        used.add(qualifier.axis_qname)
        if qualifier.member_qname:
          used.add(qualifier.member_qname)

    def live(arcs: list[Arc]) -> set[str]:
      """``used`` and everything above it in this tree."""
      parents: dict[str, list[str]] = {}
      for arc in arcs:
        parents.setdefault(arc.to_qname, []).append(arc.from_qname)
      keep: set[str] = set()
      stack = [q for q in used if q in parents]
      while stack:
        node = stack.pop()
        if node in keep:
          continue
        keep.add(node)
        stack.extend(parents.get(node, []))
      return keep

    # A reporter's own line sits above its parent's total, where a statement
    # prints it: before the first sibling the role labels a total, or that a
    # sum of this section totals.
    totals = {term.total for term in section.sums}
    siblings: dict[str, list[Arc]] = {}
    for network in taxonomy.networks:
      if network.role_uri == role and network.kind == "presentation":
        for arc in network.arcs:
          siblings.setdefault(arc.from_qname, []).append(arc)
    placed: dict[str, int] = {}

    def own_order(parent: str) -> float:
      placed[parent] = placed.get(parent, 0) + 1
      step = placed[parent] / 1000.0
      under = siblings.get(parent, [])
      before = [
        arc.order or 0.0
        for arc in under
        if "total" in (arc.preferred_label or "").lower() or arc.to_qname in totals
      ]
      if before:
        return min(before) - 1 + step
      return max((arc.order or 0.0 for arc in under), default=0.0) + step

    own_lines = [
      Arc(
        from_qname=line.parent or "",
        to_qname=line.concept,
        arcrole=PARENT_CHILD_ARCROLE,
        order=own_order(line.parent or ""),
      )
      for line in section.lines
    ]
    sums = [
      *(
        SumRow(total=line.parent or "", term=line.concept, weight=line.weight)
        for line in section.lines
        if line.weight is not None
      ),
      *section.sums,
    ]
    role_networks = [n for n in taxonomy.networks if n.role_uri == role]
    primary = next(
      (
        a.from_qname
        for n in role_networks
        if n.kind == "definition"
        for a in n.arcs
        if a.arcrole == DIM_ALL
      ),
      None,
    )
    own_members = [
      Arc(
        from_qname=primary,
        to_qname=line.concept,
        arcrole=DIM_DOMAIN_MEMBER,
        order=1000.0 + order,
      )
      for order, line in enumerate(section.lines)
      if primary
    ]
    grafted: list[Network] = []
    definition_text: str | None = None
    for network in role_networks:
      definition_text = definition_text or network.definition
      if network.kind == "presentation":
        arcs = [*network.arcs, *own_lines]
        keep = live(arcs)
        kept = [a for a in arcs if a.to_qname in keep]
      elif network.kind == "definition":
        # A parse once filed a role's dimensional arcs a second time under a
        # relationship-set name that is not an arcrole, and a taxonomy read
        # from a model written then still has them; the arcs proper follow.
        arcs = [a for a in network.arcs if (a.arcrole or "").startswith("http")]
        if any(a.arcrole == DIM_DOMAIN_MEMBER for a in arcs):
          arcs += own_members
        keep = live([a for a in arcs if a.arcrole == DIM_DOMAIN_MEMBER])
        kept = [a for a in arcs if a.arcrole != DIM_DOMAIN_MEMBER or a.to_qname in keep]
      else:
        kept = [a for a in network.arcs if {a.from_qname, a.to_qname} <= used]
      if kept:
        grafted.append(network.model_copy(update={"arcs": kept}))
    # A sum is kept for each term the report states. Its total need not be
    # stated: a row can say where a line belongs (under a subtotal the page
    # does not print) without there being a figure to foot it against.
    stated = {f.concept_qname for f in model.facts}
    groups: dict[str | None, list[SumRow]] = {}
    for term in sums:
      if term.term in stated:
        groups.setdefault(term.group, []).append(term)
    for group, terms in groups.items():
      arcs = sum_arcs(terms)
      grafted.append(
        Network(
          role_uri=sum_role(role, group),
          definition=definition_text if group is None else group,
          kind="calculation",
          arcs=arcs,
        )
      )
    model.networks.extend(grafted)
    for network in grafted:
      for arc in network.arcs:
        for qname in (arc.from_qname, arc.to_qname):
          if qname not in model.concepts and qname in taxonomy.concepts:
            model.concepts[qname] = taxonomy.concepts[qname]


__all__ = (
  "Column",
  "DraftError",
  "DraftHeader",
  "ReportDraft",
  "RoleSection",
  "Row",
  "Table",
)
