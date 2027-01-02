"""XbrlModel — the neutral, lossless, single-filing in-memory model.

One parse produces this; each serializer consumes it. Today there is one
serializer (the holon / RDF projection); a second (the LPG / parquet
projection) is planned. The point of this model is that both hang off one
parse.

Fidelity loss is a *projection* choice, never a limitation of this model. The
parse captures the full XBRL — text facts, dimensions, every network — and each
serializer decides what to shed (the holon MVP drops text facts and
dimensions; the LPG projection keeps them).

Stateless and single-filing by design: an ``XbrlModel`` describes exactly one
filing and knows nothing about any other. All cross-filing / corpus concerns
(dedup, aggregation) live in the caller, not here.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from typing import Literal

from pydantic import BaseModel, Field

PeriodType = Literal["instant", "duration", "forever"]
BalanceType = Literal["debit", "credit"]
NetworkKind = Literal["presentation", "calculation", "definition"]
ValueKind = Literal["numeric", "text"]
DurationType = Literal["annual", "quarterly", "semi_annual", "nine_months", "other"]
AxisType = Literal["segment", "scenario"]


class FilingMeta(BaseModel):
  """Identity + fiscal context of the one filing this model describes."""

  accession: str
  cik: str  # zero-padded 10-digit
  # How the report was composed. ``None`` means the source does not say, and a
  # filing's writer falls back to ``sec-as-filed``; a ledger-authored report
  # sets its own. (serialization-waist phase 2)
  reporting_style: str | None = None
  # Report-level provenance a *report* carries and a filing does not: filing
  # status, what it supersedes, share provenance. Opaque to xbrlkit — written
  # through, never interpreted. (serialization-waist phase 2)
  report_meta: dict[str, Any] | None = None
  form: str | None = None
  filing_date: date | None = None
  fiscal_year_focus: str | None = None
  fiscal_period_focus: str | None = None
  fiscal_year_end_month: str | None = None
  taxonomy_namespaces: list[str] = Field(default_factory=list)
  # EDGAR's record of the filing beyond form and date: the period the report
  # covers, when EDGAR accepted it, whether it is inline XBRL, and the file
  # Arelle loaded (the inline primary document, or the classic instance).
  report_date: date | None = None
  acceptance_datetime: str | None = None
  # ``None`` when the source cannot say: a model imported from a Tavi
  # document or a holon describes a report, and neither records whether the
  # filing behind it was inline XBRL.
  is_inline_xbrl: bool | None = True
  primary_document: str | None = None
  # The primary document's EDGAR URL. The property-graph projection scopes
  # report-level ids (the report, its facts, its dimensions) on it, exactly as
  # the RoboSystems platform does, so the same filing yields the same ids.
  report_uri: str | None = None
  # The filer's own taxonomy namespace — the schema shipped in the filing
  # package — as distinct from the standard taxonomies it imports.
  extension_namespace: str | None = None

  @property
  def report_id(self) -> str:
    """The report's identifier, named for what it is rather than for EDGAR.

    ``accession`` is the SEC's word and stays the stored field; a report that
    never went to EDGAR — a ledger's own — has an id but no accession. Depend
    on this name, not on ``accession`` meaning a report id.
    """
    return self.accession

  # The readable primary document as EDGAR names it (`form10-k.htm`). The same
  # file as `primary_document` for inline XBRL; a *sibling* of the instance for
  # a classic filing, where the narrative lives outside the XBRL package
  # entirely; and the whole filing for a form that carries no XBRL.
  document_name: str | None = None

  # An 8-K's item numbers (`["2.02", "9.01"]`) — what the current report is
  # about, which its form type and its tagged content both fail to say. Item
  # 2.02 is Results of Operations and Financial Condition: the SEC's own marker
  # for an earnings release. Empty for every other form.
  items: list[str] = Field(default_factory=list)


class EntityIdentity(BaseModel):
  """The reporting entity (the XBRL context entity, resolved to the filer).

  Everything beyond ``cik`` and ``scheme`` comes from the EDGAR submissions
  header, not the XBRL instance; each is ``None`` when unknown.

  ``identifier`` is the neutral reading of ``cik``: the entity's id under
  whatever ``scheme`` names it. An ESEF filer is an LEI, a ledger's entity is
  its own id, and neither is a CIK.
  """

  cik: str
  scheme: str = "http://www.sec.gov/CIK"
  name: str | None = None
  legal_name: str | None = None
  ein: str | None = None
  ticker: str | None = None
  exchange: str | None = None
  sic: str | None = None
  sic_description: str | None = None
  category: str | None = None

  @property
  def identifier(self) -> str:
    """The entity's id under ``scheme`` — the neutral reading of ``cik``.

    An ESEF filer is an LEI, a ledger's entity is its own id, and neither is a
    CIK. Depend on this name, not on ``cik`` meaning an arbitrary identifier.
    """
    return self.cik

  state_of_incorporation: str | None = None
  fiscal_year_end: str | None = None
  entity_type: str | None = None
  website: str | None = None
  phone: str | None = None


class Label(BaseModel):
  """One label-linkbase entry for a concept (role selects standard/terse/…).

  ``value`` is ``None`` for an empty label element (a documentation label
  with no text), which is not the same as an empty string.
  """

  value: str | None = None
  role: str | None = None
  language: str | None = None


class Reference(BaseModel):
  """One part of a reference-linkbase entry for a concept (a Topic, a
  Paragraph, a URI…), with the reference's role."""

  value: str
  role: str | None = None


class Concept(BaseModel):
  """An XBRL concept (``<xs:element>``) as walked from the DTS.

  Coverage is DTS-wide, not fact-driven: a ``Concept`` exists for every qname
  the slice touches — reported facts, presentation/calculation/definition arc
  endpoints (abstract headers, subtotals), and dimension axes/members/domains/
  hypercubes — so labels and structural flags are available for all of them.
  """

  qname: str
  namespace: str
  name: str
  period_type: PeriodType | None = None
  balance: BalanceType | None = None
  is_abstract: bool = False
  is_numeric: bool = False
  is_textblock: bool = False
  is_hypercube_item: bool = False
  is_dimension_item: bool = False
  # Used as a dimension member: on a fact's context, or in a dimension's domain.
  # Not XDT's wider sense, in which every primary item is a domain member.
  is_domain_member: bool = False
  is_shares: bool = False
  is_integer: bool = False
  is_fraction: bool = False
  substitution_group: str | None = None
  substitution_group_namespace: str | None = None
  item_type: str | None = None
  # Arelle's user-facing type name: hypercubes "Table", dimensions "Axis",
  # otherwise the item type with "ItemType" removed ("Monetary", "String").
  nice_type: str | None = None
  # The item type's QName and namespace, so a projection can name it — a
  # taxonomy-defined type (dei:yesNoItemType) becomes a datatype object in Tavi
  # rather than being folded to its base — and the XML Schema simple type it
  # ultimately derives from (Arelle's baseXsdType: "string", "decimal", …).
  item_type_qname: str | None = None
  item_type_namespace: str | None = None
  base_xsd_type: str | None = None
  # xsi:nillable on the element. Tavi defaults it to false and a nil fact on a
  # concept that does not declare it is an error; every us-gaap concept does.
  nillable: bool = False
  # Whether facts of this concept are OIM "text facts" — string-derived, and
  # not one of the DTR no-language item types. This is what decides whether the
  # OIM language dimension applies, and it is the same line Tavi draws for its
  # text-fact definition. Neither `item_type` nor the base XSD type answers it:
  # centralIndexKeyItemType and enumerationSetItemType are both token-derived,
  # and only the first takes a language. Resolving it requires walking the type
  # derivation chain against the DTS, so it is captured at parse time rather
  # than inferred downstream.
  is_text_fact: bool = False
  # A member the filing names and no taxonomy it loaded declares: the parse
  # registers a minimal concept for it (qname, namespace, name) and marks it
  # here, so an information block can take it on an axis the block holds. The
  # holon and Tavi carry the mark. Never set on a concept the taxonomy gives.
  is_undeclared: bool = False
  pref_label: str | None = None
  labels: list[Label] = Field(default_factory=list)
  references: list[Reference] = Field(default_factory=list)


class Period(BaseModel):
  """A reporting period. ``end`` carries the instant date for instant periods.

  ``id`` is a content-derived, cross-filing-stable identifier so periods
  dedupe. Dates are already normalized (Arelle's exclusive next-midnight has
  been rolled back by one day at parse time). The calendar fields are a
  deterministic enrichment derived from the dates (not raw XBRL) — they place a
  period on a common calendar axis so "which quarter/year is this" is legible
  without re-deriving it: ``duration_type`` buckets the day span,
  ``calendar_year``/``calendar_quarter`` normalize by the end date, and
  ``calendar_period_key`` is a compact label (``2026Q1`` / ``2026`` / a date).
  """

  id: str
  period_type: PeriodType
  start: date | None = None
  end: date | None = None
  duration_type: DurationType | None = None
  calendar_year: int | None = None
  calendar_quarter: str | None = None
  calendar_period_key: str | None = None


class Unit(BaseModel):
  """A unit of measure. ``measure`` is the resolved token (e.g. ``iso4217:USD``).

  ``uri`` is the measure as ``namespace#localName`` (``num/den`` for a
  divided unit) — the content the id is derived from.
  """

  id: str
  measure: str
  uri: str | None = None
  numerator_uri: str | None = None
  denominator_uri: str | None = None


class DimQualifier(BaseModel):
  """One dimensional coordinate on a fact's context (segment/scenario member).

  ``axis_type`` records whether the coordinate came from the context's
  ``<segment>`` or ``<scenario>`` (resolved per-dimension, not per-context).
  """

  axis_qname: str
  member_qname: str | None = None
  typed_value: str | None = None
  is_explicit: bool = True
  axis_type: AxisType | None = None


class FactProvenance(BaseModel):
  """Where a fact came from, as its producer states it.

  A filing has none of this: its facts are read from the document, and where
  in the document is a locator, not a derivation. A report produced from a
  ledger knows which trial-balance line, journal entry, rule or agent asserted
  each fact, and that is what this carries. The holon writes it as PROV-O
  (``prov:hadPrimarySource`` / ``prov:wasAttributedTo``) and the Tavi
  projection as fact properties under declared property types; both readers
  restore it. The typed object exists so no producer has to mint a bare
  ``source_ref`` string of its own.
  """

  # IRI of the evidence the fact was derived from — a ledger row, a
  # trial-balance line, a document span, a prior fact.
  source: str | None = None
  # The producer's word for what the source is (``trial_balance_line``,
  # ``journal_entry``, ``rule_output``, ``agent_assertion``); free text.
  kind: str | None = None
  # A content hash of the source, algorithm-prefixed (``sha256:<hex>``), so a
  # reader can check the evidence has not moved under the fact.
  content_hash: str | None = None
  # IRI or name of the agent, rule or system that asserted the fact.
  attributed_to: str | None = None


class XbrlFact(BaseModel):
  """One reported fact. Numeric ⇔ the fact carries a unit (XBRL convention)."""

  id: str
  concept_qname: str
  period_id: str
  unit_id: str | None = None
  entity_cik: str
  # The context's entity as written — scheme and identifier — beside the
  # normalized ``entity_cik``. A subsidiary's context carries its own.
  entity_scheme: str | None = None
  entity_identifier: str | None = None
  dims: list[DimQualifier] = Field(default_factory=list)
  value_str: str | None = None
  # The fact's lexical value exactly as Arelle read it, before XML Schema
  # whitespace processing; ``value_str`` is the processed form OIM writes.
  raw_value: str | None = None
  # Arelle's MD5 of the fact — the platform's report-scoped fact id stem.
  source_hash: str | None = None
  numeric_value: float | None = None
  decimals: str | None = None
  value_kind: ValueKind = "numeric"
  # xsi:nil — the filing reported the fact as *not disclosed*, which is not the
  # same as an empty string, and which every serialization writes as null.
  is_nil: bool = False
  # The fact's xml:lang, which XBRL carries on non-numeric facts. Both OIM and
  # Tavi have a place for it; the parse previously kept language only on
  # labels, so every projection was silently dropping it.
  language: str | None = None
  # The media type of a text fact's value (``text/markdown`` for an authored
  # block). A filing's text blocks are HTML and say so by being XBRL; an
  # authored report may carry something else. (serialization-waist phase 2)
  content_type: str | None = None
  # The structure this fact is pinned to, when one fact belongs to exactly one
  # section. Filings derive membership from the presentation networks instead,
  # so this stays ``None`` there; a multi-FactSet authored report needs the
  # pin. (serialization-waist phase 2)
  structure_id: str | None = None
  # The section the producer placed this fact in, as that section's extended
  # link role: Tavi's core ``xbrl:factLocation`` names one group per fact, and
  # the reader keeps it as a pin that ``fact_membership`` honours after
  # ``structure_id``. A filing leaves it ``None``.
  section_role: str | None = None
  # Where the fact came from, when the producer said. A filing leaves it
  # ``None``; an authored report may carry it, and both projections keep it.
  # The parse sets it in two cases: a fact whose context the instance never
  # declared and the parse rebuilt carries ``kind="recovered_context"``, and a
  # fact whose declared context the parse re-dated carries
  # ``kind="corrected_context"``.
  provenance: FactProvenance | None = None


class Arc(BaseModel):
  """One linkbase relationship (parent → child), qname-addressed.

  ``arcrole`` is the full arcrole URI. For presentation/calculation it is the
  parent-child / summation-item role; for definition networks it distinguishes
  the XBRL-dimensions wiring (all / hypercube-dimension / dimension-domain /
  domain-member / dimension-default), which ``Network.kind`` alone collapses.
  """

  from_qname: str
  to_qname: str
  arcrole: str | None = None
  order: float | None = None
  weight: float | None = None
  preferred_label: str | None = None
  is_root: bool = False
  # xbrldt:targetRole on a dimensional arc: the extended link role in which the
  # *next* hop of the hypercube→dimension→domain→member traversal is found.
  # Absent, the traversal stays in the arc's own role. A cube rebuilt without
  # following it loses every axis or member a filing declared in another role.
  target_role: str | None = None


def is_arcrole(value: str | None) -> bool:
  """Whether a relationship's arcrole is one: an absolute URI, as XLink has it.

  Arelle also files a linkbase's arcs under names of its own, each for a group
  of arcroles: ``XBRL-dimensions`` for the six dimensional ones, and
  ``XBRL-formulae``, ``Table-rendering`` and ``XBRL-footnotes`` beside it.
  Every arc under such a name is already there under its own arcrole, so a
  reader that takes the name for an arcrole holds each of those relationships
  twice, the second time under a name that is no URI.
  """
  return bool(value) and ":" in value


class Network(BaseModel):
  """One extended-link-role network (a statement or disclosure), one linkbase kind."""

  role_uri: str
  definition: str | None = None
  # A second, longer reading of the role — XBRL's documentation label role.
  # A producer whose definition is a composed sort key ("0001 - Statement -
  # Balance Sheet") keeps the role's own name here, so it is not lost.
  documentation: str | None = None
  kind: NetworkKind
  arcs: list[Arc] = Field(default_factory=list)
  # The ``id`` of the role's ``<link:roleType>`` in the filer's schema, when
  # declared; the property-graph projection names the structure by it.
  role_id: str | None = None
  # The semantic block type of the section this network presents. A filing
  # never sets it — classifying a role is enrichment, and xbrlkit refuses to
  # guess (see ``serialize/graph.py``) — but an authored report knows it as a
  # column, so a producer may supply it and the writers pass it through.
  # (serialization-waist phase 2)
  block_type: str | None = None
  # The producer's own place for the section in the report's sequence. A
  # filing has none — the holon ranks its sections from the role definitions'
  # leading numbers — but an authored report orders its sections itself, and a
  # holon that carried an order must give the same order back.
  structure_order: int | None = None
  # The producer's own id for the structure this network belongs to. A filing
  # has none — the role URI is the structure's identity and the holon slugs it
  # — but an authored report names its structures itself and its other
  # serializations already carry that name, so the holon uses it verbatim: the
  # structure, its associations and its Information Block then have the same
  # IRIs in every projection of the report. (serialization-waist phase 3)
  structure_id: str | None = None
  # The producer's id for the fact set behind the structure, the same way; the
  # holon mints ``rs:factSet`` from the role otherwise.
  fact_set_id: str | None = None


# ``FactProvenance.kind`` of a fact whose context the parse rebuilt.
RECOVERED_CONTEXT = "recovered_context"
# ``FactProvenance.kind`` of a fact whose declared context the parse re-dated.
CORRECTED_CONTEXT = "corrected_context"

DropReason = Literal["undeclared_context", "undefined_concept", "invalid_period"]


class DroppedFacts(BaseModel):
  """Facts in the instance that are not in the model, for one reason and context."""

  reason: DropReason
  # The ``contextRef`` the facts name; for ``undeclared_context`` an id the
  # instance never declares.
  context_id: str | None = None
  facts: int = 0
  # A sample of the concepts lost, in instance order.
  concepts: list[str] = Field(default_factory=list)


class RecoveredContext(BaseModel):
  """A context the instance references but never declares, rebuilt by the parse.

  The period is read from the filing's own reporting-period date facts under
  that context id, never borrowed from another context. The facts placed in
  it carry ``provenance.kind == "recovered_context"``.
  """

  context_id: str
  start: date
  end: date
  period_id: str
  facts: int = 0
  # The two facts the period was read from.
  period_from: list[str] = Field(default_factory=list)
  # ``declared_contexts`` when every declared context names one entity;
  # ``filing`` when the instance declares none and the caller's id stands in.
  entity_from: Literal["declared_contexts", "filing"]


class CorrectedContext(BaseModel):
  """A declared ``Four…D`` context the parse re-dated to the ``FourD`` period.

  The filing dated it exactly as ``OneD`` (the quarter) while it holds the
  year-to-date figure. It and every candidate sharing a concept with it, taken
  together, sum to the ``FourD`` total of each concept they report. ``start`` /
  ``end`` are the period now used, ``filed_start`` / ``filed_end`` the ones the
  filing declared. The facts placed in it carry
  ``provenance.kind == "corrected_context"``.
  """

  context_id: str
  start: date
  end: date
  filed_start: date
  filed_end: date
  period_id: str
  facts: int = 0
  # Its ``One<X>D`` sibling, when the instance has one.
  sibling_id: str | None = None


UnverifiedReason = Literal[
  "no_total", "sum_mismatch", "no_numeric_facts", "all_zero", "group_not_tied"
]


class UnverifiedContext(BaseModel):
  """A ``Four…D`` context dated as ``OneD`` that the parse left as filed.

  The ``FourD`` period is longer, so the dates may be wrong, but the members
  could not be checked against the ``FourD`` total of the same concept:
  ``no_total`` (there is none), ``sum_mismatch`` (the members do not sum to
  it), ``all_zero`` (they sum to it only because every member is zero),
  ``no_numeric_facts`` (nothing to sum) or ``group_not_tied`` (its own concepts
  tie, but it is linked by shared concepts to a context that fails).
  ``concepts`` names the numeric concepts that failed the check; for
  ``group_not_tied``, those that failed elsewhere in its group.
  """

  context_id: str
  start: date
  end: date
  facts: int = 0
  reason: UnverifiedReason
  concepts: list[str] = Field(default_factory=list)


class UndeclaredMembers(BaseModel):
  """Facts placed under an explicit member the taxonomy never declares, on one axis.

  The filing names the member (``in-bse-fin:FourReportableSegmentRevenue02Member``)
  and the taxonomy has no concept for it, so the model keeps the qname as filed
  on the fact's qualifier and registers a minimal concept for it: qname,
  namespace and name, marked ``is_undeclared``, every other field at its
  default except ``is_domain_member`` (the filing uses it as a member), so no
  label. A fact with such a member on two axes is counted under both. A fact
  whose explicit member cannot be read at all has no member to name: it is
  counted under its axis and in ``unreadable``.
  """

  axis: str
  facts: int = 0
  # A sample of the members, in instance order.
  members: list[str] = Field(default_factory=list)
  # How many distinct members the axis has, the sample capped or not.
  member_count: int = 0
  # Facts on the axis whose explicit member the parse could not read at all (a
  # prefix the instance never declares): counted in ``facts``, kept with the
  # axis and no member, and in neither ``members`` nor ``member_count``.
  unreadable: int = 0


class ParseReport(BaseModel):
  """What the parse could not place as the instance wrote it.

  ``None`` on a model means the parse had nothing to report, or the model was
  not parsed from XBRL at all.
  """

  dropped: list[DroppedFacts] = Field(default_factory=list)
  recovered_contexts: list[RecoveredContext] = Field(default_factory=list)
  corrected_contexts: list[CorrectedContext] = Field(default_factory=list)
  unverified_contexts: list[UnverifiedContext] = Field(default_factory=list)
  # The facts (each counted once) with an explicit member the taxonomy never
  # declares, and the same facts by axis. The facts are in the model.
  undeclared_member_facts: int = 0
  undeclared_members: list[UndeclaredMembers] = Field(default_factory=list)

  @property
  def dropped_facts(self) -> int:
    return sum(d.facts for d in self.dropped)

  @property
  def recovered_facts(self) -> int:
    return sum(r.facts for r in self.recovered_contexts)

  @property
  def corrected_facts(self) -> int:
    return sum(c.facts for c in self.corrected_contexts)


class XbrlModel(BaseModel):
  """The whole filing as neutral objects — the contract between parse and serialize."""

  filing: FilingMeta
  entity: EntityIdentity
  concepts: dict[str, Concept] = Field(default_factory=dict)
  periods: list[Period] = Field(default_factory=list)
  units: list[Unit] = Field(default_factory=list)
  facts: list[XbrlFact] = Field(default_factory=list)
  networks: list[Network] = Field(default_factory=list)
  # Facts the parse dropped or placed in a rebuilt context; ``None`` when none.
  parse_report: ParseReport | None = None
