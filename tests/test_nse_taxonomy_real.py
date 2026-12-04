"""A synthetic filing for each registered name, against the real taxonomies.

NSE's files are not in this repo, so these skip unless the archive is in the
cache (``xbrlkit cache taxonomy add <zip>``). The concept each filing tags is
read from the cached schema at run time.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from xml.etree import ElementTree

import pytest

from xbrlkit.config import Config
from xbrlkit.parse import close, load_model, nse_registry, taxonomy_cache
from xbrlkit.parse.nse_registry import Taxonomy
from xbrlkit.parse.taxonomy_cache import TaxonomyError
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


_CROSS = [
  # (the filing's family, the family whose record is forced on it)
  ("NBFC", "IndAS"),
  ("IndAS", "Banking"),
]


def _a_concept_only_in(
  folder: Path, files: list[str], absent: frozenset[tuple[str, str]]
) -> tuple[str, str, bool]:
  """(namespace, name, monetary) of a reportable duration concept these files
  declare and ``absent`` does not."""
  for relative in files:
    root = ElementTree.parse(folder / relative).getroot()
    if root.tag != f"{_XSD}schema":
      continue
    namespace = root.get("targetNamespace", "")
    for element in root.findall(f"{_XSD}element"):
      kind = element.get("type", "")
      name = element.get("name", "")
      if (
        (namespace, name) not in absent
        and kind.endswith((":stringItemType", ":monetaryItemType"))
        and element.get(_PERIOD_TYPE) == "duration"
        and element.get("abstract") != "true"
      ):
        return namespace, name, kind.endswith(":monetaryItemType")
  raise AssertionError(f"no concept of {folder} missing from the other family")


@pytest.mark.parametrize(
  ("family", "forced"), _CROSS, ids=[f"{a}-as-{b}" for a, b in _CROSS]
)
def test_a_filing_loaded_against_another_family_is_refused(
  family: str, forced: str, tmp_path: Path
) -> None:
  """The resolver is given only the other family's record (with the filing's
  namespace, so it is selected): every concept of that taxonomy loads, but the
  filing's own concept does not, and the load is refused (#147)."""
  date = "2026-01-31"
  config = Config(arelle_offline=True, taxonomy_fetch=False)
  by_key = {t.key: t for t in nse_registry.TAXONOMIES}
  own = by_key[f"in-capmkt-{family.lower()}-{date}"]
  other = by_key[f"in-capmkt-{forced.lower()}-{date}"]
  for taxonomy in (own, other):
    if not taxonomy_cache.is_cached(taxonomy, config):
      pytest.skip(f"{taxonomy.title} is not in the cache")
  own_folder = taxonomy_cache.taxonomy_dir(own, config)
  own_files, _, _ = read_taxonomy(own_folder, own.entry)
  _, _, other_concepts = read_taxonomy(
    taxonomy_cache.taxonomy_dir(other, config), other.entry
  )
  namespace, name, monetary = _a_concept_only_in(own_folder, own_files, other_concepts)
  if monetary:
    fact = f'<t:{name} contextRef="d" unitRef="u" decimals="0">1</t:{name}>\n'
  else:
    fact = f'<t:{name} contextRef="d">made up</t:{name}>\n'
  report = tmp_path / "filing.xml"
  report.write_text(
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
    'xmlns:link="http://www.xbrl.org/2003/linkbase" '
    'xmlns:xlink="http://www.w3.org/1999/xlink" '
    'xmlns:iso4217="http://www.xbrl.org/2003/iso4217" '
    f'xmlns:t="{namespace}" xmlns:ent="{own.namespace}">\n'
    f'<link:schemaRef xlink:type="simple" xlink:href="{own.schema_refs[0]}"/>\n'
    '<xbrli:context id="d"><xbrli:entity>'
    '<xbrli:identifier scheme="http://example.invalid">1</xbrli:identifier>'
    "</xbrli:entity><xbrli:period><xbrli:startDate>2025-04-01</xbrli:startDate>"
    "<xbrli:endDate>2025-06-30</xbrli:endDate></xbrli:period></xbrli:context>\n"
    '<xbrli:unit id="u"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>\n'
    + fact
    + "</xbrli:xbrl>\n",
    encoding="utf-8",
  )
  wrong = dataclasses.replace(other, namespace=own.namespace)

  with registry_packages(report, config=config, taxonomies=[wrong]) as resolved:
    assert resolved.taxonomy == wrong
    mx = load_model(
      report,
      tmp_path / "arelle",
      offline=True,
      packages=resolved.packages,
      config=config,
    )
  try:
    with pytest.raises(TaxonomyError) as excinfo:
      resolved.check(mx)
  finally:
    close(mx.modelManager.cntlr)

  message = str(excinfo.value)
  assert "1 fact " in message
  assert f"t:{name}" in message
  assert other.title in message
