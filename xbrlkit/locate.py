"""Where on the page a value was printed.

A fact read from a PDF says which page it came from; this finds the box around
the printed value, from the PDF's own text layer. The reader never supplies
coordinates: it gives the page, each row's label and its values as printed, and
a value that cannot be placed without guessing is reported, not boxed.

A box is ``(x0, y0, x1, y1)`` as fractions of the page, measured from its
top-left corner as the page is displayed, so it draws the same on any rendering
at any size. A PDF's own coordinates start at the bottom-left of a box that
need not start at zero, and turn with the page's rotation.

Needs the ``pdf`` extra (pypdfium2; Pillow to draw a page).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

Box = tuple[float, float, float, float]
Cell = tuple[int, int]  # row, column, both from 1

# Pieces of one number sit no further apart than a word space, with some room:
# the space that separates thousands in `4 283`, the parenthesis of `(4` `283)`,
# digits a page sets apart one by one. Columns sit several times further.
_JOIN = 1.6
_PIECE = re.compile(r"[(\[\-\u2212\u2013+$\u20ac\u00a3\u00a5]*[\d.,'\u2019/]*[)\]%]*")
_NUMBER = re.compile(
  r"[(\[]?[-\u2212\u2013+]?[$\u20ac\u00a3\u00a5]?\d+(?:[.,'\u2019]\d+)*%?[)\]]?%?"
)
_MARKER = re.compile(r"\(\s*[a-z0-9]{1,2}\s*\)")


class LocateError(RuntimeError):
  pass


@dataclass
class _Token:
  text: str
  box: tuple[float, float, float, float]  # display fractions
  gap: float  # space before it, as a share of the text height


@dataclass
class _Span:
  """One printed number: one token, or several that read as one."""

  line: int
  box: Box
  values: frozenset[float]
  first: int  # index of its first token on the line


@dataclass
class _Line:
  tokens: list[_Token]
  label: str = ""
  spans: list[_Span] = field(default_factory=list)


@dataclass
class Located:
  """What ``locate`` found: a box per cell it could place, and why not for
  each numeric cell it could not."""

  boxes: dict[Cell, Box] = field(default_factory=dict)
  unplaced: dict[Cell, str] = field(default_factory=dict)


def _pdfium() -> Any:
  try:
    import pypdfium2
  except ImportError as exc:  # pragma: no cover
    raise LocateError(
      "Finding a value on a PDF page needs pypdfium2: install xbrlkit[pdf]."
    ) from exc
  return pypdfium2


def _norm(text: str) -> str:
  """A label as its letters and digits alone: a page may space the letters of
  one word apart, and a footnote marker is not part of the name."""
  return re.sub(r"[^a-z0-9]+", "", _MARKER.sub(" ", text.lower()))


def _readings(text: str) -> frozenset[float]:
  """Every amount a printed number can mean, without its sign: `1.234` is one
  and a bit where a point is the decimal mark and 1,234 where it groups."""
  digits = re.sub(r"[^\d.,]", "", text)
  if not re.search(r"\d", digits):
    return frozenset()
  out: set[float] = set()
  for group, decimal in ((",", "."), (".", ",")):
    reading = digits.replace(group, "")
    if reading.count(decimal) > 1:
      continue
    try:
      out.add(float(reading.replace(decimal, ".")))
    except ValueError:
      continue
  return frozenset(out)


def _to_display(
  box: tuple[float, float, float, float],
  page_box: tuple[float, float, float, float],
  rotation: int,
) -> tuple[float, float, float, float]:
  left, bottom, right, top = page_box
  width, height = (right - left) or 1.0, (top - bottom) or 1.0
  u0, u1 = (box[0] - left) / width, (box[2] - left) / width
  v0, v1 = (top - box[3]) / height, (top - box[1]) / height
  corners = [(u0, v0), (u1, v1)]
  if rotation == 90:
    corners = [(1 - v, u) for u, v in corners]
  elif rotation == 180:
    corners = [(1 - u, 1 - v) for u, v in corners]
  elif rotation == 270:
    corners = [(v, 1 - u) for u, v in corners]
  xs, ys = sorted(c[0] for c in corners), sorted(c[1] for c in corners)
  return (xs[0], ys[0], xs[1], ys[1])


def _page_box(page: Any) -> tuple[float, float, float, float]:
  for get in (page.get_cropbox, page.get_mediabox):
    box = get()
    if box:
      return tuple(box)  # type: ignore[return-value]
  width, height = page.get_size()
  return (0.0, 0.0, width, height)


def _lines(page: Any) -> list[_Line]:
  """The page's text as lines of tokens, top to bottom, left to right."""
  text_page = page.get_textpage()
  count = text_page.count_chars()
  text = text_page.get_text_range(0, count) if count else ""
  if len(text) != count:
    text = "".join(text_page.get_text_range(i, 1) or " " for i in range(count))
  page_box, rotation = _page_box(page), page.get_rotation()
  chars: list[tuple[str, tuple[float, float, float, float]]] = []
  for i, ch in enumerate(text):
    if ch.isspace() or not ch.isprintable():
      continue
    box = text_page.get_charbox(i, loose=False)
    if box[2] <= box[0] or box[3] <= box[1]:
      continue
    chars.append((ch, _to_display(tuple(box), page_box, rotation)))
  if not chars:
    return []
  height = sorted(b[3] - b[1] for _, b in chars)[len(chars) // 2] or 0.01
  rows: list[list[tuple[str, tuple[float, float, float, float]]]] = []
  centres: list[float] = []
  for ch, box in sorted(chars, key=lambda c: ((c[1][1] + c[1][3]) / 2, c[1][0])):
    centre = (box[1] + box[3]) / 2
    if rows and abs(centre - centres[-1]) < 0.6 * height:
      rows[-1].append((ch, box))
      centres[-1] += (centre - centres[-1]) / len(rows[-1])
    else:
      rows.append([(ch, box)])
      centres.append(centre)
  # The page's aspect: a gap is measured in x, the text height in y.
  width_over_height = (page_box[2] - page_box[0]) / ((page_box[3] - page_box[1]) or 1.0)
  if rotation in (90, 270):
    width_over_height = 1 / width_over_height
  lines: list[_Line] = []
  for row in rows:
    row.sort(key=lambda c: c[1][0])
    tokens: list[_Token] = []
    for ch, box in row:
      gap = 0.0
      if tokens:
        gap = (box[0] - tokens[-1].box[2]) * width_over_height / height
      if tokens and gap < 0.25:
        last = tokens[-1]
        last.text += ch
        last.box = (
          min(last.box[0], box[0]),
          min(last.box[1], box[1]),
          max(last.box[2], box[2]),
          max(last.box[3], box[3]),
        )
      else:
        tokens.append(_Token(ch, box, gap))
    lines.append(_Line(tokens))
  join = _JOIN * _word_space(lines)
  for index, line in enumerate(lines):
    _read_line(index, line, join)
  return lines


def _word_space(lines: list[_Line]) -> float:
  """The page's usual space between two words, as a share of the text height."""
  gaps = sorted(
    b.gap
    for line in lines
    for a, b in zip(line.tokens, line.tokens[1:])
    if a.text.isalpha() and b.text.isalpha() and len(a.text) > 1 and b.gap < 2
  )
  return gaps[len(gaps) // 2] if gaps else 0.35


def _read_line(index: int, line: _Line, join: float) -> None:
  """The line's numbers and its label. A number is a whole run of number
  pieces set close together, never part of one: a value that is only part of
  a printed number is not on the page."""
  tokens = line.tokens
  first_number: int | None = None
  run: list[int] = []

  def close() -> None:
    nonlocal first_number
    if not run:
      return
    joined = "".join(tokens[i].text for i in run)
    values = _readings(joined) if _NUMBER.fullmatch(joined) else frozenset()
    if values:
      boxes = [tokens[i].box for i in run]
      line.spans.append(
        _Span(
          line=index,
          box=(
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
          ),
          values=values,
          first=run[0],
        )
      )
      if first_number is None:
        first_number = run[0]
    run.clear()

  for i, token in enumerate(tokens):
    piece = bool(token.text) and _PIECE.fullmatch(token.text) is not None
    if not piece or (run and token.gap >= join):
      close()
    if piece:
      run.append(i)
  close()
  label_tokens = tokens if first_number is None else tokens[:first_number]
  line.label = _norm(" ".join(t.text for t in label_tokens))


def _matches(span: _Span, value: float) -> bool:
  want = abs(value)
  return any(abs(v - want) <= 1e-9 * max(1.0, want) for v in span.values)


def _round(box: Box) -> Box:
  return tuple(round(max(0.0, min(1.0, v)), 4) for v in box)  # type: ignore[return-value]


def locate(
  pdf: str | Path,
  page: int,
  rows: list[tuple[str | None, list[float | str | None]]],
) -> Located:
  """Box each numeric value of ``rows`` on ``page`` (from 1) of ``pdf``.

  ``rows`` are a table as printed: each row's label and its values in column
  order, as the page prints them (before any "in thousands" scale); the sign
  is not used. A value printed once on the page is that one. One printed more
  than once is settled by its row: the line carrying the row's label, or the
  line the row's other values sit on, or the only line between the rows above
  and below; and on that line by its order among the row's equal values.
  """
  pdfium = _pdfium()
  document = pdfium.PdfDocument(str(pdf))
  try:
    if not 1 <= page <= len(document):
      raise LocateError(f"page {page} is not in the document ({len(document)} pages)")
    lines = _lines(document[page - 1])
  finally:
    document.close()
  spans = [span for line in lines for span in line.spans]
  out = Located()
  candidates: dict[Cell, list[_Span]] = {}
  for r, (_, values) in enumerate(rows, start=1):
    for c, value in enumerate(values, start=1):
      if isinstance(value, bool) or not isinstance(value, (int, float)):
        continue
      found = [s for s in spans if _matches(s, value)]
      if found:
        candidates[(r, c)] = found
      else:
        out.unplaced[(r, c)] = "not printed on this page"

  placed: dict[Cell, _Span] = {
    cell: found[0] for cell, found in candidates.items() if len(found) == 1
  }
  row_line: dict[int, int] = {}

  def settle_rows() -> None:
    for (r, _), span in placed.items():
      row_line.setdefault(r, span.line)

  settle_rows()
  # A row's label names its line: the nth row with a label is the nth line with it.
  by_label: dict[str, list[int]] = {}
  for index, line in enumerate(lines):
    if line.label and line.spans:
      by_label.setdefault(line.label, []).append(index)
  seen: Counter[str] = Counter()
  for r, (label, _) in enumerate(rows, start=1):
    name = _norm(label or "")
    if not name:
      continue
    nth = seen[name]
    seen[name] += 1
    if r in row_line:
      continue
    on = by_label.get(name)
    if on is None:
      # The label with a note reference after it.
      noted = [
        i
        for text, found in by_label.items()
        if text.startswith(name) and text[len(name) :].isdigit()
        for i in found
      ]
      on = sorted(noted) or None
    if on is None:
      # A label that wraps: its last line carries the values.
      wrapped = [
        i
        for text, found in by_label.items()
        if len(text) >= 6 and name.endswith(text)
        for i in found
      ]
      on = sorted(wrapped) if len({lines[i].label for i in wrapped}) == 1 else None
    if on and nth < len(on):
      row_line[r] = on[nth]

  def column_edge(c: int) -> float | None:
    """Where column ``c``'s numbers end: figures are set flush right."""
    edges = sorted(span.box[2] for (_, col), span in placed.items() if col == c)
    return edges[len(edges) // 2] if len(edges) >= 3 else None

  def place_on_lines() -> bool:
    moved = False
    for (r, c), found in candidates.items():
      if (r, c) in placed or r not in row_line:
        continue
      on = sorted((s for s in found if s.line == row_line[r]), key=lambda s: s.box[0])
      if not on:
        continue
      values = rows[r - 1][1]
      same = [
        k
        for k, other in enumerate(values, start=1)
        if isinstance(other, (int, float))
        and not isinstance(other, bool)
        and abs(abs(other) - abs(values[c - 1])) <= 1e-9 * max(1.0, abs(other))  # type: ignore[arg-type]
      ]
      if len(on) == 1 and len(same) == 1:
        placed[(r, c)] = on[0]
        moved = True
      elif len(on) == len(same):
        placed[(r, c)] = on[same.index(c)]
        moved = True
      else:
        # More copies on the line than the row has: the one in this column.
        edge = column_edge(c)
        if edge is None:
          continue
        off = sorted((abs(s.box[2] - edge), i) for i, s in enumerate(on))
        if off[0][0] < 0.01 and (len(off) == 1 or off[1][0] > 0.01):
          placed[(r, c)] = on[off[0][1]]
          moved = True
    return moved

  while place_on_lines():
    pass
  # A row with no line yet: the only line between its neighbours' lines.
  for _ in range(len(rows)):
    progressed = False
    for r in range(1, len(rows) + 1):
      if r in row_line:
        continue
      above = max((row_line[k] for k in row_line if k < r), default=-1)
      below = min((row_line[k] for k in row_line if k > r), default=len(lines))
      between = {
        s.line
        for (row, _), found in candidates.items()
        if row == r
        for s in found
        if above < s.line < below
      }
      cells = [cell for cell in candidates if cell[0] == r]
      shared = [
        line
        for line in between
        if all(any(s.line == line for s in candidates[cell]) for cell in cells)
      ]
      if len(shared) == 1:
        row_line[r] = shared[0]
        progressed = True
    if not (progressed and place_on_lines()):
      break

  for cell, found in candidates.items():
    if cell in placed:
      out.boxes[cell] = _round(placed[cell].box)
    else:
      out.unplaced[cell] = f"printed {len(found)} times and its row was not found"
  return out


def fragment(page: int, box: Box | None = None) -> str:
  """The part of a source link that names a place in a PDF."""
  out = f"page={page}"
  if box is not None:
    out += "&box=" + ",".join(f"{v:g}" for v in box)
  return out


def parse_fragment(source: str) -> tuple[int | None, Box | None]:
  """The page and box a source link names, where it names them."""
  _, _, tail = source.partition("#")
  page = re.search(r"(?:^|&)page=(\d+)", tail)
  box = re.search(r"(?:^|&)box=([\d.,eE+-]+)", tail)
  parts = [float(p) for p in box.group(1).split(",")] if box else []
  return (
    int(page.group(1)) if page else None,
    (parts[0], parts[1], parts[2], parts[3]) if len(parts) == 4 else None,
  )


def render(
  pdf: str | Path,
  page: int,
  boxes: list[Box],
  out: str | Path,
  *,
  scale: float = 2.0,
  colour: tuple[int, int, int] = (214, 40, 40),
) -> Path:
  """Write ``page`` of ``pdf`` as a PNG with each box drawn on it."""
  pdfium = _pdfium()
  try:
    from PIL import ImageDraw
  except ImportError as exc:  # pragma: no cover
    raise LocateError("Drawing a page needs Pillow: install xbrlkit[pdf].") from exc
  document = pdfium.PdfDocument(str(pdf))
  try:
    image = document[page - 1].render(scale=scale).to_pil().convert("RGB")
  finally:
    document.close()
  draw = ImageDraw.Draw(image)
  width, height = image.size
  pad = max(2, round(scale * 1.5))
  for x0, y0, x1, y1 in boxes:
    draw.rectangle(
      (x0 * width - pad, y0 * height - pad, x1 * width + pad, y1 * height + pad),
      outline=colour,
      width=max(2, round(scale)),
    )
  path = Path(out)
  image.save(path)
  return path
