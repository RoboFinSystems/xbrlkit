"""The RDF store: many holons in one Oxigraph store, a report at a time.

A report is its named graphs, so adding one twice replaces it and removing one
leaves the others as they were. A query with no ``GRAPH`` clause reads the
merge of them all, and answers as rdflib does over the same holons.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("pyoxigraph")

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
