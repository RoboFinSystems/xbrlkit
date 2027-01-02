"""The MCP server: the tools in :mod:`xbrlkit.serve.tools` registered on an
``MCPServer`` and run over Streamable HTTP on localhost (or stdio).

No authentication, by design: the server runs on the user's own machine over
their own filings, and the transport binds to the loopback interface with
the SDK's host- and origin-header validation on, so a page in a browser
cannot drive it. Point an MCP client at ``http://127.0.0.1:8765/mcp``.

Two switches shape what the tools return:

- ``pure`` — a faithful reading of the filing and nothing more: no statement
  kinds, no detected Items, no period buckets, the Filing Ladder v0.1.1's read
  cap, kept for replication. The ladder's own serve rung (v0.2, 4c) ran the
  default product profile, which keeps those conveniences.
- ``with_document`` — whether the text tools read the whole primary document
  or only the tagged text blocks (the form's own text). On by default for
  the product profile, off by default under ``pure`` so the document can be
  held out as a control.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio
from pydantic import Field

from xbrlkit import __version__
from xbrlkit.author import ConceptRow, LineRow, SumRow
from xbrlkit.config import DEFAULT_USER_AGENT
from xbrlkit.draft import Table
from xbrlkit.serve import drafts, tools
from xbrlkit.serve.session import FilingSession, SourceError
from xbrlkit.view import DEFAULT_VIEWER, ViewerHost

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_PATH = "/mcp"
# Where exports go without --out-dir: one folder per user, the same whichever
# client launched the server and from wherever — Claude Desktop starts a stdio
# server in `/`, Claude Code in the project that is open.
DEFAULT_EXPORT_DIR = Path("~/xbrlkit/output")
MAX_RESULT_CHARS = 60_000

# The representations `--as` will serve. Only `model` is in this release; the
# others are the tool sets of the Filing Ladder's rungs (tavi + jq, holon +
# SPARQL, lpg + Cypher, the package's files), specced but not yet moved.
REPRESENTATIONS = ("model", "tavi", "holon", "lpg", "files")

INSTRUCTIONS = """\
xbrlkit: SEC and XBRL filings loaded in memory on this machine, parsed once \
and queried through these tools. There is no graph and no index behind them: \
every answer is read from the filing.

Three kinds of filing load, and describe_filing's `profile` says which one you \
have:
- XBRL — any XBRL or inline XBRL report (SEC 10-K / 10-Q / 20-F, IFRS / ESEF, \
tagged ACFRs). Facts, networks and text; the whole toolset.
- XML — the forms with no XBRL in them: ownership (3, 4, 5), 13F, N-PORT, \
SC 13D/G. Read as fields and record tables through `records`, and as text.
- documents — an 8-K, a proxy, a registration statement: text only.

START
- list_filings says what is loaded. Nothing? load_filing takes a local path \
(an inline .htm, an instance .xml, a filing directory or zip), a URL, an \
EDGAR `cik:accession`, or a ticker (`NVDA`, `NVDA 10-Q`). Outside the SEC it \
takes `lei:<LEI>` for a filer's latest filing on filings.xbrl.org, or that \
index's own filing id — ESEF and the national regimes, identified by LEI \
rather than by ticker or CIK. XBRL is not the only source: Tavi JSON \
(`.tavi.json`), a holon (`.holon.jsonld`) or a model.json written by \
export_filing loads at once — by path or by URL — and answers everything \
below, so a report that was never an SEC filing, a ledger's own output \
included, uses the same tools. unload_filing drops one.
- describe_filing FIRST for a filing you have not looked at: the entity, the \
periods with the `key` the other tools use, the statements and the notes by \
name, the axes present, and the text sections with their offsets. Never guess a concept name \
or a period key.

NUMBERS
- resolve_element turns a phrase ("revenue", "operating lease liability") into \
the concept qnames this filing reports — the filer's own extension concepts \
included — with fact counts and the networks each sits in.
- fact_grid returns the consolidated total per concept and period: facts with \
no dimensional qualifier, the most precise of duplicate tags. Segment and \
member breakdowns need include_dimensions, axis or member.
- statement renders one presentation network — a primary statement or any \
disclosure table — as rows in filing order with values per period column.
- calculation answers "what sums to X": the calculation-linkbase children with \
their weights, the computed sum against the reported total, per period.

DISCLOSURES AND INFORMATION BLOCKS
- disclosures lists the filing's blocks as families — each note with \
its policies, tables and details tables, each statement with its \
parenthetical, the cover page — with block and fact counts; with a topic, \
one family's index. The cheap call: use it to find the block a question is \
about.
- information_block reads one block whole: rows in filing order with the \
consolidated value per period, the same rows broken out by the block's own \
axes, the calculation arcs with a footing check, and the text blocks with \
offsets for read_text. The expensive call — a large details table runs \
15,000–30,000 characters — so call disclosures first and narrow with \
`member` or `periods` when part of the block is enough. Prefer it to \
statement when the question needs the breakdown, the roll-up, or the text \
beside the numbers.

OTHER DOCUMENTS
- A filing is a set of documents and the primary one is not always where the \
content is: an 8-K is boilerplate with the press release attached as EX-99.1, \
and a 13F-HR's primary document is a cover page whose holdings are all in a \
second document. documents lists them; read_document reads one.
- **8-K: go to the exhibit.** An 8-K's tagged content is its cover page — \
twenty dei facts, no statements — so fact_grid and statement have nothing to \
say about it and the answer is always in what was filed alongside. \
describe_filing returns the SEC's own item codes, which say what the report \
is about: **Item 2.02 is Results of Operations and Financial Condition — an \
earnings release**, 7.01 a Regulation FD disclosure, 9.01 that exhibits \
exist. On a 2.02, read the EX-99.1: it carries what the company leads with — \
non-GAAP measures, adjusted EBITDA, segment detail, guidance — which no XBRL \
anywhere holds, and it lands weeks before the 10-Q that restates part of it \
in GAAP. Treat it as a primary source, not as a supplement to the 10-Q.
- An 8-K loaded from EDGAR is read with its EX-99 exhibits: while the text \
tools read the whole document, each is a section of the same text, under \
`sections.items` with its offset, so search_text finds the release and \
read_text pages it. describe_filing's items_note says which way in applies; \
reading the tagged text alone, it is documents and read_document. An exhibit \
loaded on its own, by its URL, reads as a document with no filing around it.

AUTHORING A REPORT
- A document whose numbers are not yet data (a PDF, a workbook) becomes a \
report here: start_report names it, add_section gives it its statements, and \
add_facts adds one page at a time, as printed. Nothing is typed twice: a table \
states its date, unit, scale and source once, then its columns and rows.
- Load the taxonomy first when there is one (a taxonomy zip or entry point \
loads with load_filing) and pass its id to start_report. resolve_element on \
the taxonomy finds each line's concept; add_section with a `role` takes that \
statement's lines and axes from it. A column of a statement is a member of \
one of those axes.
- Every add_facts answers with the check on the whole draft. A total that does \
not foot names its column and the difference: read the page again before \
changing anything, and never alter a number to make a total agree. If the \
document itself does not foot, say so.
- The draft is a loaded filing under its report_id: read a page back with \
statement or information_block and compare it with the document, then \
export_filing writes the holon, the workbook or the DataBook.

RECORDS (XML filings)
- records returns the form's own tables — a Form 4's transactions and \
holdings, a 13F's positions — as rows with the header fields beside them. \
A 13F's positions live in its INFORMATION TABLE; records fetches it, so ask \
records for them rather than stopping at the cover page. \
describe_filing's `sections.records` lists the primary document's tables.

TEXT
- search_text is a regular-expression search over the readable text — the \
whole primary document, or the tagged text blocks alone, as the server was \
started — returning windows with offsets; read_text pages from an offset. \
describe_filing's `profile.text` says which, and its sections give offsets.

SHOW IT
- view_filing renders the loaded filing as a report in the browser and returns \
a link. Reach for it when the user would rather look at the statements than \
read them back; the link is theirs to open.

RULES
- Instants (balances, one date) and durations (flows, start..end) are \
different period keys; compare like with like — a 12-month duration with a \
12-month duration.
- Values are as reported, scale applied; `unit` says the measure, `decimals` \
the precision (-6 = millions). Text-block values come back as a preview and a \
character count; read the block through search_text / read_text.
- Cite the concept qname and the period key for every number you report.
"""

PURE_NOTE = """
PROFILE: pure. This server answers with the filing and nothing more: networks \
are listed by the filer's own role and definition (no statement kinds — find \
the balance sheet by its name), periods carry dates and no buckets, and there \
is no Item map. Everything you read is what the filer tagged or wrote.
"""

GRAPH_NOTE = """
GRAPH
- export_filing with format lpg writes the filing as a property graph (a \
LadybugDB database) — the one to query; pass `filings` (a list of loaded filing \
ids) to stack several into one — a company's years, or peers. What they share \
(the entity, periods, units, labels) is stored once and every fact stays on \
its own report. Format icebug writes the same graph as an experimental \
icebug-disk tree: portable, but slow for a pattern that joins several \
relationships once a stack passes a few filings — prefer lpg.
- run_cypher runs one read-only Cypher query over a graph you exported, the \
newest by default. On an icebug tree, keep one relationship per MATCH and chain \
the steps with WITH. `CALL show_tables() RETURN *` and \
`CALL table_info('Fact') RETURN *` give the schema. A fact reaches its concept \
through FACT_HAS_ELEMENT (Element.qname), its period through FACT_HAS_PERIOD, \
its unit through FACT_HAS_UNIT and its report through (Report)-[:REPORT_HAS_FACT]->; \
Fact.has_dimensions false is the consolidated total. Element ids carry the \
taxonomy year, so match a concept across years on Element.qname. Two reports \
can carry different values for one period (a restatement, a recast \
comparative): return the report's accession_number beside the value. Name the \
type of every relationship and end with a LIMIT.
"""

RDF_NOTE = """
TRIPLESTORE
- export_filing with format triplestore writes loaded filings as one \
triplestore: an RDF store you query in SPARQL (pass `filings` for several). \
Each filing is its holon, in its own named graphs, and run_sparql queries them \
together. It is not the holon format, which writes one filing as an RDF file. \
Use it when the question is best asked in SPARQL; for a company's years or a \
set of peers joined node to node, the property graph (format lpg, run_cypher) \
shares the entity, periods and units between reports, which a triplestore \
does not.
- run_sparql runs one read-only SPARQL query over a triplestore you wrote, the \
newest by default. Declare PREFIX rs: <https://robosystems.ai/vocab/> and \
PREFIX xbrli: <http://www.xbrl.org/2003/instance#>. A fact is an rs:Fact with \
rs:element, rs:period, rs:entity and rs:numericValue (or rs:stringValue); an \
element's qname is its rs:internalId ("us-gaap:Assets"); a period has \
xbrli:instant, or xbrli:startDate and xbrli:endDate with rs:durationType \
("annual", "quarterly"); a fact with no rs:dimension is the consolidated \
total; the report is an rs:Report with rs:entity, rs:form, rs:accessionNumber \
and rs:periodEndDate, and the entity's CIK is its rs:internalId. Reports share \
only the standard taxonomy's elements, and those only within one taxonomy \
year, so compare reports on values: an element's rs:internalId, a period's \
dates, the entity's rs:internalId. Put the narrowest pattern first — pick the \
reports in a subquery before joining their facts — and end with a LIMIT.
"""

ReadLength = Annotated[
  int, Field(description="Characters to read (max 8000).", ge=1, le=8000)
]
PureReadLength = Annotated[
  int, Field(description="Characters to read (max 4000).", ge=1, le=4000)
]
Offset = Annotated[int, Field(description="Character offset to start at.", ge=0)]

Filing = Annotated[
  str | None,
  Field(
    description=(
      "The loaded filing's id (from list_filings; a ticker or accession also "
      "works). Omit when only one filing is loaded."
    )
  ),
]


def _dumps(payload: Any) -> str:
  text = json.dumps(payload, default=str, ensure_ascii=False)
  if len(text) > MAX_RESULT_CHARS:
    text = text[:MAX_RESULT_CHARS] + '…"clipped":true}'
  return text


def _error(message: str) -> str:
  return json.dumps({"error": message})


def _names(given: list[str] | None, alias: list[str] | None) -> list[str]:
  """One list from an argument and its alias: the argument as given, the alias's other names after it."""
  names = list(given or [])
  names.extend(name for name in alias or [] if name not in names)
  return names


def build_server(
  session: FilingSession,
  out_dir: Path | None = None,
  *,
  pure: bool = False,
  with_document: bool | None = None,
  viewer: str = DEFAULT_VIEWER,
  graph_tools: bool | None = None,
  rdf_tools: bool | None = None,
) -> Any:
  """The ``MCPServer`` with every tool registered against ``session``.

  ``out_dir`` is the only place ``export_filing`` writes; ``~/xbrlkit/output``
  when it is not given. ``with_document``
  defaults to the profile's own default: on for the product profile, off
  under ``pure``. ``viewer`` is the page ``view_filing`` links to, and the
  only origin allowed to read what it serves. ``graph_tools`` registers
  ``run_cypher`` over the graphs ``export_filing`` writes; by default it is on
  exactly when LadybugDB is installed (the ``lpg`` extra), so a server without
  it lists no tool it cannot run. ``rdf_tools`` registers ``run_sparql`` over
  the triplestores ``export_filing`` writes, on the same rule: on exactly when
  Oxigraph is installed (the ``rdf`` extra).
  """
  from mcp.server import MCPServer

  if graph_tools is None:
    graph_tools = importlib.util.find_spec("ladybug") is not None
  if rdf_tools is None:
    rdf_tools = importlib.util.find_spec("pyoxigraph") is not None
  whole = (not pure) if with_document is None else bool(with_document)
  export_dir = Path(out_dir or DEFAULT_EXPORT_DIR).expanduser().resolve()
  # Started on the first view_filing call and left running: the browser
  # fetches the document after the tool has already returned.
  viewers = ViewerHost(viewer)
  server = MCPServer(
    name="xbrlkit",
    title="xbrlkit",
    instructions=INSTRUCTIONS
    + (GRAPH_NOTE if graph_tools else "")
    + (RDF_NOTE if rdf_tools else "")
    + (PURE_NOTE if pure else ""),
    version=__version__,
  )

  def run(fn: Any, *args: Any, **kwargs: Any) -> str:
    try:
      return _dumps(fn(*args, **kwargs))
    except (tools.ToolError, SourceError) as exc:
      return _error(str(exc))

  def describe(loaded: Any) -> dict[str, Any]:
    return tools.describe_filing(loaded, pure=pure, whole=whole)

  def receipt(loaded: Any) -> dict[str, Any]:
    return tools.load_receipt(loaded, pure=pure, whole=whole)

  @server.tool(
    name="list_filings",
    description="The filings this server has loaded, with their ids.",
    structured_output=False,
  )
  def list_filings() -> str:
    return run(tools.list_filings, session)

  @server.tool(
    name="search_filings",
    description=(
      "Find filings ACROSS EDGAR by phrase, form, date and filer — the "
      "discovery step before load_filing. `text_query` searches the filing "
      "documents themselves (quote a phrase for an exact match: "
      "'\"material weakness in internal control\"'), `forms` narrows by type "
      "(['10-K', '8-K']), `start_date` / `end_date` are YYYY-MM-DD, `ciks` "
      "restricts to given filers. Returns a page of hits and the total that "
      "matched; each hit's `source` is the `cik:accession` load_filing takes, "
      "so a result reads directly. EDGAR's full-text index begins in 2001 — "
      "an earlier date range finds nothing, however the filing reads. This is "
      "the corpus-wide search; `search_text` searches inside one loaded filing."
    ),
    structured_output=False,
  )
  async def search_filings(
    text_query: Annotated[
      str | None,
      Field(
        description="A phrase to find in the filing text; quote it for an exact match."
      ),
    ] = None,
    forms: Annotated[
      list[str] | None, Field(description="Form types, e.g. ['10-K', '20-F'].")
    ] = None,
    start_date: Annotated[
      str | None,
      Field(description="Earliest filing date, YYYY-MM-DD (EDGAR indexes from 2001)."),
    ] = None,
    end_date: Annotated[
      str | None, Field(description="Latest filing date, YYYY-MM-DD.")
    ] = None,
    ciks: Annotated[
      list[str] | None,
      Field(
        description=(
          "Restrict to filings EDGAR associates with these CIKs — which for an "
          "ownership form (3, 4, 5) means the issuer as well as the reporting "
          "owner, so a company's CIK also returns the insider forms filed "
          "about it. Add `forms` to take one side."
        )
      ),
    ] = None,
    limit: Annotated[
      int,
      Field(
        description="Hits to return; the total matched is reported regardless.",
        ge=1,
        le=tools.SEARCH_MAX_LIMIT,
      ),
    ] = tools.SEARCH_DEFAULT_LIMIT,
  ) -> str:
    return await anyio.to_thread.run_sync(
      lambda: run(
        tools.search_filings,
        text_query=text_query,
        forms=forms,
        start_date=start_date,
        end_date=end_date,
        ciks=ciks,
        limit=limit,
        config=session.config,
      )
    )

  @server.tool(
    name="load_filing",
    description=(
      "Load a filing into the server and return a receipt — the entity, the "
      "form and fiscal context, and the fact counts. The layout is "
      "describe_filing's job: call it next for the period keys, the networks "
      "and the text sections. `source` is "
      "a local path (an inline XBRL .htm, an XBRL instance .xml, a filing "
      "directory, a .zip or .xbri package, or a JSON report: a ClawDog report, "
      "Tavi JSON, a holon, or a model.json written by export_filing), "
      "an http(s) URL — an XBRL document Arelle can load, or a JSON report "
      "published as an artifact — an EDGAR `cik:accession` (e.g. "
      "`1045810:0001045810-26-000021`), a ticker with an optional form "
      "(`NVDA`, `NVDA 10-Q`) for the latest filing of that form, or — outside "
      "the SEC — `lei:<LEI>` for that filer's latest filing on "
      "filings.xbrl.org, or one of that index's filing ids (e.g. "
      "`213800H2PQMIF3OVZY47-2022-03-31-ESEF-GB-0`). Any XBRL "
      "taxonomy loads: US GAAP, IFRS, ESEF, ACFR. A zip or directory with no "
      "report loads as a taxonomy; the receipt names the entry point, and "
      "`entry_point` picks another. "
      "Takes seconds to a minute; the taxonomy cache makes repeat loads fast, "
      "and a JSON report loads at once, with no Arelle and no taxonomy fetch."
    ),
    structured_output=False,
  )
  async def load_filing(
    source: Annotated[str, Field(description="Path, URL, cik:accession, or ticker.")],
    filing_id: Annotated[
      str | None,
      Field(
        description=(
          "An id to refer to the filing by; defaults to its accession or file name."
        )
      ),
    ] = None,
    entry_point: Annotated[
      str | None,
      Field(
        description=(
          "A taxonomy's entry point, by path, file name or name from the "
          "receipt's `taxonomy`; omit for the default."
        )
      ),
    ] = None,
  ) -> str:
    try:
      loaded = await anyio.to_thread.run_sync(
        session.load, source, filing_id, entry_point
      )
    except (SourceError, FileNotFoundError, ValueError) as exc:
      return _error(str(exc))
    return run(receipt, loaded)

  @server.tool(
    name="unload_filing",
    description=(
      "Drop a loaded filing from the server (its id from list_filings). "
      "Load another with load_filing; nothing else changes."
    ),
    structured_output=False,
  )
  def unload_filing(
    filing: Annotated[str, Field(description="The loaded filing's id.")],
  ) -> str:
    try:
      dropped = session.unload(filing)
    except SourceError as exc:
      return _error(str(exc))
    return _dumps({"unloaded": dropped, "loaded": session.ids()})

  @server.tool(
    name="describe_filing",
    description=(
      "How a loaded filing is laid out: entity, form and fiscal context; fact "
      "counts; the reporting periods with the `key` fact_grid and statement "
      "use; units; the primary statements by role and the notes by name "
      "(`disclosures` lists a note's blocks; under `--pure`, every "
      "presentation network by role); the dimensional axes present; and the text sections with "
      "their character offsets. For an 8-K it also returns the SEC's own item "
      "codes and what they mean (2.02 = an earnings release) with a note "
      "saying where that filing's substance actually is. Call this first — "
      "never guess names or keys."
    ),
    structured_output=False,
  )
  def describe_filing(filing: Filing = None) -> str:
    return run(lambda: describe(session.get(filing)))

  @server.tool(
    name="resolve_element",
    description=(
      "Find the XBRL concepts a filing reports for a phrase: 'revenue', "
      "'lease liability', 'us-gaap:Assets'. Matches qnames, names and labels, "
      "ranked; each match carries its label, type, period type, balance, how "
      "many facts the filing reports for it, and the networks it appears in. "
      "Use the returned qnames in fact_grid and calculation."
    ),
    structured_output=False,
  )
  def resolve_element(
    query: Annotated[
      str | None, Field(description="A concept name, qname, or label phrase.")
    ] = None,
    phrase: Annotated[
      str | None, Field(description="The same as query; either name is taken.")
    ] = None,
    filing: Filing = None,
    limit: Annotated[
      int, Field(description="Matches to return (max 100).", ge=1, le=100)
    ] = 20,
  ) -> str:
    return run(
      lambda: tools.resolve_element(session.get(filing), query or phrase or "", limit)
    )

  @server.tool(
    name="fact_grid",
    description=(
      "Values for one or more concepts across the filing's periods. By default "
      "the consolidated total per concept and period (facts with no dimensional "
      "qualifier), keeping the most precise of duplicate tags, newest period "
      "first. `period_end` (YYYY-MM-DD or YYYY) narrows the periods; "
      "`period_type` takes instant or duration (and, under the product "
      "profile, annual / quarterly buckets). Set include_dimensions, or name "
      "an axis / member (substring match), for segment and member breakdowns. "
      "Concepts may be qnames or bare names (`Revenues`)."
    ),
    structured_output=False,
  )
  def fact_grid(
    elements: Annotated[
      list[str] | None,
      Field(
        description=(
          "Concept qnames or names, e.g. ['us-gaap:Revenues', 'NetIncomeLoss']."
        )
      ),
    ] = None,
    concepts: Annotated[
      list[str] | None,
      Field(description="The same as elements; either name is taken."),
    ] = None,
    filing: Filing = None,
    period_end: Annotated[
      str | None,
      Field(description="A period end date (YYYY-MM-DD) or a year (YYYY)."),
    ] = None,
    period_type: Annotated[
      str | None,
      Field(
        description=(
          "instant | duration; product profile also annual | quarterly | "
          "semi_annual | nine_months"
        )
      ),
    ] = None,
    include_dimensions: Annotated[
      bool,
      Field(description="Return member breakdowns beside the consolidated totals."),
    ] = False,
    axis: Annotated[
      str | None,
      Field(
        description=(
          "Keep facts on an axis whose qname contains this (implies dimensions)."
        )
      ),
    ] = None,
    member: Annotated[
      str | None,
      Field(
        description=(
          "Keep facts whose member qname contains this (implies dimensions)."
        )
      ),
    ] = None,
    limit: Annotated[
      int, Field(description="Rows to return (max 500).", ge=1, le=500)
    ] = 200,
  ) -> str:
    return run(
      lambda: tools.fact_grid(
        session.get(filing),
        _names(elements, concepts),
        period_end=period_end,
        period_type=period_type,
        include_dimensions=include_dimensions,
        axis=axis,
        member=member,
        limit=limit,
        pure=pure,
      )
    )

  @server.tool(
    name="statement",
    description=(
      "Render one presentation network as a table: rows in the filing's own "
      "order with depth, label and the consolidated value per period column. "
      "`statement` is a network id, name (or part of one) or role URI from "
      "describe_filing; under the product profile a kind also works "
      "(balance_sheet, income_statement, cash_flow_statement, equity_statement, "
      "or a phrase like 'balance sheet'). `periods` limits the columns to those "
      "keys, end dates, or years; otherwise the most recent eight. A value "
      "reported in more than one unit comes as unit → value. A "
      "`truncated` response continues from its `next_offset` as `offset`."
    ),
    structured_output=False,
  )
  def statement(
    statement: Annotated[
      str,
      Field(description="Network id, name (or part of one), role URI, or a kind."),
    ],
    filing: Filing = None,
    periods: Annotated[
      list[str] | None,
      Field(description="Period keys, end dates or years to keep as columns."),
    ] = None,
    max_rows: Annotated[
      int, Field(description="Rows to return (max 400).", ge=1, le=400)
    ] = 400,
    offset: Annotated[
      int,
      Field(
        description="Rows to skip: the `next_offset` a truncated response returned.",
        ge=0,
      ),
    ] = 0,
  ) -> str:
    return run(
      lambda: tools.statement(
        session.get(filing),
        statement,
        periods=periods,
        max_rows=max_rows,
        pure=pure,
        offset=offset,
      )
    )

  @server.tool(
    name="calculation",
    description=(
      "What sums to a total: the calculation-linkbase children of a concept "
      "with their weights, and per period the reported total, the sum "
      "computed from the children's consolidated facts, and the difference. "
      "Use for 'which line items make up operating expenses' or to check a "
      "subtotal. A concept that is a child rather than a parent reports what "
      "it contributes to."
    ),
    structured_output=False,
  )
  def calculation(
    concept: Annotated[
      str,
      Field(
        description="The total's concept qname or name, e.g. us-gaap:OperatingExpenses."
      ),
    ],
    filing: Filing = None,
    role: Annotated[
      str | None,
      Field(description="Restrict to calculation networks whose name contains this."),
    ] = None,
    period_end: Annotated[
      str | None,
      Field(description="A period end date (YYYY-MM-DD) or a year (YYYY)."),
    ] = None,
  ) -> str:
    return run(
      lambda: tools.calculation(
        session.get(filing), concept, role=role, period_end=period_end
      )
    )

  @server.tool(
    name="disclosures",
    description=(
      "The filing's disclosures — its information blocks as families, read from the filer's own "
      "role titles: each note with its policies, its tables and every details "
      "table; each statement with its parenthetical; the cover page. With no "
      "topic, the list — one row per family with block and fact counts. With a "
      "topic ('leases', 'income taxes', 'cover'), that family's index: each "
      "block's id, level, fact count, axes and text blocks. The cheap call: "
      "use it to find the block a question is about, then "
      "information_block for that block alone."
    ),
    structured_output=False,
  )
  def disclosures(
    filing: Filing = None,
    topic: Annotated[
      str | None,
      Field(description="A family's title or part of one; omit to list them all."),
    ] = None,
  ) -> str:
    return run(lambda: tools.disclosures(session.get(filing), topic, pure=pure))

  @server.tool(
    name="information_block",
    description=(
      "One information block read whole — a primary statement, the cover page, "
      "or any details table: rows in the filing's order with the consolidated "
      "value per period, the same rows broken out by the block's own axes (a "
      "segment table's segments, a maturity table's years), its calculation "
      "arcs with a footing check per period, and its tagged text blocks with "
      "the offset read_text pages from. THIS IS THE EXPENSIVE CALL: a details "
      "table with many members runs 15,000–30,000 characters. Call "
      "disclosures first for the family index, and narrow this one with "
      "`member` or `periods` when part of the block answers the question. "
      "`block` is an id from disclosures or describe_filing, a name or "
      "part of one, or a role URI. A value reported in more than one unit — a "
      "holding's fair value in dollars and in its own currency — comes as unit "
      "→ value, the filing's most-used unit first. A `truncated` response "
      "continues from its `next_offset` as `offset`; a block with long member "
      "names pages sooner than `max_rows`."
    ),
    structured_output=False,
  )
  def information_block(
    block: Annotated[
      str,
      Field(description="Block id, name (or part of one), or role URI."),
    ],
    filing: Filing = None,
    periods: Annotated[
      list[str] | None,
      Field(description="Period keys, end dates or years to keep as columns."),
    ] = None,
    member: Annotated[
      str | None,
      Field(description="Keep only member breakdowns whose key contains this."),
    ] = None,
    max_rows: Annotated[
      int, Field(description="Rows to return (max 400).", ge=1, le=400)
    ] = 400,
    max_members: Annotated[
      int | None,
      Field(
        description=(
          "Member breakdowns to keep, most facts first (max 200). By default "
          "as many as fit the response budget; a row is never left blank."
        ),
        ge=1,
        le=200,
      ),
    ] = None,
    offset: Annotated[
      int,
      Field(
        description="Rows to skip: the `next_offset` a truncated response returned.",
        ge=0,
      ),
    ] = 0,
  ) -> str:
    return run(
      lambda: tools.information_block(
        session.get(filing),
        block,
        periods=periods,
        member=member,
        max_rows=max_rows,
        max_members=max_members,
        offset=offset,
        pure=pure,
        whole=whole,
      )
    )

  @server.tool(
    name="documents",
    description=(
      "What else was filed with this filing — the exhibits, and any second "
      "document the content actually lives in (an 8-K's EX-99.1 press "
      "release, a 13F's INFORMATION TABLE of holdings). An 8-K's EX-99 "
      "exhibits are also in its text while the text tools read whole "
      "documents; this lists them with the rest. Costs one small fetch the "
      "first time and "
      "nothing after. "
      "Every document carries its URL and says whether read_document can read "
      "it: a PDF or an image is listed with its address so a caller that can "
      "open one may fetch it directly. The XBRL package and the SEC's own "
      "rendered copies are not listed."
    ),
    structured_output=False,
  )
  def documents(filing: Filing = None) -> str:
    return run(lambda: tools.documents(session.get(filing), session))

  @server.tool(
    name="read_document",
    description=(
      f"Read up to {tools.MAX_READ} characters of one of the filing's other "
      "documents, from a character offset — the name comes from `documents`. "
      "An XML document (a 13F's holdings) comes back as its record tables "
      "rendered to text. Returns the next offset when more follows."
    ),
    structured_output=False,
  )
  def read_document(
    document: Annotated[
      str, Field(description="The document's name, from `documents`.")
    ],
    filing: Filing = None,
    offset: Annotated[int, Field(description="Character offset.", ge=0)] = 0,
    length: ReadLength = tools.MAX_READ,
  ) -> str:
    return run(
      lambda: tools.read_document(
        session.get(filing), session, document, offset=offset, length=length
      )
    )

  @server.tool(
    name="records",
    description=(
      "The record tables of an XML filing — a Form 4's transactions and "
      "holdings, a 13F's positions — as rows, with the document's header "
      "fields beside them. A 13F's positions are filed in its INFORMATION "
      "TABLE, not the cover page; records fetches that document and returns "
      "its `infoTable` first. Omit `table` for every table; describe_filing's "
      "`sections.records` lists the primary document's tables."
    ),
    structured_output=False,
  )
  def records(
    filing: Filing = None,
    table: Annotated[
      str | None,
      Field(description="One table's name; omit for all of them."),
    ] = None,
    limit: Annotated[int, Field(description="Rows per table.", ge=1, le=1000)] = 100,
  ) -> str:
    return run(
      lambda: tools.records(
        session.get(filing), table=table, limit=limit, session=session
      )
    )

  text_scope = (
    "the filing's primary document as plain text — every Item, note, table, "
    "the cover and the signatures, tagged or not"
    if whole
    else "the filing's tagged text blocks as plain text — the notes and "
    "policies the filer tagged, one after another under their concept names"
  )

  search_description = (
    f"Case-insensitive regular-expression search over {text_scope}. Returns "
    "up to max_hits matches (max 25), each with its character offset and a "
    "window of text centred on it (default 300 characters, max 1500), plus "
    "the total match count. Follow up with read_text at an offset."
  )
  if not pure:
    search_description += (
      " When more matched than came back, `sections` counts where the matches "
      "fall, the busiest sections first — search or read there rather than "
      "narrowing blind — and `sections_omitted` how many further sections hold "
      "the rest. When "
      "nothing matched, `terms` counts the pattern's own words separately, so "
      "a phrase the filer words differently says which word to try."
    )

  @server.tool(
    name="search_text",
    description=search_description,
    structured_output=False,
  )
  def search_text(
    pattern: Annotated[str, Field(description="A regular expression (Python syntax).")],
    filing: Filing = None,
    window: Annotated[
      int,
      Field(description="Characters of context around each match.", ge=40, le=1500),
    ] = 300,
    max_hits: Annotated[int, Field(description="Matches to return.", ge=1, le=25)] = 10,
  ) -> str:
    return run(
      lambda: tools.search_text(
        session.get(filing),
        pattern,
        window=window,
        max_hits=max_hits,
        whole=whole,
        pure=pure,
      )
    )

  read_cap = tools.PURE_MAX_READ if pure else tools.MAX_READ
  read_description = (
    f"Read up to {read_cap} characters of {text_scope}, from a character "
    "offset (from search_text, or a section offset in describe_filing). "
    "Returns the text and the next offset when more follows."
  )

  def _read(filing: str | None, offset: int, length: int) -> str:
    return run(
      lambda: tools.read_text(
        session.get(filing), offset=offset, length=length, whole=whole, pure=pure
      )
    )

  # Two registrations so the schema's maximum matches the profile's cap: the
  # SDK evaluates annotations against module globals, so the bound cannot be
  # computed here.
  if pure:

    @server.tool(
      name="read_text", description=read_description, structured_output=False
    )
    def read_text_pure(
      filing: Filing = None, offset: Offset = 0, length: PureReadLength = 4000
    ) -> str:
      return _read(filing, offset, length)

  else:

    @server.tool(
      name="read_text", description=read_description, structured_output=False
    )
    def read_text(
      filing: Filing = None, offset: Offset = 0, length: ReadLength = 4000
    ) -> str:
      return _read(filing, offset, length)

  @server.tool(
    name="export_filing",
    description=(
      f"Write the loaded filing as one of xbrlkit's projections into {export_dir} "
      "(the server's --out-dir) and return the path: `clawdog` (ClawDog "
      "JSON-LD), `holon` (RDF / JSON-LD, opens in the RoboSystems holon "
      "viewer), `tavi` (Tavi JSON, XBRL International's Project Tavi format), `oim` "
      "(xBRL-JSON), `lpg` (the property graph as a LadybugDB database, the "
      "one to query; needs the lpg extra), `icebug` (experimental: the same "
      "graph as an icebug-disk directory any LadybugDB reads in place; "
      "portable, but slow for multi-relationship queries on a large stack; "
      "needs pyarrow), `model` (the parse itself as JSON — "
      "load_filing reloads it without Arelle), `databook` (the report as a "
      "Markdown document to read: a table per section, each value linked to "
      "its fact) or `workbook` (an Excel file: a sheet per section, a row per "
      "line, a column per period, breakdowns beneath each line, every number "
      "the reported fact and no formulas; needs the xlsx extra). Those two "
      "are written from the holon, which is written beside them. For `lpg` "
      "and `icebug`, "
      "`filings` stacks several loaded filings into one graph: what they share "
      "(the entity, periods, units, labels) is stored once and every fact stays "
      "on its own report."
      + (" run_cypher queries the result." if graph_tools else "")
      + " `triplestore` writes the filing, or several with `filings`, as one "
      "triplestore, an RDF store you query in SPARQL (an Oxigraph directory; "
      "needs the rdf extra): each filing's holon in its own named graphs."
      + (" run_sparql queries it." if rdf_tools else "")
    ),
    structured_output=False,
  )
  def export_filing(
    format: Annotated[
      Literal[
        "clawdog",
        "holon",
        "tavi",
        "oim",
        "lpg",
        "icebug",
        "triplestore",
        "model",
        "databook",
        "workbook",
      ],
      Field(description="The projection to write."),
    ],
    filing: Filing = None,
    filings: Annotated[
      list[str] | None,
      Field(
        description=(
          "Several loaded filings' ids (tickers or accessions also work) to "
          "put into one graph; lpg, icebug and triplestore only. Replaces `filing`."
        )
      ),
    ] = None,
    name: Annotated[
      str | None,
      Field(
        description=(
          "The graph's file name when `filings` is given, without extension; "
          "defaults to `<ticker>-stack`."
        )
      ),
    ] = None,
  ) -> str:
    if filings:
      return run(
        lambda: tools.export_graph(
          [session.get(f) for f in filings], format, export_dir, name
        )
      )
    return run(lambda: tools.export_filing(session.get(filing), format, export_dir))

  @server.tool(
    name="start_report",
    description=(
      "Begin authoring a report from a document you are reading: a PDF or a "
      "workbook whose numbers are not yet data. Names the report and who it "
      "is about. `taxonomy` is the id of a taxonomy loaded with load_filing "
      "(a taxonomy zip or entry point loads like a filing): its concepts are "
      "then used as they stand, found with resolve_element, and add_section "
      "can take a statement's layout and axes from it. The draft is saved "
      f"under {export_dir}/drafts after every change; `resume` picks a saved "
      "one up. Once it holds a fact it is a loaded filing under its "
      "report_id, so statement, information_block, fact_grid and "
      "export_filing (holon, workbook, databook) all read it."
    ),
    structured_output=False,
  )
  def start_report(
    report_id: Annotated[
      str, Field(description="An id for the report, e.g. `nyc-acfr-fy2026`.")
    ],
    entity_name: Annotated[
      str | None, Field(description="Who the report is about.")
    ] = None,
    entity_identifier: Annotated[
      str | None,
      Field(description="The entity's identifier (an LEI, a tax id, a CIK)."),
    ] = None,
    entity_scheme: Annotated[
      str | None, Field(description="The URI of the scheme that identifier is under.")
    ] = None,
    period_end: Annotated[
      date | None, Field(description="The last day the report covers.")
    ] = None,
    form: Annotated[
      str | None, Field(description="What the report is, e.g. `ACFR`.")
    ] = None,
    taxonomy: Annotated[
      str | None, Field(description="A loaded taxonomy's id, from list_filings.")
    ] = None,
    attributed_to: Annotated[
      str | None, Field(description="Who or what is reading the values.")
    ] = None,
    namespaces: Annotated[
      dict[str, str] | None,
      Field(description="Prefix to namespace URI, for concepts of the reporter's own."),
    ] = None,
    sum_members: Annotated[
      bool,
      Field(
        description=(
          "Also check each member against the members the taxonomy nests "
          "beneath it (a total column against the columns it adds up). Only "
          "where the taxonomy's member tree is a sum."
        )
      ),
    ] = False,
    sum_axes: Annotated[
      list[str] | None,
      Field(
        description=(
          "The axes whose members add up, in place of `sum_members` for all "
          "of them. Leave out an axis such as a restatement, whose members "
          "are not terms of one total."
        )
      ),
    ] = None,
    resume: Annotated[
      bool,
      Field(
        description=(
          "Go on with the saved draft of this report_id. `namespaces` and "
          "the sum settings given with it are added to the draft's."
        )
      ),
    ] = False,
  ) -> str:
    return run(
      lambda: drafts.start_report(
        session,
        export_dir,
        report_id=report_id,
        entity_name=entity_name or report_id,
        entity_identifier=entity_identifier,
        entity_scheme=entity_scheme,
        period_end=period_end,
        form=form,
        taxonomy=taxonomy,
        attributed_to=attributed_to,
        namespaces=namespaces,
        sum_members=sum_members,
        sum_axes=sum_axes,
        resume=resume,
      )
    )

  @server.tool(
    name="add_section",
    description=(
      "Add a statement or a table to a draft. With `role`, the section is "
      "one role of the draft's taxonomy (its URI, its id, or a part of its "
      "name only one role has): the lines, their order and the axes are the "
      "taxonomy's, and the answer lists the axes and members a fact may "
      "name. `lines` then holds only the reporter's own lines, each with the "
      "`parent` it sits under. With `name`, the section is your own and "
      "`lines` is all of it, top to bottom. `sums` are the totals to check: "
      "one row per term, with `group` naming a second way of reaching a "
      "total (net position as assets less liabilities). A taxonomy that "
      "ships no calculations needs them given here, or nothing foots. "
      "`concepts` declares concepts of the reporter's own first."
    ),
    structured_output=False,
  )
  def add_section(
    role: Annotated[
      str | None, Field(description="A role of the draft's taxonomy to adopt.")
    ] = None,
    name: Annotated[
      str | None, Field(description="The title of a section of your own.")
    ] = None,
    block_type: Annotated[
      str | None,
      Field(
        description=(
          "For a section of your own: balance_sheet, income_statement, "
          "cash_flow_statement or equity_statement; omit for any other table."
        )
      ),
    ] = None,
    head: Annotated[
      str | None,
      Field(description="An abstract concept the section's top lines hang from."),
    ] = None,
    lines: Annotated[
      list[LineRow] | None,
      Field(
        description=(
          "Lines in order: `concept`, the `parent` it sits under, and a "
          "`weight` (1 adds, -1 subtracts) to make it a term of its parent."
        )
      ),
    ] = None,
    sums: Annotated[
      list[SumRow] | None,
      Field(description="Totals to check: `total`, `term`, `weight`, `group`."),
    ] = None,
    concepts: Annotated[
      list[ConceptRow] | None,
      Field(
        description=(
          "Concepts the taxonomy does not have: `qname`, `label`, `kind`, "
          "`period_type`, `balance`, `abstract`."
        )
      ),
    ] = None,
    report: Annotated[
      str | None, Field(description="The draft's report_id; omit with one draft.")
    ] = None,
  ) -> str:
    return run(
      lambda: drafts.add_section(
        session,
        export_dir,
        report=report,
        role=role,
        name=name,
        block_type=block_type,
        head=head,
        lines=lines,
        sums=sums,
        concepts=concepts,
      )
    )

  @server.tool(
    name="add_facts",
    description=(
      "Add one page or table of a document to a draft, as printed. `table` "
      "states what the page shares once: `end` (and `start` for a flow), "
      '`unit`, `scale` (1000 for "in thousands"; values are sent as '
      "printed), `source` (`report.pdf#page=3`, "
      "`book.xlsx#sheet=BS`), and any `dims` every cell carries. `columns` "
      "are the page's columns, each with the `dims` (axis to member) or "
      "`typed_dims` (axis to a name) it stands for, or its own `end`. `rows` "
      "are the printed lines: `concept`, `label` (the line's wording, kept "
      "as the source), and `values` in column order, null for a dash. Where "
      "the rows are the breakdown and the columns are the concepts, put "
      "`concept` on each column and the row's member in its `dims` or "
      "`typed_dims`. A value carries the sign of its concept. All of a table "
      "is added or none: a cell that cannot be placed is named and nothing "
      "changes. A cell at a coordinate already held replaces it, which is how "
      "a misread value is corrected; `changed` lists each one whose value "
      "differs, so two pages that state one figure differently are seen."
      " The answer is the check on the whole "
      "draft: every total against its terms, column by column."
    ),
    structured_output=False,
  )
  def add_facts(
    table: Annotated[Table, Field(description="The page or table, as printed.")],
    concepts: Annotated[
      list[ConceptRow] | None,
      Field(description="Concepts of the reporter's own to declare first."),
    ] = None,
    report: Annotated[
      str | None, Field(description="The draft's report_id; omit with one draft.")
    ] = None,
    pdf: Annotated[
      str | None,
      Field(
        description=(
          "Path of the PDF the table was read from, on this machine. With the "
          "table's `page`, each value is found in the page's text and its "
          "fact's source names the box around it; a value that is not on the "
          "page, or cannot be told from another copy of it, comes back in "
          "`not_boxed`."
        )
      ),
    ] = None,
  ) -> str:
    return run(
      lambda: drafts.add_facts(
        session, export_dir, table=table, report=report, concepts=concepts, pdf=pdf
      )
    )

  @server.tool(
    name="remove_facts",
    description=(
      "Take back one add_facts call: every fact its table added, by the "
      "`batch` number that call returned. To correct single values, send "
      "the rows again with add_facts instead."
    ),
    structured_output=False,
  )
  def remove_facts(
    batch: Annotated[int, Field(description="The batch number add_facts returned.")],
    report: Annotated[
      str | None, Field(description="The draft's report_id; omit with one draft.")
    ] = None,
  ) -> str:
    return run(
      lambda: drafts.remove_facts(session, export_dir, batch=batch, report=report)
    )

  @server.tool(
    name="check_report",
    description=(
      "One verdict on a loaded filing or a draft: every fact resolves, "
      "duplicate facts agree, every calculation foots, and the balance sheet "
      "balances where the taxonomy names the pair. `dimensional` foots each "
      "breakdown as well as the consolidated values, column by column; a "
      "filing's breakdowns often carry a total whose terms sit elsewhere, so "
      "expect differences on one. `sum_members` adds each member up from the "
      "members beneath it. `require_source` fails a fact that does not say "
      "where it was read."
    ),
    structured_output=False,
  )
  def check_report(
    filing: Filing = None,
    dimensional: Annotated[
      bool, Field(description="Foot every breakdown, not only the totals.")
    ] = True,
    sum_members: Annotated[
      bool, Field(description="Check members against the members beneath them.")
    ] = False,
    require_source: Annotated[
      bool, Field(description="Fail a fact with no source.")
    ] = False,
    require_box: Annotated[
      bool,
      Field(description="Fail a numeric fact whose source has no page and box."),
    ] = False,
  ) -> str:
    return run(
      lambda: drafts.check_report(
        session.get(filing),
        dimensional=dimensional,
        sum_members=sum_members,
        require_source=require_source,
        require_box=require_box,
      )
    )

  @server.tool(
    name="view_filing",
    description=(
      "Open a loaded filing in the browser-based report viewer and return the "
      "link. The document is serialized and served from an unguessable path on "
      "this machine's loopback interface, readable only by the viewer's own "
      "origin, for as long as this server runs. Give the returned `viewer_url` "
      "to the user; it renders the statements, notes and cover as a report."
    ),
    structured_output=False,
  )
  def view_filing(
    format: Annotated[
      Literal["holon", "tavi"],
      Field(description="The serialization the viewer reads."),
    ] = "holon",
    filing: Filing = None,
  ) -> str:
    return run(lambda: tools.view_filing(session.get(filing), format, viewers))

  if graph_tools:

    @server.tool(
      name="run_cypher",
      description=(
        "Run one read-only Cypher query over a property graph export_filing "
        "wrote (one filing or several stacked) and return the rows, at most "
        "200. Query an lpg export; an icebug tree is experimental, and on one "
        "a pattern should join one relationship per MATCH, chained with WITH. "
        "`graph` names it (the `graph` export_filing returned); omit it for the "
        "newest. Start with `CALL show_tables() RETURN *` for the tables. Name "
        "the type of every relationship — -[:FACT_HAS_ELEMENT]-> — and end with "
        "a LIMIT; a query runs for 60 s at most."
      ),
      structured_output=False,
    )
    def run_cypher(
      query: Annotated[str, Field(description="A read-only Cypher query.")],
      graph: Annotated[
        str | None,
        Field(description="The graph to query; the newest export when omitted."),
      ] = None,
    ) -> str:
      return run(lambda: tools.run_cypher(export_dir, query, graph))

  if rdf_tools:

    @server.tool(
      name="run_sparql",
      description=(
        "Run one read-only SPARQL query over a triplestore export_filing wrote "
        "with format triplestore (one filing or several) and return the rows, "
        "at most 200. `graph` names it (the `graph` export_filing returned); "
        "omit it for the newest. Declare your prefixes: rs: "
        "<https://robosystems.ai/vocab/>, xbrli: "
        "<http://www.xbrl.org/2003/instance#>. A fact is an rs:Fact with "
        "rs:element, rs:period, rs:entity and rs:numericValue; an element's "
        'qname is its rs:internalId ("us-gaap:Assets"); a period has '
        "xbrli:instant, or xbrli:startDate and xbrli:endDate; a fact with no "
        "rs:dimension is the consolidated total. A query with no GRAPH clause "
        "reads every report in the triplestore, merged, and GRAPH "
        "<report IRI#scene> { … } reads one; reports share only the "
        "standard taxonomy's elements, so compare them on values (an "
        "element's rs:internalId, a period's dates). Put the narrowest "
        "pattern first and end with a LIMIT; a query runs for 60 s at most. "
        "Updates, SERVICE and FROM are refused."
      ),
      structured_output=False,
    )
    def run_sparql(
      query: Annotated[str, Field(description="A read-only SPARQL query.")],
      graph: Annotated[
        str | None,
        Field(description="The triplestore to query; the newest when omitted."),
      ] = None,
    ) -> str:
      return run(lambda: tools.run_sparql(export_dir, query, graph))

  return server


def identity_lines(identity: str | None) -> list[str]:
  """How this server identifies itself to EDGAR, and how to change it."""
  if identity is not None:
    return [f"SEC identity: {identity}"]
  return [
    f'SEC identity: not set — EDGAR requests go out as "{DEFAULT_USER_AGENT}".',
    "  To be attributed to you, restart with:",
    '    SEC_GOV_USER_AGENT="Your Name you@example.com" xbrlkit serve',
  ]


def connect_lines(url: str) -> list[str]:
  """How to point an MCP client at a running HTTP server.

  The JSON is built from the live url rather than quoted from the README, so
  it stays correct on a non-default host, port or path.
  """
  config = {"mcpServers": {"xbrlkit": {"type": "http", "url": url}}}
  return [
    "Connect with Claude Code:",
    f"  claude mcp add --transport http xbrlkit {url}",
    "",
    "or add to an MCP client's config:",
    *("  " + line for line in json.dumps(config, indent=2).splitlines()),
  ]


def startup_banner(url: str, identity: str | None) -> str:
  """The whole HTTP start-up notice, as one block."""
  lines = [f"xbrlkit serve: MCP at {url}", "", *connect_lines(url), ""]
  lines.extend(identity_lines(identity))
  return "\n".join(lines)


def serve(
  session: FilingSession,
  *,
  host: str = DEFAULT_HOST,
  port: int = DEFAULT_PORT,
  transport: Literal["http", "stdio"] = "http",
  out_dir: Path | None = None,
  path: str = DEFAULT_PATH,
  pure: bool = False,
  with_document: bool | None = None,
  viewer: str = DEFAULT_VIEWER,
) -> None:
  """Run the server until interrupted."""
  server = build_server(
    session, out_dir, pure=pure, with_document=with_document, viewer=viewer
  )
  identity = session.config.identity()
  exports = Path(out_dir or DEFAULT_EXPORT_DIR).expanduser().resolve()
  if transport == "stdio":
    # stdout is the protocol here, so the notice goes to stderr and says only
    # the part a client cannot already know: the client did the connecting.
    for line in identity_lines(identity):
      print(line, file=sys.stderr)
    print(f"exports: {exports}", file=sys.stderr)
    server.run("stdio")
    return
  if host not in ("127.0.0.1", "localhost", "::1"):
    print(
      f"xbrlkit serve: binding {host} — this server has no authentication; "
      "only do this on a network you trust.",
      file=sys.stderr,
    )
  print(startup_banner(f"http://{host}:{port}{path}", identity), file=sys.stderr)
  print(f"exports: {exports}", file=sys.stderr)
  server.run("streamable-http", host=host, port=port, streamable_http_path=path)
