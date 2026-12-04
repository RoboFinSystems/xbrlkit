"""NSE's integrated filing (Finance) taxonomies, in-capmkt: the registry
records, the cache, selection by the declared family namespace, and the two
callers. Offline, with made-up taxonomies (:mod:`tests.nse_mini`)."""

from __future__ import annotations

import hashlib
import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.nse_mini import (
  CAPMKT_DATES,
  CAPMKT_REF,
  FAMILIES,
  PAGE,
  MiniCapmkt,
  capmkt_concepts,
  capmkt_filing,
  capmkt_namespace,
  family_and_date,
  mini_archive,
  mini_capmkt,
  zip_bytes,
)
from xbrlkit import cli
from xbrlkit.config import Config
from xbrlkit.model import FilingMeta
from xbrlkit.parse import close, load_model, nse_registry, taxonomy_cache
from xbrlkit.parse import to_xbrl_model
from xbrlkit.parse.taxonomy_cache import ADD_COMMAND, TaxonomyError
from xbrlkit.parse.taxonomy_resolver import registry_packages, select
from xbrlkit.serve.session import FilingSession, SourceError

PINNED = "b5fcb7e20e3bee034c58c45af8f19a3425d7a524938b5c09190a6651043ff182"
NSE_PAGE = "https://www.nseindia.com/companies-listing/xbrl-information"
NSE_2026 = "https://nsearchives.nseindia.in//web/mediaattachment/2026-11/"
PAIRS = [(family, date) for date in CAPMKT_DATES for family in FAMILIES]


def _capmkt() -> list[nse_registry.Taxonomy]:
  return [t for t in nse_registry.TAXONOMIES if t.namespace is not None]


@pytest.fixture
def mini(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MiniCapmkt:
  """The made-up in-capmkt archives, beside the made-up results archive, as the
  registry; an empty cache."""
  monkeypatch.setenv("XBRL_HOLON_CACHE_DIR", str(tmp_path / "xbrlkit-cache"))
  monkeypatch.delenv("XBRLKIT_ARELLE_CACHE_DIR", raising=False)
  monkeypatch.delenv("XBRLKIT_TAXONOMY_FETCH", raising=False)
  built = mini_capmkt(tmp_path / "download")
  results = mini_archive(tmp_path / "download-results")
  monkeypatch.setattr(
    nse_registry, "TAXONOMIES", (*results.taxonomies, *built.taxonomies)
  )
  return built


@pytest.fixture
def cached(mini: MiniCapmkt) -> MiniCapmkt:
  for path in dict.fromkeys(mini.paths.values()):
    taxonomy_cache.add(path, config=Config())
  return mini


def _config() -> Config:
  return Config(arelle_offline=True, taxonomy_fetch=False)


def _write(folder: Path, text: str, name: str = "filing.xml") -> Path:
  folder.mkdir(parents=True, exist_ok=True)
  path = folder / name
  path.write_text(text, encoding="utf-8")
  return path


class TestRegistry:
  def test_four_families_in_two_editions(self) -> None:
    keys = {(t.family, t.namespace) for t in _capmkt()}
    assert keys == {(family, capmkt_namespace(family, date)) for family, date in PAIRS}
    for t in _capmkt():
      family, date = family_and_date(t)
      assert t.family == family
      assert t.entry == f"IntegratedFinance_{family}/{CAPMKT_REF.format(date=date)}"
      assert t.schema_refs == (CAPMKT_REF.format(date=date),)

  def test_2025_is_the_pinned_archives_inner_zips(self) -> None:
    names = {
      "IndAS": "Ind As",
      "Banking": "Banking",
      "NBFC": "NBFC",
      "OtherThanBank": "Other Than Bank",
    }
    editions = [t for t in _capmkt() if t.namespace and "/2025-01-31/" in t.namespace]
    assert len(editions) == 4
    for t in editions:
      name = names[t.family]
      assert t.archive == nse_registry.NSE_TAXONOMY_ARCHIVES
      assert t.archive.sha256 == PINNED
      assert (
        t.inner_zip == f"Taxonomy Archives/Integrated filing (Finance) - {name}.zip"
      )
      assert t.folder == (
        f"Integrated filing (Finance) - {name}/"
        f"Integrated filing (Finance) _{name}_2025-01-31"
      )

  def test_2026_is_one_archive_per_family_and_the_zip_is_the_package(self) -> None:
    pinned = {
      "IndAS": (
        "Taxonomy_Integrated_Filing_Finance_IndAS_20261125173619.zip",
        "690fa57d8e6c50297bd79cc2a7e42775ea5005c985d77b1c38bcd042962c15f5",
      ),
      "OtherThanBank": (
        "Taxonomy_Integrated_Filing_Finance_Other_Than_Banks_20261125173722.zip",
        "fcb8254212c771e951b6633a5e95d747770af9a62cd3859c5be69688310efb13",
      ),
      "Banking": (
        "Taxonomy_Integrated_Filing_Finance_Banking_20261125175019.zip",
        "37a2b001d26b955e2d4e47e038887a569c3d723bbb4202ba4411c2e5e65260f9",
      ),
      "NBFC": (
        "Taxonomy_Integrated_Filing_Finance_NBFC_20261125175214.zip",
        "64be51c31c3858342b8650bbbb6ec0f894c7b2fa8a13bed5906cea05c7193073",
      ),
    }
    editions = [t for t in _capmkt() if t.namespace and "/2026-01-31/" in t.namespace]
    assert sorted(t.family for t in editions) == sorted(pinned)
    for t in editions:
      name, sha256 = pinned[t.family]
      assert t.archive.url == NSE_2026 + name
      assert t.archive.sha256 == sha256
      assert t.archive.page == NSE_PAGE
      assert t.inner_zip is None and t.folder == ""
    assert len({t.archive for t in editions}) == 4


class TestCache:
  def test_adds_a_package_zip_as_it_is(self, mini: MiniCapmkt) -> None:
    taxonomy = mini.taxonomy("NBFC", "2026-01-31")

    report = taxonomy_cache.add(mini.path(taxonomy), config=Config())

    assert report.added == [taxonomy]
    folder = taxonomy_cache.taxonomy_dir(taxonomy, Config())
    assert (folder / taxonomy.entry).is_file()
    assert (folder / "core" / "in-capmkt.xsd").is_file()

  def test_adds_the_2025_inner_zips_of_one_archive(self, mini: MiniCapmkt) -> None:
    first = mini.taxonomy("IndAS", "2025-01-31")

    report = taxonomy_cache.add(mini.path(first), config=Config())

    assert sorted(t.family for t in report.added) == sorted(FAMILIES)
    for family in FAMILIES:
      taxonomy = mini.taxonomy(family, "2025-01-31")
      folder = taxonomy_cache.taxonomy_dir(taxonomy, Config())
      assert (folder / taxonomy.entry).is_file()
      assert (folder / "core" / "in-capmkt.xsd").is_file()

  def test_two_families_have_their_own_core(self, cached: MiniCapmkt) -> None:
    cores = [
      (
        taxonomy_cache.taxonomy_dir(cached.taxonomy(family, "2026-01-31"), Config())
        / "core"
        / "in-capmkt.xsd"
      ).read_text(encoding="utf-8")
      for family in FAMILIES
    ]
    assert len(set(cores)) == 4

  def test_refuses_a_changed_package(self, mini: MiniCapmkt, tmp_path: Path) -> None:
    taxonomy = mini.taxonomy("IndAS", "2026-01-31")
    changed = tmp_path / "changed.zip"
    changed.write_bytes(zip_bytes({"core/in-capmkt.xsd": "<changed/>"}))

    with pytest.raises(TaxonomyError) as excinfo:
      taxonomy_cache.add(changed, config=Config())

    message = str(excinfo.value)
    assert "pinned archive has changed" in message
    assert taxonomy.archive.sha256 in message
    assert hashlib.sha256(changed.read_bytes()).hexdigest() in message
    assert not taxonomy_cache.is_cached(taxonomy, Config())


def _load(path: Path, tmp_path: Path) -> tuple[Any, list[str], int, list[str]]:
  """Resolve, load offline and check, as the callers do. Returns the taxonomy,
  the defined facts' names, the undefined count and the Arelle errors."""
  config = _config()
  with registry_packages(path, config=config) as resolved:
    assert len(resolved.packages) == 1
    mx = load_model(
      path,
      tmp_path / "arelle",
      offline=True,
      packages=resolved.packages,
      config=config,
    )
  try:
    resolved.check(mx)
    to_xbrl_model(mx, FilingMeta(accession="acc", cik="0000000042"))
    return (
      resolved.taxonomy,
      sorted(f.qname.localName for f in mx.facts if f.concept is not None),
      len(mx.undefinedFacts),
      [str(e) for e in mx.errors],
    )
  finally:
    close(mx.modelManager.cntlr)


class TestSelection:
  @pytest.mark.parametrize(("family", "date"), PAIRS)
  def test_the_declared_namespace_picks_the_family(
    self, cached: MiniCapmkt, tmp_path: Path, family: str, date: str
  ) -> None:
    folder = tmp_path / "filings"
    report = _write(folder, capmkt_filing(family, date))

    taxonomy, defined, undefined, errors = _load(report, tmp_path)

    assert taxonomy == cached.taxonomy(family, date)
    assert defined == sorted(capmkt_concepts(family))
    assert undefined == 0
    assert errors == []
    assert [p.name for p in folder.iterdir()] == ["filing.xml"]

  def test_the_file_name_prefix_does_not_decide(
    self, cached: MiniCapmkt, tmp_path: Path
  ) -> None:
    # NSE names some NBFC filings INTEGRATED_FILING_INDAS_*.
    report = _write(
      tmp_path / "filings",
      capmkt_filing("NBFC", "2026-01-31"),
      name="INTEGRATED_FILING_INDAS_1_WEB.xml",
    )

    taxonomy, defined, undefined, _ = _load(report, tmp_path)

    assert taxonomy == cached.taxonomy("NBFC", "2026-01-31")
    assert defined == ["NBFCOnly", "Revenue"] and undefined == 0

  def test_two_families_are_never_loaded_together(
    self, cached: MiniCapmkt, tmp_path: Path
  ) -> None:
    report = _write(
      tmp_path / "filings",
      capmkt_filing(
        "IndAS",
        "2026-01-31",
        declared=(
          capmkt_namespace("IndAS", "2026-01-31"),
          capmkt_namespace("NBFC", "2026-01-31"),
        ),
      ),
    )

    with pytest.raises(TaxonomyError, match="more than one registered taxonomy"):
      select(report)

  @pytest.mark.parametrize(
    ("declared", "schema_ref"),
    [
      # The namespace and the schemaRef disagree on the date.
      (capmkt_namespace("NBFC", "2026-01-31"), "in-capmkt-ent-2025-01-31.xsd"),
      (capmkt_namespace("IndAS", "2025-01-31"), "in-capmkt-ent-2026-01-31.xsd"),
      # Insurance families are not registered.
      (capmkt_namespace("GI", "2026-01-31"), "in-capmkt-ent-2026-01-31.xsd"),
      (capmkt_namespace("LI", "2026-01-31"), "in-capmkt-ent-2026-01-31.xsd"),
      # An edition that is not registered.
      (capmkt_namespace("IndAS", "2027-01-31"), "in-capmkt-ent-2027-01-31.xsd"),
      # The schemaRef of a registered edition, no family namespace declared.
      ("http://example.invalid/other", "in-capmkt-ent-2026-01-31.xsd"),
    ],
  )
  def test_anything_else_is_refused_with_what_to_do(
    self, cached: MiniCapmkt, tmp_path: Path, declared: str, schema_ref: str
  ) -> None:
    report = _write(
      tmp_path / "filings",
      capmkt_filing("IndAS", "2026-01-31", schema_ref=schema_ref, declared=(declared,)),
    )

    with pytest.raises(TaxonomyError) as excinfo:
      select(report)

    message = str(excinfo.value)
    assert "no registered taxonomy" in message
    assert schema_ref in message
    assert PAGE in message
    assert f"{ADD_COMMAND} <zip>" in message


class TestCallers:
  @pytest.mark.parametrize(
    ("family", "date"), [("NBFC", "2025-01-31"), ("OtherThanBank", "2026-01-31")]
  )
  def test_the_session_loads_it_from_the_cache(
    self, cached: MiniCapmkt, tmp_path: Path, family: str, date: str
  ) -> None:
    folder = tmp_path / "filings"
    report = _write(folder, capmkt_filing(family, date))
    session = FilingSession(Config(arelle_offline=True))
    try:
      loaded = session.load(str(report))
    finally:
      session.close()

    names = sorted(f.concept_qname.split(":")[-1] for f in loaded.model.facts)
    assert names == sorted(capmkt_concepts(family))
    assert loaded.missing_taxonomy is None
    assert [p.name for p in folder.iterdir()] == ["filing.xml"]

  def test_the_session_says_what_to_do_when_it_is_not_cached(
    self, mini: MiniCapmkt, tmp_path: Path
  ) -> None:
    report = _write(tmp_path / "filings", capmkt_filing("Banking", "2026-01-31"))
    taxonomy = mini.taxonomy("Banking", "2026-01-31")
    session = FilingSession(Config(arelle_offline=True))
    try:
      with pytest.raises(SourceError) as excinfo:
        session.load(str(report))
    finally:
      session.close()

    message = str(excinfo.value)
    assert taxonomy.title in message
    assert taxonomy.archive.url in message and taxonomy.archive.page in message
    assert f"{ADD_COMMAND} <zip>" in message

  def test_the_cli_build_loads_it_from_the_cache(
    self, cached: MiniCapmkt, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
  ) -> None:
    text = capmkt_filing("IndAS", "2026-01-31")

    def download(client: Any, cik: str, accession: str, into: Path) -> Path:
      return _write(into, text)

    monkeypatch.setattr(cli, "download_filing", download)
    monkeypatch.setattr(cli, "load_model", partial(load_model, offline=True))
    client = SimpleNamespace(
      config=Config(arelle_offline=True),
      get_filing_ref=lambda cik, accession: SimpleNamespace(
        form="RESULTS", filing_date="2025-07-01"
      ),
      company_info=lambda cik: SimpleNamespace(
        cik="0000000042", name="Made Up", ein=None, ticker=None
      ),
    )

    model = cli._build_one(
      client,  # type: ignore[arg-type]
      "42",
      "0000000042-25-000001",
      tmp_path / "out" / "report.oim.json",
      tmp_path / "arelle",
      "oim",
      named=True,
    )

    names = sorted(f.concept_qname.split(":")[-1] for f in model.facts)
    assert names == ["IndASOnly", "Revenue"]
    document = json.loads((tmp_path / "out" / "report.oim.json").read_text())
    assert document["facts"]


class TestUndefinedFacts:
  """A registry-selected load that leaves a fact without its concept can mean
  the chosen package does not fit the filing, and is refused (#147)."""

  def test_a_fact_the_chosen_family_does_not_declare_is_refused(
    self, cached: MiniCapmkt, tmp_path: Path
  ) -> None:
    # An NBFC filing that also tags a concept only the IndAS taxonomy declares.
    report = _write(
      tmp_path / "filings",
      capmkt_filing("NBFC", "2026-01-31", concepts=("Revenue", "IndASOnly")),
    )
    taxonomy = cached.taxonomy("NBFC", "2026-01-31")

    with pytest.raises(TaxonomyError) as excinfo:
      _load(report, tmp_path)

    message = str(excinfo.value)
    assert "filing.xml" in message
    assert "1 fact " in message
    assert "in-capmkt:IndASOnly" in message
    assert taxonomy.title in message
    assert "namespace" in message and "schemaRef" in message
    assert f"{ADD_COMMAND} <zip>" in message

  def test_a_filing_that_fits_its_family_loads_as_before(
    self, cached: MiniCapmkt, tmp_path: Path
  ) -> None:
    report = _write(tmp_path / "filings", capmkt_filing("NBFC", "2026-01-31"))

    taxonomy, defined, undefined, errors = _load(report, tmp_path)

    assert taxonomy == cached.taxonomy("NBFC", "2026-01-31")
    assert defined == ["NBFCOnly", "Revenue"]
    assert undefined == 0 and errors == []

  def test_the_session_refuses_it_with_the_message(
    self, cached: MiniCapmkt, tmp_path: Path
  ) -> None:
    report = _write(
      tmp_path / "filings",
      capmkt_filing("Banking", "2025-01-31", concepts=("Revenue", "NBFCOnly")),
    )
    session = FilingSession(Config(arelle_offline=True))
    try:
      with pytest.raises(SourceError) as excinfo:
        session.load(str(report))
    finally:
      session.close()

    message = str(excinfo.value)
    assert "in-capmkt:NBFCOnly" in message
    assert cached.taxonomy("Banking", "2025-01-31").title in message

  def test_the_cli_build_refuses_it(
    self, cached: MiniCapmkt, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
  ) -> None:
    text = capmkt_filing("IndAS", "2026-01-31", concepts=("Revenue", "BankingOnly"))

    def download(client: Any, cik: str, accession: str, into: Path) -> Path:
      return _write(into, text)

    monkeypatch.setattr(cli, "download_filing", download)
    monkeypatch.setattr(cli, "load_model", partial(load_model, offline=True))
    client = SimpleNamespace(
      config=Config(arelle_offline=True),
      get_filing_ref=lambda cik, accession: SimpleNamespace(
        form="RESULTS", filing_date="2025-07-01"
      ),
      company_info=lambda cik: SimpleNamespace(
        cik="0000000042", name="Made Up", ein=None, ticker=None
      ),
    )

    with pytest.raises(TaxonomyError, match="in-capmkt:BankingOnly"):
      cli._build_one(
        client,  # type: ignore[arg-type]
        "42",
        "0000000042-25-000001",
        tmp_path / "out" / "report.json",
        tmp_path / "arelle",
        "holon",
      )
    assert not (tmp_path / "out").exists()
