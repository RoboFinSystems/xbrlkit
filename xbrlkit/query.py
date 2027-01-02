"""In-memory SPARQL over a ``holon.jsonld`` — the query side of the round trip.

The holon *is* the queryable graph: parse the dataset-form JSON-LD back into an
:class:`rdflib.Graph` (all named graphs unioned, exactly as the viewer reads
them) and run SPARQL over it. No triplestore, no server — the serialization
carries the semantics and answers questions directly in memory.

:func:`fact_grid` is a faithful transliteration of the SEC ``build-fact-grid`` /
``financial-statement-analysis`` semantics against one filing: match facts by
element qname, keep only **consolidated** totals (``NOT EXISTS { ?f
rs:dimension }`` — the RDF equivalent of ``Fact.has_dimensions = false``),
optionally filter by period end date and period type, then dedup ``(qname,
end)`` keeping the newest and order by end date descending. Because dimensions
are first-class here, the same graph can *also* answer dimensional questions the
MCP tools never expose — but parity is defined on the consolidated slice.

:func:`run_sparql` runs any read-only query a caller writes, over one holon or
several loaded together (:func:`load_holons`). Each holon keeps its own named
graphs (``<report>#scene``, ``#projection``, ``#boundary``, and ``#lineage``
when it carries one), and a query with no ``GRAPH`` clause reads all of them at
once; ``GRAPH`` narrows it to one report or one kind of graph. Holons loaded
together are a union, not a merge: they share the IRIs of the standard
taxonomy's elements and nothing else, so a query across reports joins on an
element, or on a value such as a period's dates.

Three refusals before anything runs (:func:`check_sparql`), because the query
layer reads files on this machine and does nothing else:

- **Updates.** ``INSERT``, ``DELETE``, ``LOAD``, ``CLEAR``, ``DROP`` and the
  rest of SPARQL Update.
- **``SERVICE``.** A federated clause sends part of the query to another server.
- **``FROM`` and ``FROM NAMED``.** rdflib would fetch a graph it does not hold
  from the address named, a web address or a local file alike.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rdflib import Dataset, Graph
from rdflib.plugins.sparql.algebra import translateQuery
from rdflib.plugins.sparql.parser import parseQuery, parseUpdate
from rdflib.plugins.sparql.parserutils import CompValue
from rdflib.plugins.sparql.sparql import Query
from rdflib.query import Result

from .deserialize.holon import require_inline_context
from .namespaces import HOLON_VOCAB

RESULT_FORMATS = ("table", "csv", "json")

_CONSOLIDATED_FACTS = (
  f"PREFIX rs: <{HOLON_VOCAB}>"
  + """
PREFIX xbrli: <http://www.xbrl.org/2003/instance#>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
SELECT ?qname ?name ?value ?end ?ptype ?dtype ?measure WHERE {
  ?f a rs:Fact ;
     rs:element ?el ;
     rs:period ?p ;
     rs:numericValue ?value .
  ?el rs:internalId ?qname .
  OPTIONAL { ?el skos:prefLabel ?name }
  ?p xbrli:periodType ?ptype .
  OPTIONAL { ?p xbrli:instant ?inst }
  OPTIONAL { ?p xbrli:endDate ?ed }
  BIND(COALESCE(?ed, ?inst) AS ?end)
  OPTIONAL { ?p rs:durationType ?dtype }
  OPTIONAL { ?f rs:unit ?u . ?u xbrli:measure ?measure }
  FILTER NOT EXISTS { ?f rs:dimension ?dim }
}
"""
)


@dataclass(frozen=True)
class FactRow:
  """One consolidated numeric fact as returned by the query layer."""

  qname: str
  name: str | None
  value: float
  end_date: str | None
  period_type: str
  duration_type: str | None
  measure: str | None


def parse_holon(text: str) -> Graph:
  """Parse dataset-form holon JSON-LD into one queryable graph (graphs unioned).

  Raises :class:`~xbrlkit.deserialize.holon.HolonError` for a holon that uses a
  context it does not carry.
  """
  require_inline_context(text)
  ds = Dataset()
  ds.parse(data=text, format="json-ld")
  g = Graph()
  for s, p, o, _ctx in ds.quads((None, None, None, None)):
    g.add((s, p, o))
  return g


def load_holon(path: str | Path) -> Graph:
  """Load a ``holon.jsonld`` file into one queryable graph."""
  return parse_holon(Path(path).read_text(encoding="utf-8"))


def consolidated_facts(graph: Graph) -> list[FactRow]:
  """Every consolidated (undimensioned) numeric fact in the holon."""
  rows: list[FactRow] = []
  for r in graph.query(_CONSOLIDATED_FACTS):
    rows.append(
      FactRow(
        qname=str(r.qname),  # type: ignore[attr-defined]
        name=str(r.name) if r.name is not None else None,  # type: ignore[attr-defined]
        value=float(r.value),  # type: ignore[attr-defined]
        end_date=_iso(r.end),  # type: ignore[attr-defined]
        period_type=str(r.ptype),  # type: ignore[attr-defined]
        duration_type=str(r.dtype) if r.dtype is not None else None,  # type: ignore[attr-defined]
        measure=str(r.measure) if r.measure is not None else None,  # type: ignore[attr-defined]
      )
    )
  return rows


def fact_grid(
  graph: Graph,
  *,
  elements: list[str] | None = None,
  periods: list[str] | None = None,
  period_type: str | None = None,
) -> list[FactRow]:
  """Consolidated facts filtered by element / period / period type.

  Mirrors the MCP fact-grid contract: ``period_type`` ``"instant"`` keeps
  instant facts; ``"annual"`` / ``"quarterly"`` keep durations of that bucket.
  Rows are deduped on ``(qname, end)`` keeping the newest, ordered end DESC.
  """
  rows = consolidated_facts(graph)
  if elements is not None:
    wanted = set(elements)
    rows = [r for r in rows if r.qname in wanted]
  if periods is not None:
    pset = set(periods)
    rows = [r for r in rows if r.end_date in pset]
  if period_type == "instant":
    rows = [r for r in rows if r.period_type == "instant"]
  elif period_type in ("annual", "quarterly"):
    rows = [r for r in rows if r.duration_type == period_type]

  rows.sort(key=lambda r: r.end_date or "", reverse=True)
  seen: set[tuple[str, str | None]] = set()
  out: list[FactRow] = []
  for r in rows:
    key = (r.qname, r.end_date)
    if key in seen:
      continue
    seen.add(key)
    out.append(r)
  return out


class SparqlError(ValueError):
  """A query that is not valid SPARQL; the message says where."""


class SparqlRefused(SparqlError):
  """A valid request this layer will not run: an update, ``SERVICE``, ``FROM``."""


def parse_holons(texts: Iterable[str]) -> Dataset:
  """Parse one or more dataset-form holons into one dataset, graphs kept apart.

  A query with no ``GRAPH`` clause reads the union of every named graph.
  Raises :class:`~xbrlkit.deserialize.holon.HolonError` for a holon that uses a
  context it does not carry.
  """
  dataset = Dataset(default_union=True)
  for text in texts:
    require_inline_context(text)
    dataset.parse(data=text, format="json-ld")
  return dataset


def load_holons(paths: Iterable[str | Path]) -> Dataset:
  """Load one or more ``holon.jsonld`` files into one dataset for :func:`run_sparql`."""
  return parse_holons(Path(path).read_text(encoding="utf-8") for path in paths)


def check_sparql(query: str) -> Query:
  """Parse a read-only query, or raise for one :func:`run_sparql` will not run.

  Prefixes are the query's own: nothing is declared for it, so a query that
  runs here runs unchanged on any other SPARQL engine.
  """
  try:
    parsed = parseQuery(query)
  except Exception as exc:
    if _is_update(query):
      raise SparqlRefused(
        "Only read-only SPARQL is allowed: SELECT, ASK, CONSTRUCT or DESCRIBE. "
        "A holon is changed by writing a new one, never by an update."
      ) from None
    raise SparqlError(f"Not a valid SPARQL query: {_one_line(exc)}") from None
  try:
    prepared = translateQuery(parsed, None, {})
  except Exception as exc:
    message = _one_line(exc)
    if "namespace prefix" in message:
      message += (
        f". Declare each prefix the query uses, e.g. PREFIX rs: <{HOLON_VOCAB}>"
      )
    raise SparqlError(f"Not a valid SPARQL query: {message}") from None
  algebra = prepared.algebra
  if algebra.get("datasetClause"):
    raise SparqlRefused(
      "FROM and FROM NAMED are not allowed: they would fetch a graph from the "
      "address named. Every loaded holon is already in scope; use "
      "GRAPH <iri> { … } to read one named graph."
    )
  if "ServiceGraphPattern" in _algebra_names(algebra):
    raise SparqlRefused(
      "SERVICE is not allowed: it sends part of the query to another server. "
      "Load the other data as a holon and query them together."
    )
  return prepared


def run_sparql(dataset: Dataset | Graph, query: str) -> Result:
  """Run one read-only SPARQL query over loaded holons.

  The result is rdflib's: iterate a SELECT for its rows (``result.vars`` names
  the columns), read ``askAnswer`` of an ASK, and ``graph`` of a CONSTRUCT or
  DESCRIBE. :func:`format_result` renders any of them as text.
  """
  return dataset.query(check_sparql(query))


def format_result(result: Result, fmt: str = "table") -> str:
  """Render a query result as text.

  A SELECT is a ``table`` (aligned columns, terms by their plain value), ``csv``
  or ``json`` (the two W3C result formats). An ASK is ``true`` or ``false``. A
  CONSTRUCT or DESCRIBE is Turtle whatever ``fmt`` is, since its answer is a
  graph and not rows.
  """
  if fmt not in RESULT_FORMATS:
    raise ValueError(f"unknown format {fmt!r}; one of {', '.join(RESULT_FORMATS)}")
  if result.type in ("CONSTRUCT", "DESCRIBE"):
    return result.graph.serialize(format="turtle").strip() + "\n"
  if fmt == "json":
    return result.serialize(format="json").decode("utf-8") + "\n"
  if result.type == "ASK":
    return ("true" if result.askAnswer else "false") + "\n"
  header = [str(v) for v in result.vars or []]
  rows = [["" if term is None else str(term) for term in row] for row in result]
  return format_rows(header, rows, fmt)


def format_rows(header: list[str], rows: list[list[str]], fmt: str = "table") -> str:
  """Rows of plain text as a ``table`` (aligned columns) or ``csv``.

  The one layout every query command prints, whichever engine answered.
  """
  if fmt == "csv":
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue()
  widths = [len(name) for name in header]
  for row in rows:
    widths = [max(width, len(cell)) for width, cell in zip(widths, row, strict=True)]
  lines = [
    "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True))
    for line in [header, ["-" * width for width in widths], *rows]
  ]
  return "\n".join(line.rstrip() for line in lines) + "\n"


def _is_update(text: str) -> bool:
  try:
    parseUpdate(text)
  except Exception:
    return False
  return True


def _algebra_names(node: Any, found: set[str] | None = None) -> set[str]:
  """Every algebra node name under ``node``, wherever it is nested."""
  found = set() if found is None else found
  if isinstance(node, CompValue):
    found.add(node.name)
    for value in node.values():
      _algebra_names(value, found)
  elif isinstance(node, Mapping):
    for value in node.values():
      _algebra_names(value, found)
  elif isinstance(node, (list, tuple, set, frozenset)):
    for value in node:
      _algebra_names(value, found)
  return found


def _one_line(exc: Exception) -> str:
  return " ".join(str(exc).split()) or type(exc).__name__


def _iso(node: object) -> str | None:
  """Render a date/dateTime literal (or any node) as an ISO string."""
  if node is None:
    return None
  py = getattr(node, "toPython", lambda: node)()
  return py.isoformat() if hasattr(py, "isoformat") else str(py)
