"""Load a SEC XBRL filing with Arelle into a ``ModelXbrl``, with a cache that
survives a corpus.

Arelle resolves a filing's DTS by fetching every schema and linkbase it
imports: the XBRL core from xbrl.org, the W3C schemas from w3.org, ``dei``,
``srt``, ``ecd``, country and currency from xbrl.sec.gov, the us-gaap year
from xbrl.fasb.org. A 10-K resolves to a few hundred files, and the two
smallest hosts (xbrl.org and w3.org) throttle a cold cache within a few dozen
filings. So the load here is cache-first, with the pieces that keep a corpus
run alive:

- a persistent cache directory in Arelle's own layout, so a seeded bundle
  (:mod:`xbrlkit.parse.cache`) is found by Arelle itself;
- ``https`` for hosts that redirect ``http``, one cache entry per file;
- no re-validation of a cached file (Arelle's weekly recheck, with check
  times that do not survive the process, is one conditional request per DTS
  file per process — the throttle generator on a warm cache);
- request spacing per host on every fetch, and on HTTP 429 / 503 a bounded
  wait for ``Retry-After`` and a retry, in place of Arelle's own tight loop;
- an offline mode that never touches the network;
- and a loud failure when a schema still cannot be resolved:
  :class:`DtsResolutionError` names the URLs, because a filing parsed against
  a partial DTS silently loses every concept the missing schema declared. A
  filing's own schema that a taxonomy package's catalog rewrites to a path
  missing from the package fails the same way, as :class:`PackageRewriteError`.

Usage::

    mx = load_model(source)          # cache under ~/.cache/xbrlkit/arelle
    model = to_xbrl_model(mx, filing)
    close(mx.modelManager.cntlr)

A host that builds its own Arelle controller (its own cache policy, its own
timeouts) still needs the SEC inline-XBRL transforms this package vendors;
:func:`register_sec_transforms` wires them into Arelle on their behalf.
"""

from __future__ import annotations

import email.utils
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from arelle import Cntlr, PluginManager

from xbrlkit.config import CONFIG, Config
from xbrlkit.edgar.rate_limit import RateLimiter

if TYPE_CHECKING:
  from arelle.ModelXbrl import ModelXbrl

logger = logging.getLogger(__name__)

# SEC inline-XBRL transformation registry. Formatted numeric/date facts in
# modern 10-K/10-Q filings reference transforms in this namespace.
SEC_IXT_NAMESPACE = "http://www.sec.gov/inlineXBRL/transformation/2015-08-31"

# The vendored EDGAR plugin tree — its ``transform`` module carries the SEC ixt
# registry (name↔code tables) that standalone arelle-release lacks.
_VENDOR_PLUGINS = Path(__file__).resolve().parents[1] / "_vendor" / "arelle_plugins"

# Hosts a DTS resolves against. Every fetch is spaced per host; these are the
# ones a cold corpus run has been throttled by, and the ones whose ``http``
# URLs are fetched as ``https`` so a file has one cache entry.
SCHEMA_HOSTS: tuple[str, ...] = (
  "www.w3.org",
  "www.xbrl.org",
  "xbrl.org",
  "xbrl.sec.gov",
  "xbrl.fasb.org",
  "xbrl.ifrs.org",
)

# Hosts that no longer serve the taxonomy filings still cite. Every Danish ESEF
# report references the Danish Business Authority's taxonomy beside its own,
# and that host answers 404; a document there is gone, not a failed fetch.
GONE_TAXONOMY_HOSTS: tuple[str, ...] = ("archprod.service.eogs.dk",)

SCHEMA_REF_TAG = "{http://www.xbrl.org/2003/linkbase}schemaRef"
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"

# Fetch policy. ``FETCH_PER_SEC`` is per host and per process; a corpus run
# across worker processes multiplies it, which is still well under what the
# taxonomy hosts serve without complaint when the cache is warm.
FETCH_PER_SEC = 2.0
RETRY_STATUSES = (429, 503)
MAX_RETRIES = 3
MAX_RETRY_AFTER = 60.0
DEFAULT_RETRY_AFTER = 5.0


class DtsResolutionError(RuntimeError):
  """A filing loaded, but part of its DTS could not be resolved.

  ``unresolved`` lists the schema and linkbase URLs Arelle failed to obtain —
  throttled, offline with a cold cache, or simply gone. The model Arelle
  returned would be missing every concept those documents declare, so the
  load refuses it rather than hand back a filing that parses with holes.
  """

  def __init__(self, source: str, unresolved: list[str]) -> None:
    self.source = source
    self.unresolved = unresolved
    shown = ", ".join(unresolved[:5])
    more = f" (+{len(unresolved) - 5} more)" if len(unresolved) > 5 else ""
    super().__init__(
      f"{len(unresolved)} DTS document(s) could not be resolved while loading "
      f"{source}: {shown}{more}"
    )


class PackageRewriteError(DtsResolutionError):
  """The filing's own schema is rewritten by a taxonomy package's catalog to a
  path that is not in the package.

  A catalog prefix shorter than the folder of the ``schemaRef`` keeps the rest
  of the URL, so the rewrite lands where nothing is. Arelle loads the filing
  without a taxonomy and every fact undefined. ``url`` is the ``schemaRef``
  and ``path`` the rewritten location that does not exist.
  """

  def __init__(self, source: str, url: str, path: str) -> None:
    super().__init__(source, [url])
    self.url = url
    self.path = path
    self.args = (
      f"the schema {url} of {source} is rewritten by a taxonomy package's "
      f"catalog to {path}, which does not exist; check the catalog's "
      "rewrite prefix against the package's folders",
    )


@dataclass
class LoadState:
  """What one controller's cache layer saw: the URLs it could not resolve,
  the URLs a package catalog rewrote to a path that is not there, and how many
  times it backed off. Attached to the controller as ``_xbrlkit_load_state``."""

  unresolved: list[str] = field(default_factory=list)
  missing_rewrites: dict[str, str] = field(default_factory=dict)
  backoffs: int = 0
  # Folders this load made and :func:`close` removes: a repaired copy of a
  # package Arelle would not register as filed.
  temp_dirs: list[Path] = field(default_factory=list)

  def note_unresolved(self, url: str) -> None:
    if url not in self.unresolved:
      self.unresolved.append(url)

  def note_missing_rewrite(self, url: str, path: str) -> None:
    self.missing_rewrites.setdefault(url, path)


_limiters: dict[str, RateLimiter] = {}


def _limiter(host: str) -> RateLimiter:
  """One request spacer per host, shared by every controller in the process."""
  limiter = _limiters.get(host)
  if limiter is None:
    limiter = _limiters[host] = RateLimiter(FETCH_PER_SEC)
  return limiter


def load_model(
  source: str | Path,
  cache_dir: Path | None = None,
  *,
  offline: bool | None = None,
  timeout: int | None = None,
  packages: Sequence[str | Path] = (),
  config: Config = CONFIG,
) -> ModelXbrl:
  """Load an XBRL (inline or classic) document and return its ``ModelXbrl``.

  ``source`` may be a local path or an ``http(s)://`` URL. The DTS is served
  from ``cache_dir`` (default :attr:`Config.arelle_cache_dir`) and fetched on
  a miss unless ``offline`` (default :attr:`Config.arelle_offline`), each fetch
  bounded by ``timeout`` seconds (default :attr:`Config.arelle_timeout`).

  ``packages`` are XBRL taxonomy packages to register before loading. A
  filing outside EDGAR usually ships as one: the report references the filer's
  extension taxonomy at *their own domain*, which does not resolve over HTTP,
  and the package's ``META-INF/catalog.xml`` remaps that URL to the copy
  travelling beside it. Without registering it, every ESEF filing fails DTS
  resolution on a URL that was never meant to be fetched.

  Raises :class:`DtsResolutionError` if any DTS document could not be
  resolved, :class:`PackageRewriteError` (a ``DtsResolutionError``) if a
  ``schemaRef`` of the filing is rewritten by a package's catalog to a path
  that is not there, and ``RuntimeError`` if Arelle produced no document at
  all. A
  document on one of :data:`GONE_TAXONOMY_HOSTS` is the exception: the model
  comes back without the concepts it declares, and the URL stays on
  ``load_state(cntlr).unresolved`` for the caller to report.

  The controller stays open — its C-extension model is live and the caller
  owns it. Pass ``mx.modelManager.cntlr`` to :func:`close` when done.
  """
  cntlr = _build_controller(
    cache_dir,
    offline=config.arelle_offline if offline is None else offline,
    timeout=config.arelle_timeout if timeout is None else timeout,
    config=config,
  )
  _register_packages(cntlr, packages)
  mx = cntlr.modelManager.load(str(source))
  if mx is None or getattr(mx, "modelDocument", None) is None:
    close(cntlr)
    raise RuntimeError(f"Arelle failed to load an XBRL document from: {source}")
  state = load_state(cntlr)
  for url in _schema_ref_urls(mx):
    if url in state.missing_rewrites:
      path = state.missing_rewrites[url]
      close(cntlr)
      raise PackageRewriteError(str(source), url, path)
  if any(not _is_gone(url) for url in state.unresolved):
    unresolved = list(state.unresolved)
    close(cntlr)
    raise DtsResolutionError(str(source), unresolved)
  if state.unresolved:
    logger.warning(
      "loaded %s without %d taxonomy document(s) on a host that has gone: %s",
      source,
      len(state.unresolved),
      ", ".join(state.unresolved),
    )
  return mx


def _schema_ref_urls(mx: Any) -> list[str]:
  """The addresses of the ``schemaRef`` elements of the loaded instance (of
  each document of an inline set), as Arelle resolves them."""
  entry = mx.modelDocument
  webcache = mx.modelManager.cntlr.webCache
  urls: list[str] = []
  for doc in (entry, *getattr(entry, "referencesDocument", ())):
    root = getattr(doc, "xmlRootElement", None)
    if root is None:
      continue
    for ref in root.iter(SCHEMA_REF_TAG):
      href = ref.get(XLINK_HREF)
      if href:
        url = webcache.normalizeUrl(href, doc.baseForElement(ref))
        if isinstance(url, str) and url not in urls:
          urls.append(url)
  return urls


def _is_gone(url: str) -> bool:
  """Whether ``url`` is on a host known to no longer serve its taxonomy."""
  return (urlparse(url).hostname or "") in GONE_TAXONOMY_HOSTS


def _register_packages(cntlr: Any, packages: Sequence[str | Path]) -> None:
  """Register taxonomy packages so their catalogs remap the URLs they own.

  Arelle keeps what it has registered for the life of the process, so it is
  cleared first: a load resolves through its own packages and no earlier
  load's.
  """
  from arelle import PackageManager

  PackageManager.reset()
  if not packages:
    return
  PackageManager.init(cntlr, loadPackagesConfig=False)
  added = False
  for package in packages:
    if _add_package(cntlr, package):
      added = True
      continue
    # Arelle refuses a package over any error in its manifest, and on some
    # versions raises on one. Either way the catalog was never applied.
    repaired = _repaired_package(Path(package), load_state(cntlr))
    if repaired is not None and _add_package(cntlr, repaired):
      added = True
      logger.warning(
        "%s was refused as a taxonomy package; registered from a copy with "
        "a minimal manifest, so its catalog applies",
        package,
      )
    else:
      logger.warning("not a taxonomy package: %s", package)
  if added:
    PackageManager.rebuildRemappings(cntlr)


def _add_package(cntlr: Any, package: str | Path) -> bool:
  """Register one package; a malformed one must not sink the load."""
  from arelle import PackageManager

  try:
    return bool(PackageManager.addPackage(cntlr, str(package)))
  except Exception as exc:
    logger.warning("could not register taxonomy package %s: %s", package, exc)
    return False


# Where the Taxonomy Packages specification puts the manifest: in META-INF
# under the archive's one top-level folder, with exactly this name.
_MANIFEST_RE = re.compile(r"[^/]+/META-INF/taxonomyPackage\.xml")
_MINIMAL_MANIFEST = (
  '<?xml version="1.0" encoding="UTF-8"?>\n'
  '<tp:taxonomyPackage xmlns:tp="http://xbrl.org/2016/taxonomy-package" '
  'xml:lang="en">\n'
  "  <tp:identifier>{identifier}</tp:identifier>\n"
  "  <tp:name>{name}</tp:name>\n"
  "</tp:taxonomyPackage>\n"
)


def _repaired_package(package: Path, state: LoadState) -> Path | None:
  """A copy of a package archive whose manifest is the least a taxonomy
  package needs, or ``None`` when ``package`` is not an archive with one.

  Arelle validates ``META-INF/taxonomyPackage.xml`` against the package schema
  and refuses the whole package on any error in it, the catalog included. The
  errors seen are in what describes the publisher (a country that is not a
  two-letter code, or is empty) and have no bearing on where the filer's
  schema is. Without the catalog that schema is looked for on the filer's own
  website, and the filing does not load. The copy keeps every file of the
  package as it is and replaces only the manifest.

  Never raises: an archive that cannot be copied is ``None`` too, and leaves
  no folder behind.
  """
  import copy
  import hashlib
  from xml.sax.saxutils import escape
  from zipfile import ZIP_DEFLATED, ZipFile

  if not package.is_file():
    return None
  folder: Path | None = None
  try:
    with ZipFile(package) as source:
      members = source.infolist()
      manifests = [
        m.filename
        for m in members
        if _MANIFEST_RE.fullmatch(m.filename.replace("\\", "/"))
      ]
      if len(manifests) != 1:
        return None
      root = manifests[0].replace("\\", "/").split("/", 1)[0]
      # Two refused packages in one load can share a folder name; their paths
      # differ, so their identifiers do.
      where = hashlib.sha256(str(package.resolve()).encode()).hexdigest()[:12]
      manifest = _MINIMAL_MANIFEST.format(
        identifier=escape(f"urn:xbrlkit:repaired-package:{root}:{where}"),
        name=escape(root),
      )
      folder = Path(tempfile.mkdtemp(prefix="xbrlkit-package-"))
      repaired = folder / package.name
      with ZipFile(repaired, "w", ZIP_DEFLATED) as target:
        for member in members:
          if member.filename == manifests[0]:
            target.writestr(member.filename, manifest)
            continue
          # Writing changes the entry it is given, so the copy gets its own.
          entry = copy.copy(member)
          if member.is_dir():
            target.writestr(entry, b"")
            continue
          # One member at a time and never whole in memory: a report package
          # can carry large images.
          with source.open(member) as filed, target.open(entry, "w") as copied:
            shutil.copyfileobj(filed, copied)
  except Exception as exc:
    # The package is already refused, and an archive that cannot be copied (a
    # corrupt or encrypted member, a compression Python does not read) leaves
    # it that way. It must not sink the load.
    logger.debug("could not repair %s: %s", package, exc)
    if folder is not None:
      shutil.rmtree(folder, ignore_errors=True)
    return None
  state.temp_dirs.append(folder)
  return repaired


def load_state(cntlr: Any) -> LoadState:
  """The :class:`LoadState` of a controller built by :func:`_build_controller`
  (or a fresh one for a controller that was not)."""
  state = getattr(cntlr, "_xbrlkit_load_state", None)
  if state is None:
    state = cntlr._xbrlkit_load_state = LoadState()
  return state


def close(cntlr: Any) -> None:
  """Close an Arelle controller, releasing its model and file handles."""
  if cntlr is None:
    return
  try:
    cntlr.close()
  except Exception:
    pass
  state = getattr(cntlr, "_xbrlkit_load_state", None)
  for folder in getattr(state, "temp_dirs", None) or []:
    shutil.rmtree(folder, ignore_errors=True)


def _build_controller(
  cache_dir: Path | None,
  *,
  offline: bool = False,
  timeout: int = 30,
  config: Config = CONFIG,
) -> Any:
  """Construct a headless Arelle controller wired for inline SEC XBRL, with
  the cache layer of this module on its WebCache."""
  resolved = Path(cache_dir) if cache_dir is not None else config.arelle_cache_dir
  resolved.mkdir(parents=True, exist_ok=True)

  cntlr = Cntlr.Cntlr(
    hasGui=False,
    logFileName="logToBuffer",
    logFileMode="w",
    uiLang=None,
    disable_persistent_config=True,
  )

  _enable_inline_xbrl(cntlr)
  configure_webcache(cntlr, resolved, offline=offline, timeout=timeout)
  return cntlr


def _enable_inline_xbrl(cntlr: Any) -> None:
  """Load the inline-XBRL document-set plugin and SEC ixt transforms.

  Without ``inlineXbrlDocumentSet`` Arelle treats an inline 10-K as plain HTML
  and every fact silently drops, so this wiring is load-bearing for modern
  filings.
  """
  PluginManager.init(cntlr, loadPluginConfig=False)
  try:
    PluginManager.addPluginModule("inlineXbrlDocumentSet")
  except Exception:
    pass
  register_sec_transforms()
  try:
    PluginManager.reset()
  except Exception:
    pass


def register_sec_transforms() -> None:
  """Register the SEC inline-XBRL transformation functions with Arelle.

  The SEC ``2015-08-31`` transforms (``stateprovnameen``, ``edgarprovcountryen``,
  ``numwordsen``, …) are **not** in standalone ``arelle-release`` — they live in
  the EDGAR plugin's ``transform`` module, which this package vendors at
  ``_vendor/arelle_plugins/EDGAR/transform`` (just the transform registry, not the
  matplotlib-backed renderer). Without them, SEC-formatted cover-page/DEI facts
  (state/country codes, some dates/booleans/word-numbers) parse to
  ``(ixTransformValueError)``.

  The plugin publishes its transforms through a ``ModelManager.LoadCustomTransforms``
  mount point that Arelle doesn't invoke in a headless load, so they are registered
  directly into the namespace map Arelle resolves against
  (``FunctionIxt.ixtNamespaceFunctions[ns][localName]``, FunctionIxt.py:34).

  :func:`load_model` calls this itself. It is public for hosts that build their
  own Arelle controller and load through it — the RoboSystems SEC adapter's
  client, for one — so they register the same registry rather than carrying a
  copy of the EDGAR plugin. Process-wide and idempotent: the registration lives
  on Arelle's module, not on a controller, and calling it again is a no-op.
  Safe to call before any controller exists.
  """
  try:
    from arelle import FunctionIxt
  except Exception:
    return
  if str(_VENDOR_PLUGINS) not in sys.path:
    sys.path.insert(0, str(_VENDOR_PLUGINS))
  try:
    from EDGAR.transform import loadSECtransforms  # type: ignore[import-not-found]

    custom: dict[Any, Any] = {}
    loadSECtransforms(custom)
    FunctionIxt.ixtNamespaceFunctions[SEC_IXT_NAMESPACE] = {
      qn.localName: fn for qn, fn in custom.items()
    }
  except Exception:
    pass


# ---- the cache layer ----------------------------------------------------------


def configure_webcache(
  cntlr: Any, cache_dir: Path, *, offline: bool = False, timeout: int = 30
) -> LoadState:
  """Put this module's cache policy on a controller's WebCache.

  Public for hosts with their own controller: after this call the controller
  serves the DTS from ``cache_dir`` (Arelle's layout), fetches on a miss with
  per-host spacing and ``Retry-After`` backoff unless ``offline``, and records
  every document it could not resolve on the returned :class:`LoadState` —
  which :func:`load_state` reads back and :func:`load_model` turns into a
  :class:`DtsResolutionError`.
  """
  webcache = getattr(cntlr, "webCache", None)
  state = load_state(cntlr)
  if webcache is None:
    return state
  webcache.cacheDir = str(cache_dir)
  webcache.workOffline = offline
  webcache.httpsRedirect = True
  webcache.timeout = timeout
  # A cached DTS file never goes stale: taxonomy URLs are versioned, and a
  # new year is a new URL. Arelle's default is to re-validate every cached
  # file older than a week with a conditional request — and since the check
  # times are not persisted between processes, that is one request per file
  # per process, hundreds per filing, on a warm cache. That recheck, not the
  # first fetch, is what throttles a corpus run.
  try:
    webcache.recheck = "never"
  except Exception:
    webcache.maxAgeSeconds = float("inf")
  _wrap_normalize_url(webcache)
  _wrap_download(webcache, state)
  _wrap_getfilename(webcache, state)
  _wrap_opener(webcache, state)
  _wrap_package_map(cntlr, state)
  return state


def _wrap_normalize_url(webcache: Any) -> None:
  """Fetch the schema hosts over ``https`` even when the DTS says ``http``:
  one round trip fewer per file, and one cache entry instead of two."""
  original = webcache.normalizeUrl

  def normalize(url: str | None, base: str | None = None) -> str:
    normalized = original(url, base)
    if isinstance(normalized, str) and normalized.startswith("http://"):
      host = urlparse(normalized).hostname or ""
      if host in SCHEMA_HOSTS:
        return "https://" + normalized[len("http://") :]
    return normalized

  webcache.normalizeUrl = normalize


def _wrap_download(webcache: Any, state: LoadState) -> None:
  """One attempt per Arelle download call — the retries live in the opener,
  where the response headers are — and a record of every URL that failed."""
  original = getattr(webcache, "_downloadFile", None)
  if original is None:
    return

  def download(
    url: str,
    filepath: str,
    retrievingDueToRecheckInterval: bool = False,  # noqa: N803 - Arelle's name
    retryCount: int = 5,  # noqa: N803 - Arelle's name
  ) -> bool:
    ok = original(url, filepath, retrievingDueToRecheckInterval, retryCount=1)
    if not ok:
      state.note_unresolved(url)
    return bool(ok)

  webcache._downloadFile = download


def _wrap_getfilename(webcache: Any, state: LoadState) -> None:
  """Offline, Arelle answers a miss with the path the file *would* have and
  lets the loader fail on it; record the miss so the load can refuse."""
  original = webcache.getfilename

  def getfilename(url: str | None, base: str | None = None, **kwargs: Any) -> Any:
    result = original(url, base, **kwargs)
    if (
      webcache.workOffline
      and not kwargs.get("filenameOnly")
      and isinstance(url, str)
      and url.startswith(("http://", "https://"))
      and isinstance(result, str)
      and not os.path.exists(result)
    ):
      state.note_unresolved(url)
    return result

  webcache.getfilename = getfilename


def _wrap_package_map(cntlr: Any, state: LoadState) -> None:
  """Where Arelle rewrites a URL through a package catalog, check that the
  path it lands on exists, and record the URL when it does not. Arelle goes on
  to a file-not-found model error that nothing here would otherwise see."""
  registry = getattr(cntlr, "packages", None)
  original = getattr(registry, "map", None)
  if original is None:
    return
  checked: set[str] = set()

  def package_map(url: str | None) -> str | None:
    mapped = original(url)
    if (
      isinstance(url, str)
      and isinstance(mapped, str)
      and mapped != url
      and not mapped.startswith(("http://", "https://"))
      and url not in checked
    ):
      checked.add(url)
      if not _path_exists(cntlr, mapped):
        state.note_missing_rewrite(url, mapped)
    return mapped

  registry.map = package_map


def _path_exists(cntlr: Any, path: str) -> bool:
  """Whether ``path`` exists, as a file or as a member of an archive. An
  answer that cannot be got counts as present: nothing is refused on a guess."""
  from arelle.FileSource import openFileSource

  try:
    source = openFileSource(path, cntlr)
  except Exception:
    return True
  try:
    return bool(source.exists(path))
  except Exception:
    return True
  finally:
    source.close()


def _wrap_opener(webcache: Any, state: LoadState) -> None:
  """Space requests per host; on 429 / 503 wait for ``Retry-After`` (bounded)
  and retry a few times, then let the error through so the download is
  recorded as unresolved."""
  opener = getattr(webcache, "opener", None)
  original_open = getattr(opener, "open", None)
  if original_open is None:
    return

  def open_with_backoff(fullurl: Any, data: Any = None, timeout: Any = None) -> Any:
    url = fullurl if isinstance(fullurl, str) else getattr(fullurl, "full_url", "")
    host = urlparse(url).hostname if "://" in url else None
    attempt = 0
    while True:
      if host:
        _limiter(host).wait()
      try:
        return original_open(fullurl, data, timeout)
      except urllib.error.HTTPError as error:
        if error.code not in RETRY_STATUSES or attempt >= MAX_RETRIES:
          raise
        delay = retry_after_seconds(error.headers, attempt)
        state.backoffs += 1
        logger.warning(
          "HTTP %s from %s; waiting %.0fs (retry %d/%d)",
          error.code,
          host or url,
          delay,
          attempt + 1,
          MAX_RETRIES,
        )
        time.sleep(delay)
        attempt += 1

  opener.open = open_with_backoff


def retry_after_seconds(headers: Any, attempt: int) -> float:
  """The wait a 429 / 503 asks for: ``Retry-After`` as seconds or an HTTP
  date, else a doubling default; never more than ``MAX_RETRY_AFTER``."""
  value = None
  if headers is not None:
    try:
      value = headers.get("Retry-After")
    except Exception:
      value = None
  delay: float | None = None
  if value:
    text = str(value).strip()
    if text.isdigit():
      delay = float(text)
    else:
      parsed = email.utils.parsedate_to_datetime(text) if text else None
      if parsed is not None:
        delay = max(0.0, parsed.timestamp() - time.time())
  if delay is None:
    delay = DEFAULT_RETRY_AFTER * (2**attempt)
  return min(delay, MAX_RETRY_AFTER)


__all__ = (
  "DtsResolutionError",
  "LoadState",
  "PackageRewriteError",
  "SCHEMA_HOSTS",
  "SEC_IXT_NAMESPACE",
  "close",
  "configure_webcache",
  "load_model",
  "load_state",
  "register_sec_transforms",
  "retry_after_seconds",
)
