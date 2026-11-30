"""Tests for ``ladybug_or_skip``, the guard on the tests that need the engine.
The engine is stubbed, so these run whether or not the real one loads."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from tests.conftest import ladybug_or_skip


@pytest.mark.unit
class TestLadybugOrSkip:
  def test_an_engine_that_loads_is_returned(self, monkeypatch):
    closed: list[str] = []
    engine = SimpleNamespace(
      Database=lambda path: SimpleNamespace(close=lambda: closed.append(path))
    )
    monkeypatch.setitem(sys.modules, "ladybug", engine)
    assert ladybug_or_skip() is engine
    assert closed == [":memory:"]

  @pytest.mark.parametrize("error", [ImportError, OSError, RuntimeError])
  def test_an_engine_that_does_not_load_skips(self, monkeypatch, error):
    def database(path):
      raise error("the extension did not load")

    monkeypatch.setitem(sys.modules, "ladybug", SimpleNamespace(Database=database))
    with pytest.raises(pytest.skip.Exception) as skipped:
      ladybug_or_skip()
    reason = str(skipped.value)
    assert "OpenSSL 3 DLLs" in reason and "LadybugDB/ladybug#1738" in reason
    assert "the extension did not load" in reason
