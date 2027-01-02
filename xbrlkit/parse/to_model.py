"""Walk an Arelle ``ModelXbrl`` into the neutral :class:`XbrlModel`.

This mirrors the ``make_*`` methods of the robosystems SEC adapter
(``adapters/sec/processors/xbrl_graph.py``) — same Arelle touch-points, same
date normalization, same numeric-vs-text convention — but writes Pydantic
objects into one in-memory model instead of a fan of parquet DataFrames.

Key conventions carried over from the adapter:

- **Numeric ⇔ the fact carries a unit** (``f.unit is not None``), *not* the
  concept's declared type.
- Arelle stores instant/end dates as the *exclusive* next midnight, so every
  instant/end date is rolled back one day (``- timedelta(1)``).
- Measures resolve to prefixed tokens (``iso4217:USD``) from the QName.

A fact the walk cannot place is never dropped silently: it is counted on the
model's ``parse_report`` by reason, and a fact under a context the instance
references but never declares is kept when the filing states that context's
period itself (see :func:`_recoverable_contexts`). A declared ``Four…D``
context that carries ``OneD``'s quarter dates while holding the year-to-date
figure is re-dated to the ``FourD`` period, together with every such context
that shares a concept with it, when their members sum to the ``FourD`` totals
(see :func:`_misdated_contexts`).
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from arelle import XbrlConst

from xbrlkit.model import (
  CORRECTED_CONTEXT,
  RECOVERED_CONTEXT,
  Arc,
  Concept,
  CorrectedContext,
  DimQualifier,
  DroppedFacts,
  DropReason,
  EntityIdentity,
  FactProvenance,
  FilingMeta,
  Label,
  Network,
  NetworkKind,
  ParseReport,
  Period,
  RecoveredContext,
  Reference,
  UndeclaredMembers,
  Unit,
  UnverifiedContext,
  UnverifiedReason,
  XbrlFact,
  XbrlModel,
  is_arcrole,
)
from xbrlkit.parse.ids import fact_id, unit_id
from xbrlkit.periods import duration_period, forever_period, instant_period

if TYPE_CHECKING:
  from arelle.ModelXbrl import ModelXbrl

logger = logging.getLogger(__name__)

# Extended-link roles that carry no statement/disclosure network — the label
# and reference linkbases (standard link role) plus the enumeration-list roles.
ROLES_FILTERED = {
  "http://www.xbrl.org/2003/role/link",
  "http://fasb.org/srt/role/srt-eedm/ExtensibleEnumerationLists",
  "http://fasb.org/us-gaap/role/eedm/ExtensibleEnumerationLists",
}

_DEI_FISCAL_YEAR = "dei:DocumentFiscalYearFocus"
_DEI_FISCAL_PERIOD = "dei:DocumentFiscalPeriodFocus"
_DEI_FISCAL_YEAR_END = "dei:CurrentFiscalYearEndDate"
_DEI_PERIOD_END = "dei:DocumentPeriodEndDate"

# Concept local names (start, end) under which a filing states the period of
# the context they sit in. The Indian exchanges' results taxonomies report
# these under each column's context, including the ones some filings never
# declare.
_REPORTING_PERIOD_FACTS = (
  ("DateOfStartOfReportingPeriod", "DateOfEndOfReportingPeriod"),
)

# Concept local names under which the same taxonomies state what the filing as a
# whole covers. They have no ``dei`` cover page.
_PERIOD_START_FACT = "DateOfStartOfReportingPeriod"
_PERIOD_END_FACT = "DateOfEndOfReportingPeriod"
_FINANCIAL_YEAR_END_FACT = "DateOfEndOfFinancialYear"
_REPORTING_QUARTER_FACT = "ReportingQuarter"
_FILING_PERIOD_FACTS = frozenset(
  (
    _PERIOD_START_FACT,
    _PERIOD_END_FACT,
    _FINANCIAL_YEAR_END_FACT,
    _REPORTING_QUARTER_FACT,
  )
)
# Every value the 2025 and 2026 integrated filing taxonomies allow for
# ``ReportingQuarter``. The older results taxonomies leave it free text and the
# filings use the same words.
_REPORTING_QUARTERS = {
  "first quarter": "Q1",
  "second quarter": "Q2",
  "third quarter": "Q3",
  "fourth quarter": "Q4",
  "yearly": "FY",
}
# ``Half yearly`` names no half, and some filers write it for one quarter, so the
# reported period's dates say what it is.
_HALF_YEARLY = "half yearly"
_QUARTER_DAYS = 91
_HALF_YEAR_DAYS = 183
# Covers months of unequal length, leap days and a date a few days off a month
# end, and stays well short of the next month end.
_PERIOD_TOLERANCE_DAYS = 7
# The context of the column a results filing reports; ``FourD`` is the year to
# date beside it.
_REPORTED_CONTEXT = "OneD"

# A context id ``Four<X>D``; its quarter sibling, if any, is ``One<X>D``.
_FOUR_D_CONTEXT = re.compile(r"^Four(.+)D$")

# Concepts sampled per dropped group on the parse report.
_DROPPED_CONCEPT_SAMPLE = 5


def to_xbrl_model(
  mx: ModelXbrl,
  filing: FilingMeta,
  *,
  entity_name: str | None = None,
  entity_ein: str | None = None,
  entity_ticker: str | None = None,
  entity: EntityIdentity | None = None,
  validation_networks: bool = False,
) -> XbrlModel:
  """Convert a loaded ``ModelXbrl`` into the neutral single-filing model.

  ``entity_name`` / ``entity_ein`` / ``entity_ticker`` come from the EDGAR
  submissions header (the XBRL instance carries only the CIK); pass them when
  available so the reporting entity is fully identified. ``entity`` carries
  the whole header at once (its ``cik`` and ``scheme`` are replaced by what
  the instance says) and wins over the three keyword fields.

  ``validation_networks`` keeps the standard taxonomy's prohibition-only
  networks, which :func:`_make_networks` otherwise leaves out.
  """
  report_uri = filing.accession
  main_cik = _normalize_cik(filing.cik)

  concepts: dict[str, Concept] = {}
  periods: dict[str, Period] = {}
  units: dict[str, Unit] = {}
  facts: list[XbrlFact] = []
  namespaces: set[str] = set()

  entity_scheme: str | None = None
  fiscal_year_focus: str | None = None
  fiscal_period_focus: str | None = None
  fiscal_year_end_month: str | None = None
  # Concept local name -> context id -> the values stated there.
  stated_period: dict[str, dict[str, set[str]]] = {}

  tally = _ParseTally()
  rebuilt_contexts = _recoverable_contexts(mx, main_cik)
  redated_contexts, unverified_contexts = _misdated_contexts(mx, rebuilt_contexts)

  for f in mx.facts:
    context = f.context
    context_id = getattr(f, "contextID", None)
    concept = f.concept
    rebuilt: _RebuiltContext | None = None
    redated = redated_contexts.get(context_id or "") if context is not None else None
    if context is None:
      # A rebuilt context is a duration; an instant concept cannot sit in it.
      if getattr(concept, "periodType", None) == "duration":
        rebuilt = rebuilt_contexts.get(context_id or "")
      if rebuilt is None:
        tally.drop("undeclared_context", context_id, f)
        continue
    if concept is None or concept.qname is None:
      tally.drop("undefined_concept", context_id, f)
      continue

    qname_str = str(concept.qname)

    # DEI cover-page fiscal context.
    if qname_str == _DEI_FISCAL_YEAR:
      fiscal_year_focus = _text(f.value) or fiscal_year_focus
    elif qname_str == _DEI_FISCAL_PERIOD:
      fiscal_period_focus = _text(f.value) or fiscal_period_focus
    elif qname_str == _DEI_FISCAL_YEAR_END:
      month = _fiscal_year_end_month(f.value)
      if month is not None:
        fiscal_year_end_month = month

    # Concept (deduped by qname). Full DTS coverage is completed below from
    # dimension members (in _make_dims) and network endpoints (in
    # _make_networks), so abstract headers and axis/member/domain/hypercube
    # concepts also get a Concept with labels + flags.
    _ensure_concept(mx, concepts, namespaces, concept)

    # Period (deduped by content-derived id). Skip facts with invalid dates.
    period = (
      rebuilt.period
      if rebuilt
      else redated.period
      if redated
      else _make_period(context)
    )
    if period is None:
      tally.drop("invalid_period", context_id, f)
      continue
    if period.id not in periods:
      periods[period.id] = period

    # Unit (numeric facts only, deduped by resolved measure id).
    unit_ref: str | None = None
    if f.unit is not None:
      unit = _make_unit(f.unit)
      if unit is not None:
        if unit.id not in units:
          units[unit.id] = unit
        unit_ref = unit.id

    # Entity identity (prefer the context whose CIK is the filer's).
    if rebuilt:
      scheme, raw_cik = rebuilt.scheme, rebuilt.identifier
      rebuilt.facts += 1
    else:
      if redated:
        redated.facts += 1
      scheme, raw_cik = context.entityIdentifier
    norm_cik = _normalize_cik(raw_cik)
    if entity_scheme is None or norm_cik == main_cik:
      entity_scheme = scheme

    is_numeric = f.unit is not None
    numeric_value: float | None = None
    if is_numeric and f.value is not None:
      try:
        numeric_value = float(str(f.value))
      except (ValueError, TypeError):
        numeric_value = None

    raw_value = getattr(f, "value", None)
    undeclared: list[tuple[str, str | None]] = []
    dims = [] if rebuilt else _make_dims(context, mx, concepts, namespaces, undeclared)
    tally.undeclared_members(undeclared)
    local_name = concept.qname.localName
    if local_name in _FILING_PERIOD_FACTS and (rebuilt or not context.qnameDims):
      text = _text(raw_value)
      if text is not None:
        by_context = stated_period.setdefault(local_name, {})
        by_context.setdefault(context_id or "", set()).add(text)
    source_hash = _md5(f)
    if rebuilt:
      source_hash = _orphan_hash(f, source_hash, context_id, unit_ref)
    facts.append(
      XbrlFact(
        id=fact_id(report_uri, source_hash if rebuilt else f.md5sum.value),
        concept_qname=qname_str,
        period_id=period.id,
        unit_id=unit_ref,
        entity_cik=norm_cik,
        entity_scheme=scheme,
        entity_identifier=str(raw_cik),
        dims=dims,
        value_str=_value_str(f),
        raw_value=str(raw_value) if raw_value is not None else None,
        source_hash=source_hash,
        numeric_value=numeric_value,
        decimals=(str(f.decimals) if (is_numeric and f.decimals is not None) else None),
        value_kind="numeric" if is_numeric else "text",
        language=getattr(f, "xmlLang", None),
        is_nil=bool(getattr(f, "isNil", False)),
        provenance=(
          FactProvenance(kind=RECOVERED_CONTEXT, attributed_to="xbrlkit")
          if rebuilt
          else FactProvenance(kind=CORRECTED_CONTEXT, attributed_to="xbrlkit")
          if redated
          else None
        ),
      )
    )

  parse_report = tally.report(rebuilt_contexts, redated_contexts, unverified_contexts)
  if parse_report is not None:
    logger.warning("%s: %s", report_uri, _describe_report(parse_report))

  # Networks last: their arc endpoints (abstract headers, subtotals, hypercube
  # wiring) complete the concept coverage and add their namespaces.
  networks = _make_networks(mx, concepts, namespaces, validation_networks)
  _mark_domain_members(concepts, facts, networks)

  # The filing's own period facts fill only what no other source has set. A usable
  # ``dei`` period end is left to the reader of the cover page.
  dei_period_end = any(
    fact.concept_qname == _DEI_PERIOD_END
    and not fact.dims
    and _iso_date(fact.value_str) is not None
    for fact in facts
  )
  period_end = _iso_date(_stated_value(stated_period, _PERIOD_END_FACT))
  year_end = _iso_date(_stated_value(stated_period, _FINANCIAL_YEAR_END_FACT))
  quarter = _stated_value(stated_period, _REPORTING_QUARTER_FACT)
  updated_filing = filing.model_copy(
    update={
      "report_date": filing.report_date or (None if dei_period_end else period_end),
      "fiscal_year_focus": (
        fiscal_year_focus
        or filing.fiscal_year_focus
        or (str(year_end.year) if year_end else None)
      ),
      "fiscal_period_focus": (
        fiscal_period_focus
        or filing.fiscal_period_focus
        or (
          _half_yearly_period(stated_period, year_end)
          if (quarter or "").lower() == _HALF_YEARLY
          else _REPORTING_QUARTERS.get((quarter or "").lower())
        )
      ),
      "fiscal_year_end_month": (
        fiscal_year_end_month
        or filing.fiscal_year_end_month
        or (f"{year_end.month:02d}" if year_end else None)
      ),
      "taxonomy_namespaces": sorted(set(filing.taxonomy_namespaces) | namespaces),
      "extension_namespace": filing.extension_namespace or _extension_namespace(mx),
    }
  )

  scheme_resolved = entity_scheme or "http://www.sec.gov/CIK"
  if entity is not None:
    resolved_entity = entity.model_copy(
      update={
        "cik": main_cik,
        "scheme": scheme_resolved,
        "legal_name": entity.legal_name or entity.name,
      }
    )
  else:
    resolved_entity = EntityIdentity(
      cik=main_cik,
      scheme=scheme_resolved,
      name=entity_name,
      legal_name=entity_name,
      ein=entity_ein,
      ticker=entity_ticker,
    )

  return XbrlModel(
    filing=updated_filing,
    entity=resolved_entity,
    concepts=concepts,
    periods=list(periods.values()),
    units=list(units.values()),
    facts=facts,
    networks=networks,
    parse_report=parse_report,
  )


@dataclass
class _RebuiltContext:
  """An undeclared context's period and entity, as the parse rebuilt them."""

  period: Period
  start: date
  end: date
  scheme: str | None
  identifier: str
  period_from: list[str]
  entity_from: str
  facts: int = 0


@dataclass
class _RedatedContext:
  """A declared context re-dated to the ``FourD`` period."""

  period: Period
  start: date
  end: date
  filed_start: date
  filed_end: date
  sibling_id: str | None
  facts: int = 0


@dataclass
class _ParseTally:
  """Counts the facts the walk leaves out, by reason and context id."""

  groups: dict[tuple[DropReason, str | None], DroppedFacts] = field(
    default_factory=dict
  )
  undeclared_by_axis: dict[str, UndeclaredMembers] = field(default_factory=dict)
  undeclared_facts: int = 0
  # Every distinct undeclared member per axis, for the count beside the sample.
  undeclared_seen: dict[str, set[str]] = field(default_factory=dict)

  def undeclared_members(self, found: list[tuple[str, str | None]]) -> None:
    """Count one fact's undeclared explicit members, as (axis, member) pairs.

    A member of ``None`` is an explicit member the parse could not read at all:
    it is counted under its axis and in ``unreadable``, and is no member to
    sample or count.
    """
    if not found:
      return
    self.undeclared_facts += 1
    for axis, member in found:
      group = self.undeclared_by_axis.setdefault(axis, UndeclaredMembers(axis=axis))
      group.facts += 1
      if member is None:
        group.unreadable += 1
        continue
      seen = self.undeclared_seen.setdefault(axis, set())
      if member not in seen:
        seen.add(member)
        group.member_count += 1
        if len(group.members) < _DROPPED_CONCEPT_SAMPLE:
          group.members.append(member)

  def drop(self, reason: DropReason, context_id: str | None, fact: Any) -> None:
    group = self.groups.setdefault(
      (reason, context_id), DroppedFacts(reason=reason, context_id=context_id)
    )
    group.facts += 1
    qname = str(getattr(fact, "qname", None) or "")
    if (
      qname
      and qname not in group.concepts
      and len(group.concepts) < _DROPPED_CONCEPT_SAMPLE
    ):
      group.concepts.append(qname)

  def report(
    self,
    rebuilt: dict[str, _RebuiltContext],
    redated: dict[str, _RedatedContext],
    unverified: list[UnverifiedContext],
  ) -> ParseReport | None:
    recovered = [
      RecoveredContext(
        context_id=context_id,
        start=ctx.start,
        end=ctx.end,
        period_id=ctx.period.id,
        facts=ctx.facts,
        period_from=ctx.period_from,
        entity_from=ctx.entity_from,  # pyright: ignore[reportArgumentType]
      )
      for context_id, ctx in rebuilt.items()
      if ctx.facts
    ]
    corrected = [
      CorrectedContext(
        context_id=context_id,
        start=ctx.start,
        end=ctx.end,
        filed_start=ctx.filed_start,
        filed_end=ctx.filed_end,
        period_id=ctx.period.id,
        facts=ctx.facts,
        sibling_id=ctx.sibling_id,
      )
      for context_id, ctx in redated.items()
      if ctx.facts
    ]
    if (
      not self.groups
      and not recovered
      and not corrected
      and not unverified
      and not self.undeclared_facts
    ):
      return None
    return ParseReport(
      dropped=list(self.groups.values()),
      recovered_contexts=recovered,
      corrected_contexts=corrected,
      unverified_contexts=unverified,
      undeclared_member_facts=self.undeclared_facts,
      undeclared_members=list(self.undeclared_by_axis.values()),
    )


def _describe_report(report: ParseReport) -> str:
  """One line for the log: what was dropped and what was rebuilt."""
  parts: list[str] = []
  if report.dropped:
    by_reason: dict[str, int] = {}
    for group in report.dropped:
      by_reason[group.reason] = by_reason.get(group.reason, 0) + group.facts
    parts.append(
      f"{report.dropped_facts} fact(s) dropped ("
      + ", ".join(f"{reason}: {count}" for reason, count in by_reason.items())
      + ")"
    )
  if report.recovered_contexts:
    parts.append(
      f"{report.recovered_facts} fact(s) placed in rebuilt context(s) "
      + ", ".join(r.context_id for r in report.recovered_contexts)
    )
  if report.corrected_contexts:
    parts.append(
      f"{report.corrected_facts} fact(s) re-dated to the FourD period in context(s) "
      + ", ".join(c.context_id for c in report.corrected_contexts)
    )
  if report.unverified_contexts:
    parts.append(
      "context(s) dated as OneD and left as filed, unverified: "
      + ", ".join(u.context_id for u in report.unverified_contexts)
    )
  if report.undeclared_members:
    parts.append(
      f"{report.undeclared_member_facts} fact(s) placed under undeclared member(s) ("
      + ", ".join(
        f"{u.axis}: {u.facts}"
        + (
          f", {u.unreadable} with a member that could not be read"
          if u.unreadable
          else ""
        )
        for u in report.undeclared_members
      )
      + ")"
    )
  return "; ".join(parts)


def _stated_value(
  stated: dict[str, dict[str, set[str]]], local_name: str
) -> str | None:
  """The one value the filing states for ``local_name``, or ``None``.

  The reported column's (``OneD``) wins. Without one, every context that states
  it must agree; otherwise there is no telling which is the filing's.
  """
  by_context = stated.get(local_name, {})
  values = by_context.get(_REPORTED_CONTEXT) or set().union(*by_context.values())
  return next(iter(values)) if len(values) == 1 else None


def _reported_period(
  stated: dict[str, dict[str, set[str]]],
) -> tuple[date, date] | None:
  """The start and end of the period the filing reports, or ``None``.

  Both dates come from one context. The reported column's (``OneD``) wins, and
  is never completed from another. Without it, every context that states either
  date must state the same two.
  """
  starts = stated.get(_PERIOD_START_FACT, {})
  ends = stated.get(_PERIOD_END_FACT, {})
  contexts = starts.keys() | ends.keys()
  if _REPORTED_CONTEXT in contexts:
    contexts = {_REPORTED_CONTEXT}
  periods: set[tuple[str, str]] = set()
  for context_id in contexts:
    start, end = starts.get(context_id, set()), ends.get(context_id, set())
    if len(start) != 1 or len(end) != 1:
      return None
    periods.add((next(iter(start)), next(iter(end))))
  if len(periods) != 1:
    return None
  first, last = (_iso_date(value) for value in periods.pop())
  return (first, last) if first and last else None


def _about(days: int, expected: int) -> bool:
  return abs(days - expected) <= _PERIOD_TOLERANCE_DAYS


def _half_yearly_period(
  stated: dict[str, dict[str, set[str]]], year_end: date | None
) -> str | None:
  """The fiscal period of a filing that calls its period half yearly.

  Six months are ``H1`` or ``H2`` and three months are a quarter, placed by how
  far the period ends before the financial year does. ``None`` for any other
  length or place, or without the dates to tell.
  """
  period = _reported_period(stated)
  if period is None or year_end is None:
    return None
  start, end = period
  length = (end - start).days + 1
  to_year_end = (year_end - end).days
  if _about(length, _HALF_YEAR_DAYS):
    places = {"H1": _HALF_YEAR_DAYS, "H2": 0}
  elif _about(length, _QUARTER_DAYS):
    places = {"Q1": 274, "Q2": _HALF_YEAR_DAYS, "Q3": _QUARTER_DAYS, "Q4": 0}
  else:
    return None
  return next(
    (name for name, days in places.items() if _about(to_year_end, days)), None
  )


def _recoverable_contexts(mx: ModelXbrl, filing_id: str) -> dict[str, _RebuiltContext]:
  """Rebuild the contexts the instance references but never declares.

  Some filings name a context id on most of their facts and declare no
  ``<xbrli:context>`` for it; Arelle loads those facts with no context. A
  context is rebuilt only when the filing states its period itself: exactly
  one start date and one end date reported under that same id (see
  ``_REPORTING_PERIOD_FACTS``). The period is never taken from a declared
  sibling context — the same filings date some of those wrongly.

  The entity is the one every declared context names. When the declared
  contexts disagree nothing is rebuilt; when the instance declares none,
  ``filing_id`` (the caller's identifier for the filer) stands in, with no
  scheme. A rebuilt context has no dimensions.
  """
  orphans = [f for f in mx.facts if f.context is None and getattr(f, "contextID", None)]
  if not orphans:
    return {}

  entities = {c.entityIdentifier for c in (mx.contexts or {}).values()}
  if len(entities) > 1:
    return {}
  if entities:
    scheme, identifier = next(iter(entities))
    entity_from = "declared_contexts"
  else:
    scheme, identifier, entity_from = None, filing_id, "filing"

  stated: dict[str, dict[str, dict[date, str]]] = {}
  for f in orphans:
    qname = getattr(f, "qname", None)
    local = getattr(qname, "localName", None)
    if not any(local in pair for pair in _REPORTING_PERIOD_FACTS):
      continue
    value = _iso_date(getattr(f, "value", None))
    if value is not None:
      stated.setdefault(f.contextID, {}).setdefault(local, {})[value] = str(qname)

  rebuilt: dict[str, _RebuiltContext] = {}
  for context_id, by_name in stated.items():
    for start_name, end_name in _REPORTING_PERIOD_FACTS:
      starts, ends = by_name.get(start_name, {}), by_name.get(end_name, {})
      if len(starts) != 1 or len(ends) != 1:
        continue
      (start, start_qname), (end, end_qname) = (
        next(iter(starts.items())),
        next(iter(ends.items())),
      )
      if start > end:
        continue
      rebuilt[context_id] = _RebuiltContext(
        period=duration_period(start, end),
        start=start,
        end=end,
        scheme=scheme,
        identifier=str(identifier),
        period_from=[start_qname, end_qname],
        entity_from=entity_from,
      )
      break
  return rebuilt


def _misdated_contexts(
  mx: ModelXbrl, rebuilt: dict[str, _RebuiltContext]
) -> tuple[dict[str, _RedatedContext], list[UnverifiedContext]]:
  """Find the ``Four…D`` contexts that carry ``OneD``'s quarter dates.

  Some filings date a ``Four<X>D`` context (the year-to-date breakdown) as the
  quarter while it holds the year-to-date figure. A context is a candidate when
  (a) it carries exactly the dates of ``OneD``, whether or not a ``One<X>D``
  sibling exists, and (b) the ``FourD`` period is longer than ``OneD``'s.

  Candidates that share a numeric concept, directly or through other
  candidates, form one group, since one sum covers them. A group is re-dated to
  the ``FourD`` period only as a whole: when (c) every context in it reports a
  numeric concept and, for each such concept, the members sum to the ``FourD``
  total of that same concept with at least one member that is not zero.
  Otherwise the whole group is left as filed and listed as unverified.

  Contexts that no fact references are ignored. The ``OneD`` and ``FourD``
  periods are the declared contexts', else the rebuilt ones; with either
  missing (a first quarter has no ``FourD``) nothing is changed.
  """
  declared = mx.contexts or {}

  def span(context_id: str) -> tuple[date, date] | None:
    context = declared.get(context_id)
    if context is not None:
      period = _make_period(context)
      if period is not None and period.start and period.end:
        return period.start, period.end
      return None
    stated = rebuilt.get(context_id)
    return (stated.start, stated.end) if stated else None

  quarter, year = span("OneD"), span("FourD")
  if quarter is None or year is None or year[1] - year[0] <= quarter[1] - quarter[0]:
    return {}, []

  by_context: dict[str, list[Any]] = defaultdict(list)
  for f in mx.facts:
    by_context[getattr(f, "contextID", None) or ""].append(f)

  candidates: dict[str, str | None] = {}  # context id -> its One<X>D sibling
  for context_id in declared:
    match = _FOUR_D_CONTEXT.match(context_id)
    if match is None or context_id == "FourD" or not by_context.get(context_id):
      continue
    if span(context_id) == quarter:
      sibling_id = f"One{match.group(1)}D"
      exists = sibling_id in declared or sibling_id in rebuilt
      candidates[context_id] = sibling_id if exists else None

  totals: dict[str, set[Decimal]] = defaultdict(set)
  for f in by_context.get("FourD", []):
    value = _decimal(f)
    if value is not None:
      totals[str(f.qname)].add(value)
  members: dict[str, dict[str, Decimal]] = {}
  sums: dict[str, Decimal] = defaultdict(Decimal)
  nonzero: set[str] = set()  # concepts with a member that is not zero
  for context_id in candidates:
    by_concept: dict[str, Decimal] = defaultdict(Decimal)
    for f in by_context[context_id]:
      value = _decimal(f)
      if value is not None:
        by_concept[str(f.qname)] += value
        sums[str(f.qname)] += value
        if value:
          nonzero.add(str(f.qname))
    members[context_id] = by_concept

  redated: dict[str, _RedatedContext] = {}
  unverified: list[UnverifiedContext] = []
  failed: dict[str, list[str]] = {}  # context id -> its concepts that do not tie
  reasons: dict[str, UnverifiedReason] = {}  # context id -> why it does not tie
  for context_id, concepts in members.items():
    missing = [q for q in concepts if not totals.get(q)]
    differing = [q for q in concepts if totals.get(q) and sums[q] not in totals[q]]
    zero = [q for q in concepts if q not in nonzero and sums[q] in totals.get(q, set())]
    failed[context_id] = differing + missing + zero
    if not concepts:
      reasons[context_id] = "no_numeric_facts"
    elif differing:
      reasons[context_id] = "sum_mismatch"
    elif missing:
      reasons[context_id] = "no_total"
    elif zero:
      reasons[context_id] = "all_zero"

  blocking: dict[str, list[str]] = {}  # context id -> what holds its group back
  for group in _linked_by_concept(members):
    if any(c in reasons for c in group):
      held = list(dict.fromkeys(q for c in group for q in failed[c]))
      blocking.update((c, held) for c in group)

  # Both lists keep the order in which the instance declares the contexts.
  for context_id, sibling_id in candidates.items():
    if context_id not in blocking:
      redated[context_id] = _RedatedContext(
        period=duration_period(*year),
        start=year[0],
        end=year[1],
        filed_start=quarter[0],
        filed_end=quarter[1],
        sibling_id=sibling_id,
      )
      continue
    unverified.append(
      UnverifiedContext(
        context_id=context_id,
        start=quarter[0],
        end=quarter[1],
        facts=len(by_context[context_id]),
        reason=reasons.get(context_id, "group_not_tied"),
        concepts=failed[context_id] or blocking[context_id],
      )
    )
  return redated, unverified


def _linked_by_concept(members: dict[str, dict[str, Decimal]]) -> list[list[str]]:
  """Group context ids that share a concept, directly or through one another."""
  groups: list[tuple[list[str], set[str]]] = []
  for context_id, by_concept in members.items():
    ids, concepts = [context_id], set(by_concept)
    apart: list[tuple[list[str], set[str]]] = []
    for other_ids, other_concepts in groups:
      if other_concepts.isdisjoint(by_concept):
        apart.append((other_ids, other_concepts))
      else:
        ids += other_ids
        concepts |= other_concepts
    groups = [*apart, (ids, concepts)]
  return [ids for ids, _ in groups]


def _decimal(fact: Any) -> Decimal | None:
  """A numeric fact's value as a ``Decimal``, or ``None``."""
  if getattr(fact, "unit", None) is None or getattr(fact, "isNil", False):
    return None
  try:
    return Decimal(str(fact.value).strip())
  except (InvalidOperation, ValueError):
    return None


def _orphan_hash(
  fact: Any, arelle_hash: str | None, context_id: str | None, unit_ref: str | None
) -> str:
  """A hash for a fact Arelle loaded with no context.

  Arelle hashes such a fact by its qname alone — the value, language, nil and
  unit only enter beside a context — so every orphan of one concept shares a
  hash. This folds in what Arelle would have, with the context id standing
  where the context's own hash goes.
  """
  parts = [
    arelle_hash or "",
    context_id or "",
    getattr(fact, "xmlLang", None) or "",
    "nil" if getattr(fact, "isNil", False) else str(getattr(fact, "value", "") or ""),
    unit_ref or "",
  ]
  return hashlib.md5("|".join(parts).encode(), usedforsecurity=False).hexdigest()


def _iso_date(value: Any) -> date | None:
  """An ISO date from a fact's lexical value, or ``None``."""
  try:
    return _to_date(date.fromisoformat(str(value).strip()[:10]))
  except ValueError:
    return None


def _ensure_concept(
  mx: ModelXbrl,
  concepts: dict[str, Concept],
  namespaces: set[str],
  concept: Any,
) -> None:
  """Register a concept (deduped by qname) with its namespace, if valid.

  The single collection point for every concept the slice touches — reported
  facts, dimension axes/members, and network-arc endpoints — so DTS coverage is
  complete rather than fact-driven.
  """
  if concept is None:
    return
  qname = getattr(concept, "qname", None)
  if qname is None:
    return
  qname_str = str(qname)
  if qname_str in concepts:
    return
  concepts[qname_str] = _make_concept(mx, concept)
  concept_ns = getattr(qname, "namespaceURI", None)
  if concept_ns:
    namespaces.add(concept_ns)


def _make_concept(mx: ModelXbrl, concept: Any) -> Concept:
  """Build a :class:`Concept` from an Arelle ``ModelConcept``."""
  qname = concept.qname
  document = getattr(concept, "document", None)
  namespace = getattr(qname, "namespaceURI", None) or (
    getattr(document, "targetNamespace", None) if document else None
  )

  subgroup = getattr(concept, "substitutionGroupQname", None)
  type_qname = getattr(concept, "typeQname", None)
  labels, pref_label = _make_labels(mx, concept)
  references = _make_references(mx, concept)

  return Concept(
    qname=str(qname),
    namespace=namespace or "",
    name=qname.localName,
    period_type=_period_type(getattr(concept, "periodType", None)),
    balance=_balance(getattr(concept, "balance", None)),
    is_abstract=bool(getattr(concept, "isAbstract", False)),
    is_numeric=bool(getattr(concept, "isNumeric", False)),
    is_textblock=bool(getattr(concept, "isTextBlock", False)),
    is_hypercube_item=bool(getattr(concept, "isHypercubeItem", False)),
    is_dimension_item=bool(getattr(concept, "isDimensionItem", False)),
    is_shares=bool(getattr(concept, "isShares", False)),
    is_integer=bool(getattr(concept, "isInteger", False)),
    is_fraction=bool(getattr(concept, "isFraction", False)),
    substitution_group=str(subgroup) if subgroup is not None else None,
    substitution_group_namespace=(
      getattr(subgroup, "namespaceURI", None) if subgroup is not None else None
    ),
    item_type=type_qname.localName if type_qname is not None else None,
    nice_type=getattr(concept, "niceType", None) or None,
    item_type_qname=str(type_qname) if type_qname is not None else None,
    item_type_namespace=(
      getattr(type_qname, "namespaceURI", None) if type_qname is not None else None
    ),
    base_xsd_type=getattr(concept, "baseXsdType", None) or None,
    nillable=str(getattr(concept, "nillable", "false")).lower() == "true",
    is_text_fact=bool(
      getattr(getattr(concept, "type", None), "isOimTextFactType", False)
    ),
    pref_label=pref_label,
    labels=labels,
    references=references,
  )


def _mark_domain_members(
  concepts: dict[str, Concept], facts: list[XbrlFact], networks: list[Network]
) -> None:
  """Set ``is_domain_member`` on the concepts the filing uses as dimension members.

  That is an explicit member on a fact's context, a domain or member in a
  dimension's tree in the definition linkbase, or a dimension's default. A
  default must be a member of the domain (XBRL Dimensions 2.7.1), so its
  descendants are reached from there and no tree is walked from the default
  itself: under it may sit a primary-item hierarchy. Arelle's ``isDomainMember``
  is not read: in XDT any primary item may stand in a domain, so it is true of
  every line item and presentation header too.
  """
  members = {d.member_qname for f in facts for d in f.dims if d.member_qname}
  arcs: dict[tuple[str, str, str], list[Arc]] = defaultdict(list)
  queue: list[tuple[str, str]] = []
  for network in networks:
    if network.kind != "definition":
      continue
    for arc in network.arcs:
      arcs[(network.role_uri, arc.arcrole or "", arc.from_qname)].append(arc)
      if arc.arcrole == XbrlConst.dimensionDomain:
        queue.append((arc.to_qname, arc.target_role or network.role_uri))
      elif arc.arcrole == XbrlConst.dimensionDefault:
        members.add(arc.to_qname)
  seen: set[tuple[str, str]] = set()
  while queue:
    member, role = queue.pop()
    if (member, role) in seen:
      continue
    seen.add((member, role))
    members.add(member)
    for arc in arcs.get((role, XbrlConst.domainMember, member), []):
      queue.append((arc.to_qname, arc.target_role or role))
  for qname in members:
    concept = concepts.get(qname)
    if concept is None or concept.is_dimension_item or concept.is_hypercube_item:
      continue
    concept.is_domain_member = True


def _make_references(mx: ModelXbrl, concept: Any) -> list[Reference]:
  """Collect a concept's reference-linkbase entries, one per reference part."""
  references: list[Reference] = []
  rel_set = mx.relationshipSet(XbrlConst.conceptReference)
  for rel in rel_set.fromModelObject(concept):
    ref_obj = rel.toModelObject
    if ref_obj is None:
      continue
    role = getattr(ref_obj, "role", None)
    for part in ref_obj.iterchildren():
      value = getattr(part, "stringValue", None)
      if value is None:
        continue
      references.append(Reference(value=str(value), role=role))
  return references


def _md5(fact: Any) -> str | None:
  """Arelle's MD5 of a fact, as a hex string, when it carries one."""
  digest = getattr(fact, "md5sum", None)
  value = getattr(digest, "value", None) if digest is not None else None
  return str(value) if value else None


def _extension_namespace(mx: ModelXbrl) -> str | None:
  """The filer's own taxonomy namespace: the schema shipped with the filing, as
  opposed to the standard taxonomies fetched by URL.

  EDGAR ships it beside the report, in one flat directory. A report package
  (ESEF, and any filing under the Report Package specification) ships it
  elsewhere in the package: the report is under ``reports/`` and the schema
  under a directory named for the filer's domain.
  """
  model_document = getattr(mx, "modelDocument", None)
  filing_dir = getattr(model_document, "filepathdir", None)
  if not filing_dir:
    return None
  namespace_docs = getattr(mx, "namespaceDocs", None) or {}
  for namespace, docs in namespace_docs.items():
    if not docs:
      continue
    if getattr(docs[0], "filepathdir", None) == filing_dir:
      return str(namespace)

  package = _report_package_root(filing_dir)
  if package is None:
    return None
  marker = f"/{package}/"
  shipped = {
    str(namespace)
    for namespace, docs in namespace_docs.items()
    if docs and marker in _posix(getattr(docs[0], "filepath", None))
  }
  if len(shipped) > 1:
    # A package that ships more than one schema: the one the report itself
    # references is the filer's entry point.
    shipped &= _referenced_namespaces(model_document)
  return shipped.pop() if len(shipped) == 1 else None


def _posix(path: Any) -> str:
  return str(path or "").replace("\\", "/")


def _report_package_root(filing_dir: str) -> str | None:
  """The name of a report package's top-level directory, given the directory
  a report inside it sits in (``<root>/reports`` or below); ``None`` when the
  report is not laid out as a report package."""
  parts = [part for part in _posix(filing_dir).split("/") if part]
  for index in range(len(parts) - 1, 0, -1):
    if parts[index] == "reports":
      return parts[index - 1]
  return None


def _referenced_namespaces(model_document: Any) -> set[str]:
  """Namespaces of the schemas a report references directly. An inline
  document set is one step removed from them, so two levels are walked."""
  found: set[str] = set()
  level = [model_document]
  for _ in range(2):
    following: list[Any] = []
    for doc in level:
      for ref in getattr(doc, "referencesDocument", None) or {}:
        namespace = getattr(ref, "targetNamespace", None)
        if namespace:
          found.add(str(namespace))
        else:
          following.append(ref)
    level = following
  return found


def _make_labels(mx: ModelXbrl, concept: Any) -> tuple[list[Label], str | None]:
  """Collect a concept's label-linkbase entries + its standard label."""
  labels: list[Label] = []
  pref_label: str | None = None
  rel_set = mx.relationshipSet(XbrlConst.conceptLabel)
  for rel in rel_set.fromModelObject(concept):
    label_obj = rel.toModelObject
    if label_obj is None:
      continue
    role = getattr(label_obj, "role", None)
    value = getattr(label_obj, "text", None)
    labels.append(
      Label(
        value=value,
        role=role,
        language=getattr(label_obj, "xmlLang", None),
      )
    )
    if role == XbrlConst.standardLabel and pref_label is None:
      pref_label = value or ""
  if pref_label is None and labels:
    pref_label = labels[0].value or ""
  return labels, pref_label


def _make_period(context: Any) -> Period | None:
  """Build a :class:`Period` from a fact context, or ``None`` if invalid.

  Arelle stores instant/end datetimes as the exclusive next midnight, so both
  are rolled back one day to recover the reported date.
  """
  if context.isInstantPeriod:
    end = _to_date(context.instantDatetime - timedelta(1))
    return instant_period(end) if end else None
  if context.isStartEndPeriod:
    start = _to_date(context.startDatetime)
    end = _to_date(context.endDatetime - timedelta(1))
    return duration_period(start, end) if start and end else None
  if context.isForeverPeriod:
    return forever_period()
  return None


def _make_unit(unit: Any) -> Unit | None:
  """Build a :class:`Unit` from an Arelle ``ModelUnit``."""
  if unit.isSingleMeasure:
    token, uri = _measure_token(unit.measures[0][0])
    return Unit(id=unit_id(uri), measure=token, uri=uri)
  if unit.isDivide:
    num_token, num_uri = _measure_token(unit.measures[0][0])
    den_token, den_uri = _measure_token(unit.measures[1][0])
    return Unit(
      id=unit_id(f"{num_uri}/{den_uri}"),
      measure=f"{num_token}/{den_token}",
      uri=f"{num_uri}/{den_uri}",
      numerator_uri=num_uri,
      denominator_uri=den_uri,
    )
  return None


def _measure_token(qname: Any) -> tuple[str, str]:
  """Resolve a measure QName to ``(prefix:localName, namespace#localName)``."""
  local = qname.localName
  namespace = getattr(qname, "namespaceURI", None) or ""
  prefix = getattr(qname, "prefix", None)
  token = f"{prefix}:{local}" if prefix else local
  uri = f"{namespace}#{local}" if namespace else local
  return token, uri


def _make_dims(
  context: Any,
  mx: ModelXbrl,
  concepts: dict[str, Concept],
  namespaces: set[str],
  undeclared: list[tuple[str, str | None]] | None = None,
) -> list[DimQualifier]:
  """Extract explicit + typed dimensional qualifiers from a fact context.

  Registers each axis (and explicit member) as a full :class:`Concept` so the
  serializer can label them, and records segment-vs-scenario per dimension.

  A member the filing names and the taxonomy never declares resolves to no
  Arelle concept: its qname is read from the instance (Arelle's ``memberQname``) and kept as
  filed, with a minimal concept registered for it (see
  ``_register_undeclared_member``), and ``(axis, member)`` is appended to
  ``undeclared`` so the parse can count it. An explicit member Arelle reads no
  qname for at all (a prefix the instance never declares) stays an explicit
  dimension with no member, and is appended as ``(axis, None)`` so the parse
  counts it under its axis too.
  """
  # segDimValues / scenDimValues are keyed by the *axis ModelConcept*, not the
  # QName, so segment/scenario is tested against mem.dimension (the axis concept).
  seg = set(getattr(context, "segDimValues", {}) or {})
  scen = set(getattr(context, "scenDimValues", {}) or {})
  dims: list[DimQualifier] = []
  for dim, mem in context.qnameDims.items():
    axis_concept = getattr(mem, "dimension", None)
    _ensure_concept(mx, concepts, namespaces, axis_concept)
    member_qname: str | None = None
    if mem.isExplicit:
      member = getattr(mem, "member", None)
      _ensure_concept(mx, concepts, namespaces, member)
      if member is not None and member.qname is not None:
        member_qname = str(member.qname)
      else:
        filed = getattr(mem, "memberQname", None)
        if filed is not None:
          member_qname = str(filed)
          _register_undeclared_member(concepts, namespaces, filed)
          if undeclared is not None:
            undeclared.append((str(dim), member_qname))
        elif undeclared is not None:
          undeclared.append((str(dim), None))
    dims.append(
      DimQualifier(
        axis_qname=str(dim),
        member_qname=member_qname,
        typed_value=mem.stringValue if mem.isTyped else None,
        is_explicit=bool(mem.isExplicit),
        axis_type=(
          "segment"
          if axis_concept in seg
          else "scenario"
          if axis_concept in scen
          else None
        ),
      )
    )
  return dims


def _register_undeclared_member(
  concepts: dict[str, Concept], namespaces: set[str], filed: Any
) -> None:
  """Register the concept for a member the taxonomy never declares.

  The model holds a :class:`Concept` for every qname the slice touches, and the
  serializers read an explicit member through it. Only what the filing states is
  set: the qname, its namespace and its name, and the concept is marked
  ``is_undeclared`` so an information block can take the member on an axis it
  holds. It is also marked ``is_domain_member``: the filing uses it as an explicit
  member, which is what the role means, so the serializers write it as a member
  (``elementType: member``) and not as a plain concept. It is not marked abstract,
  because the taxonomy never says so. Every other field stays at the model
  default; nothing the taxonomy would say (a label, a period type, a type) is
  invented.
  """
  qname = str(filed)
  if qname in concepts:
    return
  namespace = getattr(filed, "namespaceURI", None) or ""
  concepts[qname] = Concept(
    qname=qname,
    namespace=namespace,
    name=filed.localName,
    is_undeclared=True,
    is_domain_member=True,
  )
  if namespace:
    namespaces.add(namespace)


def _is_concept(obj: Any) -> bool:
  """Whether an arc endpoint is a concept, as opposed to a linkbase resource
  (a formula's assertion, a variable, a filter)."""
  from arelle.ModelDtsObject import ModelConcept

  return isinstance(obj, ModelConcept)


def _shipped_with_filing(mx: ModelXbrl) -> Any:
  """A test for whether a document is one the filing shipped, as opposed to a
  standard taxonomy's fetched by URL. Says yes to everything when the filing's
  own location is unknown, so nothing is ever taken for the taxonomy's on a
  guess."""
  filing_dir = _posix(getattr(getattr(mx, "modelDocument", None), "filepathdir", None))
  if not filing_dir:
    return lambda doc: True
  package = _report_package_root(filing_dir)
  marker = f"/{package}/" if package else None

  def shipped(doc: Any) -> bool:
    path = _posix(getattr(doc, "filepath", None))
    if not path:
      return False
    if path.rsplit("/", 1)[0] == filing_dir:
      return True
    return marker is not None and marker in path

  return shipped


@dataclass
class _RoleTables:
  """What one role's dimensional arcs declare, gathered to tell a table that
  can hold a fact from one that cannot."""

  kinds: set[str] = field(default_factory=set)
  has_table: bool = False  # a line item is tied to a hypercube
  dimensions: set[str] = field(default_factory=set)
  # Dimensions a fact could use: one with a domain here, one whose domain is
  # declared in another role, or a typed one, which needs no domain.
  usable: set[str] = field(default_factory=set)
  is_the_filings: bool = False  # the filing wrote at least one of its arcs

  @property
  def only_prohibits(self) -> bool:
    """Whether the role's networks say only what may *not* be reported.

    A hypercube whose dimensions have no domain admits no member, so no fact
    can be reported against it: tying line items to one is a way of forbidding
    dimensions on them. A role that declares only such tables, and no
    presentation or calculation network, lays out nothing of the report. It
    is a validation rule written as a network.
    """
    return (
      self.kinds == {"definition"}
      and self.has_table
      and bool(self.dimensions)
      and not self.usable
    )

  def note(self, arcrole: str, relationship: Any) -> None:
    if arcrole in (XbrlConst.all, XbrlConst.notAll):
      self.has_table = True
    elif arcrole == XbrlConst.hypercubeDimension:
      dimension = relationship.toModelObject
      name = str(dimension.qname)
      self.dimensions.add(name)
      if getattr(relationship, "targetRole", None) or getattr(
        dimension, "isTypedDimension", False
      ):
        self.usable.add(name)
    elif arcrole == XbrlConst.dimensionDomain:
      self.usable.add(str(relationship.fromModelObject.qname))


def _make_networks(
  mx: ModelXbrl,
  concepts: dict[str, Concept],
  namespaces: set[str],
  validation_networks: bool = False,
) -> list[Network]:
  """Enumerate presentation/calculation/definition networks from base sets.

  Registers every arc endpoint as a :class:`Concept` (completing DTS coverage
  for abstract headers, subtotals, and dimensional wiring) and stamps each arc
  with its specific ``arcrole`` so definition networks stay distinguishable.

  A network relates concepts. An arc whose end is a linkbase resource belongs
  to the formula linkbase (an assertion and its variables and filters), which
  no reader of a report walks, and is never part of a network here.

  A role that only prohibits (:attr:`_RoleTables.only_prohibits`) and that the
  filing did not write a single arc of is the standard taxonomy's own
  validation rule, the same in every filing made under it; ESEF's two, which
  forbid dimensions on every line item unless a table allows them, are some
  fifteen thousand arcs and most of the taxonomy's concepts. It is left out
  unless ``validation_networks`` asks for it.
  """
  shipped = _shipped_with_filing(mx)
  found: list[tuple[str, str, NetworkKind, Any, list[Any]]] = []
  roles: dict[str, _RoleTables] = {}
  seen: set[tuple[str, str]] = set()

  for base_set_key in mx.baseSets.keys():
    arcrole = base_set_key[0]
    role_uri = base_set_key[1]
    if not isinstance(arcrole, str) or not isinstance(role_uri, str):
      continue
    if role_uri in ROLES_FILTERED:
      continue
    kind = _classify_arcrole(arcrole)
    if kind is None:
      continue
    key = (arcrole, role_uri)
    if key in seen:
      continue
    seen.add(key)

    rels = mx.relationshipSet(arcrole, role_uri)
    if rels is None:
      continue

    kept = []
    role = roles.setdefault(role_uri, _RoleTables())
    for r in rels.modelRelationships:
      frm = r.fromModelObject
      to = r.toModelObject
      if frm is None or to is None or frm.qname is None or to.qname is None:
        continue
      if not (_is_concept(frm) and _is_concept(to)):
        continue
      kept.append(r)
      role.note(arcrole, r)
      if not role.is_the_filings and shipped(getattr(r, "modelDocument", None)):
        role.is_the_filings = True
    if not kept:
      continue
    role.kinds.add(kind)
    found.append((arcrole, role_uri, kind, rels, kept))

  networks: list[Network] = []
  for arcrole, role_uri, kind, rels, kept in found:
    role = roles[role_uri]
    if not validation_networks and not role.is_the_filings and role.only_prohibits:
      continue
    roots = set(rels.rootConcepts or [])
    is_calc = kind == "calculation"
    arcs: list[Arc] = []
    for r in kept:
      frm = r.fromModelObject
      to = r.toModelObject
      _ensure_concept(mx, concepts, namespaces, frm)
      _ensure_concept(mx, concepts, namespaces, to)
      weight = r.weight if is_calc else None
      arcs.append(
        Arc(
          from_qname=str(frm.qname),
          to_qname=str(to.qname),
          arcrole=arcrole,
          order=float(r.order) if r.order is not None else None,
          weight=float(weight) if weight is not None else None,
          preferred_label=getattr(r, "preferredLabel", None),
          is_root=frm in roots,
          target_role=getattr(r, "targetRole", None) or None,
        )
      )
    networks.append(
      Network(
        role_uri=role_uri,
        definition=_role_definition(mx, role_uri),
        kind=kind,
        arcs=arcs,
        role_id=_role_id(mx, role_uri),
      )
    )
  return networks


def _value_str(fact: object) -> str | None:
  """The fact's value as text, preferring Arelle's typed value.

  ``xValue`` has XML Schema whitespace processing applied, so a token-typed
  fact tagged as ``"2024 "`` reads back as ``"2024"``. Raw ``value`` does not,
  and Arelle's own OIM writer uses ``xValue`` for exactly this reason. Numeric
  facts keep the raw text: their canonical formatting is decided downstream
  from ``numeric_value``, and ``xValue`` is a ``Decimal`` whose ``str`` would
  not match what the filing reported.
  """
  value = getattr(fact, "value", None)
  if value is None:
    return None
  if fact.unit is None:  # non-numeric
    typed = getattr(fact, "xValue", None)
    if isinstance(typed, str):
      return typed
  return str(value)


def _classify_arcrole(arcrole: str) -> NetworkKind | None:
  """Map an arcrole to a linkbase kind, or ``None`` to skip it.

  Calculations 1.1 (the 2023 ``summation-item`` arcrole) is the calculation
  linkbase as much as the 2003 one is: a filer that adopted it declares the
  same roll-ups under the newer arcrole, and reading those as definition
  arcs left every such filing with no calculation network and no footing.

  Arelle's own name for a group of base sets (:func:`xbrlkit.model.is_arcrole`)
  is skipped: read as a definition network, ``XBRL-dimensions`` repeated every
  dimensional relationship of its role.
  """
  if not is_arcrole(arcrole):
    return None
  if arcrole == XbrlConst.parentChild:
    return "presentation"
  if arcrole in (XbrlConst.summationItem, XbrlConst.summationItem11):
    return "calculation"
  if arcrole in (XbrlConst.conceptLabel, XbrlConst.conceptReference):
    return None
  return "definition"


def _role_definition(mx: ModelXbrl, role_uri: str) -> str | None:
  """Human-readable definition for an extended link role, if declared."""
  role_types = mx.roleTypes.get(role_uri)
  if not role_types:
    return None
  return getattr(role_types[0], "definition", None)


def _role_id(mx: ModelXbrl, role_uri: str) -> str | None:
  """The ``id`` of the role's ``<link:roleType>`` declaration, if any."""
  role_types = mx.roleTypes.get(role_uri)
  if not role_types:
    return None
  role_id = getattr(role_types[0], "id", None)
  return str(role_id) if role_id else None


def _to_date(value: Any) -> date | None:
  """Coerce an Arelle datetime to a validated ``date`` (or ``None``)."""
  try:
    resolved = value.date() if isinstance(value, datetime) else value
  except Exception:
    return None
  if not isinstance(resolved, date):
    return None
  if resolved.year < 1900 or resolved.year > 2100:
    return None
  return resolved


def _normalize_cik(raw: Any) -> str:
  """Zero-pad a numeric CIK to 10 digits; pass every other id through.

  A CIK is at most ten digits. A longer run of digits is another scheme's
  identifier (an LEI can be all digits) and is left exactly as written.
  """
  text = str(raw)
  if text.isdigit() and len(text) <= 10:
    return text.lstrip("0").zfill(10)
  return text


def _period_type(value: Any) -> str | None:
  """Guard an Arelle period type to the model's allowed literals."""
  return value if value in ("instant", "duration", "forever") else None


def _balance(value: Any) -> str | None:
  """Guard an Arelle balance to the model's allowed literals."""
  return value if value in ("debit", "credit") else None


def _text(value: Any) -> str | None:
  """Return a stripped string form of a fact value, or ``None``."""
  if value is None:
    return None
  text = str(value).strip()
  return text or None


def _fiscal_year_end_month(value: Any) -> str | None:
  """Parse the two-digit month from a ``--MM-DD`` fiscal-year-end value."""
  text = str(value) if value is not None else ""
  if text.startswith("--") and len(text) >= 5:
    month = text[2:4]
    if month.isdigit():
      return month
  return None
