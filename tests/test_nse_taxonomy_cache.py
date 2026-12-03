"""The taxonomy registry, its hash-checked cache, and ``cache taxonomy``.

Offline: the archives are made up (:mod:`tests.nse_mini`) and the fetch reads a
local ``file:`` URL.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from tests.nse_mini import MiniArchive, mini_archive, zip_bytes
from xbrlkit.cli import main
from xbrlkit.config import DEFAULT_USER_AGENT, Config
from xbrlkit.parse import nse_registry, taxonomy_cache
from xbrlkit.parse.taxonomy_cache import TaxonomyError

PINNED = "b5fcb7e20e3bee034c58c45af8f19a3425d7a524938b5c09190a6651043ff182"


@pytest.fixture
def cache_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
  home = tmp_path / "xbrlkit-cache"
  monkeypatch.setenv("XBRL_HOLON_CACHE_DIR", str(home))
  return home


@pytest.fixture
def mini(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MiniArchive:
  built = mini_archive(tmp_path / "download")
  monkeypatch.setattr(nse_registry, "TAXONOMIES", built.taxonomies)
  return built


def _files(root: Path) -> list[str]:
  return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


class TestRegistry:
  def test_lists_the_three_verified_results_taxonomies_in_one_pinned_archive(
    self,
  ) -> None:
    # The in-capmkt records are tests/test_nse_capmkt.py's.
    taxonomies = [t for t in nse_registry.TAXONOMIES if t.namespace is None]
    assert [(t.family, t.entry) for t in taxonomies] == [
      ("Ind AS", "Ind-AS_entry_point_2018-03-31.xsd"),
      ("Ind AS", "Ind-AS_entry_point_2020-03-31.xsd"),
      ("NBFC", "in-bse-fin-2020-03-31.xsd"),
    ]
    assert {t.archive.sha256 for t in taxonomies} == {PINNED}
    assert {t.archive.url for t in taxonomies} == {
      "https://nsearchives.nseindia.com//web/mediaattachment/2026-07/"
      "Taxonomy_Archives_20260731164437.zip"
    }

  def test_each_schema_ref_name_and_namespace_select_exactly_one_taxonomy(
    self,
  ) -> None:
    # A name several records share is told apart by the namespace the filing
    # declares.
    names = [
      (name, t.namespace) for t in nse_registry.TAXONOMIES for name in t.schema_refs
    ]
    assert len(names) == len(set(names))
    assert all(
      PurePosixPath(t.entry).name in t.schema_refs for t in nse_registry.TAXONOMIES
    )

  def test_the_2017_name_is_an_alias_of_2018(self) -> None:
    [owner] = [
      t
      for t in nse_registry.TAXONOMIES
      if "Ind-AS_entry_point_2017-03-31.xsd" in t.schema_refs
    ]
    assert owner.entry == "Ind-AS_entry_point_2018-03-31.xsd"


class TestAdd:
  def test_unzips_the_registered_folders_under_the_cache_dir(
    self, mini: MiniArchive, cache_home: Path
  ) -> None:
    report = taxonomy_cache.add(mini.path, config=Config())

    directory = cache_home / "taxonomies" / "nse" / mini.archive.sha256
    assert report.directory == directory
    assert [t.key for t in report.added] == [t.key for t in mini.taxonomies]
    for taxonomy in mini.taxonomies:
      assert (directory / taxonomy.key / taxonomy.entry).is_file()
      assert taxonomy_cache.is_cached(taxonomy, Config())
    files = _files(directory)
    assert "indas-2020-03-31/Presentation/in-bse-fin-pre-2020-03-31.xml" in files
    assert not any(name.endswith("unlisted.xsd") for name in files)
    # Nothing temporary is left beside it.
    assert [p.name for p in directory.parent.iterdir()] == [mini.archive.sha256]

  def test_two_families_keep_their_own_file_of_one_name(
    self, mini: MiniArchive, cache_home: Path
  ) -> None:
    taxonomy_cache.add(mini.path, config=Config())

    def schema(key: str) -> str:
      folder = taxonomy_cache.taxonomy_dir(mini.taxonomy(key), Config())
      return (folder / "in-bse-fin-2020-03-31.xsd").read_text()

    assert "IndAsOnly" in schema("indas-2020-03-31")
    assert "NbfcOnly" in schema("nbfc-2020-03-31")

  def test_adding_twice_leaves_what_is_there(
    self, mini: MiniArchive, cache_home: Path
  ) -> None:
    taxonomy_cache.add(mini.path, config=Config())
    again = taxonomy_cache.add(mini.path, config=Config())

    assert again.added == []
    assert len(again.present) == 3

  def test_a_taxonomy_registered_later_is_added_beside_the_others(
    self, mini: MiniArchive, cache_home: Path
  ) -> None:
    first = mini.taxonomies[:1]
    taxonomy_cache.add(mini.path, config=Config(), taxonomies=first)

    report = taxonomy_cache.add(mini.path, config=Config())

    assert [t.key for t in report.present] == [first[0].key]
    assert [t.key for t in report.added] == [t.key for t in mini.taxonomies[1:]]

  def test_refuses_a_file_that_is_not_the_pinned_archive(
    self, mini: MiniArchive, cache_home: Path, tmp_path: Path
  ) -> None:
    other = tmp_path / "newer.zip"
    other.write_bytes(mini.path.read_bytes() + b" ")
    digest = hashlib.sha256(other.read_bytes()).hexdigest()

    with pytest.raises(TaxonomyError) as excinfo:
      taxonomy_cache.add(other, config=Config())

    message = str(excinfo.value)
    assert digest in message and mini.archive.sha256 in message
    assert "pinned archive has changed" in message
    assert "updated on purpose" in message
    assert list(taxonomy_cache.cache_root(Config()).iterdir()) == []

  def test_refuses_a_path_that_would_leave_the_folder(
    self, cache_home: Path, tmp_path: Path
  ) -> None:
    folder = nse_registry.TAXONOMIES[0].folder
    inner = nse_registry.TAXONOMIES[0].inner_zip
    hostile = mini_archive(
      tmp_path / "hostile", extra={inner: {f"{folder}/../../escape.xsd": "<x/>"}}
    )

    with pytest.raises(TaxonomyError, match="unsafe path"):
      taxonomy_cache.add(hostile.path, Config(), hostile.taxonomies)

    assert not list(tmp_path.rglob("escape.xsd"))
    assert not any(taxonomy_cache.is_cached(t, Config()) for t in hostile.taxonomies)

  def test_a_pinned_zip_without_the_named_folder_is_refused(
    self, mini: MiniArchive, cache_home: Path
  ) -> None:
    wrong = replace(mini.taxonomies[0], folder="Financial result - Ind AS/absent")

    with pytest.raises(TaxonomyError, match="holds no"):
      taxonomy_cache.add(mini.path, Config(), (wrong,))

    assert not taxonomy_cache.is_cached(wrong, Config())


class TestFetch:
  """The URL is a local file; nothing here reaches a network."""

  def test_downloads_checks_and_caches(
    self, mini: MiniArchive, cache_home: Path
  ) -> None:
    report = taxonomy_cache.fetch(mini.archive, config=Config())

    assert len(report.added) == 3
    assert all(taxonomy_cache.is_cached(t, Config()) for t in mini.taxonomies)

  def test_never_sends_the_identity_declared_for_the_sec(
    self, mini: MiniArchive, cache_home: Path, monkeypatch: pytest.MonkeyPatch
  ) -> None:
    sent: list[str | None] = []
    urlopen = taxonomy_cache.urllib.request.urlopen

    def record(request: Any, *args: Any, **kwargs: Any) -> Any:
      sent.append(request.get_header("User-agent"))
      return urlopen(request, *args, **kwargs)

    monkeypatch.setattr(taxonomy_cache.urllib.request, "urlopen", record)

    taxonomy_cache.fetch(mini.archive, config=Config(user_agent="Ada ada@example.com"))

    assert sent == [DEFAULT_USER_AGENT]

  def test_refuses_a_changed_archive(self, mini: MiniArchive, cache_home: Path) -> None:
    mini.path.write_bytes(zip_bytes({"other": "content"}))

    with pytest.raises(TaxonomyError, match="pinned archive has changed"):
      taxonomy_cache.fetch(mini.archive, config=Config())

    assert list(taxonomy_cache.cache_root(Config()).iterdir()) == []

  def test_a_failed_download_says_how_to_add_it_by_hand(
    self, mini: MiniArchive, cache_home: Path
  ) -> None:
    mini.path.rename(mini.path.with_suffix(".moved"))

    with pytest.raises(TaxonomyError) as excinfo:
      taxonomy_cache.fetch(mini.archive, config=Config())

    message = str(excinfo.value)
    assert mini.archive.page in message
    assert "xbrlkit cache taxonomy add <zip>" in message


@pytest.mark.parametrize(
  ("value", "expected"), [(None, False), ("", False), ("0", False), ("true", True)]
)
def test_fetching_is_off_unless_turned_on(
  monkeypatch: pytest.MonkeyPatch, value: str | None, expected: bool
) -> None:
  if value is None:
    monkeypatch.delenv("XBRLKIT_TAXONOMY_FETCH", raising=False)
  else:
    monkeypatch.setenv("XBRLKIT_TAXONOMY_FETCH", value)

  assert Config().taxonomy_fetch is expected


class TestCli:
  def test_add_then_list(
    self, mini: MiniArchive, cache_home: Path, capsys: pytest.CaptureFixture[str]
  ) -> None:
    assert main(["cache", "taxonomy", "list"]) == 0
    before = capsys.readouterr().out
    assert before.count("not cached") == 3
    assert mini.archive.url in before and mini.archive.page in before

    assert main(["cache", "taxonomy", "add", str(mini.path)]) == 0
    assert capsys.readouterr().out.count("added ") == 3

    assert main(["cache", "taxonomy", "list"]) == 0
    after = capsys.readouterr().out
    assert "not cached" not in after
    assert "Ind-AS_entry_point_2017-03-31.xsd" in after

  def test_a_refused_zip_exits_with_the_reason(
    self,
    mini: MiniArchive,
    cache_home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
  ) -> None:
    other = tmp_path / "other.zip"
    other.write_bytes(zip_bytes({"a": "b"}))

    assert main(["cache", "taxonomy", "add", str(other)]) == 1
    assert "pinned archive has changed" in capsys.readouterr().err
