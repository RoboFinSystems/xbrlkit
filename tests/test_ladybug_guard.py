"""Tests for ``ladybug_or_skip``, the guard on the tests that need the engine.
The engine and the platform are stubbed, so these run the same everywhere."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from tests.conftest import ladybug_or_skip

LOAD_ERRORS = [ImportError, OSError, RuntimeError]
REQUIRE = "XBRLKIT_REQUIRE_LADYBUG"


def _engine_that_does_not_load(monkeypatch, error: type[Exception]) -> None:
  def database(path):
    raise error("the extension did not load")

  monkeypatch.setitem(sys.modules, "ladybug", SimpleNamespace(Database=database))


@pytest.mark.unit
class TestLadybugOrSkip:
  @pytest.mark.parametrize("platform", ["win32", "linux"])
  def test_an_engine_that_loads_is_returned(self, monkeypatch, platform):
    closed: list[str] = []
    engine = SimpleNamespace(
      Database=lambda path: SimpleNamespace(close=lambda: closed.append(path))
    )
    monkeypatch.delenv(REQUIRE, raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setitem(sys.modules, "ladybug", engine)
    assert ladybug_or_skip() is engine
    assert closed == [":memory:"]

  @pytest.mark.parametrize("error", LOAD_ERRORS)
  def test_on_windows_an_engine_that_does_not_load_skips(self, monkeypatch, error):
    monkeypatch.delenv(REQUIRE, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    _engine_that_does_not_load(monkeypatch, error)
    with pytest.raises(pytest.skip.Exception) as skipped:
      ladybug_or_skip()
    reason = str(skipped.value)
    assert "OpenSSL 3 DLLs" in reason and "LadybugDB/ladybug#1738" in reason
    assert "the extension did not load" in reason

  @pytest.mark.parametrize("error", LOAD_ERRORS)
  def test_on_linux_an_engine_that_does_not_load_raises(self, monkeypatch, error):
    monkeypatch.delenv(REQUIRE, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    _engine_that_does_not_load(monkeypatch, error)
    # A skip is caught too, so that skipping here fails this test.
    with pytest.raises(BaseException) as raised:
      ladybug_or_skip()
    assert raised.type is error

  def test_on_linux_a_missing_package_skips(self, monkeypatch):
    monkeypatch.delenv(REQUIRE, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "ladybug", None)  # makes the import fail
    # The helper's own reason, not pytest's importorskip wording.
    with pytest.raises(pytest.skip.Exception, match="ladybug is not installed"):
      ladybug_or_skip()

  @pytest.mark.parametrize("error", LOAD_ERRORS)
  def test_required_on_windows_an_engine_that_does_not_load_raises(
    self, monkeypatch, error
  ):
    monkeypatch.setenv(REQUIRE, "1")
    monkeypatch.setattr(sys, "platform", "win32")
    _engine_that_does_not_load(monkeypatch, error)
    # A skip is caught too, so that skipping here fails this test.
    with pytest.raises(BaseException) as raised:
      ladybug_or_skip()
    assert raised.type is error

  @pytest.mark.parametrize("platform", ["win32", "linux"])
  def test_required_a_missing_package_raises(self, monkeypatch, platform):
    monkeypatch.setenv(REQUIRE, "1")
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setitem(sys.modules, "ladybug", None)  # makes the import fail
    with pytest.raises(BaseException) as raised:
      ladybug_or_skip()
    assert issubclass(raised.type, ImportError)

  @pytest.mark.parametrize("value", ["0", ""])
  def test_not_required_on_windows_an_engine_that_does_not_load_skips(
    self, monkeypatch, value
  ):
    monkeypatch.setenv(REQUIRE, value)
    monkeypatch.setattr(sys, "platform", "win32")
    _engine_that_does_not_load(monkeypatch, RuntimeError)
    with pytest.raises(pytest.skip.Exception, match="OpenSSL 3 DLLs"):
      ladybug_or_skip()
