# Serialize — the projections

Five portable representations, all hanging off one parse. Fidelity loss is a
*projection* choice, never a limitation of [`XbrlModel`](../model.py): the
parse captures the full XBRL and each serializer decides what to shed.

| Target | Status | Notes |
| --- | --- | --- |
| **holon** (`.holon.jsonld`) | shipped | RDF/JSON-LD, renders in the [xbrlkit viewer](https://xbrlkit.com/). **Lossless against the model** — see below |
| **Tavi** (`.tavi.json`) | shipped | [Project Tavi](https://www.xbrl.org/Specification/tavi/PWD-2026-09-01/tavi-PWD-2026-09-01.html) compiled model, PWD-2026-09-01 |
| **OIM** (`.oim.json`) | shipped | xBRL-JSON, checked fact-for-fact against Arelle's own writer |
| **property graph** (`.lbdb`, icebug-disk, parquet) | shipped | the [RoboSystems](https://robosystems.ai) `sec` graph's tables, ids and DDL, as one LadybugDB file per filing or an icebug-disk tree any LadybugDB queries in place |
| **ClawDog** (`.clawdog.jsonld`) | shipped | authored-report JSON-LD with fact provenance and calculation equations |

Three of them read back: see [`deserialize/`](../deserialize/README.md).

```python
from xbrlkit.serialize import (
  to_clawdog_report,
  to_holon,
  to_tavi_report,
  to_oim,
  to_graph_tables,
)

clawdog, gaps = to_clawdog_report(model)
holon = to_holon(model)
tavi, gaps = to_tavi_report(model)  # the document, and what it could not express
```

## The OIM projection is the one with a reference implementation

Arelle's `saveLoadableOIM` writes the same document from the same filing. A
second writer is redundant as a feature — its value is that **every difference
is a fidelity bug in the parse or the model**, and those same bugs are
otherwise silent in the holon output: its own check
([`holon/`](../holon/README.md)) says a file is well formed, not that the
parse behind it was faithful. Current
parity is every fact on 3M FY2024 (3,150) and Boeing FY2024 (2,688), and all
but one on Microsoft FY2024 (1,855 of 1,856); footnotes are the one construct
the model does not carry.

## Tavi, and its gap report

Tavi is a **public working draft** whose name is explicitly a working title.
The emitter is written against the prose of PWD-2026-09-01, checked against the
eight example models published with the draft, and then diffed object class by
object class against the compiled model Arelle's `XbrlModel` plugin writes for
the same filing.

`to_tavi_report` returns a **`GapReport`** beside the document, split into what
the model cannot express and what this emitter has not mapped yet, so neither
is blamed for the other. That report is the substantive output of the exercise.
`SPEC_AMBIGUITIES` records where the draft is unclear or contradicts itself and
what this emitter chose.

The one genuine transformation is dimensionality: XBRL says it with arcroles
over `<xs:element>`s — a hypercube is an element, an axis is an element — while
Tavi gives each its own object type, so the definition networks are read back
into cube, dimension, domain class, domain network and member objects.

## The holon

The holon is the RDF/JSON-LD projection and the one standardisation candidate
in the set (see [`namespaces.py`](../namespaces.py)). It is a dataset of three
named graphs — **scene** (report, entity, facts, periods, units, dimensions),
**projection** (elements, structures, associations) and **boundary** (the
calculation roll-ups).

The format is written down, graph by graph, in
[`holon/README.md`](../holon/README.md), and `xbrlkit validate` checks a file
against it.

It is **lossless against `XbrlModel`**, and the round trip is the gate: model →
holon → model is identical on all 26 filings of the Filing Ladder corpus across
facts (values, decimals, dimensions, nil, language), labels (role and
language), all three network kinds (order, weight, preferred label, roots),
every concept field, and units and periods including their ids. The one thing
not carried is an element that no fact, network or dimension mentions — the
partitioner drops it, and a real parse does not produce one.

Two decisions inside it are load-bearing:

- **Each document binds its own prefixes**, from the namespaces the concepts,
  their declared types and the units carry. The alternative — a fixed table of
  year-normalized stems — addressed a us-gaap concept at an IRI FASB never
  minted and left a filer's own concepts spelling out a robosystems.ai URL.
  Year-independent identity is `rs-gaap`'s job, a real taxonomy with
  equivalence arcs onto each us-gaap version.
- **A label is a literal with a role, not a node.** Every label role is one
  predicate (`terseLabel`, `negatedLabel`, `periodStartLabel`, …); reifying
  them would add a node per label, half again as many nodes as a report has.

## The property graph

`xbrlkit build --format lpg` (with the `lpg` extra) writes the filing as a
single-file [LadybugDB](https://github.com/LadybugDB/ladybug) database with the
tables the RoboSystems `sec` graph is built from — the same node labels,
relationship types, columns and ids, declared once in
[`xbrlkit.schema`](../schema/__init__.py) — so Cypher written against the
shared graph runs on the file and a fact in either is the same row.

```python
from xbrlkit.serialize import to_graph_tables, write_parquet, build_lbug, write_icebug

tables = to_graph_tables(model)  # node and relationship rows, schema order
write_parquet(tables, Path("out/mmm"))  # nodes/*.parquet, relationships/*.parquet
build_lbug(tables, Path("out/mmm.lbdb"))  # CREATE TABLE … + COPY FROM, one file
write_icebug(tables, Path("out/mmm.icebug"))  # icebug-disk: parquet CSR + schema.cypher
```

On Windows the LadybugDB wheel needs the OpenSSL 3 DLLs (`libssl-3-x64.dll`,
`libcrypto-3-x64.dll`) and does not bundle them
([#1738](https://github.com/LadybugDB/ladybug/issues/1738)). A folder on `PATH`
is not enough: register it with `os.add_dll_directory` before `ladybug` is
imported.

### Two containers, one set of rows

**The `.lbdb` is the graph to build and query.** It is LadybugDB's own storage:
one file, loaded by `COPY`, with the indexes the engine plans around, readable
by the engine version that wrote it or a later one that still reads that
storage version. **The icebug-disk tree is experimental** — a proof of concept of
the portable form. An icebug-disk tree
([spec](https://github.com/Ladybug-Memory/icebug-format)) is the same tables as
plain parquet in CSR layout — `nodes_<Label>.parquet` (a row's position is the
node's offset), and per relationship an `indices_<TYPE>.parquet` (targets and
edge properties, sorted by source) and an `indptr_<TYPE>.parquet` (row
pointers) — plus a `schema.cypher` that declares every table over the tree. A
LadybugDB database runs that file and queries the parquet where it lies: no
load, no engine version tied to the files, and no LadybugDB needed to write
them. LadybugDB's own `EXPORT DATABASE` writes the same layout from 0.21 on.

```python
import ladybug

conn = ladybug.Connection(ladybug.Database(":memory:"))
schema = Path("out/mmm.icebug/schema.cypher").read_text(encoding="utf-8")
for statement in schema.split(";\n"):
  if statement.strip():
    conn.execute(statement)
conn.execute("MATCH (f:Fact)-[:FACT_HAS_ELEMENT]->(e:Element) RETURN e.qname, count(f)")
```

`schema.cypher` names where the tree lives — this directory's absolute path by
default, or `write_icebug(..., storage="https://…")` (or `s3://`, `hf://`) for a
tree you host; remote reads need LadybugDB's `httpfs` extension. Every table is
read back through Cypher identical to the `.lbdb` built from the same rows, on
LadybugDB 0.18.1, 0.20.2 and 0.21.0. Two engine defects, fixed upstream in
0.21.1, to know on an older engine: write relationship patterns with a type (`-[:FACT_HAS_ELEMENT]->`, never
`-[r]->`), since untyped patterns over icebug-disk tables return wrong rows
([#1066](https://github.com/LadybugDB/ladybug/issues/1066)); and on 0.21.0 a
pattern that changes direction and then filters a later node can fail
([#1068](https://github.com/LadybugDB/ladybug/issues/1068)).

And a pattern that joins several relationships in one `MATCH` slows sharply as
the tree grows. The same query — facts of one concept joined to their periods —
on stacks of 10-Ks, on engine 0.20.2 (the 90-filing tree times out the same way
on 0.18.1 and 0.21.1):

| stack | facts | tree, one `MATCH` | tree, chained with `WITH` | `.lbdb` |
| --- | --- | --- | --- | --- |
| 10 filings | 23 k | 1.0 s | 0.2 s | — |
| 90 filings | 240 k | over 45 s | 0.8–2.7 s | 0.2 s |

So query the `.lbdb`; on a tree, keep one relationship per `MATCH` and chain
the steps with `WITH`.

### Stacking filings

`merge_graph_tables` puts several filings into one graph before either
container is written. The ids are content-addressed, so what two filings share —
the entity, periods, units, labels, references — arrives with the same id and is
kept once, while the report and its facts, dimensions and structures stay apart;
a node id that arrives twice with different properties is an error, never a
silent pick. The exceptions:

- **An entity is described as of the newest filing in the stack.** A filer's
  category, name or exchange can change between filings, and each filing's own
  value stays in its `dei` facts.
- **A spelling follows the newest filing too**, when the spelling is all that
  differs: a unit's `measure` (`xbrli:shares` one year, `i:shares` the next,
  for one unit URI) and an element's `item_type` (a type named in full or by
  its local name).
- **So does an association's `root`.** An arc two years share is one node, and
  whether its parent heads the network is each filing's own.
- **An element's dimensional role** (hypercube, axis, domain member) is kept
  if any filing shows it: a model read back from Tavi marks it only where its
  own filing uses the concept that way.

What is still refused is a difference in substance. The commonest in practice
is a calculation arc whose `weight` changed between two years of one filer:
the two arcs have one id, and a stack cannot say both.

A container cannot be appended to instead: a tree's rows are positional, and
`COPY` into an existing `.lbdb` stops at the first shared id. So a stack is
built whole, from Python or from the command line:

```bash
xbrlkit store build mmm-stack.lbdb fy2024.holon.jsonld fy2025.holon.jsonld
xbrlkit store list mmm-stack.lbdb
xbrlkit query --store mmm-stack.lbdb --cypher "MATCH (r:Report) RETURN r.uri, r.form"
```

```python
from xbrlkit.serialize import merge_graph_tables

stack = merge_graph_tables(to_graph_tables(m) for m in (fy2024, fy2025))
build_lbug(stack, Path("out/mmm-stack.lbdb"))
```

Two things to know when reading a stack. An element's id carries its taxonomy
year (`us-gaap/2024`, `us-gaap/2025`), so the same concept in two years is two
`Element` nodes: match across years on `Element.qname`. And two reports can hold
different values for one period — a restatement, or a recast comparative — so
scope a value to its report (`(r:Report)-[:REPORT_HAS_FACT]->(f)`) rather than
reading a period alone.

`xbrlkit.cypher.run_cypher` runs one read-only query over either container, in a
worker process with a time limit, and refuses untyped relationship patterns on
a tree (#1066 above). `xbrlkit query --store <graph> --cypher '…'` is the same
call from the command line: 60 seconds, and 200 rows printed unless
`--max-rows` says otherwise.

The worker is spawned, and a spawned worker imports the calling script again, so
call it from a script under the `__main__` guard:

```python
from pathlib import Path
from xbrlkit.cypher import run_cypher

if __name__ == "__main__":
  out = run_cypher(
    Path("out/mmm-stack.lbdb"),
    "MATCH (r:Report)-[:REPORT_HAS_FACT]->(f:Fact) "
    "RETURN r.accession_number AS report, count(f) AS facts ORDER BY report LIMIT 10",
  )
  print(out["rows"])
```

What the platform adds *after* projection is not in the file: text blocks stay
inline in `Fact.value`, and the enrichment columns and tables
(`canonical_type`, `FactSet`) are empty.
So is everything a platform derives from the filed facts: no fact here hangs
off `ENTITY_HAS_FACT_SET` or has a `FACT_DERIVED_FROM_FACT` edge, and the four
`Fact` columns that describe a derived fact (`fiscal_year`, `fiscal_period`,
`basis`, `check_status`) are empty on every row.
The projection was checked row for row against the platform's former processor
on the 26-filing corpus, with two explained differences. Association ids were
random on the platform and are derived from the arc here. And that processor
wrote each dimensional relationship a second time, under `XBRL-dimensions`,
Arelle's own name for the group of dimensional arcroles: the parse leaves that
copy out, so an `Association` row's `arcrole` is always the relationship's own.

### A filer outside EDGAR

The platform's rules are EDGAR's, and two of them do not hold for a report from
anywhere else, an ESEF annual report above all:

- **The entity** is named under its own scheme. An SEC filer's is the CIK, and
  its row is unchanged. A filer identified by an LEI gets the LEI scheme in
  `scheme` and `uri`, the identifier in `lei`, and no `cik`.
- **Structures** are named under the filer's own namespace, which the parse
  finds beside an EDGAR report and, for a report package, in the schema the
  package ships outside `reports/`. A report with no schema of its own keeps
  its networks: each structure is then named by its role URI.

### From a model read back from Tavi or a holon

That identity holds for a model parsed by Arelle. A model read back from its
Tavi or its holon — what `xbrlkit serve` loads for a published SEC filing — does
not carry Arelle's fact hash, the networks' role ids or the filer's schema
namespace, so the projection works from what it does carry:

- **Facts** without a hash are told apart by what Arelle's hash covers (the
  concept, language, value or nil, entity, period, dimensions and unit), so a
  value the filer tagged twice is still one fact. Their ids are the model's own,
  not the platform's.
- **Structures** in a model with no role ids at all take the role URI's last
  segment, which is the role id for all but a handful of roles (the SEC's `ecd`
  taxonomy misspells two).
- The **report URI** and **extension namespace** are restored by `serve` when it
  loads a published filing; a model read from a file keeps what the file held.

Measured on two published 10-Ks, a small-cap's and a large-cap's, against the
Arelle parse: the report, periods, units, labels and dimensions have the same
ids; the fact count is equal; every presentation and calculation association
has the same id. What
still differs is what the Tavi does not hold — elements no fact or network
mentions, concept references, and the definition arcs a hypercube cannot
express.
