"""The two callers of the taxonomy resolver: the session the MCP server loads
through, and the CLI build. Offline, with made-up taxonomies
(:mod:`tests.nse_mini`)."""

from __future__ import annotations

import http.server
import json
import socketserver
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zipfile import ZipFile

import pytest

from tests.nse_mini import MiniArchive, filing, mini_archive, taxonomy_files
from xbrlkit import cli
from xbrlkit.config import DEFAULT_USER_AGENT, Config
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


@pytest.fixture
def site(tmp_path: Path) -> Iterator[tuple[Path, str]]:
  """A folder served over HTTP on this machine, and its base URL."""
  folder = tmp_path / "site"
  folder.mkdir()
  handler = partial(http.server.SimpleHTTPRequestHandler, directory=str(folder))
  with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
      yield folder, f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
      httpd.shutdown()


class TestSessionByUrl:
  """A filing loaded by URL goes through the same resolver as a local one."""

  @pytest.mark.parametrize(
    ("schema_ref", "date", "concept"),
    [
      (INDAS_2017, "2018-03-31", "FinanceCosts2018"),
      (INDAS_2020, "2020-03-31", "IndAsOnly"),
      (NBFC_2020, "2020-03-31", "NbfcOnly"),
    ],
  )
  def test_loads_a_filing_from_the_cache(
    self,
    cached: MiniArchive,
    session: FilingSession,
    site: tuple[Path, str],
    schema_ref: str,
    date: str,
    concept: str,
  ) -> None:
    folder, base = site
    _write(folder, filing(schema_ref, date, ("Revenue", concept)))
    url = f"{base}/filing.xml"

    loaded = session.load(url)

    assert _concepts_of_facts(loaded.model.facts) == sorted(["Revenue", concept])
    assert loaded.missing_taxonomy is None
    assert loaded.read_from == {"kind": "url", "url": url}
    assert loaded.model.filing.report_uri == url
    assert [p.name for p in folder.iterdir()] == ["filing.xml"]

  def test_the_first_load_says_what_to_do(
    self, mini: MiniArchive, session: FilingSession, site: tuple[Path, str]
  ) -> None:
    folder, base = site
    _write(folder, filing(INDAS_2020, "2020-03-31"))

    with pytest.raises(SourceError) as excinfo:
      session.load(f"{base}/filing.xml")

    message = str(excinfo.value)
    assert "Ind AS, 2020-03-31" in message
    assert mini.archive.url in message and mini.archive.page in message
    assert "xbrlkit cache taxonomy add <zip>" in message
    taxonomy_cache.add(mini.path, config=session.config)
    assert session.load(f"{base}/filing.xml").model.facts

  def test_a_refused_selection_is_a_source_error(
    self, cached: MiniArchive, session: FilingSession, site: tuple[Path, str]
  ) -> None:
    folder, base = site
    _write(folder, filing("in-bse-fin-2019-03-31.xsd", "2019-03-31"))

    with pytest.raises(SourceError, match="no registered taxonomy"):
      session.load(f"{base}/filing.xml")

  def test_a_package_keeps_its_own_packages(
    self,
    mini: MiniArchive,
    session: FilingSession,
    site: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
  ) -> None:
    """A results filing in a taxonomy package fetched by URL, with nothing
    cached: the package goes to the resolver, which passes it through."""
    import xbrlkit.parse as parse_package

    seen: list[tuple[list[Any], taxonomy_resolver.Resolution]] = []
    real = taxonomy_resolver.registry_packages

    @contextmanager
    def spy(
      target: Any, *, packages: Any = (), **kwargs: Any
    ) -> Iterator[taxonomy_resolver.Resolution]:
      with real(target, packages=packages, **kwargs) as resolved:
        seen.append((list(packages), resolved))
        yield resolved

    monkeypatch.setattr(parse_package, "registry_packages", spy, raising=False)
    folder, base = site
    members: dict[str, str] = {
      "pkg/META-INF/taxonomyPackage.xml": (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<tp:taxonomyPackage xml:lang="en" '
        'xmlns:tp="http://xbrl.org/2016/taxonomy-package">\n'
        "  <tp:identifier>urn:example:mine</tp:identifier>\n"
        "  <tp:name>Mine</tp:name>\n"
        "  <tp:version>1</tp:version>\n"
        "</tp:taxonomyPackage>\n"
      ),
      "pkg/reports/filing.xml": filing(INDAS_2020, "2020-03-31"),
    }
    for relative, content in taxonomy_files(mini.taxonomy("indas-2020-03-31")).items():
      members[f"pkg/reports/{relative}"] = content
    with ZipFile(folder / "filing.zip", "w") as zf:
      for name, content in members.items():
        zf.writestr(name, content)

    loaded = session.load(f"{base}/filing.zip")

    assert _concepts_of_facts(loaded.model.facts) == ["Revenue"]
    [(packages, resolved)] = seen
    assert [Path(p).name for p in packages] == ["filing.zip"]
    assert resolved.packages == packages
    assert resolved.taxonomy is None

  @pytest.mark.parametrize(
    "text",
    [
      # Someone else's taxonomy under a relative name.
      filing("acme-2025.xsd", "2020-03-31").replace(
        "http://www.bseindia.com/xbrl/fin/", "http://acme.example/"
      ),
      # An absolute schemaRef is Arelle's to resolve.
      filing(f"https://example.invalid/{INDAS_2020}", "2020-03-31"),
    ],
  )
  def test_any_other_filing_is_still_loaded_from_its_url(
    self,
    cached: MiniArchive,
    session: FilingSession,
    site: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
    text: str,
  ) -> None:
    """Arelle is handed the URL, as before: relative references in such a
    filing are resolved against where it was published."""
    targets: list[Any] = []

    class Stop(Exception):
      pass

    def parse(target: Any, **kwargs: Any) -> Any:
      targets.append(target)
      raise Stop

    monkeypatch.setattr(session, "_parse", parse)
    folder, base = site
    _write(folder, text)
    url = f"{base}/filing.xml"

    with pytest.raises(Stop):
      session.load(url)

    assert targets == [url]

  # -- review of #142 ----------------------------------------------------------

  def test_a_url_that_answers_404_gives_arelles_message_and_what_to_do(
    self, cached: MiniArchive, session: FilingSession, site: tuple[Path, str]
  ) -> None:
    """The failed fetch does not end the load: Arelle is asked, and when it
    cannot load the URL either the message says what to do."""
    _, base = site
    url = f"{base}/filing.xml"

    with pytest.raises(SourceError) as excinfo:
      session.load(url)

    message = str(excinfo.value)
    assert message.startswith(("Arelle could not load", "filing.xml is XBRL, but"))
    assert "404" in message
    assert "in a browser" in message and "load the saved file from disk" in message
    assert not list(session._tmp.glob("url-*"))

  def test_offline_a_url_arelle_holds_in_its_cache_still_loads(
    self, mini: MiniArchive, session: FilingSession, site: tuple[Path, str]
  ) -> None:
    """The host answers 404, so the fetch fails; Arelle, offline, still serves
    the filing and the taxonomy beside it from its own cache, as it did before
    the fetch was added."""
    from xbrlkit.parse import arelle_load

    folder, base = site
    url = f"{base}/filing.xml"
    cntlr = arelle_load._build_controller(
      session.config.arelle_cache_dir, offline=True, config=session.config
    )
    try:
      held = Path(cntlr.webCache.urlToCacheFilepath(url))
    finally:
      arelle_load.close(cntlr)
    _write(held.parent, filing(INDAS_2020, "2020-03-31", ("Revenue", "IndAsOnly")))
    for relative, content in taxonomy_files(mini.taxonomy("indas-2020-03-31")).items():
      _write((held.parent / relative).parent, content, Path(relative).name)
    assert session.config.arelle_offline

    loaded = session.load(url)

    assert _concepts_of_facts(loaded.model.facts) == ["IndAsOnly", "Revenue"]
    assert list(folder.iterdir()) == []

  def test_no_copy_is_left_when_the_resolver_does_not_take_it(
    self,
    cached: MiniArchive,
    session: FilingSession,
    site: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
  ) -> None:
    seen: list[list[str]] = []

    class Stop(Exception):
      pass

    def parse(target: Any, **kwargs: Any) -> Any:
      seen.append([p.name for p in session._tmp.glob("url-*")])
      raise Stop

    monkeypatch.setattr(session, "_parse", parse)
    folder, base = site
    _write(
      folder,
      filing("acme-2025.xsd", "2020-03-31").replace(
        "http://www.bseindia.com/xbrl/fin/", "http://acme.example/"
      ),
    )

    with pytest.raises(Stop):
      session.load(f"{base}/filing.xml")

    assert seen == [[]]
    assert not list(session._tmp.glob("url-*"))

  def test_a_refused_url_load_says_to_download_the_filing(
    self, cached: MiniArchive, session: FilingSession, site: tuple[Path, str]
  ) -> None:
    folder, base = site
    _write(folder, filing("in-bse-fin-2019-03-31.xsd", "2019-03-31"))

    with pytest.raises(SourceError) as excinfo:
      session.load(f"{base}/filing.xml?sig=secret")

    message = str(excinfo.value)
    assert "no registered taxonomy" in message
    assert (
      f"download the filing from {base}/filing.xml and load the saved file "
      "from disk" in message
    )
    assert "secret" not in message
    assert "beside the filing." not in message
    assert not list(session._tmp.glob("url-*"))

  def test_a_refused_local_load_keeps_its_message(
    self, cached: MiniArchive, session: FilingSession, tmp_path: Path
  ) -> None:
    path = _write(tmp_path / "local", filing("in-bse-fin-2019-03-31.xsd", "2019-03-31"))

    with pytest.raises(SourceError) as excinfo:
      session.load(str(path))

    message = str(excinfo.value)
    assert "put that taxonomy's files beside the filing." in message
    assert "download" not in message

  def test_a_url_with_a_query_string(
    self, cached: MiniArchive, session: FilingSession, site: tuple[Path, str]
  ) -> None:
    folder, base = site
    _write(folder, filing(INDAS_2020, "2020-03-31", ("Revenue", "IndAsOnly")))
    url = f"{base}/filing.xml?download=1&sig=abc"

    loaded = session.load(url)

    assert _concepts_of_facts(loaded.model.facts) == ["IndAsOnly", "Revenue"]
    assert loaded.missing_taxonomy is None
    assert loaded.model.filing.report_uri == url
    assert not list(session._tmp.glob("url-*"))

  def test_unload_after_a_url_load(
    self, cached: MiniArchive, session: FilingSession, site: tuple[Path, str]
  ) -> None:
    folder, base = site
    _write(folder, filing(INDAS_2020, "2020-03-31", ("Revenue", "IndAsOnly")))
    url = f"{base}/filing.xml"
    loaded = session.load(url)

    assert session.unload(loaded.id) == loaded.id

    with pytest.raises(SourceError, match="No filing is loaded"):
      session.get()
    assert not list(session._tmp.glob("url-*"))
    assert session.load(url).model.facts

  def test_the_fetch_does_not_send_the_declared_identity(
    self, cached: MiniArchive, tmp_path: Path
  ) -> None:
    """The identity declared for the SEC stays with the SEC: the fetch sends
    xbrlkit's default User-Agent, as the NSE taxonomy fetch does."""
    folder = tmp_path / "site-ua"
    _write(folder, filing(INDAS_2020, "2020-03-31"))
    seen: list[str | None] = []

    class Recording(http.server.SimpleHTTPRequestHandler):
      def do_GET(self) -> None:  # noqa: N802 - the handler's name
        seen.append(self.headers.get("User-Agent"))
        super().do_GET()

    held = FilingSession(
      Config(arelle_offline=True, user_agent="Jane Filer jane@example.com")
    )
    handler = partial(Recording, directory=str(folder))
    with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
      threading.Thread(target=httpd.serve_forever, daemon=True).start()
      try:
        held.load(f"http://127.0.0.1:{httpd.server_address[1]}/filing.xml")
      finally:
        httpd.shutdown()
        held.close()

    assert seen == [DEFAULT_USER_AGENT]

  def test_a_host_that_never_answers_is_given_up_on_early(
    self, session: FilingSession, monkeypatch: pytest.MonkeyPatch
  ) -> None:
    """A host that accepts the connection and says nothing, as NSE's does to a
    scripted request: the fetch waits its own short timeout, not the minute a
    download is given, before the URL is Arelle's to load."""
    import socket
    import time

    from xbrlkit.serve import session as session_module

    assert session_module._RESOLVER_FETCH_TIMEOUT <= 15
    monkeypatch.setattr(session_module, "_RESOLVER_FETCH_TIMEOUT", 0.5)
    waited: list[float] = []

    class Stop(Exception):
      pass

    def parse(target: Any, **kwargs: Any) -> Any:
      waited.append(time.monotonic() - started)
      raise Stop

    monkeypatch.setattr(session, "_parse", parse)
    with socket.socket() as silent:
      silent.bind(("127.0.0.1", 0))
      silent.listen()
      url = f"http://127.0.0.1:{silent.getsockname()[1]}/filing.xml"
      started = time.monotonic()
      with pytest.raises(Stop):
        session.load(url)

    assert len(waited) == 1 and waited[0] < 10
    assert not list(session._tmp.glob("url-*"))
