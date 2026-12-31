"""Tests for rendering a text block as Markdown (``text/markdown.py``)."""

from __future__ import annotations

from xbrlkit.text.markdown import html_to_markdown


def test_headings_start_where_they_are_asked_to() -> None:
  html = "<h1>Policy</h1><h2>Method</h2><h6>Deep</h6>"
  assert html_to_markdown(html, heading_level=3) == (
    "### Policy\n\n#### Method\n\n###### Deep"
  )


def test_lists_keep_their_numbers_and_their_nesting() -> None:
  html = "<ol><li>Buy<ul><li>beans</li><li>bags</li></ul></li><li>Sell</li></ol>"
  assert html_to_markdown(html) == "1. Buy\n   - beans\n   - bags\n2. Sell"


def test_emphasis_comes_from_tags_and_from_style_and_hugs_its_words() -> None:
  html = (
    "<p>A <b>firm </b>rule, <em>mostly</em>.</p>"
    '<div><span style="font-weight:700">Goodwill</span></div>'
  )
  assert html_to_markdown(html) == "A **firm** rule, *mostly*.\n\n**Goodwill**"


def test_a_table_is_a_table_and_a_break_in_a_cell_parts_its_words() -> None:
  html = (
    "<p>Before</p><table><tr><td>Asset</td><td>Carrying<br/>Amount</td>"
    "<td><div>Useful</div><div>Life</div></td></tr>"
    "<tr><td>Plant</td><td>5</td><td>3</td></tr></table><p>After</p>"
  )
  text = html_to_markdown(html)
  assert (
    "| Asset | Carrying Amount | Useful Life |" in text and "| Plant | 5 | 3 |" in text
  )
  assert text.startswith("Before\n\n|") and text.endswith("|\n\nAfter")


def test_what_markdown_would_read_as_markup_is_escaped() -> None:
  assert html_to_markdown("<p># not a heading</p>") == "\\# not a heading"
  assert html_to_markdown("<p>2024. A year</p>") == "2024\\. A year"
  assert html_to_markdown("<p>a*b_c `d` &lt;e&gt;</p>") == r"a\*b\_c \`d\` \<e>"
  # A data block could otherwise be opened, or closed, from inside a text.
  assert "\n```" not in "\n" + html_to_markdown("<p>```turtle</p>")


def test_text_with_no_markup_keeps_its_paragraphs() -> None:
  assert html_to_markdown("One line\nof two.\n\nAT&T; 1 < 2.") == (
    "One line of two.\n\nAT&T; 1 \\< 2."
  )


def test_scripts_and_styles_are_not_words() -> None:
  assert (
    html_to_markdown("<style>p {}</style><p>Said</p><script>x()</script>") == "Said"
  )
