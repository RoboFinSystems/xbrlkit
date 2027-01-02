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
- **Removing a report drops its graphs** and leaves every other report as it
  was.
- **A query with no ``GRAPH`` clause reads every report, merged**; ``GRAPH``
  narrows it to one report's graph. The guard is
  :func:`xbrlkit.query.check_sparql`: read-only, and nothing that reaches
  another server.

**The merge is kept, not computed.** Every holon describes the elements it
uses, in two of its graphs, so the same statement sits in thousands of graphs
of a large store, and Oxigraph asked to read all graphs together matches it
once for each. So the store also holds every statement once in its default
graph, the merge of all the reports, and a query with no ``GRAPH`` clause
reads that: the same answer :mod:`xbrlkit.query` gives over the same holons.
Removing a report takes out of the merge only what no other report still
states. The price is disk, about three quarters more than the reports alone.

Reports share the standard taxonomy's elements and nothing else, and those
only within one taxonomy year (``us-gaap/2024#Assets`` and
``us-gaap/2025#Assets`` are two nodes with one ``rs:internalId``). A comparison
across reports therefore joins on a value both hold: an element's or a
filer's ``rs:internalId``, a period's dates.

A statement whose object is not a valid IRI is left out, as JSON-LD says it
should be; rdflib keeps it as a path on the machine that read the file.
"""

from __future__ import annotations

import multiprocessing
import shutil
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Any

from .deserialize.holon import HolonError, require_inline_context
from .query import RESULT_FORMATS, SparqlError, check_sparql, format_rows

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

  def count(self) -> int:
    """Statements in the merge of every report. Counting them is a scan."""
    count = self._store.query("SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }")
    return int(next(iter(count))["n"].value)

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
    # out of the store or out of the merge, and adding the same file again
    # puts it right.
    merge = ox.DefaultGraph()
    self._store.bulk_extend(
      chain(quads, (ox.Quad(q.subject, q.predicate, q.object, merge) for q in quads))
    )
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
    """Drop the report with this IRI: its graphs, and what only it stated.

    False when the store held no such report.
    """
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

    Patterns outside a ``GRAPH`` clause read the merge of every report;
    ``GRAPH ?g { … }`` reads one graph of one report at a time.
    """
    check_sparql(sparql)
    try:
      return self._store.query(sparql)
    except SyntaxError as exc:
      raise SparqlError(f"Not a valid SPARQL query: {exc}") from None

  def close(self) -> None:
    """Let go of the store, so its directory can be moved or removed.

    Oxigraph holds its files open for as long as the store object lives, and
    Windows will not move or delete an open file. A closed store answers
    nothing more.
    """
    self.__dict__.pop("_store", None)

  def optimize(self) -> None:
    """Compact the store on disk. Worth it once, after many reports are added."""
    self._store.optimize()

  def flush(self) -> None:
    """Write everything buffered to disk."""
    self._store.flush()

  def _drop(self, root: str) -> bool:
    ox, store = self._ox, self._store
    names = [ox.NamedNode(f"{root}#{kind}") for kind in _GRAPHS]
    names = [name for name in names if store.contains_named_graph(name)]
    if not names:
      return False
    # What no other report states leaves the merge with this one. The engine
    # finds those in one pass, before the graphs go; and the answer is read to
    # its end before the first write, since a write made while an iterator
    # over an in-memory store is open never returns.
    graphs = " ".join(f"<{name.value}>" for name in names)
    listed = graphs.replace(" ", ", ")
    only_here = f"""SELECT ?s ?p ?o WHERE {{
      {{ SELECT DISTINCT ?s ?p ?o WHERE {{
        VALUES ?g {{ {graphs} }} GRAPH ?g {{ ?s ?p ?o }}
      }} }}
      FILTER NOT EXISTS {{
        GRAPH ?other {{ ?s ?p ?o }} FILTER(?other NOT IN ({listed}))
      }}
    }}"""
    merge = ox.DefaultGraph()
    orphaned = [
      ox.Quad(row["s"], row["p"], row["o"], merge)
      for row in list(store.query(only_here))
    ]
    for name in names:
      store.remove_graph(name)
    for quad in orphaned:
      store.remove(quad)
    return True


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
    ["" if row[i] is None else row[i].value for i in range(len(header))]
    for row in result
  ]
  return format_rows(header, rows, fmt)


DEFAULT_MAX_ROWS = 200
TIMEOUT_S = 60.0


def run_sparql(
  path: str | Path,
  query: str,
  *,
  max_rows: int = DEFAULT_MAX_ROWS,
  timeout_s: float = TIMEOUT_S,
) -> dict[str, Any]:
  """Run one read-only query over the RDF store at ``path``, with a time limit.

  The shape :func:`xbrlkit.cypher.run_cypher` returns, for a caller that
  cannot wait on a query written badly: ``columns``, ``row_count`` (every row
  the query produced) and ``rows`` (the first ``max_rows``, one dict of plain
  values per row). An ``ASK`` returns ``answer``; a ``CONSTRUCT`` or
  ``DESCRIBE`` returns its triples as ``subject``, ``predicate``, ``object``
  rows.

  The query runs in a spawned worker, as the Cypher one does and for the same
  reason: the engine evaluates in-process and cannot be interrupted, and a
  join written in the wrong order can run for minutes. The store is opened
  read-only. Raises :class:`~xbrlkit.query.SparqlRefused` for a query that
  writes or reaches out, and :class:`~xbrlkit.query.SparqlError` for one that
  is not valid, fails, or runs out of time.
  """
  path = Path(path)
  if store_kind(path) != "rdf":
    raise SparqlError(f"{path} is not an RDF store")
  check_sparql(query)
  _oxigraph()  # the extra's own message, before a worker is spawned to find out
  ctx = multiprocessing.get_context("spawn")
  receiver, sender = ctx.Pipe(duplex=False)
  worker = ctx.Process(
    target=_worker, args=(str(path), query, max_rows, sender), daemon=True
  )
  worker.start()
  sender.close()
  try:
    if receiver.poll(timeout_s):
      outcome = receiver.recv()
      worker.join(5)
      if "error" in outcome:
        raise SparqlError(outcome["error"])
      return outcome
  except EOFError:
    worker.join(5)
    raise SparqlError("the query worker exited without an answer") from None
  finally:
    receiver.close()
    if worker.is_alive():
      worker.kill()
      worker.join(5)
  raise SparqlError(
    f"The query timed out after {timeout_s:g}s. Put the narrowest pattern first: "
    "pick the reports in a subquery, or name one with GRAPH <report#scene> { … }, "
    "before joining their facts; and add a LIMIT."
  )


def _worker(path: str, query: str, max_rows: int, sender: Any) -> None:
  try:
    sender.send(_evaluate(path, query, max_rows))
  except Exception as exc:  # the parent turns any failure into one error
    sender.send({"error": f"SPARQL error: {exc}"})
  finally:
    sender.close()


def _evaluate(path: str, query: str, max_rows: int) -> dict[str, Any]:
  ox = _oxigraph()
  store = HolonStore(path, read_only=True)
  try:
    result = store.query(query)
    if isinstance(result, ox.QueryBoolean):
      return {"answer": bool(result)}
    if isinstance(result, ox.QueryTriples):
      columns = ["subject", "predicate", "object"]
      source = ((t.subject, t.predicate, t.object) for t in result)
    else:
      columns = [variable.value for variable in result.variables]
      source = (tuple(row[i] for i in range(len(columns))) for row in result)
    rows: list[dict[str, Any]] = []
    total = 0
    for terms in source:
      total += 1
      if len(rows) < max_rows:
        rows.append({c: _plain(term) for c, term in zip(columns, terms, strict=True)})
  finally:
    store.close()
  payload: dict[str, Any] = {"columns": columns, "row_count": total, "rows": rows}
  if total > max_rows:
    payload["note"] = (
      f"showing {max_rows} of {total} rows; narrow the pattern or add a LIMIT"
    )
  elif total == 0:
    payload["note"] = (
      "0 rows: the pattern matched nothing. Check the prefixes, the element's "
      'rs:internalId (e.g. "us-gaap:Assets") and the period shape (xbrli:instant '
      "for a balance, xbrli:startDate and xbrli:endDate for a flow)."
    )
  return payload


def _plain(term: Any) -> Any:
  """An RDF term as the value a reader wants: a number for a numeric literal,
  else its text; ``None`` for an unbound variable.

  A whole number stays an ``int`` whatever its datatype, so a reported amount
  is exact however large it is; only a value with a fraction or an exponent
  becomes a ``float``.
  """
  if term is None:
    return None
  datatype = getattr(getattr(term, "datatype", None), "value", "")
  local = datatype.rpartition("#")[2]
  text = term.value
  try:
    if local in _INTEGER_TYPES:
      return int(text)
    if local in ("decimal", "double", "float"):
      whole = text.lstrip("+-").isdigit()
      return int(text) if whole else float(text)
    if local == "boolean":
      return text == "true"
  except ValueError:
    pass
  return text


_INTEGER_TYPES = frozenset(
  {"integer", "int", "long", "short", "nonNegativeInteger", "positiveInteger"}
)


# What a store is, by the name it is given when it is built.
STORE_SUFFIXES = {
  ".oxigraph": "rdf",
  ".lbdb": "lpg",
  ".icebug": "icebug",
}


@dataclass(frozen=True)
class BuiltStore:
  """What :func:`build_store` wrote."""

  kind: str
  path: Path
  reports: int
  counts: dict[str, int]


def store_kind(path: str | Path) -> str:
  """What is at ``path``: ``"rdf"`` (an Oxigraph store), ``"lpg"`` (a
  LadybugDB database) or ``"icebug"`` (an icebug-disk tree).

  Read from what is there, not from its name. Raises
  :class:`FileNotFoundError` when nothing at ``path`` is a store.
  """
  path = Path(path)
  if path.is_file():
    return "lpg"
  if path.is_dir():
    if (path / "schema.cypher").is_file():
      return "icebug"
    if (path / "CURRENT").is_file():
      return "rdf"
  raise FileNotFoundError(f"no store at {path}")


def kind_by_name(path: str | Path) -> str:
  """The kind of store a new ``path`` names, by its suffix."""
  kind = STORE_SUFFIXES.get(Path(path).suffix.lower())
  if kind is None:
    raise ValueError(
      f"{path}: name the store for what it is: .oxigraph (RDF, queried in "
      "SPARQL), .lbdb (a property graph, queried in Cypher) or .icebug"
    )
  return kind


def build_store(path: str | Path, holons: Iterable[str | Path]) -> BuiltStore:
  """Build one graph from several holon files, replacing the store at ``path``.

  The suffix picks the kind (:data:`STORE_SUFFIXES`). Whatever the kind, the
  graph is written beside ``path`` and swapped in when it is whole, so a build
  that fails leaves the old store as it was; and a file or folder at ``path``
  that is not a store of that kind is never replaced. A property graph is
  stacked in memory first: what the reports share (the entity, periods, units,
  labels) is stored once, and every fact stays on its own report.

  Raises :class:`ValueError` naming the file that could not be read, or for
  reports that do not stack, and :class:`ImportError` naming the extra a kind
  needs.
  """
  files = [Path(holon) for holon in holons]
  return build_store_from_text(path, ((str(file), _holon_text(file)) for file in files))


def build_store_from_text(
  path: str | Path, holons: Iterable[tuple[str, str]]
) -> BuiltStore:
  """:func:`build_store` for holons already in hand: ``(name, text)`` pairs,
  the name being what an error calls the one that could not be read."""
  path = Path(path)
  kind = kind_by_name(path)
  _refuse_what_is_not_a_store(path, kind)
  building = path.with_name(path.name + ".building")
  _clear(building)
  try:
    built = _write(kind, building, path, holons)
  except BaseException:
    _clear(building)
    raise
  _clear(path)
  building.rename(path)
  _clear(building)  # an engine's sidecar files, if it left any
  return built


def _write(
  kind: str, building: Path, path: Path, holons: Iterable[tuple[str, str]]
) -> BuiltStore:
  if kind == "rdf":
    store = HolonStore(building)
    try:
      quads = 0
      for name, text in holons:
        try:
          quads += store.add(text).quads
        except HolonError as exc:
          raise ValueError(f"{name}: {exc}") from exc
      reports = len(store.reports())
      if not reports:
        raise ValueError("no holon to build the store from")
      store.flush()
      store.optimize()
    finally:
      # Closed before the caller moves or removes the directory, on success
      # and on failure alike.
      store.close()
    return BuiltStore("rdf", path, reports, {"Report": reports, "quads": quads})

  from .deserialize.holon import from_holon_json
  from .serialize import build_lbug, merge_graph_tables, to_graph_tables, write_icebug

  parts = []
  for name, text in holons:
    try:
      parts.append(to_graph_tables(from_holon_json(text)))
    except HolonError as exc:
      raise ValueError(f"{name}: {exc}") from exc
  if not parts:
    raise ValueError("no holon to build the store from")
  try:
    tables = merge_graph_tables(parts)
  except ValueError as exc:
    raise ValueError(
      f"these reports do not stack as one property graph: {exc}"
    ) from exc
  try:
    if kind == "icebug":
      # The tree records where it lives; say where it is going, not where it is built.
      write_icebug(tables, building, storage=path.resolve().as_posix())
    else:
      build_lbug(tables, building)
  except ModuleNotFoundError as exc:
    if exc.name not in ("ladybug", "pyarrow"):
      raise
    extra = "icebug" if kind == "icebug" else "lpg"
    raise ImportError(
      f'A property graph needs the {extra} extra: pip install "xbrlkit[{extra}]"'
    ) from exc
  counts = tables.counts()
  return BuiltStore(kind, path, counts.get("Report", 0), counts)


def _refuse_what_is_not_a_store(path: Path, kind: str) -> None:
  """A build replaces a store of its own kind, an empty folder, or nothing."""
  if not path.exists():
    return
  if path.is_dir():
    marker = {"rdf": "CURRENT", "icebug": "schema.cypher"}.get(kind)
    if marker and ((path / marker).is_file() or not any(path.iterdir())):
      return
  elif kind == "lpg":
    return  # a file named .lbdb is a database
  what = {
    "rdf": "an RDF store",
    "lpg": "a LadybugDB database",
    "icebug": "an icebug-disk tree",
  }[kind]
  raise ValueError(f"{path} exists and is not {what}; it is left as it is")


def _clear(path: Path) -> None:
  """Remove a store at ``path``, folder or file, with an engine's sidecars."""
  if path.is_dir():
    shutil.rmtree(path)
  elif path.exists():
    path.unlink()
  for suffix in (".wal", ".lock"):
    path.with_name(path.name + suffix).unlink(missing_ok=True)


def _holon_text(file: Path) -> str:
  try:
    return file.read_text(encoding="utf-8")
  except OSError as exc:
    raise ValueError(f"{file}: {exc.strerror or exc}") from exc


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
