"""The cache of registered taxonomies: add a downloaded archive, or fetch it.

Layout, under :attr:`Config.cache_dir` (so it follows
``XBRL_HOLON_CACHE_DIR``)::

    taxonomies/nse/<archive sha256>/<taxonomy key>/<the taxonomy's files>

An archive comes in two ways, and both end at the same SHA-256 check:
:func:`add` takes a zip the user downloaded (``xbrlkit cache taxonomy add``),
and :func:`fetch` downloads the pinned URL, only when the user has turned
fetching on. The bytes are written to a temporary name beside the target,
checked, unzipped there, and renamed into place, so a taxonomy folder that
exists is a complete one.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import tempfile
import urllib.request
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING
from zipfile import BadZipFile, ZipFile

from xbrlkit.config import CONFIG, DEFAULT_USER_AGENT, Config
from xbrlkit.parse import nse_registry
from xbrlkit.parse.nse_registry import Archive, Taxonomy

if TYPE_CHECKING:
  from collections.abc import Iterator

ADD_COMMAND = "xbrlkit cache taxonomy add"
_CHUNK = 1 << 20


class TaxonomyError(RuntimeError):
  """A registered taxonomy could not be chosen, obtained or loaded. The message
  says what to do about it."""


@dataclass
class AddReport:
  """What :func:`add` or :func:`fetch` put in the cache."""

  archive: Archive
  directory: Path
  added: list[Taxonomy]
  present: list[Taxonomy]


def registered(taxonomies: Sequence[Taxonomy] | None = None) -> Sequence[Taxonomy]:
  """``taxonomies``, or the registry's, read at call time."""
  return nse_registry.TAXONOMIES if taxonomies is None else taxonomies


def cache_root(config: Config = CONFIG) -> Path:
  return config.cache_dir / "taxonomies" / "nse"


def taxonomy_dir(taxonomy: Taxonomy, config: Config = CONFIG) -> Path:
  return cache_root(config) / taxonomy.archive.sha256 / taxonomy.key


def is_cached(taxonomy: Taxonomy, config: Config = CONFIG) -> bool:
  return (taxonomy_dir(taxonomy, config) / taxonomy.entry).is_file()


def add(
  source: str | Path,
  config: Config = CONFIG,
  taxonomies: Sequence[Taxonomy] | None = None,
) -> AddReport:
  """Put a downloaded archive in the cache, matched to the registry by its
  SHA-256. Raises :class:`TaxonomyError` for any other file."""
  source = Path(source)
  if not source.is_file():
    raise TaxonomyError(f"No file at {source}.")
  with _incoming(config) as incoming:
    copy = incoming / "archive.zip"
    with source.open("rb") as handle:
      digest = _save(handle, copy)
    known = registered(taxonomies)
    matched = [t for t in known if t.archive.sha256 == digest]
    if not matched:
      raise TaxonomyError(_mismatch_message(source.name, digest, known))
    return _install(copy, matched, incoming, config)


def fetch(
  archive: Archive,
  config: Config = CONFIG,
  taxonomies: Sequence[Taxonomy] | None = None,
) -> AddReport:
  """Download an archive from its pinned URL and cache it, with the same hash
  check as :func:`add`. The caller decides whether fetching is allowed."""
  wanted = [t for t in registered(taxonomies) if t.archive == archive]
  with _incoming(config) as incoming:
    copy = incoming / "archive.zip"
    # Never ``config.headers``: that is the identity a user declared for the SEC.
    request = urllib.request.Request(
      archive.url, headers={"User-Agent": DEFAULT_USER_AGENT}
    )
    try:
      with urllib.request.urlopen(request, timeout=config.request_timeout) as response:
        digest = _save(response, copy)
    except (OSError, ValueError, HTTPException) as exc:
      raise TaxonomyError(
        f"Fetching {archive.url} failed ({type(exc).__name__}: {exc}). Download it "
        f"in a browser from {archive.page} and run: {ADD_COMMAND} <zip>"
      ) from exc
    if digest != archive.sha256:
      raise TaxonomyError(_mismatch_message(archive.url, digest, wanted))
    return _install(copy, wanted, incoming, config)


def _mismatch_message(name: str, digest: str, taxonomies: Sequence[Taxonomy]) -> str:
  archives = dict.fromkeys(t.archive for t in taxonomies)
  pinned = "; ".join(
    f'NSE "{a.name}", SHA-256 {a.sha256}, from {a.url} (listed on {a.page})'
    for a in archives
  )
  return (
    f"Refused: {name} has SHA-256 {digest}, which is not a pinned taxonomy "
    f"archive. Pinned: {pinned}. If that download now gives a different file, the "
    "pinned archive has changed and the registry (xbrlkit/parse/nse_registry.py) "
    "must be updated on purpose; a changed archive is never accepted silently."
  )


@contextmanager
def _incoming(config: Config) -> Iterator[Path]:
  """A temporary directory beside the targets, removed afterwards."""
  root = cache_root(config)
  root.mkdir(parents=True, exist_ok=True)
  incoming = Path(tempfile.mkdtemp(prefix=".incoming-", dir=root))
  try:
    yield incoming
  finally:
    shutil.rmtree(incoming, ignore_errors=True)


def _save(source: IO[bytes], target: Path) -> str:
  """Write a stream to ``target`` and return the SHA-256 of what was written."""
  digest = hashlib.sha256()
  with target.open("xb") as out:
    while chunk := source.read(_CHUNK):
      digest.update(chunk)
      out.write(chunk)
  return digest.hexdigest()


def _install(
  archive_zip: Path, taxonomies: Sequence[Taxonomy], incoming: Path, config: Config
) -> AddReport:
  """Unzip the registered taxonomies of a verified archive and rename each into
  place. One already there is left alone."""
  archive = taxonomies[0].archive
  directory = cache_root(config) / archive.sha256
  report = AddReport(archive=archive, directory=directory, added=[], present=[])
  report.present = [t for t in taxonomies if is_cached(t, config)]
  missing = [t for t in taxonomies if t not in report.present]
  staging = incoming / "unzipped"
  for taxonomy in missing:
    _extract(archive_zip, taxonomy, staging / taxonomy.key)
  directory.mkdir(parents=True, exist_ok=True)
  for taxonomy in missing:
    target = taxonomy_dir(taxonomy, config)
    try:
      (staging / taxonomy.key).rename(target)
    except OSError as exc:
      # Another process may have put it there first.
      if not is_cached(taxonomy, config):
        raise TaxonomyError(f"Could not move a taxonomy to {target}: {exc}") from exc
    report.added.append(taxonomy)
  return report


def _extract(archive_zip: Path, taxonomy: Taxonomy, into: Path) -> None:
  """Unzip one taxonomy's folder from its zip: one inside the archive, or the
  archive itself."""
  prefix = taxonomy.folder.rstrip("/") + "/" if taxonomy.folder else ""
  source = taxonomy.inner_zip or archive_zip.name
  try:
    if taxonomy.inner_zip is None:
      inner_bytes = archive_zip.read_bytes()
    else:
      with ZipFile(archive_zip) as outer:
        inner_bytes = outer.read(taxonomy.inner_zip)
    with ZipFile(io.BytesIO(inner_bytes)) as inner:
      for member in inner.infolist():
        name = member.filename.replace("\\", "/")
        if member.is_dir() or not name.startswith(prefix):
          continue
        target = _guarded(into, name[len(prefix) :])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(inner.read(member))
  except (BadZipFile, KeyError) as exc:
    raise TaxonomyError(f"{source} could not be read from the archive: {exc}") from exc
  if not (into / taxonomy.entry).is_file():
    raise TaxonomyError(f"{source} holds no {prefix}{taxonomy.entry}.")


def _guarded(root: Path, relative: str) -> Path:
  """``root / relative``, refusing a zip member name that would leave ``root``."""
  parts = PurePosixPath(relative).parts
  target = root.joinpath(*parts)
  if (
    not parts
    or PurePosixPath(relative).is_absolute()
    or ".." in parts
    or any(":" in part for part in parts)
    or not target.resolve().is_relative_to(root.resolve())
  ):
    raise TaxonomyError(f"Refused: unsafe path in a taxonomy zip: {relative!r}")
  return target


__all__ = (
  "ADD_COMMAND",
  "AddReport",
  "TaxonomyError",
  "add",
  "cache_root",
  "fetch",
  "is_cached",
  "registered",
  "taxonomy_dir",
)
