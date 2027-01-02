"""A holon is read from its own text: every context it uses is in the file.

Each reader that hands a holon to rdflib is checked against the same file with
a context it does not carry, with a server listening for anything they send.
"""

from __future__ import annotations

import http.server
import json
import threading
from typing import Any

import pytest

from tests.test_holon_databook import _book_model
from xbrlkit.deserialize.holon import HolonError, require_inline_context
from xbrlkit.holon import read_graphs, validate_holon
from xbrlkit.holon.databook import databook_from_holon
from xbrlkit.holon.workbook import workbook_from_holon
from xbrlkit.query import parse_holon, parse_holons
from xbrlkit.serialize import to_holon

_ELSEWHERE = "https://context.invalid/terms"


@pytest.fixture(scope="module")
def holon_text() -> str:
  return to_holon(_book_model())


def _not_carried(holon_text: str, address: str = _ELSEWHERE) -> dict[str, str]:
  """The holon, each way a context can be named without being carried."""
  sample = json.loads(holon_text)
  inline = sample["@context"]

  def with_context(context: Any) -> str:
    return json.dumps({**sample, "@context": context})

  first_graph = sample["@graph"][0]
  node = {**first_graph["@graph"][0], "@context": address}
  nested = {
    **sample,
    "@graph": [
      {**first_graph, "@graph": [node, *first_graph["@graph"][1:]]},
      *sample["@graph"][1:],
    ],
  }
  return {
    "by address": with_context(address),
    "an address beside the inline one": with_context([address, inline]),
    "the inline one, then an address": with_context([inline, address]),
    "on a node inside a graph": json.dumps(nested),
    "imported into the inline one": with_context({**inline, "@import": address}),
    "scoped to one term": with_context(
      {**inline, "scoped": {"@id": "urn:scoped", "@context": address}}
    ),
    "under an escaped key": with_context(inline)
    .replace('"@context"', '"\\u0040context"', 1)
    .replace(json.dumps(inline), json.dumps(address), 1),
  }


_CASES = sorted(
  _not_carried(json.dumps({"@context": {}, "@graph": [{"@graph": [{}]}]}))
)


@pytest.mark.parametrize("case", _CASES)
def test_a_context_the_file_does_not_carry_is_refused(
  case: str, holon_text: str
) -> None:
  with pytest.raises(HolonError, match="context"):
    require_inline_context(_not_carried(holon_text)[case])


def test_a_holon_that_carries_its_context_passes(holon_text: str) -> None:
  inline = json.loads(holon_text)["@context"]
  require_inline_context(holon_text)
  # A list of inline objects, or none at all, is still the file's own text.
  listed = json.dumps({**json.loads(holon_text), "@context": [None, inline, {}]})
  require_inline_context(listed)
  require_inline_context(json.dumps({"@context": None, "@graph": []}))
  with pytest.raises(HolonError, match="not JSON"):
    require_inline_context("not json at all")


class _Counting(http.server.BaseHTTPRequestHandler):
  seen: list[str] = []

  def do_GET(self) -> None:
    type(self).seen.append(self.path)
    body = b'{"@context": {}}'
    self.send_response(200)
    self.send_header("Content-Type", "application/ld+json")
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def log_message(self, format: str, *args: Any) -> None:
    pass


@pytest.fixture
def listener():
  """A server on this machine that records every request it is sent."""
  _Counting.seen = []
  server = http.server.HTTPServer(("127.0.0.1", 0), _Counting)
  thread = threading.Thread(target=server.serve_forever, daemon=True)
  thread.start()
  try:
    yield f"http://127.0.0.1:{server.server_address[1]}/terms", _Counting.seen
  finally:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.mark.parametrize(
  "read",
  [
    read_graphs,
    validate_holon,
    lambda text: databook_from_holon(text, href="acme.holon.jsonld"),
    lambda text: workbook_from_holon(text, href="acme.holon.jsonld"),
    parse_holon,
    lambda text: parse_holons([text]),
  ],
  ids=["read_graphs", "validate", "databook", "workbook", "query", "sparql"],
)
def test_no_reader_asks_anyone_for_a_context(read, holon_text: str, listener) -> None:
  address, seen = listener
  for case, text in _not_carried(holon_text, address).items():
    with pytest.raises(HolonError, match="context"):
      read(text)
    assert seen == [], case
  # The holon as written is still read, and still asks nobody.
  assert read(holon_text)
  assert seen == []
