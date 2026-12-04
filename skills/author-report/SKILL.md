---
name: author-report
description: >-
  Turn a document whose numbers are not yet data (a PDF or a workbook: a board
  package, a fund's quarterly report, a government's annual financial report)
  into a checked report with the xbrlkit MCP server, one page at a time, and
  write it out as a holon, an Excel workbook or a DataBook. Use for "turn this
  PDF into a report", "tag this statement", "draft this against the taxonomy",
  "make a holon from this", "load these statements so I can query them", or any
  request to author a report from a document rather than read a filed one.
metadata:
  lane: use
  requires: "xbrlkit"
  source: https://github.com/RoboFinSystems/xbrlkit
---

# Author a report from a document

A filed XBRL report loads with `load_filing`. A PDF or a workbook has no data
in it yet, so you draft the report: name it, give it its statements, and add
one printed page at a time. The server checks the whole draft after every page,
so a misread number shows up as a total that does not foot.

This needs xbrlkit 0.28 or later. For connecting the server and for reading a
report once it exists, see the xbrlkit skill. The server's own tool
descriptions are the reference for each argument; follow them over anything
here.

## The rule that matters most

**Never change a number to make a total agree.** A total that does not foot
means one of three things, in this order of likelihood: you misread a digit,
you put a value in the wrong column, or the document itself does not foot.
Read the page again before changing anything. If the document is the one that
is off, keep its numbers as printed, leave that one sum out, and tell the user
which total and by how much.

## 1. Read the pages, and write them down first

- **Read a PDF page as an image**, not as extracted text. A text layer drifts
  across columns and splits a label from its values. Use the text layer as a
  second opinion: every number you transcribed should appear in it.
- **Transcribe before you tag.** Write each page out as printed: the labels,
  the column headings, the numbers in the printed unit, a dash as nothing.
  Check that transcription against itself (each column against its total)
  before any of it goes into the draft. Finding a misread here is cheaper than
  finding it later.
- **Note what the page says once**: the date or the period, "in thousands", the
  currency. Those are stated once per table, not per value.
- **Load only what the document reports as actual.** A variance or a
  percentage-change column is arithmetic on values you are already loading.

## 2. Start the report

1. If the report follows a taxonomy, load it first with `load_filing` (a
   taxonomy zip or its entry point loads like a filing) and pass its id to
   `start_report` as `taxonomy`.
2. `start_report` names the report and who it is about. Give `namespaces` a
   prefix for concepts of the reporter's own, before you need one.
3. Turn on member sums only for axes whose members add up: `sum_axes` with the
   axis of a total column and its parts. Leave out an axis such as a
   restatement, whose members are not terms of one total.

The draft is saved after every change. `start_report` with `resume` picks it
up, so a long document survives a restart.

## 3. Give it its statements

`add_section` with a `role` adopts one statement of the taxonomy: its lines,
their order and its axes. The answer lists the axes and members a value may
name. Two things the taxonomy may not give you:

- **Totals.** A taxonomy that ships no calculations checks nothing until you
  say what adds up. Give `sums`: one row for each term of each total the page
  prints. Use `group` for a second way of reaching one total (net position as
  its components, and as assets less liabilities).
- **Lines the taxonomy does not have.** Choose each line's concept in this
  order, and stop at the first that fits:
  1. a line of the adopted role;
  2. any other concept of the taxonomy that means the same thing
     (`resolve_element` finds it), added to the section under the heading it
     belongs to;
  3. a concept of the reporter's own, declared in `concepts` and placed under
     its heading in `lines`.

  A taxonomy concept is worth the search: two reports that use it compare with
  no mapping, and two reporters' own concepts never do. Name an own concept for
  what the line means, not for who reports it.

Without a taxonomy, `add_section` with a `name` is a statement of your own and
`lines` is all of it, top to bottom.

## 4. Add each page

`add_facts` takes one table as printed.

- **A column is usually a member of an axis**: an activity, a fund, a segment,
  a scenario. Put the member in the column's `dims`.
- **Where the rows are the breakdown and the columns are the concepts** (a grid
  of functions against revenue types), put `concept` on each column and the
  row's name in its `typed_dims` or member in its `dims`.
- **A value every cell shares** (a basis of accounting the taxonomy requires on
  every fact) goes in the table's own `dims`, once.
- **A total row** is the same concepts with no breakdown named.
- **One concept holds one value per period and column.** A line the page prints
  twice (once under current, once under noncurrent) is two lines and needs two
  concepts.
- **A value stated on two pages** goes in both times. The second replaces the
  first, and `changed` lists it if the two differ. An empty `changed` is the
  proof that two statements tie.

Read each answer. It is the check on the whole draft, and it names the column
and the difference for every total that is off. To correct a value, send its
row again. `remove_facts` takes back a whole table.

## 5. Check what the tool cannot

The check foots a total against its terms within one column and one period.
Verify these yourself and say that you did:

- **Arithmetic across a row** whose terms sit on an axis (net equals revenues
  less expenses, where the revenue types are members).
- **A roll-forward across two dates** (beginning plus change equals ending).
- **A page that rounds each cell on its own.** Its totals miss their terms by
  one or two units and the check has no tolerance. Do not loosen the precision
  to hide it: keep the sums that foot, leave out the ones that do not, and
  report the pattern.

Then read a page back with `statement` or `information_block` and compare it
with the document, line by line. Footing catches a wrong number. Only reading
it back catches a wrong concept or a skipped line.

## 6. Write it out

`export_filing` writes the holon (the record: lossless, and it loads again),
the Excel workbook or the DataBook. Several drafts stack into one graph file
with the `lpg` format.

## What to tell the user

- The counts: values, sections, totals that foot, member sums that hold.
- Every concept of the reporter's own, with the printed label it stands for.
- Every printed line left out, and why.
- Every sum you left out because the document does not satisfy it.
- What you verified by hand, and what nobody has verified. A report read by a
  model from a PDF has not been compared with the source by a person; say so.
