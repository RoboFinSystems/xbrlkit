"""Where a value sits on a PDF page: a box per cell, found from the page's own
text, and no box where finding one would be a guess."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

pytest.importorskip("pypdfium2")

from xbrlkit.author import EntityRow, SectionRow  # noqa: E402
from xbrlkit.check import check_report  # noqa: E402
from xbrlkit.draft import Column, DraftHeader, ReportDraft, Row, Table  # noqa: E402
from xbrlkit.author import ConceptRow, LineRow  # noqa: E402
from xbrlkit.locate import fragment, locate, parse_fragment, render  # noqa: E402

# Text placed by hand: (x, y from the bottom, text), in points on a US Letter
# page whose box starts at (18, 18), as some producers write it.
ORIGIN = 18
WIDTH, HEIGHT = 612, 792
LINES = [
  (72, 700, "Revenue"),
  (400, 700, "1,200"),
  (480, 700, "1,100"),
  (72, 680, "Cost of sales"),
  (400, 680, "(700)"),
  (480, 680, "(650)"),
  (72, 660, "Gross profit"),
  (400, 660, "500"),
  (480, 660, "450"),
  # The same label and the same values again, lower down.
  (72, 600, "Other"),
  (400, 600, "25"),
  (480, 600, "25"),
  (72, 580, "Other"),
  (400, 580, "25"),
  (480, 580, "30"),
  # A number set in pieces, a space for the thousands.
  (72, 540, "Total assets"),
  (400, 540, "(4"),
  (411, 540, "283)"),
  (480, 540, "3 900"),
  # A label on two lines; the figures sit on the second.
  (72, 500, "Profit attributable to"),
  (72, 488, "owners of the parent"),
  (400, 488, "500"),
  (480, 488, "450"),
]


def _pdf(path: Path) -> Path:
  stream = "BT /F1 10 Tf\n"
  x0 = y0 = 0
  for x, y, text in LINES:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream += f"{x + ORIGIN - x0} {y + ORIGIN - y0} Td ({escaped}) Tj\n"
    x0, y0 = x + ORIGIN, y + ORIGIN
  stream += "ET"
  box = f"[{ORIGIN} {ORIGIN} {WIDTH + ORIGIN} {HEIGHT + ORIGIN}]"
  objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    f"<< /Type /Page /Parent 2 0 R /MediaBox {box} /Contents 4 0 R "
    "/Resources << /Font << /F1 5 0 R >> >> >>",
    f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ]
  out = "%PDF-1.4\n"
  offsets = []
  for number, body in enumerate(objects, start=1):
    offsets.append(len(out))
    out += f"{number} 0 obj\n{body}\nendobj\n"
  xref = len(out)
  out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
  out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
  out += (
    f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
  )
  path.write_bytes(out.encode("latin-1"))
  return path


@pytest.fixture(scope="module")
def pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
  return _pdf(tmp_path_factory.mktemp("pdf") / "statement.pdf")


def _at(box: tuple[float, float, float, float], x: float, y: float) -> bool:
  """The box starts at the text placed at (x, y) and sits on its line."""
  left, top = x / WIDTH, 1 - (y + 10) / HEIGHT
  return abs(box[0] - left) < 0.01 and top - 0.005 < box[1] < box[3] < top + 0.02


def test_a_value_printed_once_is_boxed_where_it_is_printed(pdf: Path) -> None:
  found = locate(pdf, 1, [("Revenue", [1200, 1100]), ("Cost of sales", [-700, -650])])
  assert not found.unplaced
  # Fractions of the page from its top-left, whatever the page's own origin.
  assert _at(found.boxes[(1, 1)], 400, 700)
  assert _at(found.boxes[(1, 2)], 480, 700)
  # A negative printed in parentheses: the sign is not part of the search.
  assert _at(found.boxes[(2, 1)], 400, 680)
  assert all(0 <= v <= 1 for box in found.boxes.values() for v in box)


def test_a_repeated_value_is_settled_by_its_row_and_its_place_in_it(pdf: Path) -> None:
  found = locate(
    pdf,
    1,
    [
      ("Gross profit", [500, 450]),
      ("Other", [25, 25]),
      ("Other", [25, 30]),
      ("Profit attributable to owners of the parent", [500, 450]),
    ],
  )
  assert not found.unplaced
  assert _at(found.boxes[(1, 1)], 400, 660)
  # The first "Other" is the first line with that label; its two 25s in order.
  assert _at(found.boxes[(2, 1)], 400, 600)
  assert _at(found.boxes[(2, 2)], 480, 600)
  # The second "Other": its 25 is on the line its 30 is on.
  assert _at(found.boxes[(3, 1)], 400, 580)
  assert _at(found.boxes[(3, 2)], 480, 580)
  # A label that wraps: the line that ends it carries the figures.
  assert _at(found.boxes[(4, 1)], 400, 488)


def test_a_number_set_in_pieces_gets_one_box(pdf: Path) -> None:
  found = locate(pdf, 1, [("Total assets", [-4283, 3900])])
  assert not found.unplaced
  box = found.boxes[(1, 1)]
  assert _at(box, 400, 540)
  assert box[2] > (411 + 15) / WIDTH  # reaches past the second piece
  # A piece of a printed number is not a value on the page.
  assert locate(pdf, 1, [("Total assets", [283])]).unplaced == {
    (1, 1): "not printed on this page"
  }


def test_a_value_that_cannot_be_told_apart_is_not_boxed(pdf: Path) -> None:
  found = locate(pdf, 1, [("Sundry", [25]), ("Revenue", [1250]), ("Note", ["text"])])
  assert found.boxes == {}
  assert found.unplaced == {
    (1, 1): "printed 3 times and its row was not found",
    (2, 1): "not printed on this page",
  }


def test_the_box_travels_in_the_source_and_the_check_can_require_it(pdf: Path) -> None:
  table = Table(
    end=date(2026, 12, 31),
    start=date(2026, 1, 1),
    source="statement.pdf",
    page=1,
    columns=[Column()],
    rows=[
      Row(concept="co:Revenue", label="Revenue", values=[1200]),
      Row(concept="co:Other", label="Sundry items", values=[25]),
    ],
  )
  draft = ReportDraft(
    DraftHeader(
      report_id="r1",
      entity=EntityRow(name="Example Co", identifier="example"),
      period_end=date(2026, 12, 31),
      namespaces={"co": "https://example.com/co"},
    )
  )
  draft.declare(
    [
      ConceptRow(qname="co:Revenue", label="Revenue", period_type="duration"),
      ConceptRow(qname="co:Other", label="Other", period_type="duration"),
      ConceptRow(qname="co:Income", label="Income", abstract=True),
    ]
  )
  draft.add_section(
    SectionRow(
      name="Income",
      head="co:Income",
      lines=[LineRow(concept="co:Revenue"), LineRow(concept="co:Other")],
    )
  )
  found = locate(pdf, 1, [(row.label, list(row.values)) for row in table.rows])
  draft.add_table(table, found.boxes)
  model = draft.build()
  sources = {f.concept_qname: f.provenance.source for f in model.facts if f.provenance}
  page, box = parse_fragment(sources["co:Revenue"])
  assert page == 1 and box == found.boxes[(1, 1)]
  # A boxed fact's source is the place alone; one with no box keeps its row's
  # label, written so the link stays a link.
  assert sources["co:Revenue"] == "statement.pdf#" + fragment(1, box)
  assert sources["co:Other"] == "statement.pdf#page=1&label=Sundry%20items"
  verdict = check_report(model, require_box=True)
  assert [p.code for p in verdict.problems] == ["no_box"]
  assert check_report(model, require_source=True).ok


def test_a_fragment_reads_back() -> None:
  box = (0.6359, 0.2807, 0.6871, 0.2905)
  assert parse_fragment("a.pdf#" + fragment(9, box) + "&label=Cash") == (9, box)
  assert parse_fragment("a.pdf#page=3&label=Cash") == (3, None)
  assert parse_fragment("a.pdf") == (None, None)


def test_a_page_is_drawn_with_its_boxes(pdf: Path, tmp_path: Path) -> None:
  pytest.importorskip("PIL")
  found = locate(pdf, 1, [("Revenue", [1200, 1100])])
  out = render(pdf, 1, list(found.boxes.values()), tmp_path / "page.png")
  assert out.stat().st_size > 1000
