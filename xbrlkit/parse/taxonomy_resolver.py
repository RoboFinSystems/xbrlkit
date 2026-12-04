"""From a filing to the taxonomy packages :func:`load_model` should register.

An Indian exchange results filing names its schema by a bare file name, which
resolves to a file beside the filing that is not there. Arelle loads such a
filing with every fact undefined and raises nothing. :func:`registry_packages`
reads the filing's ``schemaRef`` (and, for a name several families share, the
namespace the filing declares), picks the one registered taxonomy
(:mod:`xbrlkit.parse.nse_registry`) it names, takes it from the cache
(:mod:`xbrlkit.parse.taxonomy_cache`) and writes a taxonomy package for this one
load::

    with registry_packages(path, config=config) as resolved:
      mx = load_model(path, packages=resolved.packages, config=config)
    resolved.check(mx)

The package is a catalog in a temporary directory; nothing is written beside the
filing. Arelle keeps the entry point's address in the filing's folder and looks
there for everything the entry point reaches by relative path, so the catalog
rewrites each of those paths to the cached file. A miss is silent in Arelle,
which is why :meth:`Resolution.check` counts the taxonomy's concepts afterwards.
A fact left with no concept is silent too. It can mean that the chosen package
does not fit the filing, or that the cached copy has changed, so the check
refuses that as well.
:func:`undefined_facts` finds those facts, for the check and for the session.

The resolver stays out of the way of a setup made by hand: packages the caller
gives, a package the filing sits inside, a schema already beside the filing, an
absolute ``schemaRef``, and any filing that is not one of these results filings
all load as they did before.
"""

from __future__ import annotations

import logging
import os
import posixpath
import re
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZipFile

from xbrlkit.config import CONFIG, Config
from xbrlkit.parse import nse_registry, taxonomy_cache
from xbrlkit.parse.nse_registry import Taxonomy
from xbrlkit.parse.taxonomy_cache import ADD_COMMAND, TaxonomyError

LIST_COMMAND = "xbrlkit cache taxonomy list"

logger = logging.getLogger(__name__)

# Some NSE types schemas import this by bare file name.
BARE_INSTANCE_SCHEMA = "xbrl-instance-2003-12-31.xsd"
INSTANCE_SCHEMA_URL = f"http://www.xbrl.org/2003/{BARE_INSTANCE_SCHEMA}"

_SCHEMA_REF = "{http://www.xbrl.org/2003/linkbase}schemaRef"
_XSD = "{http://www.w3.org/2001/XMLSchema}"
_XSI = "{http://www.w3.org/2001/XMLSchema-instance}"
_HREF = "{http://www.w3.org/1999/xlink}href"
_REFERRING = (f"{_XSD}import", f"{_XSD}include", f"{_XSD}redefine")
# A URL scheme, or a Windows drive letter.
_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass(frozen=True)
class Selection:
  """The taxonomy a filing names, and the ``schemaRef`` values naming it."""

  taxonomy: Taxonomy
  refs: tuple[str, ...]


@dataclass(frozen=True)
class Resolution:
  """What to load a filing with, and what the load has to have found."""

  source: str
  packages: list[str | Path]
  # ``None`` when the resolver added nothing.
  taxonomy: Taxonomy | None = None
  # (namespace, name) of every concept the taxonomy's schemas declare.
  concepts: frozenset[tuple[str, str]] = frozenset()

  def check(self, mx: Any) -> None:
    """Raise :class:`TaxonomyError` unless the loaded model holds every concept
    of the chosen taxonomy and every fact the filing tags has its concept. A
    load the resolver added nothing to is not checked."""
    if self.taxonomy is None:
      return
    loaded = {(q.namespaceURI, q.localName) for q in mx.qnameConcepts}
    missing = self.concepts - loaded
    if missing:
      raise TaxonomyError(
        f"{self.source} did not load against {self.taxonomy.title}: "
        f"{len(self.concepts) - len(missing)} of its {len(self.concepts)} concepts "
        "were found, so facts would be missing their concepts. The load is "
        "refused. If the cached copy has been changed, move its folder away and "
        f"run: {ADD_COMMAND} <zip>"
      )
    undefined = undefined_facts(mx)
    if undefined:
      names = list(dict.fromkeys(tagged_name(f) for f in undefined))
      more = len(names) - 3
      shown = ", ".join(names[:3]) + (f" (+{more} more names)" if more > 0 else "")
      one = len(undefined) == 1
      raise TaxonomyError(
        f"{self.source} loaded against {self.taxonomy.title}, but "
        f"{len(undefined)} {'fact' if one else 'facts'} it tags "
        f"{'has' if one else 'have'} no concept there: {shown}. This can mean "
        "that the chosen package does not fit the filing, or that the cached "
        "copy has changed, so the load is refused. Check the "
        "namespace and the schemaRef the filing declares against the registered "
        f"records ({LIST_COMMAND}). If the cached copy has been changed, move its "
        f"folder away and run: {ADD_COMMAND} <zip>"
      )


def undefined_facts(mx: Any) -> list[Any]:
  """The facts Arelle read with no concept behind them.

  An inline fact without a concept is reported and left out of the model's
  facts, so the inline documents are walked for them; an instance element
  lands in ``undefinedFacts``.
  """
  undefined = list(getattr(mx, "undefinedFacts", ()))
  for html in getattr(mx, "ixdsHtmlElements", ()):
    ix = html.modelDocument.ixNStag
    tags = (ix + "nonNumeric", ix + "nonFraction", ix + "fraction")
    undefined += [f for f in html.iterdescendants(*tags) if f.concept is None]
  return undefined


def tagged_name(fact: Any) -> str:
  """The name a fact was tagged with: an inline fact names its concept, an
  instance element is one."""
  name = fact.get("name")
  if name:
    return name
  qname = getattr(fact, "qname", None)
  if qname is None:
    return "(no name)"
  return f"{qname.prefix}:{qname.localName}" if qname.prefix else qname.localName


@contextmanager
def registry_packages(
  filing: str | Path,
  *,
  packages: Sequence[str | Path] = (),
  config: Config = CONFIG,
  taxonomies: Sequence[Taxonomy] | None = None,
  origin: str | None = None,
) -> Iterator[Resolution]:
  """The packages to load ``filing`` with, for as long as the load takes.

  ``packages`` the caller already has are passed through untouched. Otherwise a
  filing naming a registered taxonomy gets a generated package for it, from the
  cache — or, only with :attr:`Config.taxonomy_fetch` on and not offline, from
  the pinned URL. Raises :class:`TaxonomyError` when the filing names no
  registered taxonomy or more than one, or the taxonomy is not to be had.
  ``origin`` is the URL ``filing`` was fetched from, if it was (see
  :func:`select`).
  """
  source = str(filing)
  selection = None if packages else select(filing, taxonomies, origin=origin)
  if selection is None:
    yield Resolution(source=source, packages=list(packages))
    return
  taxonomy = selection.taxonomy
  _obtain(taxonomy, Path(filing).name, config, taxonomies)
  cached = taxonomy_cache.taxonomy_dir(taxonomy, config).resolve()
  files, bare, concepts = read_taxonomy(cached, taxonomy.entry)
  if not concepts:
    raise TaxonomyError(f"The cached {taxonomy.title} declares no concepts: {cached}")
  rows = _catalog_rows(Path(filing), selection, cached, files, bare)
  with tempfile.TemporaryDirectory(
    prefix="xbrlkit-taxonomy-", ignore_cleanup_errors=True
  ) as work:
    package = _write_package(Path(work), taxonomy, rows)
    logger.info("loading %s with %s", source, taxonomy.title)
    yield Resolution(
      source=Path(filing).name,
      packages=[package],
      taxonomy=taxonomy,
      concepts=concepts,
    )


def select(
  filing: str | Path,
  taxonomies: Sequence[Taxonomy] | None = None,
  *,
  origin: str | None = None,
) -> Selection | None:
  """The registered taxonomy ``filing`` needs, or ``None`` when it is not the
  resolver's to load. Raises :class:`TaxonomyError` for a results filing that
  names no registered taxonomy, or a filing that names more than one.
  ``origin`` is the URL ``filing`` was fetched from, if it was: the refusal's
  advice is then to download the filing, not to put files beside it."""
  path = Path(filing)
  if not path.is_file():
    return None
  # A filing inside a taxonomy package is resolved by that package.
  if any((p / "META-INF" / "taxonomyPackage.xml").is_file() for p in path.parents):
    return None
  known = taxonomy_cache.registered(taxonomies)
  names = {name for t in known for name in t.schema_refs}
  prefixes = [
    nse_registry.RESULTS_NAMESPACE_PREFIX,
    nse_registry.INTEGRATED_NAMESPACE_PREFIX,
  ]
  if not _mentions(path, [*prefixes, *names]):
    return None
  read = _read_filing(path)
  if read is None:
    return None
  refs, declared = read
  results_filing = any(ns.startswith(tuple(prefixes)) for ns in declared)
  relative = [ref for ref in refs if _is_relative(ref)]
  # A schema already beside the filing is a setup made by hand, and it wins.
  if not relative or any((path.parent / ref).exists() for ref in relative):
    return None
  named = [
    t for t in known if any(PurePosixPath(r).name in t.schema_refs for r in relative)
  ]
  # A name several families share selects the one whose namespace the filing
  # declares.
  matched = [t for t in named if t.namespace is None or t.namespace in declared]
  if not named and not results_filing:
    return None
  if len(matched) > 1:
    raise TaxonomyError(
      f"{path.name} names more than one registered taxonomy in its schemaRef "
      f"({', '.join(relative)}) and namespaces: "
      f"{'; '.join(t.title for t in matched)}. A load uses one taxonomy, so none "
      "is chosen."
    )
  if not matched:
    listed = "; ".join(f"{t.title} ({', '.join(t.schema_refs)})" for t in known)
    family = [ns for ns in declared if ns.startswith(prefixes[1])]
    shown = f" and namespace ({', '.join(family)})" if family else ""
    pages = ", ".join(dict.fromkeys(t.archive.page for t in known))
    if origin is None:
      where = "put that taxonomy's files beside the filing."
    else:
      # Files cannot be put beside a URL. The query is left out: on a
      # presigned link it is the credential.
      where = (
        f"download the filing from {origin.split('?', 1)[0]} and load the saved "
        "file from disk, with that taxonomy's files beside it."
      )
    raise TaxonomyError(
      f"{path.name} is a financial results filing whose schemaRef "
      f"({', '.join(relative)}){shown} matches no registered taxonomy. "
      f"Registered: {listed}. A registered taxonomy's zip, listed on "
      f"{pages}, is added with: {ADD_COMMAND} <zip>. To load it with your own "
      f"copy of its taxonomy, {where}"
    )
  [taxonomy] = matched
  chosen = tuple(r for r in relative if PurePosixPath(r).name in taxonomy.schema_refs)
  return Selection(taxonomy=taxonomy, refs=chosen)


def read_taxonomy(
  root: Path, entry: str
) -> tuple[list[str], list[str], frozenset[tuple[str, str]]]:
  """Walk the files ``entry`` reaches by relative path inside ``root``.

  Returns those files, the places a bare ``xbrl-instance`` import looks (both as
  paths relative to ``root``), and the concepts the schemas among them declare.
  """
  files: list[str] = []
  bare: list[str] = []
  concepts: set[tuple[str, str]] = set()
  queue = [entry]
  while queue:
    current = queue.pop(0)
    if current in files:
      continue
    files.append(current)
    try:
      document = ElementTree.parse(root / current).getroot()
    except (OSError, ElementTree.ParseError) as exc:
      raise TaxonomyError(f"Unreadable taxonomy file {root / current}: {exc}") from exc
    if document.tag == f"{_XSD}schema":
      namespace = document.get("targetNamespace", "")
      concepts.update(
        (namespace, name)
        for element in document.findall(f"{_XSD}element")
        if (name := element.get("name"))
      )
    for ref in _references(document):
      target = posixpath.normpath(posixpath.join(posixpath.dirname(current), ref))
      if target == ".." or target.startswith("../"):
        continue
      if (root / target).is_file():
        queue.append(target)
      elif posixpath.basename(target) == BARE_INSTANCE_SCHEMA and target not in bare:
        bare.append(target)
  return files, bare, frozenset(concepts)


def _references(document: ElementTree.Element) -> Iterator[str]:
  """The relative paths one taxonomy document refers to, without fragments."""
  for element in document.iter():
    found: list[str] = []
    if element.tag in _REFERRING:
      found.append(element.get("schemaLocation", ""))
    found.append(element.get(_HREF, ""))
    # Pairs of namespace and location.
    found.extend(element.get(f"{_XSI}schemaLocation", "").split()[1::2])
    for value in found:
      ref = value.split("#", 1)[0].strip()
      if _is_relative(ref):
        yield ref


def _is_relative(ref: str) -> bool:
  return bool(ref) and not ref.startswith(("/", "\\")) and not _SCHEME_RE.match(ref)


def _mentions(path: Path, needles: Sequence[str]) -> bool:
  """Whether the file's bytes hold any of ``needles``: a cheap look before
  parsing, since every local load comes through here."""
  try:
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
      data = data.decode("utf-16").encode("utf-8")
  except (OSError, UnicodeError):
    return False
  return any(needle.encode("utf-8") in data for needle in needles)


def _read_filing(path: Path) -> tuple[list[str], set[str]] | None:
  """The filing's ``schemaRef`` targets, and the namespaces it declares.
  ``None`` for a file that is not well-formed XML."""
  refs: list[str] = []
  declared: set[str] = set()
  try:
    for event, item in ElementTree.iterparse(path, events=("start-ns", "start")):
      if event == "start-ns":
        _, uri = item
        declared.add(uri)
      elif item.tag == _SCHEMA_REF:
        ref = item.get(_HREF, "").split("#", 1)[0].strip()
        if ref:
          refs.append(ref)
  except (OSError, ElementTree.ParseError):
    return None
  return refs, declared


def _obtain(
  taxonomy: Taxonomy,
  filing: str,
  config: Config,
  taxonomies: Sequence[Taxonomy] | None,
) -> None:
  """Make sure the taxonomy is cached, or say how to get it."""
  if taxonomy_cache.is_cached(taxonomy, config):
    return
  needs = f'{filing} needs the taxonomy "{taxonomy.title}"'
  if config.taxonomy_fetch and not config.arelle_offline:
    logger.info("%s; fetching %s", needs, taxonomy.archive.url)
    try:
      taxonomy_cache.fetch(taxonomy.archive, config, taxonomies)
    except TaxonomyError as exc:
      raise TaxonomyError(f"{needs}. {exc}") from exc
    return
  raise TaxonomyError(not_cached_message(taxonomy, filing, config))


def not_cached_message(taxonomy: Taxonomy, filing: str, config: Config) -> str:
  """What a first load says: which taxonomy, where to download it, what to run."""
  archive = taxonomy.archive
  offline = (
    " Fetching is turned on, but this run is offline, so nothing was fetched."
    if config.taxonomy_fetch and config.arelle_offline
    else ""
  )
  return (
    f'{filing} needs the taxonomy "{taxonomy.title}", which is not in the xbrlkit '
    f'cache. Download NSE\'s "{archive.name}" zip from {archive.url} (listed on '
    f"{archive.page}), then run:\n\n  {ADD_COMMAND} <zip>\n\nor, where xbrlkit "
    f"runs through uvx and is not installed:\n\n  uvx {ADD_COMMAND} <zip>\n\nwith "
    "<zip> the path of the downloaded file, and load the filing again. The cache is "
    f"{taxonomy_cache.cache_root(config)}; XBRL_HOLON_CACHE_DIR moves it, and the "
    f"command and the load must see the same value.{offline}"
  )


def _catalog_rows(
  filing: Path,
  selection: Selection,
  cached: Path,
  files: Sequence[str],
  bare: Sequence[str],
) -> dict[str, str]:
  """Plain local paths Arelle will look for, and what each should read instead."""
  # As Arelle forms them: the filing's absolute path (unquoted when it holds a
  # ``%``), then each reference joined to the referring document's folder. A
  # ``file://`` form of the same path does not match.
  base = os.path.abspath(filing)
  if "%" in base:
    base = unquote(base)
  # Arelle reads the entry point as if it were in the filing's folder, so every
  # path is taken from the entry point's own folder in the cache: its siblings
  # land beside the filing, and ``../core/x`` above it.
  home = posixpath.dirname(selection.taxonomy.entry)
  rows: dict[str, str] = {}
  for ref in selection.refs:
    entry = os.path.normpath(os.path.join(os.path.dirname(base), ref))
    rows[entry] = str(cached / selection.taxonomy.entry)
    folder = os.path.dirname(entry)
    for relative in files:
      reached = _from(home, relative)
      rows[os.path.normpath(os.path.join(folder, reached))] = str(cached / relative)
    for relative in bare:
      reached = _from(home, relative)
      rows[os.path.normpath(os.path.join(folder, reached))] = INSTANCE_SCHEMA_URL
  return rows


def _from(home: str, relative: str) -> str:
  """``relative``, a path inside the taxonomy folder, as reached from ``home``,
  a folder in it: ``_from("A", "A/x") == "x"``, ``_from("A", "core/x") ==
  "../core/x"``."""
  start = PurePosixPath(home).parts
  parts = PurePosixPath(relative).parts
  common = 0
  while common < min(len(start), len(parts) - 1) and start[common] == parts[common]:
    common += 1
  return "/".join([".."] * (len(start) - common) + list(parts[common:]))


def _write_package(work: Path, taxonomy: Taxonomy, rows: dict[str, str]) -> Path:
  """A taxonomy package holding only a manifest and the catalog of ``rows``."""
  manifest = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<tp:taxonomyPackage xml:lang="en" '
    'xmlns:tp="http://xbrl.org/2016/taxonomy-package">\n'
    f"  <tp:identifier>urn:xbrlkit:taxonomy-load:{escape(taxonomy.key)}"
    "</tp:identifier>\n"
    f"  <tp:name>{escape(taxonomy.title)}</tp:name>\n"
    "  <tp:description>Generated by xbrlkit for one load</tp:description>\n"
    "  <tp:version>1</tp:version>\n"
    "</tp:taxonomyPackage>\n"
  )
  rewrites = "".join(
    f"  <rewriteURI uriStartString={quoteattr(start)} "
    f"rewritePrefix={quoteattr(target)}/>\n"
    for start, target in rows.items()
  )
  catalog = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<catalog xmlns="urn:oasis:names:tc:entity:xmlns:xml:catalog">\n'
    f"{rewrites}</catalog>\n"
  )
  package = work / "taxonomy-load.zip"
  with ZipFile(package, "w") as archive:
    archive.writestr("taxonomy-load/META-INF/taxonomyPackage.xml", manifest)
    archive.writestr("taxonomy-load/META-INF/catalog.xml", catalog)
  return package


__all__ = (
  "BARE_INSTANCE_SCHEMA",
  "INSTANCE_SCHEMA_URL",
  "Resolution",
  "Selection",
  "TaxonomyError",
  "not_cached_message",
  "read_taxonomy",
  "registry_packages",
  "select",
)
