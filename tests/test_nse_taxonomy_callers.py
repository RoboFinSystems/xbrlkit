"""The two callers of the taxonomy resolver: the session the MCP server loads
through, and the CLI build. Offline, with made-up taxonomies
(:mod:`tests.nse_mini`)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zipfile import ZipFile

import pytest

from tests.nse_mini import MiniArchive, filing, mini_archive, taxonomy_files
from xbrlkit import cli
from xbrlkit.config import Config
from xbrlkit.parse import load_model, nse_registry, taxonomy_cache, taxonomy_resolver
from xbrlkit.parse.taxonomy_cache import TaxonomyError
from xbrlkit.serve.session import FilingSession, SourceError

INDAS_2020 = "Ind-AS_entry_point_2020-03-31.xsd"
INDAS_2017 = "Ind-AS_entry_point_2017-03-31.xsd"
NBFC_2020 = "in-bse-fin-2020-03-31.xsd"


@pytest.fixture
def mini(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MiniArchive:
  monkeypatch.setenv("XBRL_HOLON_CACHE_DIR", str(tmp_path / "xbrlkit-cache"))
  monkeypatch.delenv("XBRLKIT_ARELLE_CACHE_DIR", raising=False)
  monkeypatch.delenv("XBRLKIT_TAXONOMY_FETCH", raising=False)
  built = mini_archive(tmp_path / "download")
  monkeypatch.setattr(nse_registry, "TAXONOMIES", built.taxonomies)
  return built


@pytest.fixture
def cached(mini: MiniArchive) -> MiniArchive:
  taxonomy_cache.add(mini.path, config=Config())
  return mini


@pytest.fixture
def session(mini: MiniArchive) -> Iterator[FilingSession]:
  held = FilingSession(Config(arelle_offline=True))
  yield held
  held.close()


def _write(folder: Path, text: str, name: str = "filing.xml") -> Path:
  folder.mkdir(parents=True, exist_ok=True)
  path = folder / name
  path.write_text(text, encoding="utf-8")
  return path


def _concepts_of_facts(facts: Any) -> list[str]:
  return sorted(f.concept_qname.split(":")[-1] for f in facts)


class TestSession:
  @pytest.mark.parametrize(
    ("schema_ref", "date", "concept"),
    [
      (INDAS_2017, "2018-03-31", "FinanceCosts2018"),
      (INDAS_2020, "2020-03-31", "IndAsOnly"),
      (NBFC_2020, "2020-03-31", "NbfcOnly"),
    ],
  )
  def test_loads_a_filing_from_the_cache_without_any_setup(
    self,
    cached: MiniArchive,
    session: FilingSession,
    tmp_path: Path,
    schema_ref: str,
    date: str,
    concept: str,
  ) -> None:
    folder = tmp_path / "filings"
    report = _write(folder, filing(schema_ref, date, ("Revenue", concept)))

    loaded = session.load(str(report))

    assert _concepts_of_facts(loaded.model.facts) == sorted(["Revenue", concept])
    assert loaded.missing_taxonomy is None
    assert [p.name for p in folder.iterdir()] == ["filing.xml"]

  def test_loads_a_filing_inside_a_zip(
    self, cached: MiniArchive, session: FilingSession, tmp_path: Path
  ) -> None:
    archive = tmp_path / "filing.zip"
    with ZipFile(archive, "w") as zf:
      zf.writestr("filing.xml", filing(INDAS_2020, "2020-03-31"))

    loaded = session.load(str(archive))

    assert _concepts_of_facts(loaded.model.facts) == ["Revenue"]

  def test_the_first_load_says_what_to_do(
    self, mini: MiniArchive, session: FilingSession, tmp_path: Path
  ) -> None:
    report = _write(tmp_path / "filings", filing(INDAS_2020, "2020-03-31"))

    with pytest.raises(SourceError) as excinfo:
      session.load(str(report))

    message = str(excinfo.value)
    assert "Ind AS, 2020-03-31" in message
    assert mini.archive.url in message and mini.archive.page in message
    assert "xbrlkit cache taxonomy add <zip>" in message
    # And after doing it, the same load works.
    taxonomy_cache.add(mini.path, config=session.config)
    assert session.load(str(report)).model.facts

  def test_a_refused_selection_is_a_source_error(
    self, cached: MiniArchive, session: FilingSession, tmp_path: Path
  ) -> None:
    report = _write(
      tmp_path / "filings", filing("in-bse-fin-2019-03-31.xsd", "2019-03-31")
    )

    with pytest.raises(SourceError, match="no registered taxonomy"):
      session.load(str(report))

  def test_a_failed_concept_check_is_a_source_error(
    self,
    cached: MiniArchive,
    session: FilingSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
  ) -> None:
    full = taxonomy_resolver._catalog_rows

    def entry_only(*args: Any) -> dict[str, str]:
      rows = full(*args)
      return {k: v for k, v in rows.items() if k.endswith(INDAS_2020)}

    monkeypatch.setattr(taxonomy_resolver, "_catalog_rows", entry_only)
    report = _write(tmp_path / "filings", filing(INDAS_2020, "2020-03-31"))

    with pytest.raises(SourceError, match="0 of its 3 concepts"):
      session.load(str(report))

  def test_a_taxonomy_beside_the_filing_still_wins(
    self, mini: MiniArchive, session: FilingSession, tmp_path: Path
  ) -> None:
    folder = tmp_path / "filings"
    taxonomy = mini.taxonomy("indas-2020-03-31")
    for relative, content in taxonomy_files(taxonomy).items():
      (folder / relative).parent.mkdir(parents=True, exist_ok=True)
      (folder / relative).write_text(content, encoding="utf-8")
    report = _write(folder, filing(INDAS_2020, "2020-03-31"))

    loaded = session.load(str(report))

    assert _concepts_of_facts(loaded.model.facts) == ["Revenue"]


class _Client:
  """What ``_build_one`` asks of the EDGAR client, with no EDGAR behind it."""

  def __init__(self) -> None:
    self.config = Config(arelle_offline=True)

  def get_filing_ref(self, cik: str, accession: str) -> SimpleNamespace:
    return SimpleNamespace(form="RESULTS", filing_date="2020-07-01")

  def company_info(self, cik: str) -> SimpleNamespace:
    return SimpleNamespace(cik="0000000042", name="Made Up", ein=None, ticker=None)


class TestCliBuild:
  @pytest.fixture
  def downloaded(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The filing the build "downloads", set by the test."""
    text = [filing(NBFC_2020, "2020-03-31", ("Revenue", "NbfcOnly"))]

    def download(client: Any, cik: str, accession: str, into: Path) -> Path:
      return _write(into, text[0])

    monkeypatch.setattr(cli, "download_filing", download)
    # The build leaves ``offline`` to the process settings; the test must not
    # reach a network.
    monkeypatch.setattr(cli, "load_model", partial(load_model, offline=True))
    return text

  def _build(self, tmp_path: Path) -> Any:
    client = _Client()
    return cli._build_one(
      client,  # type: ignore[arg-type]
      "42",
      "0000000042-20-000001",
      tmp_path / "out" / "report.oim.json",
      tmp_path / "arelle",
      "oim",
      named=True,
    )

  def test_builds_with_the_registered_taxonomy(
    self, cached: MiniArchive, downloaded: list[str], tmp_path: Path
  ) -> None:
    model = self._build(tmp_path)

    assert _concepts_of_facts(model.facts) == ["NbfcOnly", "Revenue"]
    document = json.loads((tmp_path / "out" / "report.oim.json").read_text())
    assert document["facts"]

  def test_says_what_to_do_when_it_is_not_cached(
    self, mini: MiniArchive, downloaded: list[str], tmp_path: Path
  ) -> None:
    with pytest.raises(TaxonomyError, match="cache taxonomy add <zip>"):
      self._build(tmp_path)

    assert not (tmp_path / "out").exists()
