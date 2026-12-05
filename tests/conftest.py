"""Shared pytest fixtures and helpers for the xbrlkit test suite."""

import os
import sys
from pathlib import Path
from types import ModuleType

import pytest


def ladybug_or_skip() -> ModuleType:
  """``ladybug``; skip the test if it is not installed, or, on Windows, if its
  engine does not load.

  On Windows ``import ladybug`` succeeds even where the compiled extension
  cannot load, so the engine is tried by opening an in-memory database.
  LadybugDB does not bundle OpenSSL, by policy: the extension needs the
  machine's OpenSSL 3 DLLs (LadybugDB/ladybug#1738). On other platforms an
  engine that fails to start raises, and the test fails.

  Set ``XBRLKIT_REQUIRE_LADYBUG`` (``1``, ``true`` or ``yes``) to never skip,
  on every platform: a missing package raises ``ImportError`` and an engine
  that does not load re-raises its error, so the test fails. For a runner
  that is meant to have a working engine; unset, or any other value, keeps
  the skips.
  """
  value = os.environ.get("XBRLKIT_REQUIRE_LADYBUG", "")
  required = value.lower() in ("1", "true", "yes")
  try:
    import ladybug
  except ImportError:
    if required:
      raise
    pytest.skip("ladybug is not installed: pip install 'xbrlkit[lpg]'")
  try:
    ladybug.Database(":memory:").close()
  except (ImportError, OSError, RuntimeError) as exc:
    if required or sys.platform != "win32":
      raise
    pytest.skip(
      "the ladybug engine does not load; on Windows it needs the OpenSSL 3 DLLs "
      "(libssl-3-x64.dll, libcrypto-3-x64.dll), which LadybugDB does not bundle "
      f"(LadybugDB/ladybug#1738). {type(exc).__name__}: {exc}"
    )
  return ladybug


@pytest.fixture
def sample_output_dir(tmp_path: Path) -> Path:
  """Return a temporary directory for tests that write output artifacts."""
  out = tmp_path / "output"
  out.mkdir()
  return out


@pytest.fixture(autouse=True)
def declared_sec_identity(monkeypatch):
  """Give every test a SEC identity of its own.

  The EDGAR and EFTS clients refuse to start without one. Setting a fixed
  test value here keeps the suite hermetic: it neither depends on the
  developer's ``SEC_GOV_USER_AGENT`` nor sends their address anywhere. Tests
  that exercise the absent case delete it themselves.
  """
  monkeypatch.setenv("SEC_GOV_USER_AGENT", "xbrlkit tests tests@example.com")
