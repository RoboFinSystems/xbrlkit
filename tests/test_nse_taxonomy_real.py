"""A synthetic filing for each registered name, against the real taxonomies.

NSE's files are not in this repo, so these skip unless the archive is in the
cache (``xbrlkit cache taxonomy add <zip>``). The concept each filing tags is
read from the cached schema at run time.
"""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree

import pytest

from xbrlkit.config import Config
from xbrlkit.parse import close, load_model, nse_registry, taxonomy_cache
from xbrlkit.parse.nse_registry import Taxonomy
from xbrlkit.parse.taxonomy_resolver import read_taxonomy, registry_packages

_XSD = "{http://www.w3.org/2001/XMLSchema}"
_PERIOD_TYPE = "{http://www.xbrl.org/2003/instance}periodType"

NAMES = [(t, name) for t in nse_registry.TAXONOMIES for name in t.schema_refs]


def _a_string_concept(folder: Path, files: list[str]) -> tuple[str, str]:
  """(namespace, name) of a reportable text concept the taxonomy declares."""
  for relative in files:
    root = ElementTree.parse(folder / relative).getroot()
    if root.tag != f"{_XSD}schema":
      continue
    for element in root.findall(f"{_XSD}element"):
      if (
        element.get("type", "").endswith(":stringItemType")
        and element.get(_PERIOD_TYPE) == "duration"
        and element.get("abstract") != "true"
      ):
        return root.get("targetNamespace", ""), element.get("name", "")
  raise AssertionError(f"no text concept in {folder}")


@pytest.mark.parametrize(
  ("taxonomy", "schema_ref"), NAMES, ids=[f"{t.key}:{name}" for t, name in NAMES]
)
def test_a_synthetic_filing_loads(
  taxonomy: Taxonomy, schema_ref: str, tmp_path: Path
) -> None:
  config = Config(arelle_offline=True, taxonomy_fetch=False)
  if not taxonomy_cache.is_cached(taxonomy, config):
    pytest.skip(f"{taxonomy.title} is not in the cache")
  folder = taxonomy_cache.taxonomy_dir(taxonomy, config)
  files, _, concepts = read_taxonomy(folder, taxonomy.entry)
  namespace, name = _a_string_concept(folder, files)
  # An in-capmkt filing names its family by declaring the entry point's namespace.
  declared = f' xmlns:ent="{taxonomy.namespace}"' if taxonomy.namespace else ""
  report = tmp_path / "filing.xml"
  report.write_text(
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
    'xmlns:link="http://www.xbrl.org/2003/linkbase" '
    'xmlns:xlink="http://www.w3.org/1999/xlink" '
    f'xmlns:t="{namespace}"{declared}>\n'
    f'<link:schemaRef xlink:type="simple" xlink:href="{schema_ref}"/>\n'
    '<xbrli:context id="d"><xbrli:entity>'
    '<xbrli:identifier scheme="http://example.invalid">1</xbrli:identifier>'
    "</xbrli:entity><xbrli:period><xbrli:startDate>2020-04-01</xbrli:startDate>"
    "<xbrli:endDate>2020-06-30</xbrli:endDate></xbrli:period></xbrli:context>\n"
    f'<t:{name} contextRef="d">made up</t:{name}>\n'
    "</xbrli:xbrl>\n",
    encoding="utf-8",
  )

  with registry_packages(report, config=config) as resolved:
    mx = load_model(
      report,
      tmp_path / "arelle",
      offline=True,
      packages=resolved.packages,
      config=config,
    )
  try:
    resolved.check(mx)
    assert resolved.taxonomy == taxonomy
    assert len(concepts) > 100
    assert len(mx.undefinedFacts) == 0
    assert [f.concept is not None for f in mx.facts] == [True]
    errors = [str(e) for e in mx.errors]
    assert not [e for e in errors if "IOerror" in e or "FileNotLoadable" in e], errors
  finally:
    close(mx.modelManager.cntlr)
