"""Command-line interface — a SEC filing to a portable report document.

    xbrlkit build --cik 320193 --accno 0000320193-23-000106  # -> output/<accno>.holon.jsonld
    xbrlkit build --cik 320193 --accno … --format clawdog    # -> output/<accno>.clawdog.jsonld
    xbrlkit build --cik 320193 --accno … --format tavi       # -> output/<accno>.tavi.json
    xbrlkit build --cik 320193 --accno … --format lpg        # -> output/<accno>.lbdb
    xbrlkit build --cik 320193 --accno … --format icebug     # -> output/<accno>.icebug/
    xbrlkit fetch --ticker NVDA --form 10-K --n 1            # -> output/
    xbrlkit view NVDA                                        # -> the browser
    xbrlkit validate output/<accno>.holon.jsonld             # -> a verdict per named graph
    xbrlkit databook output/<accno>.holon.jsonld             # -> output/<accno>.databook.md
    xbrlkit workbook output/<accno>.holon.jsonld             # -> output/<accno>.xlsx
    xbrlkit query --in output/<accno>.holon.jsonld --sparql … # -> rows, from any read-only SPARQL
    xbrlkit store build reports.oxigraph output/*.holon.jsonld  # -> many reports in one RDF store
    xbrlkit store build reports.lbdb output/*.holon.jsonld      # -> the same, as a property graph
    xbrlkit query --store reports.lbdb --cypher …               # -> rows, from read-only Cypher

Wires the three layers: ``edgar`` (fetch) -> ``parse`` (Arelle -> XbrlModel) ->
``serialize`` (XbrlModel -> a ClawDog document, a holon, a Tavi compiled
model, an OIM report, or a property-graph database).

``--format lpg`` needs the ``lpg`` extra (``pip install "xbrlkit[lpg]"``) and
writes the filing as a single-file LadybugDB database with the same tables as
the RoboSystems ``sec`` graph, text blocks inline.

``--format icebug`` (experimental) writes the same tables as an icebug-disk tree
— a directory of parquet in CSR layout plus a ``schema.cypher`` — that any
LadybugDB reads in place, whatever its version. It needs pyarrow only
(``xbrlkit[icebug]``). The ``.lbdb`` is the graph to query: over a tree,
patterns that join several relationships slow sharply as a stack grows.

``--format clawdog`` and ``--format tavi`` write gap-report sidecars for fields
the target document does not carry. Those files are part of the projection, not
by-products of it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import threading
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from .config import Config
from .edgar import EdgarClient, download_filing
from .edgar.items import parse_items
from .model import EntityIdentity, FilingMeta, XbrlModel
from .parse import close, load_model, registry_packages, to_xbrl_model
from .serialize import (
  build_lbug,
  to_clawdog_report,
  to_graph_tables,
  to_holon,
  to_oim_document,
  to_tavi_report,
  write_icebug,
)
from .view import DEFAULT_VIEWER, serve_report

# Generated documents land here by default — a git-tracked folder whose contents
# are git-ignored (see output/.gitignore). Relative to the working directory.
DEFAULT_OUTPUT_DIR = Path("output")

FORMATS = ("clawdog", "holon", "tavi", "oim", "lpg", "icebug", "all", "both")
SUFFIXES = {
  "clawdog": ".clawdog.jsonld",
  "holon": ".holon.jsonld",
  "tavi": ".tavi.json",
  "oim": ".oim.json",
  "lpg": ".lbdb",
  "icebug": ".icebug",
}
# "both" predates the OIM projection and is kept as an alias for the two it
# originally meant, so an existing invocation keeps writing the same two files.
FORMAT_SETS = {
  "both": ("holon", "tavi"),
  "all": ("clawdog", "holon", "tavi", "oim"),
}


def _parse_date(value: str | None) -> date | None:
  if not value:
    return None
  try:
    return date.fromisoformat(value)
  except ValueError:
    return None


def _write_outputs(model: XbrlModel, out_path: Path, fmt: str, named: bool) -> None:
  """Write the requested projection(s) of ``model``.

  A single format with an explicit ``-o`` writes exactly that path, unchanged
  from before ``--format`` existed. A multi-format run has to derive a stem,
  because one parse then produces several documents that cannot share a name.
  """
  out_path.parent.mkdir(parents=True, exist_ok=True)
  stem = out_path.name
  for suffix in SUFFIXES.values():
    stem = stem.removesuffix(suffix)
  exact = out_path if named and fmt not in FORMAT_SETS else None

  wanted = FORMAT_SETS.get(fmt, (fmt,))
  for name in wanted:
    target = exact or out_path.parent / f"{stem}{SUFFIXES[name]}"
    if name == "clawdog":
      document, gaps = to_clawdog_report(model)
      target.write_text(
        json.dumps(document, indent=2, default=str), encoding="utf-8", newline="\n"
      )
      gaps_path = out_path.parent / f"{stem}.clawdog.gaps.json"
      gaps_path.write_text(
        json.dumps(gaps.to_dict(), indent=2, default=str),
        encoding="utf-8",
        newline="\n",
      )
      print(f"wrote {target}")
      print(f"wrote {gaps_path}  ({len(gaps.missing)} gaps)")
    elif name == "holon":
      target.write_text(to_holon(model), encoding="utf-8", newline="\n")
      print(f"wrote {target}")
    elif name == "oim":
      target.write_text(
        json.dumps(to_oim_document(model), indent=2, default=str),
        encoding="utf-8",
        newline="\n",
      )
      print(f"wrote {target}")
    elif name == "lpg":
      tables = to_graph_tables(model)
      build_lbug(tables, target)
      counts = tables.counts()
      print(
        f"wrote {target}  ({counts.get('Fact', 0)} facts, "
        f"{counts.get('Element', 0)} elements, {counts.get('Structure', 0)} structures)"
      )
    elif name == "icebug":
      tables = to_graph_tables(model)
      write_icebug(tables, target)
      print(f"wrote {target}/  (icebug-disk; mount with {target / 'schema.cypher'})")
    else:
      document, gaps = to_tavi_report(model)
      target.write_text(
        json.dumps(document, indent=2, default=str), encoding="utf-8", newline="\n"
      )
      gaps_path = out_path.parent / f"{stem}.tavi.gaps.json"
      gaps_path.write_text(
        json.dumps(gaps.to_dict(), indent=2, default=str),
        encoding="utf-8",
        newline="\n",
      )
      print(f"wrote {target}")
      against_model = len(gaps.item_types_without_builtin) + len(
        gaps.dropped_period_semantics
      )
      print(f"wrote {gaps_path}  ({against_model} findings against the model)")


def _build_one(
  client: EdgarClient,
  cik: str,
  accession: str,
  out_path: Path,
  cache_dir: Path,
  fmt: str = "holon",
  named: bool = False,
) -> XbrlModel:
  """Fetch one filing, parse it, and write the requested projection(s)."""
  ref = client.get_filing_ref(cik, accession)
  info = client.company_info(cik)
  with tempfile.TemporaryDirectory() as tmp:
    target = download_filing(client, cik, accession, Path(tmp))
    with registry_packages(target, config=client.config) as resolved:
      mx = load_model(target, cache_dir=cache_dir, packages=resolved.packages)
    try:
      resolved.check(mx)
      filing = filing_meta(client.config.sec_base_url, cik, accession, ref, target.name)
      model = to_xbrl_model(
        mx,
        filing,
        entity=entity_identity(info),
        validation_networks=client.config.validation_networks,
      )
    finally:
      close(mx.modelManager.cntlr)
  _write_outputs(model, out_path, fmt, named)
  print(f"  ({len(model.facts)} facts, {len(model.networks)} networks)")
  return model


def filing_meta(
  sec_base_url: str, cik: str, accession: str, ref: Any, primary_document: str
) -> FilingMeta:
  """The :class:`FilingMeta` for one filing from its EDGAR record and the
  file Arelle loaded. ``report_uri`` is the primary document's Archives URL
  — the stem the property-graph projection scopes its report-level ids on."""
  padded = str(int(cik)).zfill(10)
  report_uri = (
    f"{sec_base_url}/Archives/edgar/data/{int(cik)}/"
    f"{accession.replace('-', '')}/{primary_document}"
  )
  return FilingMeta(
    accession=accession,
    cik=padded,
    form=ref.form or None,
    filing_date=_parse_date(ref.filing_date),
    report_date=_parse_date(getattr(ref, "report_date", None)),
    acceptance_datetime=getattr(ref, "acceptance_datetime", None) or None,
    is_inline_xbrl=bool(getattr(ref, "is_inline", True)),
    primary_document=primary_document,
    report_uri=report_uri,
    items=parse_items(getattr(ref, "items", "")),
  )


def entity_identity(info: Any) -> EntityIdentity:
  """The :class:`EntityIdentity` carried by an EDGAR submissions header."""
  return EntityIdentity(
    cik=info.cik,
    name=info.name,
    legal_name=info.name,
    ein=info.ein,
    ticker=info.ticker,
    exchange=getattr(info, "exchange", None),
    sic=getattr(info, "sic", None),
    sic_description=getattr(info, "sic_description", None),
    category=getattr(info, "category", None),
    state_of_incorporation=getattr(info, "state_of_incorporation", None),
    fiscal_year_end=getattr(info, "fiscal_year_end", None),
    entity_type=getattr(info, "entity_type", None),
    website=getattr(info, "website", None),
    phone=getattr(info, "phone", None),
  )


def _config_from_args(args: argparse.Namespace) -> Config:
  if getattr(args, "user_agent", None):
    return Config(user_agent=args.user_agent)
  # Fresh Config() re-reads os.environ after main()'s load_dotenv(), so a
  # SEC_GOV_USER_AGENT set in .env is honored (the module-level CONFIG was
  # frozen at import, before the .env was loaded).
  return Config()


def _serve_config(args: argparse.Namespace) -> Config:
  """The server's settings. Under ``--pure`` a filing is parsed from EDGAR, not
  read from RoboSystems' published parse of it, unless XBRLKIT_ARTIFACTS_URL
  is set, which chooses the source either way."""
  config = _config_from_args(args)
  if args.pure and "XBRLKIT_ARTIFACTS_URL" not in os.environ:
    return replace(config, artifacts_base_url="")
  return config


def _cmd_build(args: argparse.Namespace) -> int:
  config = _config_from_args(args)
  client = EdgarClient(config=config)
  out = Path(args.out) if args.out else DEFAULT_OUTPUT_DIR / args.accno
  _build_one(
    client,
    args.cik,
    args.accno,
    out,
    config.arelle_cache_dir,
    args.format,
    named=bool(args.out),
  )
  return 0


def _cmd_query(args: argparse.Namespace) -> int:
  from .query import fact_grid, load_holon

  if args.cypher is not None or args.cypher_file is not None:
    return _cmd_query_cypher(args)
  if args.store is not None:
    return _cmd_query_store(args)
  if not args.infile:
    print("error: give --in <holon.jsonld> or --store <store>", file=sys.stderr)
    return 2
  if args.sparql is not None or args.sparql_file is not None:
    return _cmd_query_sparql(args)
  if len(args.infile) != 1:
    print(
      "error: the consolidated-fact query reads one holon; several --in need "
      "--sparql or --sparql-file",
      file=sys.stderr,
    )
    return 2
  if args.format != "table":
    print("error: --format applies to --sparql and --sparql-file", file=sys.stderr)
    return 2
  graph = load_holon(args.infile[0])
  rows = fact_grid(
    graph,
    elements=args.element or None,
    periods=args.period or None,
    period_type=args.period_type,
  )
  for r in rows:
    print(f"{r.end_date or '':<12} {r.qname:<55} {r.value:>20,.4f}  {r.measure or ''}")
  print(f"({len(rows)} consolidated facts)", file=sys.stderr)
  return 0


def _cmd_query_sparql(args: argparse.Namespace) -> int:
  """Any read-only SPARQL over one holon or several. Exit 1 for a query that is
  not valid, 2 for a refused one, a bad argument or a file that cannot be read."""
  from .query import SparqlError, SparqlRefused, format_result, load_holons, run_sparql

  if args.sparql is not None and args.sparql_file is not None:
    print("error: give --sparql or --sparql-file, not both", file=sys.stderr)
    return 2
  if args.element or args.period or args.period_type:
    print(
      "error: --element, --period and --period-type belong to the consolidated-"
      "fact query; write the filter into the SPARQL",
      file=sys.stderr,
    )
    return 2
  try:
    query = args.sparql
    if query is None:
      query = Path(args.sparql_file).read_text(encoding="utf-8")
    dataset = load_holons(args.infile)
  except (OSError, ValueError) as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 2
  try:
    text = format_result(run_sparql(dataset, query), args.format)
  except SparqlRefused as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 2
  except SparqlError as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 1
  sys.stdout.write(text)
  return 0


def _cmd_query_store(args: argparse.Namespace) -> int:
  """Any read-only SPARQL over an RDF store. The exit codes are the ones
  ``--in`` has: 1 for a query that is not valid, 2 for everything refused."""
  from .query import SparqlError, SparqlRefused

  if args.infile:
    print("error: give --in or --store, not both", file=sys.stderr)
    return 2
  if (args.sparql is None) == (args.sparql_file is None):
    print(
      "error: a store is queried with --sparql or --sparql-file (one of them)",
      file=sys.stderr,
    )
    return 2
  if args.element or args.period or args.period_type:
    print(
      "error: --element, --period and --period-type belong to the consolidated-"
      "fact query; write the filter into the SPARQL",
      file=sys.stderr,
    )
    return 2
  try:
    from .store import format_result, store_kind

    if Path(args.store).exists() and store_kind(args.store) != "rdf":
      raise ValueError(
        f"{args.store} is a property graph: query it with --cypher or --cypher-file"
      )
    query = args.sparql
    if query is None:
      query = Path(args.sparql_file).read_text(encoding="utf-8")
    store = _open_store(args.store)
  except (OSError, ValueError, ImportError) as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 2
  try:
    text = format_result(store.query(query), args.format)
  except SparqlRefused as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 2
  except SparqlError as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 1
  sys.stdout.write(text)
  return 0


def _cmd_query_cypher(args: argparse.Namespace) -> int:
  """Read-only Cypher over a property graph ``store build`` wrote. Exit 1 for a
  query the engine rejects or that runs out of time, 2 for a refused one, a bad
  argument or a store that cannot be read."""
  from .cypher import CypherError, check_query, graph_kind, run_cypher
  from .query import format_rows

  if (args.cypher is None) == (args.cypher_file is None):
    print("error: give --cypher or --cypher-file (one of them)", file=sys.stderr)
    return 2
  if args.sparql is not None or args.sparql_file is not None:
    print("error: one query language at a time: --cypher or --sparql", file=sys.stderr)
    return 2
  if args.infile or args.store is None:
    print(
      "error: --cypher reads a property graph: build one with `xbrlkit store "
      "build <name>.lbdb <holon>…` and pass it as --store",
      file=sys.stderr,
    )
    return 2
  if args.element or args.period or args.period_type:
    print(
      "error: --element, --period and --period-type belong to the consolidated-"
      "fact query; write the filter into the Cypher",
      file=sys.stderr,
    )
    return 2
  if args.max_rows < 1:
    print("error: --max-rows is at least 1", file=sys.stderr)
    return 2
  try:
    from .store import store_kind

    if store_kind(args.store) == "rdf":
      raise ValueError(
        f"{args.store} is an RDF store: query it with --sparql or --sparql-file"
      )
    query = args.cypher
    if query is None:
      query = Path(args.cypher_file).read_text(encoding="utf-8")
    check_query(query, graph_kind(Path(args.store)))
  except (OSError, ValueError) as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 2
  try:
    answer = run_cypher(Path(args.store), query, max_rows=args.max_rows)
  except ImportError:
    print('error: Cypher needs LadybugDB: pip install "xbrlkit[lpg]"', file=sys.stderr)
    return 2
  except CypherError as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 1
  if args.format == "json":
    sys.stdout.write(json.dumps(answer, indent=2, default=str) + "\n")
    return 0
  columns = answer["columns"]
  rows = [[_cell(row.get(c)) for c in columns] for row in answer["rows"]]
  sys.stdout.write(format_rows(columns, rows, args.format))
  if answer["row_count"] > len(rows):
    print(
      f"({len(rows)} of {answer['row_count']} rows; raise --max-rows or add a LIMIT)",
      file=sys.stderr,
    )
  return 0


def _cell(value: object) -> str:
  """One Cypher value as table or CSV text. The runner hands back numbers,
  strings, booleans and nulls, and anything else already as text."""
  if value is None:
    return ""
  if isinstance(value, bool):
    return "true" if value else "false"
  return str(value)


def _open_store(path: str) -> Any:
  """An existing RDF store, for reading. Opening one never creates it."""
  from .store import HolonStore

  if not Path(path).is_dir():
    raise FileNotFoundError(f"no RDF store at {path}")
  return HolonStore(path, read_only=True)


_REPORTS_IN_A_GRAPH = (
  "MATCH (r:Report) RETURN r.uri AS report, r.form AS form, "
  "r.report_date AS period_end ORDER BY report"
)


def _cmd_store(args: argparse.Namespace) -> int:
  """``store build | add | list | remove | optimize``. Exit 1 for a report that
  is not in the store, 2 for a file or a store that cannot be read. ``add``
  loads every file it can and exits 2 if any could not be added."""
  from .store import HolonStore, build_store, store_kind

  try:
    if args.store_command == "build":
      built = build_store(args.store, args.holon)
      counts = built.counts
      if built.kind == "rdf":
        detail = f"{counts['quads']:,} quads"
      else:
        detail = (
          f"{counts.get('Fact', 0):,} facts, {counts.get('Element', 0):,} elements"
        )
      print(f"built     {built.path}  {built.reports} reports, {detail}")
      return 0

    if args.store_command == "list":
      if store_kind(args.store) == "rdf":
        reports = _open_store(args.store).reports()
        for report in reports:
          print(f"{report.iri}  {' '.join(report.graphs)}")
        print(f"({len(reports)} reports)", file=sys.stderr)
        return 0
      from .cypher import run_cypher

      answer = run_cypher(Path(args.store), _REPORTS_IN_A_GRAPH, max_rows=1_000_000)
      for row in answer["rows"]:
        print(
          f"{row['report']}  {row['form'] or ''}  {row['period_end'] or ''}".rstrip()
        )
      print(f"({answer['row_count']} reports)", file=sys.stderr)
      return 0

    # The rest change a store one report at a time, which an RDF store can do
    # and a stacked property graph cannot: it shares its nodes between reports.
    target = Path(args.store)
    # An empty folder is somewhere to put a store, not one: `add` may fill it.
    existing = target.exists() and not (target.is_dir() and not any(target.iterdir()))
    kind = store_kind(args.store) if existing else _kind_for_add(args.store)
    if kind != "rdf":
      raise ValueError(
        f"{args.store} is a property graph, which is built whole: run `xbrlkit "
        "store build` again with every holon it should hold"
      )

    if args.store_command == "optimize":
      if not existing:
        raise FileNotFoundError(f"no RDF store at {args.store}")
      store = HolonStore(args.store)
      try:
        store.optimize()
      finally:
        store.close()
      return 0

    if args.store_command == "remove":
      if not existing:
        raise FileNotFoundError(f"no RDF store at {args.store}")
      store = HolonStore(args.store)
      missing = 0
      for iri in args.report:
        if store.remove(iri):
          print(f"removed   {iri}")
        else:
          print(f"error: no report {iri} in the store", file=sys.stderr)
          missing += 1
      store.flush()
      store.close()
      return 1 if missing else 0

    store = HolonStore(args.store)
    failed = 0
    try:
      for path in args.holon:
        try:
          added = store.add_file(path)
        except (OSError, ValueError) as exc:
          # Say which file, and go on: one bad file in a long list is not a
          # reason to leave the rest out.
          print(f"error: {path}: {exc}", file=sys.stderr)
          failed += 1
          continue
        verb = "replaced" if added.replaced else "added"
        print(f"{verb:<9} {added.iri}  {added.quads:,} quads")
        if added.skipped:
          print(
            f"  {path}: {added.skipped:,} quads outside the report's graphs left out",
            file=sys.stderr,
          )
    finally:
      store.flush()
      store.close()
    return 2 if failed else 0
  except (OSError, ValueError, ImportError) as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 2


def _kind_for_add(path: str) -> str:
  """A store that does not exist yet is RDF unless its name says otherwise, so
  ``store add`` to any new directory still works."""
  from .store import STORE_SUFFIXES

  return STORE_SUFFIXES.get(Path(path).suffix.lower(), "rdf")


def _cmd_validate(args: argparse.Namespace) -> int:
  import json

  from .deserialize.holon import HolonError
  from .holon import render, validate_holon_file

  try:
    result = validate_holon_file(args.infile, check=not args.no_check)
  except (OSError, HolonError) as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 2
  print(json.dumps(result.to_dict(), indent=2) if args.json else render(result))
  return 0 if (result.ok if args.strict else result.conforms) else 1


def _cmd_databook(args: argparse.Namespace) -> int:
  from .deserialize.holon import HolonError
  from .holon.databook import databook_from_holon

  source = Path(args.infile)
  name = source.name
  for suffix in (".holon.jsonld", ".jsonld", ".json"):
    if name.endswith(suffix):
      name = name[: -len(suffix)]
      break
  out = Path(args.out) if args.out else source.with_name(f"{name}.databook.md")
  try:
    text = databook_from_holon(
      source.read_text(encoding="utf-8"),
      href=source.name,
      inline_rdf=not args.no_rdf,
      details=args.details,
      links=not args.no_links,
      validate=not args.no_validate,
    )
  except (OSError, HolonError) as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 2
  out.parent.mkdir(parents=True, exist_ok=True)
  out.write_text(text, encoding="utf-8", newline="\n")
  print(f"wrote {out} ({len(text):,} bytes)")
  return 0


def _cmd_workbook(args: argparse.Namespace) -> int:
  from .deserialize.holon import HolonError
  from .holon.workbook import EXTENSION, workbook_from_holon

  source = Path(args.infile)
  name = source.name
  for suffix in (".holon.jsonld", ".jsonld", ".json"):
    if name.endswith(suffix):
      name = name[: -len(suffix)]
      break
  out = Path(args.out) if args.out else source.with_name(f"{name}{EXTENSION}")
  try:
    data = workbook_from_holon(source.read_text(encoding="utf-8"), href=source.name)
  except (OSError, HolonError, RuntimeError) as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 2
  out.parent.mkdir(parents=True, exist_ok=True)
  out.write_bytes(data)
  print(f"wrote {out} ({len(data):,} bytes)")
  return 0


def _cmd_fetch(args: argparse.Namespace) -> int:
  config = _config_from_args(args)
  client = EdgarClient(config=config)
  cik = client.ticker_to_cik(args.ticker)
  filings = client.list_filings(cik, forms=[args.form] if args.form else None)
  if not filings:
    print(f"no {args.form or 'matching'} filings for {args.ticker}", file=sys.stderr)
    return 1
  out_dir = Path(args.out)
  out_dir.mkdir(parents=True, exist_ok=True)
  for ref in filings[: args.n]:
    _build_one(
      client,
      cik,
      ref.accession,
      out_dir / ref.accession,
      config.arelle_cache_dir,
      args.format,
    )
  return 0


def _cmd_cache(args: argparse.Namespace) -> int:
  from .parse import cache as schema_cache

  config = _config_from_args(args)
  if args.cache_command == "taxonomy":
    return _cmd_cache_taxonomy(args, config)
  cache_dir = Path(args.cache_dir) if args.cache_dir else config.arelle_cache_dir

  if args.cache_command == "status":
    report = schema_cache.status(cache_dir, config=config)
    print(f"cache: {report.cache_dir}")
    print(f"files: {report.files} ({report.schemas} schemas)")
    for host, count in sorted(report.by_host.items(), key=lambda kv: -kv[1]):
      print(f"  {host}: {count}")
    if report.missing_essentials:
      print("missing essentials:")
      for url in report.missing_essentials:
        print(f"  {url}")
      return 1
    print("seeded: yes")
    return 0

  if args.cache_command == "extract":
    report = schema_cache.seed(Path(args.bundle), cache_dir, config=config)
    print(
      f"extracted {report.bundle} into {report.cache_dir}: "
      f"{report.written} written, {report.skipped} skipped"
    )
    return 0

  if args.cache_command == "bundle":
    hosts = tuple(args.host) if args.host else None
    count = schema_cache.bundle(Path(args.out), cache_dir, hosts=hosts, config=config)
    print(f"packed {count} files from {cache_dir} into {args.out}")
    return 0

  if args.cache_command == "download":
    if args.url:
      urls = list(args.url)
    else:
      years = _parse_years(args.years) if args.years else schema_cache.DEFAULT_YEARS
      urls = schema_cache.entry_points(years)
    print(f"loading {len(urls)} entry points into {cache_dir}", file=sys.stderr)
    report = schema_cache.download(urls, cache_dir, config=config)
    for url in report.loaded:
      print(f"ok      {url}")
    for url, reason in report.failed.items():
      print(f"failed  {url}: {reason}")
    print(
      f"{len(report.loaded)} loaded, {len(report.failed)} failed, "
      f"{report.files_added} files added ({report.files_after} in cache)"
    )
    return 1 if report.failed and not report.loaded else 0

  raise ValueError(f"unknown cache command: {args.cache_command}")


def _cmd_cache_taxonomy(args: argparse.Namespace, config: Config) -> int:
  from .parse import taxonomy_cache

  if args.taxonomy_command == "add":
    report = taxonomy_cache.add(args.zip, config=config)
    print(f"{report.archive.name}: SHA-256 matches; cache {report.directory}")
    for taxonomy in report.added:
      print(f"added    {taxonomy.title}")
    for taxonomy in report.present:
      print(f"present  {taxonomy.title}")
    return 0

  if args.taxonomy_command == "list":
    taxonomies = taxonomy_cache.registered()
    print(f"cache: {taxonomy_cache.cache_root(config)}")
    for taxonomy in taxonomies:
      state = "cached" if taxonomy_cache.is_cached(taxonomy, config) else "not cached"
      print(f"{state:<11}{taxonomy.title}  ({', '.join(taxonomy.schema_refs)})")
    for archive in dict.fromkeys(t.archive for t in taxonomies):
      print(f'archive "{archive.name}"')
      print(f"  download: {archive.url}")
      print(f"  page:     {archive.page}")
      print(f"  SHA-256:  {archive.sha256}")
    return 0

  raise ValueError(f"unknown cache taxonomy command: {args.taxonomy_command}")


MCP_EXTRA_HINT = (
  "xbrlkit serve needs the mcp extra: pip install 'xbrlkit[mcp]'  "
  "(or, without installing: uvx --from 'xbrlkit[mcp]@latest' xbrlkit serve …)"
)


def _cmd_serve(args: argparse.Namespace) -> int:
  # The session imports without the SDK; the server does not. Check for the
  # SDK up front so the message names the extra rather than a module.
  try:
    import mcp  # noqa: F401  # pyright: ignore[reportUnusedImport]
  except ImportError:
    print(f"error: {MCP_EXTRA_HINT}", file=sys.stderr)
    return 1
  from .serve import FilingSession, serve
  from .serve.server import REPRESENTATIONS

  if args.representation != "model":
    known = ", ".join(r for r in REPRESENTATIONS if r != "model")
    print(
      f"error: --as {args.representation}: only `model` is served in this release; "
      f"{known} are the next backends (the tools of the Filing Ladder's rungs).",
      file=sys.stderr,
    )
    return 1
  with_document = args.with_document
  if with_document is None:
    with_document = not args.pure
  profile = "pure" if args.pure else "product"
  text_source = "the primary document" if with_document else "the tagged text blocks"
  print(
    f"xbrlkit serve: --as {args.representation}, {profile} profile, "
    f"text tools read {text_source}",
    file=sys.stderr,
  )

  config = _serve_config(args)
  print(
    "filings load from "
    + (
      f"{config.artifacts_base_url} first, then EDGAR"
      if config.artifacts_base_url
      else "EDGAR"
    ),
    file=sys.stderr,
  )
  session = FilingSession(config=config)
  for source in args.sources:
    print(f"loading {source} …", file=sys.stderr)
    loaded = session.load(source)
    model = loaded.model
    print(
      f"  {loaded.id}: {model.entity.name or model.entity.cik} {model.filing.form or ''} "
      f"({len(model.facts)} facts, {len(model.networks)} networks, "
      f"{len(loaded.text):,} chars of text)",
      file=sys.stderr,
    )
  try:
    serve(
      session,
      host=args.host,
      port=args.port,
      transport=args.transport,
      out_dir=Path(args.out_dir) if args.out_dir else None,
      path=args.path,
      pure=args.pure,
      with_document=with_document,
      viewer=args.viewer or DEFAULT_VIEWER,
    )
  except KeyboardInterrupt:
    pass
  finally:
    session.close()
  return 0


VIEW_FORMATS = ("holon", "tavi")
VIEW_SUFFIXES = {"holon": ".holon.jsonld", "tavi": ".tavi.json"}


def _already_serialized(source: str, fmt: str) -> Path | None:
  """A local file that already *is* the requested serialization.

  Serving it verbatim is not only faster than a round trip through the model:
  a Tavi document read in and written back is the round-tripped document, and
  ``.tavi.gaps.json`` exists precisely because that is not the same document.
  What the user names is what they see.
  """
  from .serve.session import json_kind

  path = Path(source)
  if not path.is_file() or path.suffix.lower() not in (".json", ".jsonld"):
    return None
  try:
    with path.open(encoding="utf-8", errors="replace") as handle:
      head = handle.read(4000)
  except OSError:
    return None
  return path if json_kind(head) == fmt else None


def _view_document(source: str, fmt: str, config: Config) -> tuple[str, str]:
  """The document to hand the viewer, and the filename to serve it under."""
  direct = _already_serialized(source, fmt)
  if direct is not None:
    print(f"serving {direct} as it is", file=sys.stderr)
    return direct.read_text(encoding="utf-8"), direct.name

  from .serialize import to_holon, to_tavi_report
  from .serve import FilingSession

  session = FilingSession(config=config)
  try:
    print(f"loading {source} …", file=sys.stderr)
    loaded = session.load(source)
    model = loaded.model
    print(
      f"  {loaded.id}: {model.entity.name or model.entity.cik} "
      f"{model.filing.form or ''} ({len(model.facts)} facts, "
      f"{len(model.networks)} networks)",
      file=sys.stderr,
    )
    if fmt == "holon":
      body = to_holon(model)
    else:
      document, _gaps = to_tavi_report(model)
      body = json.dumps(document, indent=2, default=str)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", loaded.id) or loaded.accession
    return body, f"{stem}{VIEW_SUFFIXES[fmt]}"
  finally:
    session.close()


def _cmd_view(args: argparse.Namespace) -> int:
  config = _config_from_args(args)
  body, filename = _view_document(args.source, args.format, config)
  served = serve_report(
    body,
    filename,
    viewer=args.viewer or DEFAULT_VIEWER,
    port=args.port,
  )
  try:
    print(f"serving {filename} at {served.file_url}", file=sys.stderr)
    print(served.viewer_url, flush=True)
    if args.open:
      import webbrowser

      webbrowser.open(served.viewer_url)
    print(
      "\nThe report is readable on that port, by that viewer, while this runs.\n"
      "Ctrl-C to stop.",
      file=sys.stderr,
    )
    threading.Event().wait()
  except KeyboardInterrupt:
    pass
  finally:
    served.stop()
  return 0


def _parse_years(text: str) -> tuple[int, ...]:
  """``2022-2026`` or ``2023,2024`` → a tuple of years."""
  if "-" in text:
    start, end = text.split("-", 1)
    return tuple(range(int(start), int(end) + 1))
  return tuple(int(part) for part in text.split(",") if part.strip())


def build_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
    prog="xbrlkit",
    description="Work with XBRL filings above Arelle: one parse, portable models.",
  )
  parser.add_argument(
    "--user-agent",
    help="SEC User-Agent (else $SEC_GOV_USER_AGENT). Must identify you with contact info.",
  )
  sub = parser.add_subparsers(dest="command", required=True)

  b = sub.add_parser("build", help="Build one filing by CIK + accession number.")
  b.add_argument("--cik", required=True, help="CIK (zero-padded or bare).")
  b.add_argument(
    "--accno", required=True, help="Accession number, e.g. 0000320193-23-000106."
  )
  b.add_argument(
    "-o",
    "--out",
    default=None,
    help="Output path (default: output/<accession>.holon.jsonld).",
  )
  b.add_argument(
    "--format",
    choices=FORMATS,
    default="holon",
    help="Projection: clawdog | holon | tavi | oim | lpg | icebug | all (default holon). 'clawdog' and 'tavi' also write gap reports; 'lpg' writes a LadybugDB database and needs the lpg extra; 'icebug' (experimental) writes an icebug-disk directory and needs pyarrow.",
  )
  b.set_defaults(func=_cmd_build)

  f = sub.add_parser("fetch", help="Fetch N filings for a ticker.")
  f.add_argument("--ticker", required=True, help="Ticker symbol, e.g. NVDA.")
  f.add_argument("--form", default="10-K", help="Form type filter (default 10-K).")
  f.add_argument(
    "--n", type=int, default=1, help="Number of most-recent filings (default 1)."
  )
  f.add_argument(
    "-o",
    "--out",
    default=str(DEFAULT_OUTPUT_DIR),
    help="Output directory (default: output/).",
  )
  f.add_argument(
    "--format",
    choices=FORMATS,
    default="holon",
    help="Projection: clawdog | holon | tavi | oim | lpg | icebug | all (default holon). 'clawdog' and 'tavi' also write gap reports; 'lpg' writes a LadybugDB database and needs the lpg extra; 'icebug' (experimental) writes an icebug-disk directory and needs pyarrow.",
  )
  f.set_defaults(func=_cmd_fetch)

  q = sub.add_parser(
    "query",
    help="Query a holon.jsonld in memory: its consolidated facts, or any read-only SPARQL.",
    description=(
      "Query a holon in memory, with no server. With --element / --period it "
      "lists consolidated facts. With --sparql or --sparql-file it runs any "
      "read-only SPARQL query, over one holon or several: each keeps its own "
      "named graphs (<report>#scene, #projection, #boundary), a query with no "
      "GRAPH clause reads them all, and the query declares its own prefixes. "
      "Updates, SERVICE and FROM are refused. Exits 1 for a query that is not "
      "valid and 2 for a refused one. With --store the same query runs over an "
      "RDF store built by `xbrlkit store`, for more reports than memory suits; "
      "and over a property graph store, --cypher runs read-only Cypher, stopped "
      "after 60 seconds."
    ),
  )
  q.add_argument(
    "--in",
    dest="infile",
    action="append",
    help="Path to a holon.jsonld (repeat it to query several with --sparql).",
  )
  q.add_argument(
    "--store",
    help="A store `xbrlkit store` wrote, in place of --in: an RDF store (.oxigraph) takes --sparql, a property graph (.lbdb, .icebug) takes --cypher.",
  )
  q.add_argument(
    "--cypher", help="A read-only Cypher query to run over a property graph --store."
  )
  q.add_argument(
    "--cypher-file", dest="cypher_file", help="A file holding the Cypher query."
  )
  q.add_argument(
    "--max-rows",
    dest="max_rows",
    type=int,
    default=200,
    help="The most rows a --cypher query prints (default 200); the count of all of them is still reported.",
  )
  q.add_argument("--sparql", help="A read-only SPARQL query to run.")
  q.add_argument(
    "--sparql-file", dest="sparql_file", help="A file holding the SPARQL query."
  )
  q.add_argument(
    "--format",
    choices=["table", "csv", "json"],
    default="table",
    help="How --sparql and --cypher rows print (default table). CONSTRUCT and DESCRIBE print Turtle.",
  )
  q.add_argument(
    "--element", action="append", help="Element qname filter, e.g. us-gaap:Assets."
  )
  q.add_argument(
    "--period", action="append", help="Period end date YYYY-MM-DD (repeatable)."
  )
  q.add_argument(
    "--period-type",
    choices=["instant", "annual", "quarterly"],
    dest="period_type",
    help="Restrict to instant / annual-duration / quarterly-duration facts.",
  )
  q.set_defaults(func=_cmd_query)

  st = sub.add_parser(
    "store",
    help="Many reports in one graph on disk: build | add | list | remove | optimize.",
    description=(
      "Keep many holons in one graph on disk and query them together with "
      "`xbrlkit query --store`. The name picks the kind. An RDF store "
      "(.oxigraph: Oxigraph, embedded, no server; the rdf extra) is queried in "
      "SPARQL and changes a report at a time: adding one that is already there "
      "replaces it, and removing one leaves the others as they were. A "
      "property graph (.lbdb, or an .icebug tree; the lpg extra) is queried in "
      "Cypher and is built whole, since its reports share their nodes."
    ),
  )
  st_sub = st.add_subparsers(dest="store_command", required=True)
  sb = st_sub.add_parser(
    "build",
    help="Build a store from holons, replacing what is there: .oxigraph, .lbdb or .icebug.",
  )
  sb.add_argument("store", help="The store to write; its suffix picks the kind.")
  sb.add_argument("holon", nargs="+", help="One or more holon.jsonld files.")
  sa = st_sub.add_parser(
    "add", help="Add holons to an RDF store, replacing a report already in it."
  )
  sa.add_argument("store", help="The store's directory (created when missing).")
  sa.add_argument("holon", nargs="+", help="One or more holon.jsonld files.")
  sl = st_sub.add_parser("list", help="The reports in a store of either kind.")
  sl.add_argument("store", help="The store's directory.")
  sr = st_sub.add_parser("remove", help="Remove reports from an RDF store.")
  sr.add_argument("store", help="The store's directory.")
  sr.add_argument("report", nargs="+", help="A report IRI, as `store list` prints it.")
  so = st_sub.add_parser(
    "optimize", help="Compact an RDF store on disk, once many reports are added."
  )
  so.add_argument("store", help="The store's directory.")
  st.set_defaults(func=_cmd_store)

  va = sub.add_parser(
    "validate",
    help="Check a holon.jsonld against the format, one verdict per named graph.",
    description=(
      "Validate a holon: each named graph (#scene, #projection, #boundary, "
      "#lineage) against its own SHACL shapes, then the graphs together. The "
      "report is also read back and checked (it is whole, its calculations "
      "foot, its balance sheet balances). Exits 1 when the file does not meet "
      "the format; with --strict, also when the report check fails."
    ),
  )
  va.add_argument("infile", help="Path to a holon.jsonld.")
  va.add_argument(
    "--no-check",
    action="store_true",
    help="Check the file's shape only; skip reading the report back.",
  )
  va.add_argument(
    "--strict",
    action="store_true",
    help="Also exit 1 when the report check fails (a filing rarely foots everywhere).",
  )
  va.add_argument("--json", action="store_true", help="Print the verdict as JSON.")
  va.set_defaults(func=_cmd_validate)

  db = sub.add_parser(
    "databook",
    help="Write a holon.jsonld as a DataBook: the report as a document to read.",
    description=(
      "Project a holon into a DataBook (.databook.md): each section of the "
      "report as a table of its consolidated values, the same facts beside it "
      "as RDF, the validation verdict, and a pointer to the holon, which holds "
      "everything the document leaves out."
    ),
  )
  db.add_argument("infile", help="Path to a holon.jsonld.")
  db.add_argument(
    "-o", "--out", help="Output path (default: <name>.databook.md beside the holon)."
  )
  db.add_argument(
    "--details",
    action="store_true",
    help='Also draw a filing\'s "(Tables)" and "(Details)" sections.',
  )
  db.add_argument(
    "--no-rdf", action="store_true", help="Tables only; leave every fact to the holon."
  )
  db.add_argument(
    "--no-links",
    action="store_true",
    help="Plain values; do not link each one to its fact in the holon.",
  )
  db.add_argument(
    "--no-validate",
    action="store_true",
    help="Skip validating the holon; the document then carries no verdict.",
  )
  db.set_defaults(func=_cmd_databook)

  wb = sub.add_parser(
    "workbook",
    help="Write a holon.jsonld as an Excel workbook: a sheet per section.",
    description=(
      "Project a holon into a workbook (.xlsx): one sheet per section of the "
      "report, a row per line and a column per period, each line's breakdowns "
      "beneath it. Every number is the reported fact; no cell is a formula. "
      'Needs the xlsx extra: pip install "xbrlkit[xlsx]".'
    ),
  )
  wb.add_argument("infile", help="Path to a holon.jsonld.")
  wb.add_argument(
    "-o", "--out", help="Output path (default: <name>.xlsx beside the holon)."
  )
  wb.set_defaults(func=_cmd_workbook)

  c = sub.add_parser(
    "cache",
    help="The caches: status | download | extract | bundle | taxonomy.",
  )
  cache_common = argparse.ArgumentParser(add_help=False)
  cache_common.add_argument(
    "--cache-dir",
    default=None,
    help="Cache directory (default: $XBRLKIT_ARELLE_CACHE_DIR or ~/.cache/xbrlkit/arelle).",
  )
  cache_sub = c.add_subparsers(dest="cache_command", required=True)
  cache_sub.add_parser(
    "status", parents=[cache_common], help="Count the cache and check it is seeded."
  )
  d = cache_sub.add_parser(
    "download",
    parents=[cache_common],
    help="Fill the cache by loading the standard entry points (or the given URLs) through Arelle.",
  )
  d.add_argument("url", nargs="*", help="Entry-point URLs (default: the standard set).")
  d.add_argument(
    "--years", default=None, help="Taxonomy years for the standard set, e.g. 2022-2026."
  )
  e = cache_sub.add_parser(
    "extract", parents=[cache_common], help="Seed the cache from a bundle (tar.gz)."
  )
  e.add_argument("--bundle", required=True, help="Bundle path.")
  bd = cache_sub.add_parser(
    "bundle", parents=[cache_common], help="Pack the cache as a tar.gz."
  )
  bd.add_argument("--out", required=True, help="Output tar.gz path.")
  bd.add_argument(
    "--host", action="append", help="Only these hosts (repeatable; default: all)."
  )
  tx = cache_sub.add_parser(
    "taxonomy",
    help="Registered taxonomies (NSE financial results): add | list.",
  )
  tx_sub = tx.add_subparsers(dest="taxonomy_command", required=True)
  ta = tx_sub.add_parser(
    "add", help="Cache a downloaded taxonomy archive, matched by its SHA-256."
  )
  ta.add_argument("zip", help="The zip as downloaded.")
  tx_sub.add_parser(
    "list", help="The registered taxonomies, whether each is cached, and where from."
  )
  c.set_defaults(func=_cmd_cache)

  s = sub.add_parser(
    "serve",
    help="Serve loaded filings to an MCP client over Streamable HTTP (needs the mcp extra).",
    description=(
      "Load filings into memory and serve them over MCP with no authentication, "
      "bound to localhost. Each SOURCE is a local path (an inline .htm, an "
      "instance .xml, a filing directory or .zip), an http(s) URL, an EDGAR "
      "cik:accession, or a ticker with an optional form ('NVDA', 'NVDA 10-Q'). "
      "Filings can also be loaded later through the load_filing tool."
    ),
  )
  s.add_argument("sources", nargs="*", help="Filings to load at start (see above).")
  s.add_argument(
    "--host", default="127.0.0.1", help="Interface to bind (default: 127.0.0.1)."
  )
  s.add_argument("--port", type=int, default=8765, help="Port (default: 8765).")
  s.add_argument(
    "--path", default="/mcp", help="URL path of the MCP endpoint (default: /mcp)."
  )
  s.add_argument(
    "--transport",
    choices=["http", "stdio"],
    default="http",
    help="Streamable HTTP on --host:--port (default), or stdio for clients that speak nothing else.",
  )
  s.add_argument(
    "--out-dir",
    default=None,
    help=(
      "Where export_filing writes (default: ~/xbrlkit/output). Set it for a "
      "client that launches the server itself: Claude Desktop starts it in /."
    ),
  )
  s.add_argument(
    "--as",
    dest="representation",
    default="model",
    metavar="REPRESENTATION",
    help=(
      "The representation to serve: `model` (the parsed filing behind shaped "
      "tools; the only one in this release). Coming: tavi, holon, lpg, files."
    ),
  )
  s.add_argument(
    "--pure",
    action="store_true",
    help=(
      "A faithful reading of the filing and nothing more: no statement kinds, "
      "no detected Items, no period buckets, the ladder's read cap. The "
      "profile a benchmark rung runs under; the default is the product profile."
    ),
  )
  s.add_argument(
    "--with-document",
    dest="with_document",
    action="store_true",
    default=None,
    help=(
      "search_text / read_text read the whole primary document (default under "
      "the product profile)."
    ),
  )
  s.add_argument(
    "--without-document",
    dest="with_document",
    action="store_false",
    help=(
      "search_text / read_text read only the tagged text blocks — the form's "
      "own text (default under --pure)."
    ),
  )
  s.add_argument(
    "--viewer",
    default=None,
    help=(
      f"Viewer base URL for view_filing (default: {DEFAULT_VIEWER}). Its origin "
      "is the only one allowed to read what that tool serves."
    ),
  )
  s.set_defaults(func=_cmd_serve)

  v = sub.add_parser(
    "view",
    help="Open a filing in the browser-based report viewer.",
    description=(
      "Resolve a filing, serialize it, serve that one document on the loopback "
      "interface, and open the viewer at a URL that names it. SOURCE is a local "
      "path (an inline .htm, an instance .xml, a filing directory or .zip, a "
      "holon.jsonld or a tavi.json), an http(s) URL, an EDGAR cik:accession, a "
      "ticker with an optional form ('NVDA', 'NVDA 10-Q'), or an lei: for a "
      "filer outside EDGAR. A local file that already is the requested "
      "serialization is served as it is, with no parse. The server runs until "
      "Ctrl-C; while it does, the document is readable on that port by the "
      "viewer's origin."
    ),
  )
  v.add_argument("source", help="The filing to view (see above).")
  v.add_argument(
    "--as",
    dest="format",
    choices=VIEW_FORMATS,
    default="holon",
    help="The serialization the viewer reads: holon (default) or tavi.",
  )
  v.add_argument(
    "--viewer",
    default=None,
    help=f"Viewer base URL (default: {DEFAULT_VIEWER}). Its origin is the only one allowed to read the document.",
  )
  # Deliberately no --host: loopback is the premise the whole design rests on.
  # `http://127.0.0.1` is a potentially trustworthy origin, which is why an https
  # viewer may read it at all; Chrome refuses 0.0.0.0 outright, and any other
  # interface is a LAN exposure that buys nothing.
  v.add_argument(
    "--port", type=int, default=0, help="Port to bind (default: an ephemeral one)."
  )
  v.add_argument(
    "--no-open",
    dest="open",
    action="store_false",
    default=True,
    help="Print the viewer URL without opening a browser.",
  )
  v.set_defaults(func=_cmd_view)
  return parser


def main(argv: list[str] | None = None) -> int:
  load_dotenv()  # load SEC_GOV_USER_AGENT (and other overrides) from a local .env
  parser = build_parser()
  args = parser.parse_args(argv)
  try:
    return args.func(args)
  except Exception as exc:  # surface a clean message, not a traceback, to the CLI user
    print(f"error: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
  raise SystemExit(main())
