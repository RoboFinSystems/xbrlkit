---
name: acfr
description: >-
  Draft a US state or local government's annual comprehensive financial report
  (ACFR) from its PDF with the xbrlkit MCP server, against GASB's taxonomy, and
  make it comparable with other governments' reports through the rs-acfr
  roll-up. Use for "tag this ACFR", "turn this city's financial statements into
  data", "compare these states' net position", "load this government's ACFR",
  or any request to draft or compare government-wide statements.
metadata:
  lane: use
  requires: "xbrlkit"
  source: https://github.com/RoboFinSystems/xbrlkit
---

# Draft an ACFR, and make it comparable

The author-report skill is the method: read the pages, transcribe, draft a page
at a time, check, write it out. Follow it. This skill adds what is particular
to a government's report: which taxonomy, which statements, how a column and a
function are tagged, and how a line gets a name another government's report
will share.

Scope is the two **government-wide statements**: the Statement of Net Position
and the Statement of Activities. Fund statements and notes are not covered.

## What you need

- **xbrlkit newer than 0.28.0.** That release drops a row that places a line
  under a subtotal the page does not print, which this skill depends on.
- **GASB's taxonomy**: the 2026 exposure draft, published with GASB's
  documents for public comment at
  <https://www.gasb.org/projects/documents-for-public-comment>. Its entry point
  is `gasb-exposure-2026.xsd`. Load the zip or the entry point with
  `load_filing` and pass its id to `start_report` as `taxonomy`. It names the
  lines. It ships no calculations. GASB's site refuses some automated
  downloads: try one request with a browser's User-Agent, then a browser tool,
  then ask the user to save the file.
- **rs-acfr**, the folder
  [`frameworks/rs-acfr`](https://github.com/RoboFinSystems/robosystems/tree/main/frameworks/rs-acfr)
  of the RoboSystems repository. Clone the repository or download that folder
  whole: `outline.md` is the elements as an indented tree, and the rest is
  what the roll-up reads. rs-acfr is the level two governments' reports
  compare at: the subtotals GASB's taxonomy does not have, and what adds up to
  them. **It is a draft**, written against an exposure draft, and both will
  change.
- **The roll-up script**, `roll_up.py` beside this skill.

## Start the report

Give `start_report` two namespaces beside the taxonomy:

- `rs-acfr` = `https://robosystems.ai/taxonomy/rs-acfr/v1/`
- a prefix of the government's own, for lines that are its alone.

Turn on member sums for the reporting-entity axis and the function axis. Leave
the restatement axis out: its members are not terms of one total.

## The statements, and how a value is tagged

| Statement | GASB role |
|---|---|
| Net position | `gw-snp-unclassified-txp` |
| Net position: a government's own restricted lines | `gw-snp-unclassified-gsl-np` |
| Activities: the grid of functions against program revenues | `gw-soapr-txp` |
| Activities: general revenues and the change in net position | `gw-soagr-txp` |

- **Every value** names the basis of accounting:
  `gasb:BasisOfAccountingAxis` = `gasb:AccrualBasisMember`. GASB's taxonomy
  requires it and xbrlkit does not check it.
- **A column** is a member of `gasb:FinancialReportingEntityAxis`:
  `GovernmentalActivitiesMember`, `BusinessTypeActivitiesMember`,
  `PrimaryGovernmentIncludingBlendedComponentUnitsMember` (the total primary
  government column), `DiscretelyPresentedComponentUnitsMember`.
- **A function row** of the activities grid is a typed value on
  `gasb:NameOfFunctionsProgramsAxis`, the label as printed. Its cells are
  `gasb:Expenses`, `gasb:ProgramRevenues` on `gasb:TypeOfProgramRevenuesAxis`
  (charges for services, operating grants, capital grants), and
  `gasb:NetExpenseRevenueAndChangesInNetPosition`. A total row is the same
  concepts with no function named.
- **A restricted net position line GASB does not name** is
  `gasb:NetPositionRestrictedAmountCustom` with a typed
  `gasb:IdentifierOfCustomLineItemAxis` value: the purpose as printed, without
  a lead-in such as "Restricted for". Use one of GASB's named restricted
  concepts only where the column has one line for it.
- **A total GASB prints across two sections** (total assets and deferred
  outflows of resources) takes GASB's concept. The roll-up leaves it out.
- **Beginning net position as previously reported** is `gasb:NetPosition` at
  the prior date on `gasb:RestatementsAxis` =
  `gasb:ScenarioPreviouslyReportedMember`; the adjustment is
  `gasb:CumulativeEffect`; restated beginning is plain `gasb:NetPosition` at
  the prior date.

## Naming a line: the order to try

Stop at the first that fits.

1. **A GASB concept that means the line.** Search the whole taxonomy with
   `resolve_element`, by label as well as by name, not only the adopted role:
   GASB has `IncomeTax`, `SalesAndUseTax`, `MotorFuelTax`, `UtilityTax`,
   `MiscellaneousRevenue` and many more outside the government-wide roles. A
   concept from outside the role is added to the section under its heading.
   Take the concept for what it means, not for a word its label shares.
2. **For a total or subtotal the page prints, the rs-acfr element that is that
   total**: "Total general revenues" is `rs-acfr:GeneralRevenues`, the total
   that takes in transfers is `rs-acfr:GeneralRevenuesAndTransfers`. Only a
   total: a detail line is never tagged with an rs-acfr element, even one
   labelled "Other assets" or "Property taxes". Other lines of the report can
   land in the same element, and the element's value has to be all of them.
3. **A concept of the government's own**, in its own prefix, named for what the
   line means, and placed in an element (next section).

One concept holds one value in a column. Where the page prints two lines that
would take the same concept (a line once as current and once as noncurrent,
two refunding lines, two property-tax lines), neither takes it: both are own
lines, placed in the element.

## Placing an own line

**Every line named by step 3 is placed in an element.** Add a sum row to the
section with `total` the element, `term` the line, and `group` `"rs-acfr"`.
The element need not have a value: the row says where the line belongs, and
the roll-up adds it up.

- **Cite the element as the outline writes it.** `gasb:ReceivablesNet` is
  GASB's and is not declared. `rs-acfr:OtherAssets` is declared in `concepts`,
  with the label, the balance and the period type the outline gives.
- **Pick the lowest element that fits.** Of a current and noncurrent pair,
  each line goes where it fits: both under payables, or one under long-term
  liabilities due within one year and the other under due in more than one.
- **A line labelled "Other"** goes in its group's `Other` element. So does a
  line that fits no other element; say so, since that is a judgement.
- **A line that spans two elements** ("Sales and excise taxes") goes in the
  element of the part named first, unless the document says another part is
  larger. Say which and why.
- **Never place a line at a total that has groups beneath it**
  (`gasb:Taxes`, `gasb:Assets`). It tells the roll-up nothing about which
  group the line is in, and every group under that total is then left blank.

Never add an element to rs-acfr.

## Totals to check

GASB ships no calculations, so give `sums` for every total the page prints:
each section's total against its lines, total general revenues against its
lines, the change in net position against net (expense) revenue and general
revenues, and net position as assets and deferred outflows less liabilities
and deferred inflows (a `group` of its own). These are separate from the
`"rs-acfr"` rows: one says what the page adds up, the other where a line
belongs.

- **Net position against its components cannot be given as a sum** where the
  restricted lines share GASB's custom concept. Add them by hand.
- **A page that rounds each cell on its own** misses its totals by a unit or
  two. Keep the sums that foot, leave out the ones that do not, and turn off
  member sums on an axis the page does not satisfy. The `"rs-acfr"` rows all
  stay: a placement is not a footing.
- **A subtotal neither GASB nor rs-acfr has** (total current assets) may be
  left out. Say so.

The component units' rows of the activities grid use another GASB role and
are not covered here; neither is rolling the function rows up to common
functions.

## Roll it up

When the draft checks clean and is written as a holon:

```bash
uvx --from xbrlkit python roll_up.py \
  --framework <path to>/frameworks/rs-acfr <report>.holon.jsonld
```

Any Python that has xbrlkit installed runs it. `--column` picks another
column (`governmental`, `business`, `component`); check each one the report
states.

Read what it prints under the table, and fix the draft until:

- **"no element holds"** lists nothing. Each line named there needs a GASB
  concept the bridge knows, or an `"rs-acfr"` row.
- **"placed at a total, not a group"** lists nothing.
- **"left blank"** lists nothing. It follows from the two above.
- **"stated ... is X; what is placed in it adds to Y"** is explained for each
  line. The roll-up keeps the stated figure and never changes a number. The
  usual causes: a line placed in the wrong element; a line the page prints
  beside a subtotal, not inside it, counted into that subtotal (leases
  receivable beside "Receivables"); or a page that does not foot. Say which.

"Left out on purpose" and "values on other axes were not read" are expected.

Then run it with `--write` to save `<report>.rs-acfr.holon.jsonld`: the same
report with each subtotal it does not print added as a fact of its element,
marked derived, with the terms it was added up from, so the report still
foots. A subtotal the report states in one column is not written as derived in
another; the script says which. Several reports on one command line give one table,
a column per government.

## What to tell the user

Beside what author-report asks for:

- each line named by an rs-acfr element, and each own line with the element it
  was placed in;
- each `Other` placement, since those are judgement calls;
- what the roll-up reported, and what you did about it;
- which subtotals are the government's own figures and which are derived.
