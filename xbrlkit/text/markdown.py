"""Render a text block's HTML as Markdown, whole.

A text block is what the report's author wrote: headings, paragraphs, lists
and tables. The other renderings here feed a search index and clean as they
go; this one is for a reader, so it keeps the structure and drops nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser

from .tables import html_tables_to_markdown

_TAGGED = re.compile(r"</?[a-zA-Z][^>]*>")
_BLANK_LINE = re.compile(r"\n[^\S\n]*\n")
_SPACE = re.compile(r"\s+")
# What Markdown would read as markup, wherever it sits in a line.
_MARKUP = re.compile(r"([\\`*_\[\]<])")
# And what it would read as a heading, quote or list at the start of one.
_LEADING = re.compile(r"^(#{1,6}(?=\s|$)|>|[-+](?=\s|$)|\d+(?=[.)]\s)|[-=]{3,}$)")
_BOLD_STYLE = re.compile(r"font-weight\s*:\s*(?:bold|[6-9]00)", re.I)
_ITALIC_STYLE = re.compile(r"font-style\s*:\s*italic", re.I)

_BLOCKS = {
  "p", "div", "section", "article", "blockquote", "table", "thead", "tbody",
  "tr", "dl", "dt", "dd", "pre", "hr", "br",
}  # fmt: skip
_HEADINGS = {f"h{n}": n for n in range(1, 7)}
_VOID = {"br", "hr", "img", "col", "input", "meta", "link", "wbr"}
_HIDDEN = {"script", "style", "ix:header"}


@dataclass
class _Open:
  tag: str
  bold: bool
  italic: bool
  hidden: bool


class _Writer(HTMLParser):
  def __init__(self, heading_level: int) -> None:
    super().__init__()
    self.heading_level = heading_level
    self.blocks: list[tuple[str, bool]] = []  # text, and whether a list item
    self.runs: list[tuple[str, bool, bool]] = []
    self.open: list[_Open] = []
    self.lists: list[int | None] = []  # the next number, None when unordered
    self.marker: str | None = None
    self.heading: int | None = None

  def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
    if tag in _BLOCKS or tag in _HEADINGS or tag in ("ul", "ol", "li"):
      self.flush()
    if tag in ("td", "th"):
      self.runs.append((" ", False, False))
    if tag in _HEADINGS:
      self.heading = _HEADINGS[tag]
    elif tag in ("ul", "ol"):
      self.lists.append(1 if tag == "ol" else None)
    elif tag == "li":
      number = self.lists[-1] if self.lists else None
      self.marker = "- " if number is None else f"{number}. "
      if number is not None:
        self.lists[-1] = number + 1
    if tag in _VOID:
      return
    outer = self.open[-1] if self.open else _Open("", False, False, False)
    style = dict(attrs).get("style") or ""
    self.open.append(
      _Open(
        tag,
        outer.bold or tag in ("b", "strong") or bool(_BOLD_STYLE.search(style)),
        outer.italic or tag in ("i", "em") or bool(_ITALIC_STYLE.search(style)),
        outer.hidden or tag in _HIDDEN,
      )
    )

  def handle_endtag(self, tag: str) -> None:
    if tag in _BLOCKS or tag in _HEADINGS or tag in ("ul", "ol", "li"):
      self.flush()
    if tag in _HEADINGS:
      self.heading = None
    elif tag in ("ul", "ol") and self.lists:
      self.lists.pop()
    elif tag == "li":
      self.marker = None
    for at in range(len(self.open) - 1, -1, -1):
      if self.open[at].tag == tag:
        del self.open[at:]
        break

  def handle_data(self, data: str) -> None:
    state = self.open[-1] if self.open else _Open("", False, False, False)
    if state.hidden:
      return
    # A table arrives already written, a pipe at the start of each line.
    plain: list[str] = []
    table: list[str] = []

    def close_table() -> None:
      if table:
        self.flush()
        self.blocks.append(("\n".join(table), False))
        table.clear()

    for line in data.split("\n"):
      if line.startswith("|") and line.rstrip().endswith("|"):
        if plain:
          self.runs.append(("\n".join(plain), state.bold, state.italic))
          plain.clear()
        table.append(line.strip())
      else:
        if line.strip():
          close_table()
        plain.append(line)
    close_table()
    if plain:
      self.runs.append(("\n".join(plain), state.bold, state.italic))

  def flush(self) -> None:
    text = _inline(self.runs, plain=self.heading is not None)
    self.runs = []
    if not text:
      return
    if self.heading is not None:
      level = min(self.heading_level + self.heading - 1, 6)
      self.blocks.append((f"{'#' * level} {text}", False))
      return
    text = _LEADING.sub(lambda m: _escape_leading(m.group(1)), text)
    # Under a list item, what follows its first line is indented to it.
    indent = "   " * max(len(self.lists) - 1, 0)
    if self.marker is not None:
      self.blocks.append((f"{indent}{self.marker}{text}", True))
      self.marker = None
    elif self.lists:
      self.blocks.append((f"{indent}   {text}", False))
    else:
      self.blocks.append((text, False))


def _escape_leading(mark: str) -> str:
  return f"{mark}\\" if mark.isdigit() else f"\\{mark}"


def _inline(runs: list[tuple[str, bool, bool]], *, plain: bool) -> str:
  """One paragraph from its runs of text, emphasis kept off the spaces."""
  merged: list[tuple[str, bool, bool]] = []
  for text, bold, italic in runs:
    text = _SPACE.sub(" ", text)
    if not text:
      continue
    if not text.strip() and merged:
      # A space belongs to whichever run it follows.
      merged[-1] = (merged[-1][0] + text, *merged[-1][1:])
    elif merged and merged[-1][1:] == (bold, italic):
      merged[-1] = (merged[-1][0] + text, bold, italic)
    else:
      merged.append((text, bold, italic))
  out: list[str] = []
  for text, bold, italic in merged:
    core = _MARKUP.sub(r"\\\1", text.strip())
    if not core:
      out.append(" ")
      continue
    mark = "" if plain else "**" * bold + "*" * italic
    before = " " if text[0] == " " else ""
    after = " " if text[-1] == " " else ""
    out.append(f"{before}{mark}{core}{mark}{after}")
  return _SPACE.sub(" ", "".join(out)).strip()


def html_to_markdown(html: str, *, heading_level: int = 1) -> str:
  """``html`` as Markdown: every word of it, with its headings, lists,
  emphasis and tables. ``heading_level`` is where an ``<h1>`` starts, for text
  set inside a document with headings of its own. Text with no markup keeps
  its paragraphs."""
  if not _TAGGED.search(html):
    html = "".join(f"<p>{part}</p>" for part in _BLANK_LINE.split(html))
  elif "<table" in html.lower():
    html = html_tables_to_markdown(html)
  writer = _Writer(heading_level)
  writer.feed(html)
  writer.close()
  writer.flush()
  out: list[str] = []
  for index, (text, item) in enumerate(writer.blocks):
    if index:
      out.append("\n" if item and writer.blocks[index - 1][1] else "\n\n")
    out.append(text)
  return "".join(out)


__all__ = ["html_to_markdown"]
