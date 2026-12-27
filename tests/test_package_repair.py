"""A package whose manifest Arelle refuses still gets its catalog applied.

Arelle validates ``META-INF/taxonomyPackage.xml`` and rejects the whole
package on any error in it. First-year ESEF packages often carry one in what
describes the publisher, and without the catalog the filer's own schema is
looked for on the filer's website.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from xbrlkit.parse import arelle_load
from xbrlkit.parse.arelle_load import LoadState, _repaired_package

MANIFEST = "acme-2020-12-31/META-INF/taxonomyPackage.xml"
CATALOG = "acme-2020-12-31/META-INF/catalog.xml"
SCHEMA = "acme-2020-12-31/www.acme.example/2020/acme-2020.xsd"

BAD_MANIFEST = (
  '<tp:taxonomyPackage xmlns:tp="http://xbrl.org/2016/taxonomy-package" xml:lang="en">'
  "<tp:identifier>http://www.acme.example/2020</tp:identifier>"
  "<tp:name>Acme 2020</tp:name>"
  "<tp:publisherCountry>Suomi</tp:publisherCountry>"
  "</tp:taxonomyPackage>"
)
CATALOG_XML = (
  '<catalog xmlns="urn:oasis:names:tc:entity:xmlns:xml:catalog">'
  '<rewriteURI rewritePrefix="../www.acme.example/2020/" '
  'uriStartString="http://www.acme.example/2020/"/>'
  "</catalog>"
)
SCHEMA_XML = '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>'


def _package(folder: Path, manifest: str = BAD_MANIFEST) -> Path:
  path = folder / "acme-2020-12-31.zip"
  with zipfile.ZipFile(path, "w") as zf:
    zf.writestr(MANIFEST, manifest)
    zf.writestr(CATALOG, CATALOG_XML)
    zf.writestr(SCHEMA, SCHEMA_XML)
    zf.writestr("acme-2020-12-31/reports/acme.xhtml", "<html/>")
  return path


def test_the_copy_replaces_the_manifest_and_nothing_else(tmp_path: Path) -> None:
  package = _package(tmp_path)
  state = LoadState()
  repaired = _repaired_package(package, state)
  assert repaired is not None and repaired != package
  assert repaired.name == package.name
  with zipfile.ZipFile(package) as before, zipfile.ZipFile(repaired) as after:
    assert after.namelist() == before.namelist()
    for name in before.namelist():
      if name == MANIFEST:
        manifest = after.read(name).decode()
        assert "publisherCountry" not in manifest
        assert (
          "<tp:identifier>" in manifest
          and "<tp:name>acme-2020-12-31</tp:name>" in manifest
        )
      else:
        assert after.read(name) == before.read(name)
  # The folder is the load's to remove.
  assert state.temp_dirs == [repaired.parent]


def test_what_is_not_a_package_archive_is_left_alone(tmp_path: Path) -> None:
  state = LoadState()
  manifest = tmp_path / "META-INF" / "taxonomyPackage.xml"
  manifest.parent.mkdir()
  manifest.write_text(BAD_MANIFEST)
  assert _repaired_package(manifest, state) is None  # a manifest in a folder
  assert _repaired_package(tmp_path / "gone.zip", state) is None
  plain = tmp_path / "plain.zip"
  with zipfile.ZipFile(plain, "w") as zf:
    zf.writestr("report.xhtml", "<html/>")
  assert _repaired_package(plain, state) is None  # a zip with no manifest
  assert state.temp_dirs == []


def test_a_refused_package_is_registered_from_its_repaired_copy(
  tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
  from arelle import PackageManager

  package = _package(tmp_path)
  cntlr = arelle_load._build_controller(tmp_path / "cache", offline=True)
  try:
    arelle_load._register_packages(cntlr, [package])
    assert PackageManager.isMappedUrl("http://www.acme.example/2020/acme-2020.xsd")
    mapped = PackageManager.mappedUrl("http://www.acme.example/2020/acme-2020.xsd")
    assert mapped is not None and mapped.replace("\\", "/").endswith(SCHEMA)
    folders = list(arelle_load.load_state(cntlr).temp_dirs)
    assert len(folders) == 1 and folders[0].is_dir()
  finally:
    arelle_load.close(cntlr)
    PackageManager.reset()
  assert not folders[0].exists()


def test_a_valid_package_is_registered_as_it_is(tmp_path: Path) -> None:
  from arelle import PackageManager

  good = BAD_MANIFEST.replace(
    "<tp:publisherCountry>Suomi</tp:publisherCountry>",
    "<tp:publisherCountry>FI</tp:publisherCountry>",
  )
  package = _package(tmp_path, good)
  cntlr = arelle_load._build_controller(tmp_path / "cache", offline=True)
  try:
    arelle_load._register_packages(cntlr, [package])
    assert PackageManager.isMappedUrl("http://www.acme.example/2020/acme-2020.xsd")
    assert arelle_load.load_state(cntlr).temp_dirs == []
  finally:
    arelle_load.close(cntlr)
    PackageManager.reset()
