# xbrlkit

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

<!-- mcp-name: ai.robosystems/xbrlkit -->

**The XBRL™ toolkit from [RoboSystems](https://github.com/RoboFinSystems/robosystems), the open-source knowledge graph for finance.** Read any XBRL financial report on your own machine: an SEC 10-K, a European ESEF filing, or a report that was never filed with anyone. No account, no database, nothing indexed.

xbrlkit is an independent project, not affiliated with, or sponsored or endorsed by, XBRL International. See [Trademarks](#trademarks).

It is a command line, a Python library and a local MCP server. Reports render in the [xbrlkit viewer](https://github.com/RoboFinSystems/xbrlkit-viewer) at [xbrlkit.com](https://xbrlkit.com).

## What it does

| You want to | Run |
| --- | --- |
| See a filing as a rendered report | `uvx xbrlkit view NVDA` |
| Ask questions of a filing from an MCP client | `uvx --from "xbrlkit[mcp]@latest" xbrlkit serve` |
| Save a filing as one portable file | `xbrlkit fetch --ticker NVDA` |
| Turn that file into Markdown or Excel | `xbrlkit databook <file>` · `xbrlkit workbook <file>` |
| Build a report from your own numbers, and check it | `build_report` · `ReportDraft` · `check_report` |

## Quick Start

Needs Python 3.12 or later.

```bash
pip install xbrlkit
xbrlkit view NVDA        # the latest 10-K, rendered in your browser
```

| Extra | Adds |
| --- | --- |
| `xbrlkit[mcp]` | The MCP server, `xbrlkit serve` |
| `xbrlkit[lpg]` | The property graph as a LadybugDB database, and Cypher over it |
| `xbrlkit[rdf]` | Many holons in one RDF store on disk, and SPARQL over it |
| `xbrlkit[icebug]` | The same graph as an icebug-disk tree (experimental) |
| `xbrlkit[xlsx]` | A holon as an Excel workbook |

Combine them for the server: `xbrlkit[mcp,lpg,xlsx]` adds the graph tools and
the workbook export.

### SEC User-Agent

Optional. EDGAR works under a default that names the project, saying so once;
identifying yourself is a courtesy the SEC asks for.

```bash
export SEC_GOV_USER_AGENT="Your Name your@email.com"
```

- **Where to set it**: the environment, `--user-agent` before the command, or an MCP client's `env` block
- **A `.env` file**: read only inside a checkout of this repo, never by a `pip` or `uvx` install
- **When it matters**: only for EDGAR; a local file, a JSON report and filings.xbrl.org need none

## Usage

### See a filing

`xbrlkit view` opens a filing as a rendered report in your browser.

```bash
xbrlkit view NVDA                       # the latest 10-K
xbrlkit view "NVDA 10-Q" --as tavi      # a different form, a different serialization
xbrlkit view 320193:0000320193-23-000106
xbrlkit view lei:549300E9PC51EN656011   # a filer outside EDGAR
xbrlkit view ./report.zip               # a file you already have, no network
xbrlkit view NVDA --no-open             # print the link instead of opening it
```

The report renders in the [xbrlkit viewer](https://xbrlkit.com/)
([source](https://github.com/RoboFinSystems/xbrlkit-viewer)), which reads the
document entirely in the browser. Your machine serves it on a loopback port
that only the viewer's origin can read, until you press Ctrl-C.

### Ask a filing questions

`xbrlkit serve` is a local MCP server: it holds filings in memory and answers
from them.

```bash
uvx --from "xbrlkit[mcp]@latest" xbrlkit serve
# → MCP at http://127.0.0.1:8765/mcp
```

Point a client at that URL:

```json
{
  "mcpServers": {
    "xbrlkit": { "type": "http", "url": "http://127.0.0.1:8765/mcp" }
  }
}
```

Or let the client launch the server itself, over stdio:

```json
{
  "mcpServers": {
    "xbrlkit": {
      "command": "uvx",
      "args": ["--from", "xbrlkit[mcp]@latest", "xbrlkit", "serve", "--transport", "stdio"],
      "env": { "SEC_GOV_USER_AGENT": "Your Name you@example.com" }
    }
  }
}
```

Then load a filing from the chat (*"load NVDA's latest 10-K"*) and ask:

- **A statement as a table**: the income statement, balance sheet, cash flow or any disclosure, in the filer's own order and labels
- **The concept behind a phrase**: "revenue" → the element names this filer reports, its own extensions included
- **Values by concept and period**: consolidated totals, or broken out by segment, product or any other axis
- **Whether a subtotal foots**: the parts, their weights, and the computed sum against the reported total
- **One disclosure whole**: a note's rows, its breakdowns, its roll-up and its text together
- **A search of the prose**: regex over the whole document, tagged or not
- **The other documents**: exhibits, an 8-K's earnings release, a 13F's holdings
- **Forms with no XBRL**: a Form 4's transactions, a 13F's positions, as rows
- **Filings worth reading**: EDGAR full-text search, where every hit carries the id that loads it
- **An export**: the filing as any format below, or opened in the browser
- **Several filings at once** (the `lpg` extra): a company's years or its peers as one graph, with read-only Cypher over it

Every answer is read from the filing in memory. The one graph it can query is
one you asked it to write.

A ticker loads RoboSystems' published parse of the filing when one exists, and
the answer's `read_from` says which copy you have; `--pure` parses from EDGAR
instead. The tool table, the switches and where exports go are in
[`serve/`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/serve/README.md).

### Skills for an assistant

The repository ships [agent skills](https://github.com/RoboFinSystems/xbrlkit/tree/main/skills):
instructions an assistant loads when the job comes up. Install them into Claude
Code, Cursor, Codex or another agent with the open
[`skills`](https://github.com/vercel-labs/skills) CLI:

```bash
npx skills add RoboFinSystems/xbrlkit
```

| Skill | What it is for |
| --- | --- |
| `xbrlkit` | Connecting the MCP server, and which tool answers which question |
| `nse-filings` | Loading a results filing from India's National Stock Exchange |
| `author-report` | Turning a PDF or a workbook into a checked report, a page at a time |
| `acfr` | Drafting a government's ACFR against GASB's taxonomy, and making it comparable with others |
| `margin-vs-public-peer` | Comparing a company's margins with a public peer's 10-K, from the [Harbinger FinLab skill library](https://harbinger.finance/skills) |

The skills install instructions only. The MCP server is connected separately, as
in the section above.

### Convert a filing

`build` and `fetch` write a filing as a file; `--format` picks which.

```bash
xbrlkit fetch --ticker NVDA                                        # latest 10-K -> ./output/
xbrlkit fetch --ticker NVDA --form 10-Q --n 4 --format tavi
xbrlkit build --cik 320193 --accno 0000320193-23-000106 --format all
```

| Format | What it is | Reads back |
| --- | --- | --- |
| `holon` (default) | The whole report as one RDF / JSON-LD file, lossless | yes |
| `tavi` | Tavi JSON, XBRL International's Project Tavi format, with a sidecar listing what it could not carry | yes |
| `clawdog` | Authored-report JSON-LD, with the same kind of sidecar | yes |
| `oim` | xBRL-JSON, the standard's own JSON | no |
| `lpg` | A property graph as a LadybugDB database you can query (the `lpg` extra) | no |
| `icebug` | The same graph as a directory any LadybugDB reads in place (experimental) | no |

A holon is the file the other commands take:

```bash
xbrlkit validate output/0000320193-23-000106.holon.jsonld   # checked against the format, graph by graph
xbrlkit databook output/0000320193-23-000106.holon.jsonld   # Markdown tables, with the facts as RDF
xbrlkit workbook output/0000320193-23-000106.holon.jsonld   # Excel, a sheet per section (the xlsx extra)
xbrlkit query --in output/0000320193-23-000106.holon.jsonld --element us-gaap:Assets   # its consolidated facts
```

Each format is described in
[`serialize/`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/serialize/README.md),
and the holon itself in
[`holon/`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/holon/README.md).

### Query a holon with SPARQL

A holon is RDF, so `xbrlkit query` also runs any read-only SPARQL query over
it, in memory, with no server:

```sparql
# assets.rq
PREFIX rs:    <https://robosystems.ai/vocab/>
PREFIX xbrli: <http://www.xbrl.org/2003/instance#>

SELECT ?end ?value WHERE {
  ?fact a rs:Fact ;
        rs:element ?element ;
        rs:period ?period ;
        rs:numericValue ?value .
  ?element rs:internalId "us-gaap:Assets" .
  ?period xbrli:instant ?end .
  FILTER NOT EXISTS { ?fact rs:dimension ?member }   # the consolidated total
}
ORDER BY DESC(?end)
```

```bash
xbrlkit query --in output/0000320193-23-000106.holon.jsonld --sparql-file assets.rq
# end         value
# ----------  ------------
# 2023-09-30  352583000000
# 2022-09-24  352755000000
```

- **One holon or several.** Repeat `--in` and the query reads them together.
  Each report keeps its own named graphs (`<report>#scene`, `#projection`,
  `#boundary`): a query with no `GRAPH` clause reads all of them, and `GRAPH`
  narrows it to one report or one kind of graph. Reports loaded together are a
  union, not a merge. They share the standard taxonomy's elements and nothing
  else, so a query across reports joins on an element, or on a value such as a
  period's dates.
- **The query declares its own prefixes**, so it runs unchanged on any other
  SPARQL engine. `--sparql '…'` takes it inline.
- **Read-only, and on this machine.** An update, a `SERVICE` clause, and `FROM`
  or `FROM NAMED` are refused before anything runs (exit code 2; 1 for a query
  that is not valid).
- **`--format table | csv | json`** for the rows. The table prints plain
  values, so use `csv` or `json` when a script reads the result. A `CONSTRUCT`
  or `DESCRIBE` prints Turtle.
- **rdflib does the work**, which suits a report or a handful: a join across
  dozens of filings gets slow. Nothing caps what a query costs, so give one
  that could return a great deal a `LIMIT`.

From Python it is `xbrlkit.query.load_holons([...])` and `run_sparql(dataset, query)`.

### Keep many reports in an RDF store

Past a handful of reports, keep them in a store on disk and query that. The
store is [Oxigraph](https://github.com/oxigraph/oxigraph), embedded in the
process like LadybugDB is for the property graph: a directory, no server.

```bash
pip install "xbrlkit[rdf]"

xbrlkit store add reports.oxigraph output/*.holon.jsonld
# added     https://robosystems.ai/report/0000320193-23-000106  50,046 quads
xbrlkit store list reports.oxigraph
xbrlkit store optimize reports.oxigraph      # once, after a large load
xbrlkit query --store reports.oxigraph --sparql-file assets.rq
xbrlkit store remove reports.oxigraph https://robosystems.ai/report/0000320193-23-000106
```

- **The same queries, the same answers.** A query written for `--in` runs
  unchanged with `--store`, under the same guard (read-only, no `SERVICE`, no
  `FROM`) and with the same `--format` and exit codes. `assets.rq` above now
  returns total assets for every report in the store.
- **A report is its named graphs.** Adding a report that is already in the
  store replaces it, lineage graph and all; removing one leaves every other
  report as it was. Neither rebuilds the store.
- **A query with no `GRAPH` clause reads the reports merged**; `GRAPH ?g { … }`
  reads one graph of one report at a time. The store keeps the merge itself:
  every report describes the elements it uses, so the same statement sits in
  thousands of graphs, and each is held once more in the store's default
  graph. That copy is what makes a plain query exact, and it costs disk.
- **Reports share the standard taxonomy's elements and nothing else**, and
  those only within one taxonomy year (`us-gaap/2024#Assets` and
  `us-gaap/2025#Assets` are two nodes with one `rs:internalId`). So a
  comparison across reports joins on a value both hold: an element's or a
  filer's `rs:internalId`, a period's dates.
- **Put the narrow part of a query first.** Oxigraph runs what it is given
  more literally than a SQL planner would. `?report rs:entity ?entity` also
  matches every fact of that entity, so pick the reports in a subquery before
  joining their facts:

  ```sparql
  PREFIX rs:    <https://robosystems.ai/vocab/>
  PREFIX xbrli: <http://www.xbrl.org/2003/instance#>
  PREFIX skos:  <http://www.w3.org/2004/02/skos/core#>

  # Total assets at each report's own year end, largest first.
  SELECT ?name ?end ?value WHERE {
    { SELECT ?entity ?end WHERE {
        ?report a rs:Report ; rs:entity ?entity ; rs:periodEndDate ?end } }
    ?entity skos:prefLabel ?name .
    ?element rs:internalId "us-gaap:Assets" .
    ?fact rs:entity ?entity ; rs:element ?element ;
          rs:period ?period ; rs:numericValue ?value .
    ?period xbrli:instant ?end .
    FILTER NOT EXISTS { ?fact rs:dimension ?member }
  }
  ORDER BY DESC(?value) LIMIT 10
  ```

- **What it costs**, measured on 1,194 annual reports (7.4 GB of holons, 98.5
  million quads) on a laptop: 16 minutes to load, 21.5 GB on disk after
  `optimize`, the query above in 0.4 seconds, and `assets.rq` over every
  report in about a second. Replacing a typical report takes about 3 seconds,
  the largest 25. Adding a report takes memory in proportion to its file:
  roughly 300 MB for a typical 5 MB holon and 1.3 GB for a 35 MB one. A
  question that touches every fact in the store, such as how many filers
  report each concept, takes tens of seconds.

From Python it is `xbrlkit.store.HolonStore(path)`, with `add_file`, `remove`,
`reports` and `query`.

### NSE financial results filings

A results filing from India's National Stock Exchange names its taxonomy by a
bare file name, with nowhere to fetch it from. xbrlkit resolves these from a
cache:

- financial results: Ind AS 2018-03-31, Ind AS 2020-03-31, NBFC 2020-03-31
  (in the "Taxonomy Archives" zip);
- integrated filings (Finance), `in-capmkt`: Ind AS, Banking, NBFC and Other
  Than Bank, 2025-01-31 (in the same zip) and 2026-01-31 (one zip per family on
  NSE's [XBRL page](https://www.nseindia.com/companies-listing/xbrl-information)).
  The family is read from the namespace the filing declares, not its file name.
  The insurance families (GI, LI) are not covered.

xbrlkit ships no NSE file. The first load stops and names the taxonomy, the
link to its zip and the command to run. Download the zip
in a browser and add it once:

```bash
xbrlkit cache taxonomy add Taxonomy_Archives_20260731164437.zip
xbrlkit view ./filing.xml                   # now it loads
```

Download the filing in a browser too: a link on NSE's own server is refused,
because NSE answers a browser and not a program.

The [`nse-filings` skill](https://github.com/RoboFinSystems/xbrlkit/blob/main/skills/nse-filings/SKILL.md)
walks an assistant through the whole sequence. The hash check, the cache
location, the opt-in fetch and how to register another taxonomy are in
[`parse/`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/parse/README.md#registered-taxonomies).

### Use it as a library

A `FilingSession` loads a filing the way `view` and `serve` do, with no extra
installed.

```python
from xbrlkit.deserialize import from_holon_json
from xbrlkit.serialize import to_holon, to_tavi_report
from xbrlkit.serve import FilingSession

session = FilingSession()
model = session.load("NVDA").model  # or "NVDA 10-Q", "cik:accession", "lei:…", a path
holon = to_holon(model)  # holon.jsonld text
tavi, gaps = to_tavi_report(model)  # the Tavi model, and what it could not carry
model = from_holon_json(holon)  # and back again
session.close()
```

A host running its own Arelle goes a level down: `xbrlkit.parse.load_model`
returns the `ModelXbrl`, and `to_xbrl_model(mx, filing)` walks it into the same
model.

### Author a report

`build_report` turns rows into a report, and `check_report` gives one verdict
on it.

```python
from datetime import date
from xbrlkit.author import (
  ConceptRow,
  EntityRow,
  FactRow,
  LineRow,
  ReportRows,
  SectionRow,
  build_report,
)
from xbrlkit.check import check_report

model = build_report(
  ReportRows(
    report_id="acme-2026-10",
    entity=EntityRow(identifier="acme-co", name="Acme Co"),
    reporting_style="authored-package",
    concepts=[
      ConceptRow(qname="us-gaap:Assets", label="Total assets", period_type="instant"),
      ConceptRow(qname="us-gaap:Cash", label="Cash", period_type="instant"),
    ],
    sections=[
      SectionRow(
        name="Balance Sheet",
        block_type="balance_sheet",
        lines=[
          LineRow(concept="us-gaap:Assets"),
          LineRow(concept="us-gaap:Cash", parent="us-gaap:Assets", weight=1),
        ],
      )
    ],
    facts=[
      FactRow(
        concept="us-gaap:Assets",
        value=600,
        end=date(2026, 10, 31),
        unit="USD",
        decimals=0,
        source="package.xlsx#sheet=BS&cell=B10",
      ),
      FactRow(
        concept="us-gaap:Cash",
        value=600,
        end=date(2026, 10, 31),
        unit="USD",
        decimals=0,
        source="package.xlsx#sheet=BS&cell=B4",
      ),
    ],
  )
)
result = check_report(model, require_source=True)
result.ok, result.to_dict()["problems"]  # (True, [])
```

- **What the builder does**: mints the periods, units, fact ids and the presentation and calculation networks, so nobody writes a holon or a Tavi by hand
- **What the check covers**: every fact resolves, duplicate facts agree, every calculation foots, the balance sheet balances
- **When a row is wrong**: `AuthoringError` names every row at fault
- **A fact's `source`**: the document's name or URL, then `key=value` pairs saying where the value was read (`page=3` for a PDF, with `box=x0,y0,x1,y1` around the value as fractions of the page from its top-left when `add_facts` was given the PDF; `sheet=BS&cell=B10` for a workbook; `label=` for the line's own wording where there is no box)

The model that comes back is the same one a filing parses into, so it
serializes, serves and renders like one.

A long report is read a page at a time, not sent whole. A `ReportDraft`
(`xbrlkit.draft`) keeps the rows and rebuilds the model as tables are added:
a table states its date, unit, scale and source once and then gives its
columns and rows as printed, a column can be a member of an axis, and a
section can take its lines and axes from a loaded taxonomy.
`check_report(model, dimensional=True)` then foots every column. The local
server drives the same thing as tools (`start_report`, `add_section`,
`add_facts`): see
[`serve/`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/serve/README.md#authoring-a-report).
The [`author-report` skill](https://github.com/RoboFinSystems/xbrlkit/blob/main/skills/author-report/SKILL.md)
walks an assistant through a document page by page: what to transcribe first,
how to choose each line's concept, and what to check by hand.

## Development

```bash
brew install uv just
just install             # dependencies, and .env from the template
just test                # pytest suite
just test-all            # tests, then format, lint and typecheck
just lint                # Ruff (just format to write)
just typecheck           # basedpyright
just build 320193 0000320193-23-000106    # the CLI from the checkout; just fetch NVDA
```

## Architecture

A filing is parsed once into a neutral model, and everything else reads that
model.

```
  EDGAR ───────────┐
  filings.xbrl.org ├──▶ Arelle ──▶ XbrlModel ──┬──▶ holon.jsonld ──▶ DataBook, workbook
  XBRL zip / iXBRL ┘                 ▲         ├──▶ Tavi
                                     │         ├──▶ xBRL-JSON
     holon, Tavi, ClawDog ───────────┤         ├──▶ ClawDog
     your own rows (author) ─────────┘         └──▶ property graph

                   primary HTML ──▶ xbrlkit.text ──▶ sections (text blocks, Items, tables)
```

[Arelle](https://arelle.org) stays the parser; nobody should reimplement DTS
resolution. What it does not give you is anything ergonomic to hold:
`ModelXbrl` is a large mutable object graph tied to a controller you have to
close. `XbrlModel` is stateless, single-filing and lossless.

**The one architectural rule:** everything goes through `XbrlModel`. A feature
that reaches into Arelle's `ModelXbrl` directly is bypassing it.

| Module | What it does |
| --- | --- |
| [`parse`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/parse/README.md) | Arelle in, `XbrlModel` out: the load, the DTS cache policy, taxonomy packages |
| [`serialize`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/serialize/README.md) | The formats out, and the gap reports |
| [`deserialize`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/deserialize/README.md) | A holon, a Tavi or a ClawDog report read back into the model, no Arelle |
| [`holon`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/holon/README.md) | The holon format, `validate`, `databook` and `workbook` |
| [`edgar`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/edgar/README.md) | The SEC: discovery, download, full-text search, 1994 onward |
| [`filings_org`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/filings_org/README.md) | ESEF and the national regimes, by LEI |
| [`text`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/text/README.md) | The filing as prose: text blocks, 10-K/10-Q Items, the XML forms; needs neither Arelle nor the network |
| [`serve`](https://github.com/RoboFinSystems/xbrlkit/blob/main/xbrlkit/serve/README.md) | The local MCP server |

`author.py` and `check.py` build and check a report from rows, `query.py` runs
SPARQL over a holon, `cypher.py` runs read-only Cypher over a built graph, and
`view.py` is the loopback server behind `xbrlkit view`.

**Where it runs:**

- **RoboSystems**: the [platform's](https://github.com/RoboFinSystems/robosystems) SEC pipeline parses, projects and indexes every filing with this package, and the shared `sec` graph is declared from `xbrlkit.schema`
- **Filing Ladder**: the [benchmark](https://github.com/HarbingerFinLab/filing-ladder) built its 26-filing corpus with this package, each format is a rung, and since protocol v0.2 `xbrlkit serve` is a rung of its own in the [published table](https://github.com/HarbingerFinLab/filing-ladder/blob/main/results/README.md)

## Documentation

- **Modules**: the table above links each module's own README
- **Technical docs**: [robosystems.ai/docs/technical](https://robosystems.ai/docs/technical)
- **Related**: [RoboSystems](https://github.com/RoboFinSystems/robosystems) · [xbrlkit viewer](https://github.com/RoboFinSystems/xbrlkit-viewer) · [Filing Ladder](https://github.com/HarbingerFinLab/filing-ladder)

## Support

- [Issues](https://github.com/RoboFinSystems/xbrlkit/issues) · [Discussions](https://github.com/orgs/RoboFinSystems/discussions) · [Projects](https://github.com/orgs/RoboFinSystems/projects)

## Trademarks

XBRL™, iXBRL™ and xBRL-JSON™ are trademarks of XBRL International, Inc. All rights reserved. The XBRL™ standards are open and freely licensed by way of the XBRL International License Agreement.

xbrlkit is an independent project of RFS LLC. It is not affiliated with, or sponsored or endorsed by, XBRL International.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

MIT © 2026 RFS LLC
