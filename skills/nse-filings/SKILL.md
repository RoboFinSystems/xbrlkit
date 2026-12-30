---
name: nse-filings
description: >-
  Load a financial results filing from India's National Stock Exchange (NSE)
  into the xbrlkit MCP server: get the filing onto disk, make sure its Ind AS,
  NBFC or integrated filing taxonomy is cached, load the saved file, and report
  what was dropped. Use for "load this NSE filing", "read this company's
  quarterly results from NSE", a link on nsearchives.nseindia.com, an XBRL file
  named INDAS_…, NBFC_… or INTEGRATED_FILING_…, "Ind AS results", or any
  request to read an Indian listed company's
  financial results with xbrlkit.
metadata:
  lane: use
  requires: "xbrlkit"
  source: https://github.com/RoboFinSystems/xbrlkit
---

# Load an NSE financial results filing

A results filing from NSE takes three steps that an SEC filing does not. NSE's
server does not answer scripted requests, and the filing names its taxonomy by
a bare file name with nowhere to fetch it from. The work is the same every
time: the filing on disk, the taxonomy in the cache, then the load.

This needs xbrlkit 0.27.1 or later. For connecting the server and for reading a
filing once it is loaded, see the xbrlkit skill.

## 1. Get the filing onto disk

Do not pass an NSE link to `load_filing`. The load waits about a minute and is
then refused with the advice to download the file. Get the file first, in this
order of preference:

1. **A browser tool, if you have one.** Open the link and save the `.xml`.
2. **Otherwise one request with a browser's User-Agent**, saved to a file. NSE
   answers a browser and nothing else.
3. **Otherwise ask the user** to open the link in their browser and tell you
   where they saved it.

Save it in a folder of its own. Fetch only the filing the user asked for. NSE's
terms of use do not allow collecting from the site in bulk, so never loop over
its listings or fetch filings nobody asked for.

## 2. Load the saved file

Call `load_filing` with the file's path.

- **It loads.** The taxonomy was already cached. Go to step 4.
- **It is refused and names a taxonomy to download.** Go to step 3.
- **It is refused because the filing "matches no registered taxonomy".** xbrlkit
  resolves:
  - results: Ind AS 2018-03-31 (also filed under the 2017 name), Ind AS
    2020-03-31 and NBFC 2020-03-31;
  - integrated filings (Finance), `in-capmkt`: Ind AS, Banking, NBFC and Other
    Than Bank, 2025-01-31 and 2026-01-31. The family comes from the namespace
    the filing declares; an `INTEGRATED_FILING_INDAS_…` file may be NBFC.

  Other families and years, and the insurance integrated filings (GI, LI), are
  not covered. Tell the user which taxonomy the message names. The filing still
  loads if they put that taxonomy's files beside it.

## 3. Cache the taxonomy, once

The refusal gives the taxonomy's name, the link to its zip, and the command to
run. The results taxonomies and the 2025-01-31 integrated ones are in NSE's
"Taxonomy Archives" zip; each 2026-01-31 integrated family is a zip of its own.
Each zip is added once per machine.

1. Get the zip the same way as the filing (step 1).
2. Run the command from the message: `uvx xbrlkit cache taxonomy add <zip>`.
   The zip is checked against a pinned SHA-256. A file that does not match is
   refused; do not look for another copy elsewhere.
3. Load the filing again.

Two things that go wrong here:

- **The server was started with its own cache folder.** If `XBRL_HOLON_CACHE_DIR`
  is set in the MCP server's `env`, run the `add` command with the same value,
  or the server will not see the zip.
- **Fetching the zip automatically is the user's choice.** The server downloads
  the pinned zip itself when `XBRLKIT_TAXONOMY_FETCH=true` is set in its `env`.
  It is off by default because it is a download from NSE on the user's behalf.
  Offer it; do not turn it on for them.

## 4. Read the receipt before answering

- **Say what was dropped.** `parse_report.facts_dropped` counts facts the load
  could not keep, usually facts pointing at a context the filing never
  declares. Report the count and the concepts with the answer.
- **Say what sits under an undeclared member.**
  `parse_report.undeclared_member_facts` (and `undeclared_members`, by axis)
  counts facts under an explicit member the taxonomy never declares, such as
  `in-bse-fin:FourReportableSegmentRevenue02Member`. The facts are kept and the
  member is the filing's own; in `fact_grid` it reads as a qname with no label,
  so name the segment from the filing's own description facts if it has them,
  and say the taxonomy gives no label. An axis entry with `unreadable` also
  counts facts whose member could not be read at all: there is no member to
  name, so give the count. In the NSE results filings checked so
  far (GALLISPAT, BALLARPUR, BAJAJHIND, RELIGARE, ZEELEARN), the member name's
  leading word matches the column of the results form (`One…` the current
  quarter, `Four…` the year to date: the half-year in Q2, nine months in Q3),
  and within a filing the two-digit suffix lines the segments up across
  columns. Do not use the name to assign a fact's period: HSIL's December 2021
  filing carries `Four…` nine-month values under a quarter-dated context (the
  same family as xbrlkit #122); the context's period decides.
- **Take periods from `describe_filing`.** These filings name their periods in
  their own way (`OneD`, `FourD`). Use the keys `describe_filing` returns, and
  say when a period was re-dated or rebuilt from the filing's own date facts.
- **A filing's own dates can be wrong and agree with themselves.** RAILTEL's
  standalone filing for the quarter ended 30 Sep 2025 declares a half-year
  `OneD` and its reporting-period date facts agree with it, but the figures are
  the quarter's. Nothing in that one filing shows it; only the company's second
  filing for the quarter does. When a period matters, compare the company's
  filings for it, and do not call a period verified because the dates agree.
- **`fiscal_year` is the year the fiscal year ends in.** `period_end`,
  `fiscal_year`, `fiscal_period` and `fiscal_year_end_month` come from the
  filing's own date facts. `2026` is what Indian filers write as FY2025-26; say
  it their way in the answer. A filing that calls its period "Half yearly" is
  read by the length of the reported period: `H1` or `H2` for about six months,
  the quarter (`Q2` for September with a March year end) for about three, which
  the older results filings report under those words. A named quarter stays as
  written even when the dates disagree, so still read the column's own period. An
  empty field means the filing does not state it or its dates do not settle it.
- **The receipt may not name the company or the form.** A results filing carries
  no cover page and NSE gives it no form type, so the entity and form can be
  empty. Take the company's name from the user or from the filing's own facts,
  and say which.
- **Amounts are as filed.** Check the unit and any rounding the filing declares
  before quoting a figure.

From there the filing is read like any other: `statement`, `fact_grid`,
`calculation`, `disclosures`.
