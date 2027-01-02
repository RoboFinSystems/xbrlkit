"""The RDF store: many holons in one Oxigraph store, a report at a time.

A report is its named graphs, so adding one twice replaces it and removing one
leaves the others as they were. A query with no ``GRAPH`` clause reads the
merge of them all, and answers as rdflib does over the same holons.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("pyoxigraph")

from tests.conftest import ladybug_or_skip  # noqa: E402
from tests.test_query import _model, _other_model  # noqa: E402
from xbrlkit.cli import main  # noqa: E402
from xbrlkit.deserialize.holon import HolonError  # noqa: E402
from xbrlkit.query import SparqlError, SparqlRefused, parse_holons, run_sparql  # noqa: E402
from xbrlkit.serialize import to_holon  # noqa: E402
from xbrlkit.store import HolonStore, add_files, format_result  # noqa: E402

_RS = "PREFIX rs: <https://robosystems.ai/vocab/>\n"
_FACTS = _RS + "SELECT ?v WHERE { ?f a rs:Fact ; rs:numericValue ?v } ORDER BY ?v"
_COUNT = "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }"
_ELEMENT = _RS + 'SELECT ?e WHERE { ?e rs:internalId "us-gaap:Revenues" }'
_ACME = "https://robosystems.ai/report/0000000000-24-000003"
_BOLT = "https://robosystems.ai/report/0000000000-24-000099"


def _values(result) -> list[float]:
  return [float(row[0].value) for row in result]


def _rows(result) -> int:
  return len(list(result))


def _with_lineage(holon: str) -> str:
  """The holon with a ``#lineage`` graph beside its own, as a lineage holon has."""
  doc = json.loads(holon)
  root = doc["@graph"][0]["@id"].rpartition("#")[0]
  lineage = {
    "@id": f"{root}#lineage",
    "@graph": [{"@id": "urn:entry:1", "urn:amount": 5}],
  }
  return json.dumps({**doc, "@graph": [*doc["@graph"], lineage]})


def test_two_reports_are_held_apart_and_queried_together() -> None:
  store = HolonStore()
  acme = store.add(to_holon(_model()))
  bolt = store.add(to_holon(_other_model()))

  assert (acme.iri, bolt.iri) == (_ACME, _BOLT)
  assert acme.graphs == ("scene", "projection") and not acme.replaced
  assert [report.iri for report in store.reports()] == [_ACME, _BOLT]
  # No GRAPH clause: every report, the segment breakdowns included.
  assert _values(store.query(_FACTS)) == [600.0, 600.0, 900.0, 900.0, 1000.0, 1000.0]
  # GRAPH narrows to one report.
  one = _RS + f"SELECT ?v WHERE {{ GRAPH <{_BOLT}#scene> {{ ?f rs:numericValue ?v }} }}"
  assert sorted(_values(store.query(one))) == [600.0, 900.0, 1000.0]


def test_a_plain_query_reads_the_merge_and_answers_as_rdflib_does() -> None:
  holons = [to_holon(_model()), to_holon(_other_model())]
  store = HolonStore()
  for holon in holons:
    store.add(holon)
  dataset = parse_holons(holons)

  # Four graphs describe the element (two reports, scene and projection each);
  # merged, it is one statement, and a join through it repeats nothing.
  join = _RS + (
    'SELECT ?f WHERE { ?e rs:internalId "us-gaap:Revenues" . ?f rs:element ?e }'
  )
  for query, rows in ((_ELEMENT, 1), (join, 6), (_COUNT, 1)):
    assert _rows(store.query(query)) == _rows(run_sparql(dataset, query)) == rows
  assert store.count() == int(next(iter(run_sparql(dataset, _COUNT)))[0])
  # GRAPH still reads each graph on its own.
  scoped = _ELEMENT.replace("WHERE { ", "WHERE { GRAPH ?g { ") + " }"
  assert _rows(store.query(scoped)) == 4


def test_adding_a_report_again_replaces_it() -> None:
  store = HolonStore()
  first = store.add(to_holon(_model()))
  store.add(to_holon(_other_model()))
  before = store.count()

  again = store.add(to_holon(_model()))
  assert again.replaced and again.quads == first.quads
  assert store.count() == before
  assert len(store.reports()) == 2
  assert _values(store.query(_FACTS)) == [600.0, 600.0, 900.0, 900.0, 1000.0, 1000.0]


def test_a_holon_and_its_lineage_holon_are_one_report() -> None:
  plain = to_holon(_model())
  alone = HolonStore()
  alone.add(plain)

  store = HolonStore()
  with_lineage = store.add(_with_lineage(plain))
  assert with_lineage.graphs == ("scene", "projection", "lineage")
  assert format_result(store.query("ASK { <urn:entry:1> ?p ?o }")) == "true\n"

  # The plain holon of the same report replaces all of it, the lineage too.
  replaced = store.add(plain)
  assert replaced.replaced and store.count() == alone.count()
  assert store.reports()[0].graphs == ("scene", "projection")
  assert format_result(store.query("ASK { <urn:entry:1> ?p ?o }")) == "false\n"


def test_removing_a_report_leaves_the_others_as_they_were() -> None:
  alone = HolonStore()
  alone.add(to_holon(_other_model()))

  store = HolonStore()
  store.add(to_holon(_model()))
  store.add(to_holon(_other_model()))
  assert store.remove(_ACME) is True
  assert [report.iri for report in store.reports()] == [_BOLT]
  # What the other report also states stays in the merge; the rest is gone.
  assert store.count() == alone.count()
  assert _rows(store.query(_ELEMENT)) == 1
  assert _values(store.query(_FACTS)) == [600.0, 900.0, 1000.0]
  assert store.remove(_ACME) is False
  # Listing and then writing does not stall an in-memory store.
  for report in store.reports():
    assert store.remove(report.iri)
  assert store.count() == 0 and store.reports() == []
  assert _rows(store.query(_ELEMENT)) == 0


def test_a_statement_stays_in_the_merge_while_any_report_states_it() -> None:
  third = _other_model()
  third = third.model_copy(
    update={
      "filing": third.filing.model_copy(update={"accession": "0000000000-24-000777"})
    }
  )
  store = HolonStore()
  added = [store.add(to_holon(m)) for m in (_model(), _other_model(), third)]
  assert _rows(store.query(_ELEMENT)) == 1
  # Two reports go, one after the other; the third still describes the element.
  for report in added[:2]:
    assert store.remove(report.iri)
    assert _rows(store.query(_ELEMENT)) == 1
  assert store.remove(added[2].iri)
  assert _rows(store.query(_ELEMENT)) == 0 and store.count() == 0


def test_a_store_on_disk_is_there_when_reopened(tmp_path) -> None:
  holon = tmp_path / "acme.holon.jsonld"
  holon.write_text(to_holon(_model()), encoding="utf-8")
  path = tmp_path / "reports.oxigraph"

  store = HolonStore(path)
  add_files(store, [holon])
  held = store.count()
  store.flush()
  del store

  reopened = HolonStore(path)
  assert reopened.count() == held > 0
  assert _values(reopened.query(_FACTS)) == [600.0, 900.0, 1000.0]
  with pytest.raises(ValueError, match="path"):
    HolonStore(read_only=True)


def test_what_is_not_one_holon_is_refused() -> None:
  store = HolonStore()
  with pytest.raises(HolonError, match="not JSON"):
    store.add("not json at all")
  with pytest.raises(HolonError, match="no named graph of a holon"):
    store.add(json.dumps({"@id": "urn:a", "urn:p": "x"}))

  acme, bolt = json.loads(to_holon(_model())), json.loads(to_holon(_other_model()))
  two = {**acme, "@graph": [*acme["@graph"], *bolt["@graph"]]}
  with pytest.raises(HolonError, match="one report"):
    store.add(json.dumps(two))
  named = {**acme, "@context": "https://context.invalid/terms"}
  with pytest.raises(HolonError, match="context"):
    store.add(json.dumps(named))
  assert store.count() == 0 and store.reports() == []

  # Quads outside the report's own graphs are left out, and counted.
  stray = {"@id": "urn:elsewhere", "@graph": [{"@id": "urn:a", "urn:p": "x"}]}
  added = store.add(json.dumps({**acme, "@graph": [*acme["@graph"], stray]}))
  assert added.skipped == 1
  assert format_result(store.query("ASK { <urn:a> ?p ?o }")) == "false\n"
  assert format_result(store.query("ASK { GRAPH ?g { <urn:a> ?p ?o } }")) == "false\n"


@pytest.mark.parametrize(
  "query",
  [
    "DELETE WHERE { ?s ?p ?o }",
    "LOAD <https://example.org/data.ttl>",
    "SELECT * WHERE { SERVICE <https://example.org/sparql> { ?s ?p ?o } }",
    "SELECT * FROM <https://example.org/graph> WHERE { ?s ?p ?o }",
  ],
)
def test_the_store_refuses_what_writes_or_reaches_out(query: str) -> None:
  store = HolonStore()
  store.add(to_holon(_model()))
  before = store.count()
  with pytest.raises(SparqlRefused):
    store.query(query)
  assert store.count() == before > 0


def test_a_query_that_is_not_valid_says_so() -> None:
  store = HolonStore()
  with pytest.raises(SparqlError, match="Not a valid SPARQL query") as bad:
    store.query("SELEKT nothing")
  assert not isinstance(bad.value, SparqlRefused)


def test_format_result_table_csv_json_ask_and_turtle() -> None:
  store = HolonStore()
  store.add(to_holon(_model()))
  query = _RS + (
    "SELECT ?v ?missing WHERE { ?f a rs:Fact ; rs:numericValue ?v } ORDER BY ?v LIMIT 2"
  )
  assert format_result(store.query(query)) == "v    missing\n---  -------\n600\n900\n"
  assert format_result(store.query(query), "csv") == "v,missing\n600,\n900,\n"
  body = json.loads(format_result(store.query(query), "json"))
  assert body["head"]["vars"] == ["v", "missing"]
  assert [row["v"]["value"] for row in body["results"]["bindings"]] == ["600", "900"]

  assert format_result(store.query("ASK { ?s ?p ?o }")) == "true\n"
  assert format_result(store.query("ASK { <urn:no> ?p ?o }")) == "false\n"
  turtle = format_result(
    store.query(_RS + "CONSTRUCT { ?f a rs:Fact } WHERE { ?f a rs:Fact }"), "csv"
  )
  assert "vocab/Fact" in turtle
  with pytest.raises(ValueError, match="unknown format"):
    format_result(store.query(query), "xml")


def test_store_commands_add_list_query_and_remove(tmp_path, capsys) -> None:
  acme = tmp_path / "acme.holon.jsonld"
  bolt = tmp_path / "bolt.holon.jsonld"
  acme.write_text(to_holon(_model()), encoding="utf-8")
  bolt.write_text(to_holon(_other_model()), encoding="utf-8")
  store = str(tmp_path / "reports.oxigraph")

  assert main(["store", "add", store, str(acme), str(bolt)]) == 0
  out = capsys.readouterr().out
  assert f"added     {_ACME}" in out and f"added     {_BOLT}" in out
  assert main(["store", "add", store, str(acme)]) == 0
  assert f"replaced  {_ACME}" in capsys.readouterr().out

  assert main(["store", "list", store]) == 0
  listed = capsys.readouterr()
  assert _ACME in listed.out and _BOLT in listed.out and "2 reports" in listed.err

  assert main(["query", "--store", store, "--sparql", _COUNT, "--format", "csv"]) == 0
  total = int(capsys.readouterr().out.splitlines()[1])
  assert main(["store", "remove", store, _ACME]) == 0
  assert "removed" in capsys.readouterr().out
  assert main(["store", "optimize", store]) == 0
  assert main(["query", "--store", store, "--sparql", _COUNT, "--format", "csv"]) == 0
  assert 0 < int(capsys.readouterr().out.splitlines()[1]) < total


def test_store_command_exit_codes(tmp_path, capsys) -> None:
  acme = tmp_path / "acme.holon.jsonld"
  acme.write_text(to_holon(_model()), encoding="utf-8")
  store = str(tmp_path / "reports.oxigraph")
  assert main(["store", "add", store, str(acme)]) == 0
  capsys.readouterr()

  # A report that is not there, a file that is not a holon, a store that is not there.
  assert main(["store", "remove", store, _BOLT]) == 1
  assert "no report" in capsys.readouterr().err
  broken = tmp_path / "broken.holon.jsonld"
  broken.write_text("not json at all", encoding="utf-8")
  assert main(["store", "add", store, str(broken)]) == 2
  assert "not JSON" in capsys.readouterr().err
  assert main(["store", "add", store, str(tmp_path / "absent.holon.jsonld")]) == 2
  assert main(["store", "list", str(tmp_path / "absent.oxigraph")]) == 2
  empty = tmp_path / "empty"
  empty.mkdir()
  assert main(["store", "list", str(empty)]) == 2
  assert main(["query", "--store", str(empty), "--sparql", "ASK { ?s ?p ?o }"]) == 2
  capsys.readouterr()

  # One bad file in a list: it is named, the files after it are still added.
  bolt = tmp_path / "bolt.holon.jsonld"
  bolt.write_text(to_holon(_other_model()), encoding="utf-8")
  assert main(["store", "add", store, str(broken), str(bolt)]) == 2
  result = capsys.readouterr()
  assert f"error: {broken}: " in result.err and f"added     {_BOLT}" in result.out

  ask = "ASK { ?s ?p ?o }"
  absent = str(tmp_path / "absent.oxigraph")
  assert main(["query", "--store", store, "--sparql", "SELEKT nothing"]) == 1
  assert main(["query", "--store", store, "--sparql", "DELETE WHERE { ?s ?p ?o }"]) == 2
  assert main(["query", "--store", store, "--in", str(acme), "--sparql", ask]) == 2
  assert main(["query", "--store", store, "--element", "us-gaap:Revenues"]) == 2
  assert main(["query", "--store", absent, "--sparql", ask]) == 2
  assert main(["query", "--sparql", ask]) == 2
  capsys.readouterr()
  assert main(["query", "--store", store, "--sparql", ask]) == 0
  assert capsys.readouterr().out == "true\n"


# --- one graph of several reports, of either kind ------------------------------

_CYPHER_FACTS = "MATCH (f:Fact) RETURN f.numeric_value AS v ORDER BY v"


def _two_holons(tmp_path) -> list[str]:
  acme = tmp_path / "acme.holon.jsonld"
  bolt = tmp_path / "bolt.holon.jsonld"
  acme.write_text(to_holon(_model()), encoding="utf-8")
  bolt.write_text(to_holon(_other_model()), encoding="utf-8")
  return [str(acme), str(bolt)]


def test_store_build_writes_either_kind_and_each_answers_in_its_language(
  tmp_path, capsys
) -> None:
  ladybug_or_skip()
  holons = _two_holons(tmp_path)
  rdf, lpg = str(tmp_path / "reports.oxigraph"), str(tmp_path / "reports.lbdb")
  for store in (rdf, lpg):
    assert main(["store", "build", store, *holons]) == 0
    assert "2 reports" in capsys.readouterr().out
    assert main(["store", "list", store]) == 0
    listed = capsys.readouterr()
    assert "2 reports" in listed.err and "0000000000-24-000099" in listed.out

  # The same six facts, asked for in SPARQL of one and Cypher of the other.
  assert main(["query", "--store", rdf, "--sparql", _FACTS, "--format", "csv"]) == 0
  sparql = [float(v) for v in capsys.readouterr().out.split()[1:]]
  assert (
    main(["query", "--store", lpg, "--cypher", _CYPHER_FACTS, "--format", "csv"]) == 0
  )
  cypher = [float(v) for v in capsys.readouterr().out.split()[1:]]
  assert sparql == cypher == [600.0, 600.0, 900.0, 900.0, 1000.0, 1000.0]

  assert (
    main(["query", "--store", lpg, "--cypher", _CYPHER_FACTS, "--format", "json"]) == 0
  )
  answer = json.loads(capsys.readouterr().out)
  assert answer["columns"] == ["v"] and answer["row_count"] == 6
  assert (
    main(["query", "--store", lpg, "--cypher", _CYPHER_FACTS, "--max-rows", "2"]) == 0
  )
  capped = capsys.readouterr()
  assert (
    capped.out.splitlines()[2:] == ["600.0", "600.0"] and "2 of 6 rows" in capped.err
  )

  # Building again replaces what was there.
  assert main(["store", "build", rdf, holons[0]]) == 0
  assert main(["store", "build", lpg, holons[0]]) == 0
  capsys.readouterr()
  for store in (rdf, lpg):
    assert main(["store", "list", store]) == 0
    assert "1 reports" in capsys.readouterr().err


def test_each_kind_of_store_takes_its_own_language_and_verbs(tmp_path, capsys) -> None:
  ladybug_or_skip()
  holons = _two_holons(tmp_path)
  rdf, lpg = str(tmp_path / "reports.oxigraph"), str(tmp_path / "reports.lbdb")
  assert main(["store", "build", rdf, *holons]) == 0
  assert main(["store", "build", lpg, *holons]) == 0
  capsys.readouterr()

  ask, match = "ASK { ?s ?p ?o }", "MATCH (r:Report) RETURN count(r) AS n"
  assert main(["query", "--store", lpg, "--sparql", ask]) == 2
  assert "--cypher" in capsys.readouterr().err
  assert main(["query", "--store", rdf, "--cypher", match]) == 2
  assert "--sparql" in capsys.readouterr().err
  assert main(["query", "--in", holons[0], "--cypher", match]) == 2
  assert main(["query", "--store", lpg, "--cypher", match, "--sparql", ask]) == 2
  assert (
    main(["query", "--store", lpg, "--cypher", match, "--cypher-file", "q.cyp"]) == 2
  )
  assert main(["query", "--store", lpg, "--cypher", match, "--element", "x:Y"]) == 2
  assert (
    main(["query", "--store", str(tmp_path / "absent.lbdb"), "--cypher", match]) == 2
  )
  capsys.readouterr()
  # A write is refused (2); a query the engine rejects is an error (1).
  assert (
    main(["query", "--store", lpg, "--cypher", "MATCH (f:Fact) DETACH DELETE f"]) == 2
  )
  assert "read-only" in capsys.readouterr().err
  assert main(["query", "--store", lpg, "--cypher", "MATCH (f:Nope) RETURN f"]) == 1
  capsys.readouterr()

  # A property graph shares its nodes between reports, so it is built whole.
  for verb in (["add", lpg, holons[0]], ["remove", lpg, _ACME], ["optimize", lpg]):
    assert main(["store", *verb]) == 2
    assert "built whole" in capsys.readouterr().err
  assert main(["store", "add", str(tmp_path / "new.lbdb"), holons[0]]) == 2
  assert not (tmp_path / "new.lbdb").exists()
  capsys.readouterr()


def test_a_store_build_that_fails_leaves_what_was_there(tmp_path, capsys) -> None:
  holons = _two_holons(tmp_path)
  rdf = tmp_path / "reports.oxigraph"
  assert main(["store", "build", str(rdf), *holons]) == 0
  broken = tmp_path / "broken.holon.jsonld"
  broken.write_text("not json at all", encoding="utf-8")
  capsys.readouterr()

  assert main(["store", "build", str(rdf), holons[0], str(broken)]) == 2
  assert f"{broken}: " in capsys.readouterr().err
  assert main(["store", "list", str(rdf)]) == 0
  assert "2 reports" in capsys.readouterr().err
  assert not (tmp_path / "reports.oxigraph.building").exists()

  # The name says what the store is, and a folder that is not a store stays.
  assert main(["store", "build", str(tmp_path / "reports.graph"), *holons]) == 2
  assert ".oxigraph" in capsys.readouterr().err
  mine = tmp_path / "mine.oxigraph"
  mine.mkdir()
  (mine / "notes.txt").write_text("keep", encoding="utf-8")
  assert main(["store", "build", str(mine), *holons]) == 2
  assert (mine / "notes.txt").read_text(encoding="utf-8") == "keep"
  assert (
    main(["store", "build", str(tmp_path / "absent.lbdb"), "absent.holon.jsonld"]) == 2
  )


def test_the_all_extra_names_every_other_extra() -> None:
  import tomllib
  from pathlib import Path

  project = tomllib.loads(
    (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
  )["project"]
  extras = project["optional-dependencies"]
  (everything,) = extras["all"]
  named = set(everything.removeprefix("xbrlkit[").removesuffix("]").split(","))
  assert named == set(extras) - {"all", "dev"}


def test_a_property_graph_build_never_replaces_what_is_not_one(
  tmp_path, capsys
) -> None:
  ladybug_or_skip()
  holons = _two_holons(tmp_path)
  for name in ("notes.lbdb", "notes.icebug"):
    mine = tmp_path / name
    mine.mkdir()
    (mine / "notes.txt").write_text("keep", encoding="utf-8")
    assert main(["store", "build", str(mine), *holons]) == 2
    assert "left as it is" in capsys.readouterr().err
    assert (mine / "notes.txt").read_text(encoding="utf-8") == "keep"
  a_file = tmp_path / "paper.icebug"
  a_file.write_text("keep", encoding="utf-8")
  assert main(["store", "build", str(a_file), *holons]) == 2
  assert a_file.read_text(encoding="utf-8") == "keep"
  capsys.readouterr()

  # A tree built beside its path still says where it lives once it is moved there.
  tree = tmp_path / "reports.icebug"
  assert main(["store", "build", str(tree), *holons]) == 0
  assert main(["store", "build", str(tree), holons[0]]) == 0
  schema = (tree / "schema.cypher").read_text(encoding="utf-8")
  assert tree.resolve().as_posix() in schema and ".building" not in schema
  capsys.readouterr()
  assert main(["store", "list", str(tree)]) == 0
  assert "1 reports" in capsys.readouterr().err
  assert [p.name for p in tmp_path.iterdir() if "building" in p.name] == []


def test_store_add_fills_an_empty_folder(tmp_path, capsys) -> None:
  holons = _two_holons(tmp_path)
  empty = tmp_path / "reports"
  empty.mkdir()
  assert main(["store", "add", str(empty), holons[0]]) == 0
  assert main(["store", "list", str(empty)]) == 0
  assert "1 reports" in capsys.readouterr().err
  other = tmp_path / "other"
  other.mkdir()
  assert main(["store", "remove", str(other), _ACME]) == 2
  assert main(["store", "optimize", str(other)]) == 2


def test_cypher_cells_are_plain_text_and_the_row_cap_is_at_least_one(
  tmp_path, capsys
) -> None:
  ladybug_or_skip()
  lpg = str(tmp_path / "reports.lbdb")
  assert main(["store", "build", lpg, *_two_holons(tmp_path)]) == 0
  capsys.readouterr()
  flags = "MATCH (f:Fact) RETURN DISTINCT f.has_dimensions AS d ORDER BY d"
  assert main(["query", "--store", lpg, "--cypher", flags, "--format", "csv"]) == 0
  assert capsys.readouterr().out.splitlines() == ["d", "false", "true"]
  assert main(["query", "--store", lpg, "--cypher", flags, "--max-rows", "0"]) == 2
  assert "--max-rows" in capsys.readouterr().err


def test_a_closed_store_lets_go_of_its_directory(tmp_path) -> None:
  import shutil

  path = tmp_path / "reports.oxigraph"
  store = HolonStore(path)
  store.add(to_holon(_model()))
  store.flush()
  store.close()
  store.close()  # twice is fine
  # On Windows this fails while anything still holds the store's files open.
  shutil.rmtree(path)
  assert not path.exists()


# --- a query with a time limit, as the MCP tool runs it -------------------------


def test_run_sparql_returns_plain_rows_with_a_cap_and_a_time_limit(tmp_path) -> None:
  from xbrlkit.store import build_store, run_sparql

  store = tmp_path / "reports.oxigraph"
  build_store(store, _two_holons(tmp_path))

  answer = run_sparql(store, _FACTS)
  assert answer["columns"] == ["v"] and answer["row_count"] == 6
  # A numeric literal comes back as a number, not as its text, and a whole
  # one as an int, so an amount is exact however large it is.
  assert [row["v"] for row in answer["rows"]] == [600, 600, 900, 900, 1000, 1000]
  assert all(isinstance(row["v"], int) for row in answer["rows"])
  capped = run_sparql(store, _FACTS, max_rows=2)
  assert len(capped["rows"]) == 2 and capped["row_count"] == 6
  assert "2 of 6 rows" in capped["note"]
  none = run_sparql(store, _RS + "SELECT ?f WHERE { ?f a rs:Nothing }")
  assert none["row_count"] == 0 and "0 rows" in none["note"]

  assert run_sparql(store, "ASK { ?s ?p ?o }") == {"answer": True}
  built = run_sparql(store, _RS + "CONSTRUCT { ?f a rs:Fact } WHERE { ?f a rs:Fact }")
  assert (
    built["columns"] == ["subject", "predicate", "object"] and built["row_count"] == 6
  )

  with pytest.raises(SparqlRefused):
    run_sparql(store, "DELETE WHERE { ?s ?p ?o }")
  with pytest.raises(SparqlError, match="Not a valid SPARQL query"):
    run_sparql(store, "SELEKT nothing")
  with pytest.raises(SparqlError, match="timed out"):
    run_sparql(store, _FACTS, timeout_s=0.0)
  with pytest.raises(SparqlError, match="not an RDF store"):
    run_sparql(tmp_path / "acme.holon.jsonld", _FACTS)
