# Parse — Arelle in, `XbrlModel` out

One filing, parsed once, into the neutral typed model every other component
reads. Arelle stays the parser: nobody should reimplement DTS resolution. What
it does not give you is anything ergonomic to *hold* — `ModelXbrl` is a large
mutable object graph tied to a controller you have to close — and this package
is the answer to that.

```python
from xbrlkit.parse import load_model, to_xbrl_model, close

mx = load_model("mmm-20241231.htm")
model = to_xbrl_model(mx, filing_meta)
close(mx.modelManager.cntlr)
```

| Module | What it does |
| --- | --- |
| `arelle_load.py` | Builds a headless Arelle controller (inline XBRL on, SEC transforms registered, the cache policy below) and loads a document. Raises `DtsResolutionError` when part of the DTS could not be resolved |
| `to_model.py` | Walks the loaded `ModelXbrl` into [`XbrlModel`](../model.py) — every fact (numeric and text), every concept in the DTS, every network, dimensional qualifiers as first-class objects |
| `cache.py` | The Arelle web cache: status, download, bundle, extract |
| `taxonomy_resolver.py` | Gives `load_model` the packages for a filing that names a [registered taxonomy](#registered-taxonomies) by bare file name |
| `taxonomy_cache.py` | The hash-checked cache of those taxonomies: add, fetch |
| `nse_registry.py` | Which taxonomies are registered. Data only |
| `ids.py` | Deterministic UUID5 ids, so a period or a unit resolves to the same id in every run, process and machine |

Periods are built by [`xbrlkit.periods`](../periods.py) rather than here,
because three sources mint them — this parse and the two
[importers](../deserialize/README.md) — and a period's id is content-derived,
so all three have to agree exactly.

## Conventions worth knowing

- **Numeric ⇔ the fact carries a unit**, not the concept's declared type. That
  is XBRL's own convention and the platform's.
- **Arelle stores an instant or an end date as the exclusive next midnight**,
  so every one is rolled back a day to recover the date the filing reported.
- **Concept coverage is DTS-wide, not fact-driven**: a `Concept` exists for
  every qname the slice touches — abstract headers, subtotals, axes, domains,
  members — so labels and structural flags are available for all of them.

## Facts the walk cannot place

A fact is left out of the model for three reasons, and each is counted on
`model.parse_report` (by reason and context id, with a sample of the concepts)
and logged as a warning, never dropped silently:

| Reason | What happened |
| --- | --- |
| `undeclared_context` | The fact's `contextRef` names an id the instance never declares. Arelle loads the fact with no context |
| `undefined_concept` | The fact has no concept behind it |
| `invalid_period` | The context's dates could not be read |

`parse_report` is `None` when there was nothing to report.

**An undeclared context is rebuilt when the filing states its period itself.**
Some Indian exchange results filings put most of their facts under `OneD` (the
quarter) and `FourD` (the year to date) and declare neither, but report
`DateOfStartOfReportingPeriod` and `DateOfEndOfReportingPeriod` under each. When
exactly one start and one end date sit under an undeclared id, the parse builds
a duration from them and keeps the facts. The rules are narrow on purpose:

- The period comes only from those two facts, never from a declared sibling
  context: the same filings date some of those wrongly.
- The entity is the one every declared context names. If they disagree, nothing
  is rebuilt; if the instance declares none, the caller's filer id stands in.
- Only duration concepts are placed, and a rebuilt context has no dimensions.

A fact kept this way carries `provenance.kind == "recovered_context"`, which
the holon and Tavi projections write and their readers restore, and the
context is listed in `parse_report.recovered_contexts`. Arelle hashes a fact
with its context, so these facts' ids fold in the context id.

### Contexts the filing dates wrongly

Some of the same filings declare a `Four<X>D` context, a year-to-date
breakdown, with the quarter's dates. These facts are in the model either way;
what the parse may change is their period, never a value. A context is a
candidate when its dates are exactly those of `OneD` and the `FourD` period is
longer. It does not need a `One<X>D` sibling.

Candidates that share a numeric concept, directly or through one another, are
one group, and a group is re-dated to the `FourD` period or left as filed as a
whole. It is re-dated only when every context in it reports a numeric concept
and, for each concept, the members sum to the `FourD` total of that same concept
with at least one member that is not zero. No sum is taken across concepts.

A re-dated fact carries `provenance.kind == "corrected_context"`, which the
holon and Tavi projections write and their readers restore.
`parse_report.corrected_contexts` lists each context with the dates used, the
dates filed and its `One<X>D` sibling if there is one. A group left as filed is
listed in `parse_report.unverified_contexts`, each context with a reason:

| Reason | Why it was left |
| --- | --- |
| `sum_mismatch` | Its members do not sum to the `FourD` total |
| `no_total` | There is no `FourD` total of that concept |
| `all_zero` | Every member is zero, so a zero total proves nothing |
| `no_numeric_facts` | There is nothing to sum |
| `group_not_tied` | Its own concepts tie, but it is linked by shared concepts to a context that fails |

**A filing whose own dates are wrong cannot be caught from that filing alone.**
The check above compares a context with the `FourD` total in the same filing.
RAILTEL's standalone filing for the quarter ended 30 Sep 2025 declares a
half-year `OneD`, and its reporting-period date facts agree with it, yet the
figures are the quarter's. Nothing inside that filing contradicts its dates, so
the parse keeps them; only the company's second filing for the quarter shows the
mismatch. Compare the two filings before relying on such a period.

### The period and fiscal year of an NSE filing

NSE and BSE filings have no `dei` cover page. They state the same things under
their own taxonomy's names, and the parse reads them by local name, so the
results (`in-bse-fin`) and integrated filing (`in-capmkt`) taxonomies are both
covered:

| `FilingMeta` field | Fact | Value |
| --- | --- | --- |
| `report_date` | `DateOfEndOfReportingPeriod` | the date |
| `fiscal_year_focus` | `DateOfEndOfFinancialYear` | its year: `2026` for FY2025-26, the convention EDGAR uses |
| `fiscal_year_end_month` | `DateOfEndOfFinancialYear` | its month, `03` |
| `fiscal_period_focus` | `ReportingQuarter` | First to Fourth quarter `Q1` to `Q4`, Yearly `FY`, Half yearly by the period's dates (below) |

- They fill only a field that EDGAR, filings.xbrl.org and `dei` left empty.
- Only facts with no dimensions count. The `OneD` context, the column the filing
  reports, wins; without one, every context that states the fact must agree. A
  value that is missing, ambiguous or not in the table leaves the field empty.
- `Half yearly` names no half, and some filers write it for one quarter, so
  the length of the reported period decides, from
  `DateOfStartOfReportingPeriod` and `DateOfEndOfReportingPeriod` of one
  context. About six months is `H2` when it ends with the financial year and
  `H1` when it ends six months before. About three months is the quarter its
  distance to the year end gives (September is `Q2` for a March year end).
  "About" is 7 days either way. Any other length or distance, a missing date
  or no financial year end leaves the field empty. A `OneD` that states only
  one of the two dates, or two values for one, is not completed from another
  context. A named quarter stays as written, whatever the dates say.
- `TypeOfReportingPeriod` is not used: the integrated filing taxonomies allow it
  only `Quarterly` and `Half Yearly`, so it never says a filing is annual.
- `form` stays empty. The filings carry no form type.

### Which concepts are domain members

`Concept.is_domain_member` marks a concept the filing uses as a dimension
member: an explicit member on a fact's context, a domain or member in a
dimension's tree in the definition linkbase (`dimension-domain`, then
`domain-member`, following `targetRole`), or a dimension's default
(`dimension-default`, the target alone). It is not
Arelle's `isDomainMember`: in XDT any primary item may stand in a domain, so
that is true of every line item and presentation header as well. A member a
presentation tree lists but no fact and no dimension uses is not marked.
A member is usually declared abstract, so the holon writes such a member as
`abstract`, not `member`. For a filing with no definition linkbase, this means a
member no fact uses is never marked.

The holon's `elementType`, the LPG `Element.is_domain_member` and ClawDog's
`lg:isDomainMember` all come from this flag.

### Which networks a filing has

A network relates concepts. Three things in a filing's taxonomy look like
networks to Arelle and are not read as the filing's:

- **Arelle's own groups.** Beside each base set Arelle keeps the same arcs
  under a name of its own for a group of arcroles: `XBRL-dimensions` for the
  six dimensional ones, and `XBRL-formulae`, `Table-rendering` and
  `XBRL-footnotes`. None is an arcrole (an arcrole is an absolute URI), and
  every arc under one is already read under its own. Taken for a definition
  network, `XBRL-dimensions` gave the model each dimensional relationship
  twice: 703 of the 2,593 relationships a holon of NVIDIA's FY2026 10-K held.

- **The formula linkbase.** Its arcs tie an assertion to its variables and
  filters, which are linkbase resources and not concepts. They are never part
  of a network. The ESEF taxonomy brings about five thousand of them into
  every filing made under it.
- **A table no fact can be reported against.** A role that ties line items to
  a hypercube whose dimensions have no domain admits no member: it exists to
  forbid dimensions on those line items. ESEF declares two (*Prevents default
  use of line items…*, for segment and for scenario), about fifteen thousand
  arcs between them and most of the IFRS concepts. Such a role is left out
  when the filing wrote none of its arcs and it has no presentation or
  calculation network. `Config.validation_networks` (or
  `XBRLKIT_VALIDATION_NETWORKS=1`) keeps it.

What stays is everything the filing wrote, and every network of the standard
taxonomy a fact could sit in: the SEC's own disclosure tables, whose
dimensions have members, are kept. Concepts only the left-out networks mention
are not registered, so an ESEF filing's model holds the few hundred concepts
it uses and not the four thousand its taxonomy defines.

### Members the taxonomy never declares

Some filings name explicit members their taxonomy has no concept for:
BAJAJHIND's segment contexts use `in-bse-fin:FourReportableSegmentRevenue02Member`
and the 2020 taxonomy declares only `ReportableSegments1Member` to `7Member` on
that axis. Arelle resolves no concept for such a member. The facts are not
dropped and keep their value: the fact's qualifier carries the member as filed
(Arelle's `memberQname`, read from the instance), and the model registers a
minimal `Concept` for it with only the qname, namespace and name from the filing,
marked `is_undeclared` and `is_domain_member` (the filing uses it as an explicit
member, so the holon writes `elementType: member`; it is not marked abstract,
which the taxonomy never says), and every other field at its default. It has no
label, type or period type because the taxonomy gives none. The mark travels through
the holon (`rs:undeclared`) and Tavi (the `rs:undeclared` concept property),
and an information block takes such a member on an axis its cube or its
presentation holds, since no domain or presentation can list it.

In the NSE results filings checked so far (GALLISPAT, BALLARPUR, BAJAJHIND,
RELIGARE, ZEELEARN), the member name's leading word matches the column of the
results form (`One…` the current quarter, `Four…` the year to date: the
half-year in Q2, nine months in Q3), and within a filing the two-digit suffix
lines the segments up across columns. The name must not be used to assign a
fact's period: HSIL's December 2021 filing carries `Four…` nine-month values
under a quarter-dated context (the same family as #122); the context's period
decides.

`parse_report.undeclared_member_facts` counts the facts placed under such a
member and `parse_report.undeclared_members` counts them by axis (each entry has
the axis, the fact count, a sample of up to five members and `member_count`,
the number of distinct members). A fact with undeclared
members on two axes is counted once in the total and once under each axis. An
explicit member Arelle reads no qname for at all (a prefix the instance never
declares) keeps its axis and has no member; it is counted under that axis and in
`unreadable`, and is in neither `members` nor `member_count`. The
load warning and `describe_filing` carry the same counts. In `fact_grid` such a
member reads as a bare qname with no label, and asked for by name it is reported
as an undeclared member, not as a declared one. The minimal concept also appears in
`concepts_in_dts` and in `resolve_element` results, with no label, no type and
no facts of its own.

## The Arelle cache

Arelle resolves a filing's DTS by fetching every schema and linkbase it
imports — the XBRL core from xbrl.org, the W3C schemas from w3.org, `dei` /
`srt` / `ecd` / country / currency from xbrl.sec.gov, the us-gaap year from
xbrl.fasb.org. A 10-K resolves to a few hundred files, and the two smallest
hosts throttle a cold cache within a few dozen filings.

So `load_model` serves the DTS from a persistent cache
(`~/.cache/xbrlkit/arelle`, or `$XBRLKIT_ARELLE_CACHE_DIR`) in Arelle's own
layout, spaces its fetches per host, waits out a `Retry-After` on a 429 or 503,
and — when a document still cannot be resolved — raises `DtsResolutionError`
naming the URLs rather than returning a filing that parses with holes.

The one exception is a host known to be gone (`GONE_TAXONOMY_HOSTS`: the Danish
Business Authority's, which every Danish ESEF report cites beside its own
taxonomy). The filing loads without that taxonomy's concepts, a warning says
so, and the URL stays on `load_state(cntlr).unresolved` for the caller to report.

Warm the cache once, or ship it:

```bash
xbrlkit cache status                          # what the cache holds; exit 1 if unseeded
xbrlkit cache download --years 2022-2026      # load the standard entry points through Arelle
xbrlkit cache bundle --out schemas.tar.gz --host www.xbrl.org --host www.w3.org
xbrlkit cache extract --bundle schemas.tar.gz # seed a container's cache at build time
```

`XBRLKIT_ARELLE_OFFLINE=1` (or `load_model(..., offline=True)`) never touches
the network; a miss is then an error, not a fetch.

## Hosting your own controller

A host that loads filings through its own Arelle controller takes two things
from here instead of carrying the EDGAR plugin itself:

```python
from xbrlkit.parse import configure_webcache, register_sec_transforms

configure_webcache(cntlr, cache_dir)  # the same cache, spacing and backoff
register_sec_transforms()  # the SEC inline-XBRL transforms this package vendors
```

## Taxonomy packages

A filing from outside the SEC usually ships as a **taxonomy package**, because
it references the filer's extension taxonomy at their own domain. Point at the
`.zip` or the unpacked directory and the package's catalog is registered, so
those URLs resolve to the schema travelling beside the report. Register the
*archive*, not its manifest: one Dutch package's manifest raises inside Arelle
where the same package as a zip registers cleanly.

A package is registered for the one load. Arelle keeps its registrations for
the life of the process, so `load_model` clears them first: a later filing
never resolves through an earlier filing's catalog.

### A manifest Arelle refuses

Arelle validates a package's `META-INF/taxonomyPackage.xml` and refuses the
whole package on any error in it, the catalog included. First-year ESEF
packages often carry one in what describes the publisher (a country that is
not a two-letter code, or is empty). Without the catalog the filer's own
schema is looked for on the filer's website and the filing does not load.

When registration of a package archive is refused, the load registers a copy
instead: every file as it is, and the manifest replaced by the least a
taxonomy package needs. The copy lives in a temporary folder that `close`
removes, and the load logs that it happened. A manifest in an unpacked folder
is not repaired; nothing is written into a folder the caller owns. An archive
that cannot be copied (a corrupt or encrypted member) stays refused, and the
load goes on without it.

## Registered taxonomies

Some filings come with no package and no URL. An NSE results filing names
`Ind-AS_entry_point_2020-03-31.xsd`, Arelle looks beside the filing, finds
nothing, and returns every fact undefined without raising.
[`load_model`](arelle_load.py) is unchanged: it registers the `packages` it is
given. The resolver beside it works out what to give:

```python
from xbrlkit.parse import close, load_model, registry_packages

with registry_packages("filing.xml") as resolved:
  mx = load_model("filing.xml", packages=resolved.packages)
resolved.check(mx)  # refuses a missed taxonomy, or facts left undefined
close(mx.modelManager.cntlr)
```

`FilingSession` (so `view`, `serve` and the MCP server) and `xbrlkit build` do
this already. It raises `TaxonomyError` where it cannot go on.

**Selection** is by the `schemaRef`'s file name, and picks one taxonomy. A name
several families share (`in-capmkt-ent-<date>.xsd`) also needs the record's
`namespace` declared in the filing: `http://www.sebi.gov.in/xbrl/IntegratedFinance_<family>/<date>/in-capmkt/in-capmkt-ent`.
A filing that declares a `http://www.bseindia.com/xbrl/fin/` or
`…/IntegratedFinance_` namespace and matches no registered record is refused, as
is any filing matching two. Everything else is
left alone: packages the caller gives, a package the filing sits in, a schema
already beside the filing, an absolute `schemaRef`, a URL, other filings.

**The cache** is `<cache_dir>/taxonomies/nse/<archive sha256>/<taxonomy>/`
(`cache_dir` follows `XBRL_HOLON_CACHE_DIR`). By default it is filled only by
hand, and a miss says what to download:

```bash
xbrlkit cache taxonomy add <zip>   # a downloaded archive, matched by SHA-256
xbrlkit cache taxonomy list
```

`XBRLKIT_TAXONOMY_FETCH=true` (`Config.taxonomy_fetch`) lets a miss download
the pinned URL, with the same hash check; offline never fetches. A file that
does not match the pin is refused either way: the archive has changed, and the
registry is updated on purpose.

**The load** gets a package generated for it in a temporary directory, never
beside the filing. Arelle keeps the entry point's address in the filing's
folder, so the catalog rewrites that path and every path the entry point reaches
by relative reference to the cached file, and remaps a bare
`xbrl-instance-2003-12-31.xsd` import to xbrl.org where a taxonomy has one.
`resolved.check` then requires every concept the taxonomy declares to be in the
model, because a path missed here would be silent, and every fact the filing
tags to have its concept. A fact left undefined can mean that the chosen
package does not fit the filing, or that the cached copy has changed, so the
load is refused with up to three of their names. Loads the resolver adds nothing to are not checked.

**Adding a taxonomy** is a record in `nse_registry.py`: the archive and its
hash, the zip and folder inside it, the entry file, and the `schemaRef` names
that select it. List one when a real filing has verified it.
