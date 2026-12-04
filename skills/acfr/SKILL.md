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
  under a subtotal the page does not print, which this skill depends on. Until
  a newer release is on PyPI, install from the repository
  (`git+https://github.com/RoboFinSystems/xbrlkit`). Without the MCP server,
  the tools' own functions are in `xbrlkit.serve.drafts` (`start_report`,
  `add_section`, `add_facts`, `check_report`), with loading,
  `resolve_element`, `statement` and `export_filing` in
  `xbrlkit.serve.session.FilingSession` and `xbrlkit.serve.tools`.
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

Turn on member sums for `gasb:FinancialReportingEntityAxis` and
`gasb:NameOfFunctionsProgramsAxis` (rs-acfr's own `FunctionAxis` is for the
roll-up, not for tagging). Leave the restatement axis out: its members are not
terms of one total.

## The statements, and how a value is tagged

| Statement | GASB role |
|---|---|
| Net position | `gw-snp-unclassified-txp` |
| Net position: a government's own restricted lines | `gw-snp-unclassified-gsl-np` |
| Activities: the grid of functions against program revenues | `gw-soapr-txp` |
| Activities: general revenues and the change in net position | `gw-soagr-txp` |
| The same, where beginning net position has two or more restatement lines | `gw-soagr-txp-restate` |

A **classified** Statement of Net Position (current and noncurrent groups)
still uses the unclassified role: GASB's draft has no classified one. Its
current and noncurrent subtotals are covered under *Totals to check*.

- **Every value** names the basis of accounting:
  `gasb:BasisOfAccountingAxis` = `gasb:AccrualBasisMember`. GASB's taxonomy
  requires it and xbrlkit does not check it.
- **A column** is a member of `gasb:FinancialReportingEntityAxis`:
  `GovernmentalActivitiesMember`, `BusinessTypeActivitiesMember`,
  `PrimaryGovernmentIncludingBlendedComponentUnitsMember` (the total primary
  government column), `DiscretelyPresentedComponentUnitsMember`.
- **Component units printed one to a column**, with no column totalling them:
  leave those columns out, with the rows and lines that have values only
  there, and say so. A single component-units column is the member above.
  (GASB's draft also has major and nonmajor discretely presented members;
  this skill does not use them yet.)
- **A function row** of the activities grid is a typed value on
  `gasb:NameOfFunctionsProgramsAxis`, the label as printed. Its cells are
  `gasb:Expenses`, `gasb:ProgramRevenues` on `gasb:TypeOfProgramRevenuesAxis`
  (charges for services, operating grants, capital grants), and
  `gasb:NetExpenseRevenueAndChangesInNetPosition`. A total row is the same
  concepts with no function named.

### The activities grid, cell by cell

The grid names the entity two ways: the expense and program-revenue columns
are not split by activity, so a row takes its entity from the heading it sits
under; the net (expense) revenue columns are split by activity, so a cell takes
its entity from its column. One table cannot name the same axis on a row and
on a column, so send the grid as **two tables**:

1. **Expenses and program revenues**, the entity on each row:
   `GovernmentalActivitiesMember` for a row under governmental activities,
   `BusinessTypeActivitiesMember` under business-type activities, the
   primary-government member for "Total primary government".
2. **Net (expense) revenue**, the entity on each column. A function row's
   cell in the Total column is the primary-government member with the
   function named.

**Leave out the Total-column cell of an activity's subtotal row** ("Total
governmental activities", "Total business-type activities"). It repeats that
activity's own figure, and tagged as the primary government with no function
it lands on the same coordinate as "Total primary government" and overwrites
it. If `changed` lists the primary government's net (expense) revenue after
the second table, that is what happened. The Governmental and Business-type
cells of "Total primary government" repeat the subtotal rows' figures; they
replace them with no change, which is expected.

Where the report has one component-units column, its total net (expense)
revenue goes in with the general revenues section, so the component units'
change in net position foots. Their per-unit rows stay out (below).
- **A restricted net position line GASB does not name** is
  `gasb:NetPositionRestrictedAmountCustom` with a typed
  `gasb:IdentifierOfCustomLineItemAxis` value: the purpose as printed, without
  a lead-in such as "Restricted for". Use one of GASB's named restricted
  concepts only where the column has one line for it.
- **A total GASB prints across two sections** (total assets and deferred
  outflows of resources) takes GASB's concept. The roll-up leaves it out.
- **Beginning net position as previously reported** is `gasb:NetPosition` at
  the prior date on `gasb:RestatementsAxis` =
  `gasb:ScenarioPreviouslyReportedMember`; restated beginning is plain
  `gasb:NetPosition` at the prior date.
- **The restatement itself** is `gasb:CumulativeEffect`, an **instant** at the
  prior year-end (not the fiscal year's duration). One adjustment line takes it
  with no member. Two or more (a change in accounting principle and an error
  correction) use the `-restate` role, each on `gasb:RestatementsAxis`:
  `RevisionOfPriorPeriodCumulativeEffectChangesInAccountingPrinciplesMember`,
  `RevisionOfPriorPeriodCumulativeEffectErrorCorrectionsMember`.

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

**One concept holds one value per column.** Two rows collide only where both
print a value in a column you load. When they do:

- **A pair that splits one thing** (current and noncurrent, or a restricted
  twin of an unrestricted line): the main line (current, unrestricted) keeps
  GASB's concept; the other is an own line placed in the element it fits.
  Restricted assets go in `rs-acfr:RestrictedAssets`; a liability payable from
  restricted assets goes where that kind of liability goes. For liabilities,
  look for GASB's `…DueWithinOneYear` and `…DueInMoreThanOneYear` pair first.
- **Two lines that are each a kind of the concept** (cable and utility
  franchise taxes; property taxes levied for general purposes and for debt
  service): neither is the concept's whole meaning, so both are own lines,
  placed in the element.

Two rules hold with or without a collision:

- **A line narrower than GASB's concept of the same name** ("Depreciable
  capital assets (net)" printed beside right-to-use assets) is an own line
  placed in the element, not GASB's concept: tagged with the concept, it would
  read as the element's whole value.
- **A liability under a current or noncurrent heading takes GASB's dated
  concept** where one exists: net pension liability under noncurrent is
  `gasb:NetPensionLiabilityDueInMoreThanOneYear`, not `gasb:NetPensionLiability`.
  The undated concept rolls into long-term liabilities without saying which
  half, so two reports of the same page split differently.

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
and deferred inflows (a `group` of its own). These say what the page adds up;
the `"rs-acfr"` rows say where a line belongs. The roll-up reads both, so an
own line that appears in a footing sum still needs its `"rs-acfr"` row at the
lowest element, or it counts as placed at the page's total.

- **Net position against its three components** (net investment in capital
  assets, restricted, unrestricted) is a sum like any other. **Total restricted
  against its lines** cannot be one where the lines share GASB's custom
  concept: add those by hand.
- **A contra line** printed in parentheses (accumulated depreciation, an
  allowance) is stored as a positive amount and given weight −1 in its sum.
  Internal balances are not a contra line: they are stored with the sign
  printed, negative in one activity's column and positive in the other's.
- **A page that rounds each cell on its own** misses its totals by a unit or
  two. Keep the sums that foot, leave out the ones that do not, and turn off
  member sums on an axis the page does not satisfy. The `"rs-acfr"` rows all
  stay: a placement is not a footing.
- **A subtotal neither GASB nor rs-acfr has** (total current assets, total
  current liabilities) may be left out; check it by hand and say so. "Total
  noncurrent liabilities" is `gasb:LongTermLiabilitiesDueInMoreThanOneYear`
  only when every line under it is long-term debt; where it also takes in
  unearned revenue or payables, leave it out the same way.

The component units' rows of the activities grid use another GASB role and
are not covered here; neither is rolling the function rows up to common
functions.

## Roll it up

When the draft checks clean and is written as a holon:

```bash
uvx --from 'xbrlkit>0.28.0' python roll_up.py \
  --framework <path to>/frameworks/rs-acfr <report>.holon.jsonld
```

(Until that release is out, `--from git+https://github.com/RoboFinSystems/xbrlkit`.)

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
  One is expected: a page that prints depreciable capital assets as gross cost
  less accumulated depreciation. rs-acfr leaves gross amounts out, so capital
  assets, net differs by exactly depreciable capital assets, net; check that
  against the capital-assets note and say so.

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
