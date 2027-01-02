"""Many holons in one RDF store, queried in SPARQL.

:mod:`xbrlkit.query` reads a holon or a handful into memory with rdflib, which
gets slow on a join across dozens of filings. This is the next rung: an
`Oxigraph <https://github.com/oxigraph/oxigraph>`_ store, embedded in the
process like LadybugDB is for the property graph, kept in a directory on disk
(or in memory when no path is given). Needs the ``rdf`` extra
(``pip install "xbrlkit[rdf]"``).

    from xbrlkit.store import HolonStore

    store = HolonStore("reports.oxigraph")
    store.add_file("output/0000320193-23-000106.holon.jsonld")
    for row in store.query("SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }"):
      print(row["n"].value)

A report is its named graphs. Each holon writes ``<report>#scene``,
``#projection`` and ``#boundary`` (and ``#lineage`` when it carries one), so
the store holds every report apart from the others:

- **Adding a report that is already there replaces it.** Every graph of that
  report is dropped first, so a holon and its lineage holon are one report
  and a newer generation leaves nothing of the older one behind.
- **Removing a report drops its graphs** and touches nothing else.
- **A query with no ``GRAPH`` clause reads every report**; ``GRAPH`` narrows
  it. The guard is :func:`xbrlkit.query.check_sparql`: read-only, and nothing
  that reaches another server.

**Write a report's patterns inside ``GRAPH ?g { … }``.** Outside one, Oxigraph
matches a triple once for every graph that states it, where rdflib (and
:mod:`xbrlkit.query`) match it once. An element's description is stated in two
graphs of every report that uses it, so a join through a common element with
no ``GRAPH`` clause repeats each row thousands of times in a large store and
takes minutes; the same join inside ``GRAPH ?g { … }`` stays within one graph,
is exact, and takes seconds. A comparison across reports is two such blocks
joined on a value both hold (a filer's identifier, a period's dates, an
element's ``rs:internalId``): reports share no nodes but the standard
taxonomy's elements, and those only within one taxonomy year.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .deserialize.holon import HolonError, require_inline_context
from .query import RESULT_FORMATS, SparqlError, check_sparql

# The graphs a holon may write under its report IRI (xbrlkit.holon.GRAPHS,
# repeated here so opening a store does not import the SHACL stack).
_GRAPHS = ("scene", "projection", "boundary", "lineage")


@dataclass(frozen=True)
class StoredReport:
  """One report in the store: its IRI and which of its graphs are there."""

  iri: str
  graphs: tuple[str, ...]


@dataclass(frozen=True)
class AddedReport:
  """What :meth:`HolonStore.add` did."""

  iri: str
  graphs: tuple[str, ...]
  quads: int
  replaced: bool
  # Quads the file holds outside its report's graphs; they are not loaded.
  skipped: int = 0


class HolonStore:
  """An Oxigraph store of holons: add, replace, remove and query reports.

  ``path`` is a directory, created when it is missing; ``None`` keeps the
  store in memory. ``read_only`` opens a store another process may be
  writing, for queries only.
  """

  def __init__(self, path: str | Path | None = None, *, read_only: bool = False):
    ox = _oxigraph()
    self._ox = ox
    if read_only:
      if path is None:
        raise ValueError("a read-only store needs a path")
      self._store = ox.Store.read_only(str(path))
    else:
      self._store = ox.Store(str(path)) if path is not None else ox.Store()
    self.read_only = read_only

  def __len__(self) -> int:
    """Quads in the store."""
    return len(self._store)

  def add(self, text: str) -> AddedReport:
    """Load one holon, replacing the report if the store already holds it.

    Raises :class:`~xbrlkit.deserialize.holon.HolonError` for text that is not
    a holon: not JSON-LD, a context the file does not carry, no graph of a
    holon, or the graphs of more than one report.
    """
    ox = self._ox
    require_inline_context(text)
    try:
      parsed = list(ox.parse(input=text, format=ox.RdfFormat.JSON_LD))
    except (SyntaxError, ValueError) as exc:
      raise HolonError(f"not JSON-LD: {exc}") from exc

    quads: list[Any] = []
    kinds: dict[str, set[str]] = {}
    for quad in parsed:
      root, kind = _report_graph(quad.graph_name, ox)
      if root is None:
        continue
      kinds.setdefault(root, set()).add(kind)
      quads.append(quad)
    if not quads:
      raise HolonError("no named graph of a holon (#scene, #projection, #boundary)")
    if len(kinds) > 1:
      raise HolonError(
        f"the graphs of {len(kinds)} reports in one file; a holon holds one report"
      )
    ((root, found),) = kinds.items()

    replaced = self._drop(root)
    # Not one transaction with the drop: an interrupted add leaves the report
    # out of the store, and adding the same file again puts it right.
    self._store.bulk_extend(quads)
    return AddedReport(
      iri=root,
      graphs=tuple(k for k in _GRAPHS if k in found),
      quads=len(quads),
      replaced=replaced,
      skipped=len(parsed) - len(quads),
    )

  def add_file(self, path: str | Path) -> AddedReport:
    """Load one ``holon.jsonld`` file; see :meth:`add`."""
    return self.add(Path(path).read_text(encoding="utf-8"))

  def remove(self, report: str) -> bool:
    """Drop every graph of the report with this IRI. False when none was there."""
    return self._drop(report)

  def reports(self) -> list[StoredReport]:
    """The reports in the store, by IRI."""
    found: dict[str, set[str]] = {}
    # Read to the end before anything else touches the store: a write made
    # while an iterator over an in-memory store is open never returns.
    for name in list(self._store.named_graphs()):
      root, kind = _report_graph(name, self._ox)
      if root is not None:
        found.setdefault(root, set()).add(kind)
    return [
      StoredReport(iri=root, graphs=tuple(k for k in _GRAPHS if k in kinds))
      for root, kinds in sorted(found.items())
    ]

  def query(self, sparql: str) -> Any:
    """Run one read-only SPARQL query over every report in the store.

    The result is pyoxigraph's: iterate a SELECT for its solutions
    (``result.variables`` names the columns), take ``bool()`` of an ASK, and
    iterate a CONSTRUCT or DESCRIBE for its triples. :func:`format_result`
    renders any of them as text. Raises what
    :func:`xbrlkit.query.check_sparql` raises.

    Patterns outside a ``GRAPH`` clause match a triple once per graph that
    states it (see the module docstring); ``GRAPH ?g { … }`` is exact.
    """
    check_sparql(sparql)
    try:
      return self._store.query(sparql, use_default_graph_as_union=True)
    except SyntaxError as exc:
      raise SparqlError(f"Not a valid SPARQL query: {exc}") from None

  def optimize(self) -> None:
    """Compact the store on disk. Worth it once, after many reports are added."""
    self._store.optimize()

  def flush(self) -> None:
    """Write everything buffered to disk."""
    self._store.flush()

  def _drop(self, root: str) -> bool:
    dropped = False
    for kind in _GRAPHS:
      name = self._ox.NamedNode(f"{root}#{kind}")
      if self._store.contains_named_graph(name):
        self._store.remove_graph(name)
        dropped = True
    return dropped


def add_files(store: HolonStore, paths: Iterable[str | Path]) -> list[AddedReport]:
  """Load several ``holon.jsonld`` files into ``store``, in the order given."""
  return [store.add_file(path) for path in paths]


def format_result(result: Any, fmt: str = "table") -> str:
  """Render a :meth:`HolonStore.query` result as text.

  The same shapes as :func:`xbrlkit.query.format_result`: a SELECT is a
  ``table``, ``csv`` or ``json``; an ASK is ``true`` or ``false``; a CONSTRUCT
  or DESCRIBE is Turtle whatever ``fmt`` is.
  """
  ox = _oxigraph()
  if fmt not in RESULT_FORMATS:
    raise ValueError(f"unknown format {fmt!r}; one of {', '.join(RESULT_FORMATS)}")
  if isinstance(result, ox.QueryTriples):
    turtle = result.serialize(format=ox.RdfFormat.TURTLE) or b""
    return turtle.decode("utf-8").strip() + "\n"
  if fmt == "json":
    body = result.serialize(format=ox.QueryResultsFormat.JSON) or b""
    return body.decode("utf-8") + "\n"
  if isinstance(result, ox.QueryBoolean):
    return ("true" if result else "false") + "\n"
  header = [variable.value for variable in result.variables]
  rows = [
    [
      "" if term is None else term.value
      for term in (row[i] for i in range(len(header)))
    ]
    for row in result
  ]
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


def _report_graph(name: Any, ox: Any) -> tuple[str | None, str]:
  """``(<report IRI>, <kind>)`` for a graph a holon names, else ``(None, "")``."""
  if not isinstance(name, ox.NamedNode):
    return None, ""
  root, sep, kind = name.value.rpartition("#")
  if not sep or not root or kind not in _GRAPHS:
    return None, ""
  return root, kind


def _oxigraph() -> Any:
  try:
    import pyoxigraph
  except ImportError as exc:  # pragma: no cover - depends on the extra
    raise ImportError(
      'An RDF store needs pyoxigraph: pip install "xbrlkit[rdf]"'
    ) from exc
  return pyoxigraph
