"""The resolver beside ``load_model``: selection, the per-load catalog and the
concept check, loaded offline through Arelle against made-up taxonomies
(:mod:`tests.nse_mini`)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

from tests.nse_mini import (
  BARE_INSTANCE_XSD,
  CONCEPTS,
  INSTANCE_XSD,
  PAGE,
  MiniArchive,
  filing,
  mini_archive,
  taxonomy_files,
)
from xbrlkit.config import Config
from xbrlkit.model import FilingMeta
from xbrlkit.parse import close, load_model, nse_registry, to_xbrl_model
from xbrlkit.parse import taxonomy_cache, taxonomy_resolver
from xbrlkit.parse.taxonomy_cache import TaxonomyError
from xbrlkit.parse.taxonomy_resolver import registry_packages

INDAS_2020 = "Ind-AS_entry_point_2020-03-31.xsd"
INDAS_2018 = "Ind-AS_entry_point_2018-03-31.xsd"
INDAS_2017 = "Ind-AS_entry_point_2017-03-31.xsd"
NBFC_2020 = "in-bse-fin-2020-03-31.xsd"
_CATALOG = "{urn:oasis:names:tc:entity:xmlns:xml:catalog}rewriteURI"


@pytest.fixture
def mini(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MiniArchive:
  """The made-up archive as the registry, with an empty cache."""
  monkeypatch.setenv("XBRL_HOLON_CACHE_DIR", str(tmp_path / "xbrlkit-cache"))
  built = mini_archive(tmp_path / "download")
  monkeypatch.setattr(nse_registry, "TAXONOMIES", built.taxonomies)
  return built


@pytest.fixture
def cached(mini: MiniArchive) -> MiniArchive:
  taxonomy_cache.add(mini.path, config=Config())
  return mini


def _config(**settings: bool) -> Config:
  values = {"arelle_offline": True, "taxonomy_fetch": False, **settings}
  return Config(**values)


def _write(folder: Path, text: str, name: str = "filing.xml") -> Path:
  folder.mkdir(parents=True, exist_ok=True)
  path = folder / name
  path.write_text(text, encoding="utf-8")
  return path


def _snapshot(folder: Path) -> dict[str, bytes]:
  return {
    p.relative_to(folder).as_posix(): p.read_bytes() if p.is_file() else b""
    for p in folder.rglob("*")
  }


@dataclass
class Loaded:
  defined: list[str]
  undefined: int
  errors: list[str]
  concepts: set[str]
  documents: list[Path]
  rows: dict[str, str]
  dropped: int


def _catalog(package: Path) -> dict[str, str]:
  with ZipFile(package) as archive:
    root = ElementTree.fromstring(archive.read("taxonomy-load/META-INF/catalog.xml"))
  return {
    row.attrib["uriStartString"]: row.attrib["rewritePrefix"]
    for row in root.iter(_CATALOG)
  }


def _load(path: Path, tmp_path: Path, packages: Sequence[Path] = ()) -> Loaded:
  """Load as the two callers do: resolve, load offline, check."""
  config = _config()
  with registry_packages(path, packages=packages, config=config) as resolved:
    rows = _catalog(resolved.packages[0]) if resolved.taxonomy else {}
    mx = load_model(
      path,
      tmp_path / "arelle",
      offline=True,
      packages=resolved.packages,
      config=config,
    )
  try:
    resolved.check(mx)
    model = to_xbrl_model(mx, FilingMeta(accession="acc", cik="0000000042"))
    report = model.parse_report
    return Loaded(
      defined=sorted(f.qname.localName for f in mx.facts if f.concept is not None),
      undefined=len(mx.undefinedFacts),
      errors=[str(e) for e in mx.errors],
      concepts={q.localName for q in mx.qnameConcepts},
      documents=[
        Path(d.filepath).resolve()
        for d in mx.urlDocs.values()
        if "in-bse-fin" in Path(d.filepath).name
        or "entry_point" in Path(d.filepath).name
      ],
      rows=rows,
      dropped=report.dropped_facts if report else 0,
    )
  finally:
    close(mx.modelManager.cntlr)


class TestLoads:
  @pytest.mark.parametrize(
    ("schema_ref", "date", "key"),
    [
      (INDAS_2018, "2018-03-31", "indas-2018-03-31"),
      (INDAS_2017, "2018-03-31", "indas-2018-03-31"),
      (INDAS_2020, "2020-03-31", "indas-2020-03-31"),
      (NBFC_2020, "2020-03-31", "nbfc-2020-03-31"),
    ],
  )
  def test_a_bare_schema_ref_loads_its_taxonomy_from_the_cache(
    self,
    cached: MiniArchive,
    tmp_path: Path,
    schema_ref: str,
    date: str,
    key: str,
  ) -> None:
    concepts = (*CONCEPTS[key], "CashFlowType")
    report = _write(
      tmp_path / "filings", filing(schema_ref, date, concepts=concepts[:2])
    )

    loaded = _load(report, tmp_path)

    assert loaded.defined == sorted(concepts[:2])
    assert loaded.undefined == 0
    assert loaded.errors == []
    assert set(concepts) <= loaded.concepts
    folder = taxonomy_cache.taxonomy_dir(cached.taxonomy(key), Config()).resolve()
    # Every taxonomy document was read from this one taxonomy's cached folder.
    assert len(loaded.documents) >= 4
    assert all(d.is_relative_to(folder) for d in loaded.documents)

  def test_one_file_name_and_namespace_stay_two_families(
    self, cached: MiniArchive, tmp_path: Path
  ) -> None:
    indas = _write(tmp_path / "a", filing(INDAS_2020, "2020-03-31"))
    nbfc = _write(tmp_path / "b", filing(NBFC_2020, "2020-03-31"))

    first, second = _load(indas, tmp_path), _load(nbfc, tmp_path)
    again = _load(indas, tmp_path)

    assert "IndAsOnly" in first.concepts and "NbfcOnly" not in first.concepts
    assert "NbfcOnly" in second.concepts and "IndAsOnly" not in second.concepts
    assert again.concepts == first.concepts

  def test_every_file_reached_by_relative_path_is_rewritten(
    self, cached: MiniArchive, tmp_path: Path
  ) -> None:
    folder = tmp_path / "filings"
    report = _write(folder, filing(INDAS_2020, "2020-03-31"))

    rows = _load(report, tmp_path).rows

    taxonomy = cached.taxonomy("indas-2020-03-31")
    home = taxonomy_cache.taxonomy_dir(taxonomy, Config()).resolve()
    assert rows == {
      str(folder / relative): str(home / relative)
      for relative in taxonomy_files(taxonomy)
    }
    assert not any(start.startswith("file:") for start in rows)

  def test_the_2017_name_is_rewritten_to_the_2018_entry_point(
    self, cached: MiniArchive, tmp_path: Path
  ) -> None:
    folder = tmp_path / "filings"
    report = _write(folder, filing(INDAS_2017, "2018-03-31"))

    rows = _load(report, tmp_path).rows

    assert rows[str(folder / INDAS_2017)].endswith(INDAS_2018)

  def test_the_bare_instance_import_is_remapped_only_where_it_is(
    self, cached: MiniArchive, tmp_path: Path
  ) -> None:
    with_it = _write(tmp_path / "a", filing(INDAS_2018, "2018-03-31"))
    without = _write(tmp_path / "b", filing(INDAS_2020, "2020-03-31"))

    first, second = _load(with_it, tmp_path), _load(without, tmp_path)

    bare = str(tmp_path / "a" / BARE_INSTANCE_XSD)
    assert first.rows[bare] == INSTANCE_XSD
    assert first.errors == []
    assert not any(start.endswith(BARE_INSTANCE_XSD) for start in second.rows)

  def test_without_that_remap_the_import_fails(
    self, cached: MiniArchive, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
  ) -> None:
    """The control for the test above: the made-up types schema really does
    depend on the remap."""
    full = taxonomy_resolver._catalog_rows

    def without_remap(*args: object) -> dict[str, str]:
      rows = full(*args)  # type: ignore[arg-type]
      return {k: v for k, v in rows.items() if v != INSTANCE_XSD}

    monkeypatch.setattr(taxonomy_resolver, "_catalog_rows", without_remap)
    report = _write(tmp_path / "filings", filing(INDAS_2018, "2018-03-31"))

    errors = _load(report, tmp_path).errors

    assert any("IOerror" in e or "FileNotLoadable" in e for e in errors), errors

  def test_a_folder_with_spaces_and_non_ascii_letters(
    self, cached: MiniArchive, tmp_path: Path
  ) -> None:
    folder = tmp_path / "My filings & notes" / "Régie 100% वित्त"
    report = _write(folder, filing(INDAS_2020, "2020-03-31"))

    loaded = _load(report, tmp_path)

    assert loaded.defined == ["Revenue"] and loaded.errors == []

  def test_a_relative_path_to_the_filing(
    self, cached: MiniArchive, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
  ) -> None:
    _write(tmp_path / "filings", filing(INDAS_2020, "2020-03-31"))
    monkeypatch.chdir(tmp_path)

    loaded = _load(Path("filings/filing.xml"), tmp_path)

    assert loaded.defined == ["Revenue"]

  def test_nothing_is_written_beside_the_filing(
    self, cached: MiniArchive, tmp_path: Path
  ) -> None:
    folder = tmp_path / "filings"
    report = _write(folder, filing(INDAS_2017, "2018-03-31"))
    before = _snapshot(folder)

    config = _config()
    with registry_packages(report, config=config) as resolved:
      package = resolved.packages[0]
      assert not package.is_relative_to(folder)
    _load(report, tmp_path)

    assert _snapshot(folder) == before
    assert not package.exists()

  def test_an_undefined_fact_refuses_the_load(
    self, cached: MiniArchive, tmp_path: Path
  ) -> None:
    """Arelle keeps an instance element with no concept in ``undefinedFacts``,
    outside the facts ``parse_report`` counts, so the check refuses it: the
    chosen package may not fit the filing (#147)."""
    report = _write(
      tmp_path / "filings",
      filing(
        INDAS_2020,
        "2020-03-31",
        concepts=("Revenue", "NotDeclared", "AlsoNot", "NorThis", "NorThat"),
      ),
    )

    with pytest.raises(TaxonomyError) as excinfo:
      _load(report, tmp_path)

    message = str(excinfo.value)
    assert "filing.xml" in message
    assert "4 facts " in message
    names = ("NotDeclared", "AlsoNot", "NorThis", "NorThat")
    assert sum(f"in-bse-fin:{name}" in message for name in names) == 3
    assert cached.taxonomy("indas-2020-03-31").title in message
    assert "namespace" in message and "schemaRef" in message
    assert "cache taxonomy add <zip>" in message

  def test_an_undefined_fact_with_the_schema_beside_the_filing_still_loads(
    self, mini: MiniArchive, tmp_path: Path
  ) -> None:
    """A setup made by hand is not the registry's choice: left as it was."""
    folder = tmp_path / "filings"
    for relative, content in taxonomy_files(mini.taxonomy("indas-2020-03-31")).items():
      (folder / relative).parent.mkdir(parents=True, exist_ok=True)
      (folder / relative).write_text(content, encoding="utf-8")
    report = _write(
      folder, filing(INDAS_2020, "2020-03-31", concepts=("Revenue", "NotDeclared"))
    )

    loaded = _load(report, tmp_path)

    assert loaded.defined == ["Revenue"]
    assert loaded.undefined == 1
    assert loaded.dropped == 0


class TestTheConceptCheck:
  def test_refuses_a_load_that_did_not_find_the_concepts(
    self, cached: MiniArchive, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
  ) -> None:
    """With only the entry point rewritten, Arelle looks for what it imports
    beside the filing, finds nothing and raises nothing."""
    full = taxonomy_resolver._catalog_rows

    def entry_only(*args: object) -> dict[str, str]:
      rows = full(*args)  # type: ignore[arg-type]
      return {k: v for k, v in rows.items() if k.endswith(INDAS_2020)}

    monkeypatch.setattr(taxonomy_resolver, "_catalog_rows", entry_only)
    report = _write(tmp_path / "filings", filing(INDAS_2020, "2020-03-31"))

    with pytest.raises(TaxonomyError) as excinfo:
      _load(report, tmp_path)

    message = str(excinfo.value)
    assert "0 of its 3 concepts" in message and "refused" in message


class TestSelectionRefuses:
  @pytest.mark.parametrize(
    "schema_ref",
    ["in-bse-fin-2019-03-31.xsd", "Ind-AS_entry_point_2019-09-30.xsd"],
  )
  def test_a_results_filing_naming_no_registered_taxonomy(
    self, cached: MiniArchive, tmp_path: Path, schema_ref: str
  ) -> None:
    report = _write(tmp_path / "filings", filing(schema_ref, "2019-03-31"))

    with pytest.raises(TaxonomyError) as excinfo:
      _load(report, tmp_path)

    message = str(excinfo.value)
    assert schema_ref in message and "no registered taxonomy" in message
    assert NBFC_2020 in message

  @pytest.mark.parametrize("refs", [(INDAS_2020, NBFC_2020), (INDAS_2018, INDAS_2020)])
  def test_a_filing_naming_two(
    self, cached: MiniArchive, tmp_path: Path, refs: tuple[str, str]
  ) -> None:
    report = _write(tmp_path / "filings", filing(refs, "2020-03-31"))

    with pytest.raises(TaxonomyError, match="more than one registered taxonomy"):
      _load(report, tmp_path)


class TestHandSetupIsLeftAlone:
  def _passes_through(self, path: Path, packages: Sequence[str | Path] = ()) -> None:
    with registry_packages(path, packages=packages, config=_config()) as resolved:
      assert resolved.taxonomy is None
      assert resolved.packages == list(packages)

  def test_packages_the_caller_gives(self, mini: MiniArchive, tmp_path: Path) -> None:
    report = _write(tmp_path / "filings", filing(INDAS_2020, "2020-03-31"))
    self._passes_through(
      report, [tmp_path / "mine.zip", "https://example.invalid/theirs.zip"]
    )

  def test_a_package_the_filing_sits_in(
    self, mini: MiniArchive, tmp_path: Path
  ) -> None:
    report = _write(tmp_path / "pkg" / "reports", filing(INDAS_2020, "2020-03-31"))
    _write(tmp_path / "pkg" / "META-INF", "<x/>", "taxonomyPackage.xml")
    self._passes_through(report)

  def test_a_schema_already_beside_the_filing(
    self, mini: MiniArchive, tmp_path: Path
  ) -> None:
    """The taxonomy copied beside the filing loads from there, cache or not."""
    folder = tmp_path / "filings"
    taxonomy = mini.taxonomy("indas-2020-03-31")
    for relative, content in taxonomy_files(taxonomy).items():
      (folder / relative).parent.mkdir(parents=True, exist_ok=True)
      (folder / relative).write_text(content, encoding="utf-8")
    report = _write(folder, filing(INDAS_2020, "2020-03-31"))

    self._passes_through(report)
    assert _load(report, tmp_path).defined == ["Revenue"]

  @pytest.mark.parametrize(
    "text",
    [
      # An absolute schemaRef is Arelle's to resolve.
      filing(f"https://example.invalid/{INDAS_2020}", "2020-03-31"),
      # Someone else's taxonomy under a relative name.
      filing("acme-2025.xsd", "2020-03-31").replace(
        "http://www.bseindia.com/xbrl/fin/", "http://acme.example/"
      ),
      "<html><body>in-bse-fin-2020-03-31.xsd</body></html>",
      "not XML at all, though it says in-bse-fin-2020-03-31.xsd <",
    ],
  )
  def test_any_other_filing(self, mini: MiniArchive, tmp_path: Path, text: str) -> None:
    self._passes_through(_write(tmp_path / "filings", text))

  def test_a_source_that_is_not_a_local_file(self, mini: MiniArchive) -> None:
    with registry_packages(
      f"https://example.invalid/{INDAS_2020}", config=_config()
    ) as resolved:
      assert resolved.taxonomy is None

  def test_an_inline_filing_is_read_too(
    self, cached: MiniArchive, tmp_path: Path
  ) -> None:
    report = _write(
      tmp_path / "filings",
      '<html xmlns="http://www.w3.org/1999/xhtml" '
      'xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" '
      'xmlns:link="http://www.xbrl.org/2003/linkbase" '
      'xmlns:xlink="http://www.w3.org/1999/xlink"><body><ix:header>'
      f'<ix:references><link:schemaRef xlink:href="{INDAS_2020}"/></ix:references>'
      "</ix:header></body></html>",
      "filing.xhtml",
    )

    with registry_packages(report, config=_config()) as resolved:
      assert resolved.taxonomy == cached.taxonomy("indas-2020-03-31")


class TestNotCached:
  def test_the_message_says_what_to_download_and_run(
    self, mini: MiniArchive, tmp_path: Path
  ) -> None:
    report = _write(tmp_path / "filings", filing(NBFC_2020, "2020-03-31"))

    with pytest.raises(TaxonomyError) as excinfo:
      _load(report, tmp_path)

    message = str(excinfo.value)
    assert "filing.xml needs" in message
    assert "NSE financial results, NBFC, 2020-03-31" in message
    assert mini.archive.url in message and PAGE in message
    assert "\n  xbrlkit cache taxonomy add <zip>" in message
    assert "\n  uvx xbrlkit cache taxonomy add <zip>" in message
    assert str(taxonomy_cache.cache_root(Config())) in message
    assert "offline" not in message

  @pytest.fixture
  def no_network(self, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
      raise AssertionError("fetched")

    monkeypatch.setattr(taxonomy_cache.urllib.request, "urlopen", refuse)

  def test_nothing_is_fetched_by_default(
    self, mini: MiniArchive, tmp_path: Path, no_network: None
  ) -> None:
    report = _write(tmp_path / "filings", filing(INDAS_2020, "2020-03-31"))
    config = _config(arelle_offline=False)

    with pytest.raises(TaxonomyError, match="cache taxonomy add"):
      with registry_packages(report, config=config):
        pass

  def test_offline_never_fetches(
    self, mini: MiniArchive, tmp_path: Path, no_network: None
  ) -> None:
    report = _write(tmp_path / "filings", filing(INDAS_2020, "2020-03-31"))
    config = _config(arelle_offline=True, taxonomy_fetch=True)

    with pytest.raises(TaxonomyError, match="offline, so nothing was fetched"):
      with registry_packages(report, config=config):
        pass

    assert not taxonomy_cache.is_cached(mini.taxonomy("indas-2020-03-31"), config)

  def test_opted_in_it_fetches_the_pinned_url_once(
    self, mini: MiniArchive, tmp_path: Path
  ) -> None:
    """The pinned URL here is a local file."""
    report = _write(tmp_path / "filings", filing(INDAS_2020, "2020-03-31"))
    config = _config(arelle_offline=False, taxonomy_fetch=True)

    with registry_packages(report, config=config) as resolved:
      assert resolved.taxonomy == mini.taxonomy("indas-2020-03-31")
    mini.path.rename(mini.path.with_suffix(".gone"))
    with registry_packages(report, config=config) as resolved:
      assert resolved.taxonomy is not None

  def test_a_changed_download_is_refused(
    self, mini: MiniArchive, tmp_path: Path
  ) -> None:
    mini.path.write_bytes(b"a different file")
    report = _write(tmp_path / "filings", filing(INDAS_2020, "2020-03-31"))
    config = _config(arelle_offline=False, taxonomy_fetch=True)

    with pytest.raises(TaxonomyError) as excinfo:
      with registry_packages(report, config=config):
        pass

    message = str(excinfo.value)
    assert "needs the taxonomy" in message and "pinned archive has changed" in message
