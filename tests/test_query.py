"""Tests for the in-memory SPARQL query layer (``query.py``).

Round-trips a hand-authored model through ``to_holon`` → ``parse_holon`` →
``fact_grid`` and asserts the consolidated-slice semantics that back MCP parity:
dimensional breakdowns are excluded, facts dedup on ``(qname, end)`` keeping the
newest, and period-type filtering works.

The free-form half (``run_sparql``) is checked on the same model: a query with
no ``GRAPH`` clause reads every named graph, holons loaded together stay apart
and share only what has the same IRI, and an update, ``SERVICE`` or ``FROM`` is
refused before anything runs.
"""

from __future__ import annotations

import json
from datetime import date

import pytest

from xbrlkit.cli import main
from xbrlkit.model import (
  Concept,
  DimQualifier,
  EntityIdentity,
  FilingMeta,
  Network,
  Arc,
  Period,
  Unit,
  XbrlFact,
  XbrlModel,
)
from xbrlkit.query import (
  SparqlError,
  SparqlRefused,
  check_sparql,
  fact_grid,
  format_result,
  load_holons,
  parse_holon,
  parse_holons,
  run_sparql,
)
from xbrlkit.serialize import to_holon


def _model() -> XbrlModel:
  """Revenue reported consolidated (two years) plus one segment breakdown."""
  concepts = {
    "us-gaap:Revenues": Concept(
      qname="us-gaap:Revenues",
      namespace="http://fasb.org/us-gaap/2024-01-31",
      name="Revenues",
      period_type="duration",
      balance="credit",
      is_numeric=True,
      item_type="monetaryItemType",
      pref_label="Revenues",
    ),
  }
  periods = [
    Period(
      id="D-2024",
      period_type="duration",
      start=date(2024, 1, 1),
      end=date(2024, 12, 31),
      duration_type="annual",
    ),
    Period(
      id="D-2023",
      period_type="duration",
      start=date(2023, 1, 1),
      end=date(2023, 12, 31),
      duration_type="annual",
    ),
  ]
  units = [Unit(id="usd", measure="iso4217:USD")]
  seg = DimQualifier(
    axis_qname="us-gaap:StatementBusinessSegmentsAxis",
    member_qname="acme:WidgetsMember",
    is_explicit=True,
    axis_type="segment",
  )
  facts = [
    XbrlFact(
      id="c24",
      concept_qname="us-gaap:Revenues",
      period_id="D-2024",
      unit_id="usd",
      entity_cik="0001234567",
      numeric_value=1000.0,
      value_kind="numeric",
    ),
    XbrlFact(
      id="d24",  # a dimensional breakdown for the same concept + period
      concept_qname="us-gaap:Revenues",
      period_id="D-2024",
      unit_id="usd",
      entity_cik="0001234567",
      dims=[seg],
      numeric_value=600.0,
      value_kind="numeric",
    ),
    XbrlFact(
      id="c23",
      concept_qname="us-gaap:Revenues",
      period_id="D-2023",
      unit_id="usd",
      entity_cik="0001234567",
      numeric_value=900.0,
      value_kind="numeric",
    ),
  ]
  networks = [
    Network(
      role_uri="http://acme.com/role/Income",
      definition="Consolidated Statements of Operations",
      kind="presentation",
      arcs=[Arc(from_qname="us-gaap:Revenues", to_qname="us-gaap:Revenues", order=1.0)],
    )
  ]
  return XbrlModel(
    filing=FilingMeta(accession="0000000000-24-000003", cik="0001234567", form="10-K"),
    entity=EntityIdentity(cik="0001234567", name="Acme"),
    concepts=concepts,
    periods=periods,
    units=units,
    facts=facts,
    networks=networks,
  )


def _graph():
  return parse_holon(to_holon(_model()))


def test_fact_grid_excludes_dimensional_breakdowns() -> None:
  rows = fact_grid(_graph(), elements=["us-gaap:Revenues"], period_type="annual")
  by_end = {r.end_date: r.value for r in rows}
  # The 600 segment breakdown must never surface as a consolidated value.
  assert by_end == {"2024-12-31": 1000.0, "2023-12-31": 900.0}


def test_fact_grid_period_filter() -> None:
  rows = fact_grid(
    _graph(),
    elements=["us-gaap:Revenues"],
    periods=["2024-12-31"],
    period_type="annual",
  )
  assert len(rows) == 1
  assert rows[0].value == 1000.0
  assert rows[0].qname == "us-gaap:Revenues"


def test_fact_grid_orders_newest_first() -> None:
  rows = fact_grid(_graph(), elements=["us-gaap:Revenues"], period_type="annual")
  assert [r.end_date for r in rows] == ["2024-12-31", "2023-12-31"]


# --- free-form SPARQL ---------------------------------------------------------

_RS = "PREFIX rs: <https://robosystems.ai/vocab/>\n"
_FACTS = _RS + "SELECT ?v WHERE { ?f a rs:Fact ; rs:numericValue ?v } ORDER BY ?v"


def _other_model() -> XbrlModel:
  """The same statement from a second filer: another report, the same concept."""
  model = _model()
  return model.model_copy(
    update={
      "filing": FilingMeta(
        accession="0000000000-24-000099", cik="0007654321", form="10-K"
      ),
      "entity": EntityIdentity(cik="0007654321", name="Bolt"),
      "facts": [
        fact.model_copy(update={"entity_cik": "0007654321"}) for fact in model.facts
      ],
    }
  )


def _values(result) -> list[float]:
  return [float(row[0]) for row in result]


def test_sparql_with_no_graph_clause_reads_every_named_graph() -> None:
  dataset = parse_holons([to_holon(_model())])
  # All three facts, the segment breakdown included: nothing is filtered for you.
  assert _values(run_sparql(dataset, _FACTS)) == [600.0, 900.0, 1000.0]


def test_sparql_graph_clause_narrows_to_one_kind_of_graph() -> None:
  dataset = parse_holons([to_holon(_model())])
  query = _RS + "SELECT DISTINCT ?g WHERE { GRAPH ?g { ?f a rs:Fact } }"
  graphs = [str(row[0]) for row in run_sparql(dataset, query)]
  assert len(graphs) == 1 and graphs[0].endswith("#scene")


def test_sparql_over_two_holons_is_a_union_that_shares_elements_only() -> None:
  dataset = parse_holons([to_holon(_model()), to_holon(_other_model())])
  assert len(_values(run_sparql(dataset, _FACTS))) == 6

  per_report = _RS + (
    "SELECT ?g (COUNT(?f) AS ?n) WHERE { GRAPH ?g { ?f a rs:Fact } } "
    "GROUP BY ?g ORDER BY ?g"
  )
  assert [int(row[1]) for row in run_sparql(dataset, per_report)] == [3, 3]

  shared = _RS + (
    "SELECT (COUNT(DISTINCT ?el) AS ?elements) (COUNT(DISTINCT ?p) AS ?periods) "
    "(COUNT(DISTINCT ?r) AS ?reports) WHERE { "
    "?f a rs:Fact ; rs:element ?el ; rs:period ?p . ?r a rs:Report }"
  )
  elements, periods, reports = (int(v) for v in next(iter(run_sparql(dataset, shared))))
  # One concept both filers report; each report's periods are its own nodes.
  assert (elements, periods, reports) == (1, 4, 2)


def test_sparql_ask_and_construct() -> None:
  dataset = parse_holons([to_holon(_model())])
  assert format_result(run_sparql(dataset, _RS + "ASK { ?f a rs:Fact }")) == "true\n"
  assert format_result(run_sparql(dataset, "ASK { ?s a <urn:none> }")) == "false\n"
  built = run_sparql(
    dataset,
    _RS + "CONSTRUCT { ?f <urn:worth> ?v } WHERE { ?f a rs:Fact ; rs:numericValue ?v }",
  )
  turtle = format_result(built, "json")  # a graph prints as Turtle whatever is asked
  assert sum("worth" in line for line in turtle.splitlines()) == 3
  assert turtle.startswith("@prefix")


def test_format_result_table_csv_and_json() -> None:
  dataset = parse_holons([to_holon(_model())])
  query = _RS + (
    "SELECT ?v ?missing WHERE { ?f a rs:Fact ; rs:numericValue ?v } ORDER BY ?v LIMIT 2"
  )
  table = format_result(run_sparql(dataset, query)).splitlines()
  assert table[0].split() == ["v", "missing"]
  assert set(table[1].replace(" ", "")) == {"-"}
  assert [float(line.split()[0]) for line in table[2:]] == [600.0, 900.0]

  lines = format_result(run_sparql(dataset, query), "csv").splitlines()
  assert lines[0] == "v,missing"
  assert [float(line.split(",")[0]) for line in lines[1:]] == [600.0, 900.0]
  assert all(line.endswith(",") for line in lines[1:])  # an unbound value is empty

  payload = json.loads(format_result(run_sparql(dataset, query), "json"))
  assert payload["head"]["vars"] == ["v", "missing"]
  assert len(payload["results"]["bindings"]) == 2

  with pytest.raises(ValueError, match="unknown format"):
    format_result(run_sparql(dataset, query), "xml")


@pytest.mark.parametrize(
  "query",
  [
    "INSERT DATA { <urn:a> <urn:b> <urn:c> }",
    "DELETE WHERE { ?s ?p ?o }",
    "DELETE { ?s ?p ?o } INSERT { ?s ?p 1 } WHERE { ?s ?p ?o }",
    "LOAD <https://example.org/data.ttl>",
    "CLEAR ALL",
    "DROP GRAPH <urn:g>",
    "SELECT * WHERE { SERVICE <https://example.org/sparql> { ?s ?p ?o } }",
    "SELECT * WHERE { ?a ?b ?c OPTIONAL { SERVICE SILENT <https://example.org/sparql> { ?s ?p ?o } } }",
    "SELECT * WHERE { { SELECT ?s WHERE { SERVICE <https://example.org/sparql> { ?s ?p ?o } } } }",
    "SELECT * WHERE { { ?a ?b ?c } UNION { SERVICE <https://example.org/sparql> { ?s ?p ?o } } }",
    "SELECT * WHERE { ?a ?b ?c FILTER EXISTS { SERVICE <https://example.org/sparql> { ?a ?p ?o } } }",
    "ASK { SERVICE <https://example.org/sparql> { ?s ?p ?o } }",
    "CONSTRUCT { ?s ?p ?o } WHERE { SERVICE <https://example.org/sparql> { ?s ?p ?o } }",
    "SELECT * FROM <https://example.org/graph> WHERE { ?s ?p ?o }",
    "SELECT * FROM <file:///etc/hosts> WHERE { ?s ?p ?o }",
    "SELECT * FROM NAMED <https://example.org/graph> WHERE { GRAPH ?g { ?s ?p ?o } }",
  ],
)
def test_sparql_refuses_what_writes_or_reaches_out(query: str) -> None:
  with pytest.raises(SparqlRefused):
    check_sparql(query)
  with pytest.raises(SparqlRefused):
    run_sparql(parse_holons([to_holon(_model())]), query)


def test_sparql_that_is_not_valid_says_so_and_is_not_a_refusal() -> None:
  with pytest.raises(SparqlError, match="Not a valid SPARQL query") as bad:
    check_sparql("SELEKT nothing")
  assert not isinstance(bad.value, SparqlRefused)
  # A prefix is never declared for the query, so it runs the same anywhere.
  with pytest.raises(SparqlError, match="PREFIX rs:") as undeclared:
    check_sparql("SELECT * WHERE { ?f a rs:Fact }")
  assert not isinstance(undeclared.value, SparqlRefused)
  # An update that does not parse is not valid either; only a real one is refused.
  with pytest.raises(SparqlError, match="Not a valid SPARQL query") as broken:
    check_sparql("INSERT DATA { <urn:a> <urn:b> }")
  assert not isinstance(broken.value, SparqlRefused)


def test_query_command_runs_sparql_over_one_holon_or_several(tmp_path, capsys) -> None:
  one = tmp_path / "one.holon.jsonld"
  two = tmp_path / "two.holon.jsonld"
  one.write_text(to_holon(_model()), encoding="utf-8")
  two.write_text(to_holon(_other_model()), encoding="utf-8")
  assert len(_values(run_sparql(load_holons([one, two]), _FACTS))) == 6

  count = _RS + "SELECT (COUNT(?f) AS ?n) WHERE { ?f a rs:Fact }"
  assert main(["query", "--in", str(one), "--sparql", count, "--format", "csv"]) == 0
  assert capsys.readouterr().out == "n\n3\n"

  saved = tmp_path / "count.rq"
  saved.write_text(count, encoding="utf-8")
  args = ["query", "--in", str(one), "--in", str(two), "--sparql-file", str(saved)]
  assert main([*args, "--format", "csv"]) == 0
  assert capsys.readouterr().out == "n\n6\n"


def test_query_command_exit_codes(tmp_path, capsys) -> None:
  holon = tmp_path / "one.holon.jsonld"
  holon.write_text(to_holon(_model()), encoding="utf-8")
  base = ["query", "--in", str(holon)]

  assert main([*base, "--sparql", "SELEKT nothing"]) == 1
  assert "Not a valid SPARQL query" in capsys.readouterr().err
  assert main([*base, "--sparql", "DELETE WHERE { ?s ?p ?o }"]) == 2
  assert "read-only" in capsys.readouterr().err
  service = "SELECT * WHERE { SERVICE <https://example.org/sparql> { ?s ?p ?o } }"
  assert main([*base, "--sparql", service]) == 2
  assert "SERVICE is not allowed" in capsys.readouterr().err

  ask = "ASK { ?s ?p ?o }"
  assert main([*base, "--sparql", ask, "--sparql-file", "q.rq"]) == 2
  assert main([*base, "--sparql", ask, "--element", "us-gaap:Revenues"]) == 2
  assert main([*base, "--sparql-file", str(tmp_path / "absent.rq")]) == 2
  missing = str(tmp_path / "absent.holon.jsonld")
  assert main(["query", "--in", missing, "--sparql", ask]) == 2
  capsys.readouterr()
  # A holon is read from its own text, here as everywhere else.
  foreign = tmp_path / "foreign.holon.jsonld"
  named = {**json.loads(holon.read_text()), "@context": "https://context.invalid/t"}
  foreign.write_text(json.dumps(named), encoding="utf-8")
  assert main(["query", "--in", str(foreign), "--sparql", ask]) == 2
  assert "context" in capsys.readouterr().err
  # The consolidated-fact query is unchanged and still reads exactly one holon.
  assert main([*base, "--in", str(holon), "--element", "us-gaap:Revenues"]) == 2
  assert main([*base, "--format", "csv"]) == 2
  capsys.readouterr()
  assert main([*base, "--element", "us-gaap:Revenues"]) == 0
  assert "us-gaap:Revenues" in capsys.readouterr().out
