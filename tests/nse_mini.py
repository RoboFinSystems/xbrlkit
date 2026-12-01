"""Made-up mini taxonomies in the shapes of the registered NSE ones.

Every schema, linkbase and filing here is written by this module; only the file
names, folder names and namespaces are the real ones, which the registry already
holds. The shapes copied: one file name and namespace in two families, a bare
``schemaRef``, an entry point that imports by relative path, a 2017 entry-point
name that loads against 2018, and (in the 2018 types schema) the bare
``xbrl-instance-2003-12-31.xsd`` import.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass, replace
from pathlib import Path
from zipfile import ZipFile

from xbrlkit.parse import nse_registry
from xbrlkit.parse.nse_registry import Archive, Taxonomy

BASE = "http://www.bseindia.com/xbrl/fin"
PAGE = "https://example.invalid/xbrl-page"
INSTANCE_XSD = "http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd"
BARE_INSTANCE_XSD = "xbrl-instance-2003-12-31.xsd"

# Concepts each taxonomy declares. ``Revenue`` is in all of them.
CONCEPTS = {
  "indas-2018-03-31": ("Revenue", "FinanceCosts2018"),
  "indas-2020-03-31": ("Revenue", "IndAsOnly"),
  "nbfc-2020-03-31": ("Revenue", "NbfcOnly"),
}
DATES = {
  "indas-2018-03-31": "2018-03-31",
  "indas-2020-03-31": "2020-03-31",
  "nbfc-2020-03-31": "2020-03-31",
}

_SCHEMA_HEAD = (
  '<?xml version="1.0" encoding="utf-8"?>\n'
  '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"'
  ' xmlns:xbrli="http://www.xbrl.org/2003/instance"'
  ' xmlns:link="http://www.xbrl.org/2003/linkbase"'
  ' xmlns:xlink="http://www.w3.org/1999/xlink"'
)

_LINKBASE_HEAD = (
  '<?xml version="1.0" encoding="utf-8"?>\n'
  '<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"'
  ' xmlns:xlink="http://www.w3.org/1999/xlink">\n'
)


def _linkbase_refs(*hrefs: str) -> str:
  refs = "".join(
    f'<link:linkbaseRef xlink:type="simple" xlink:href="{href}"'
    ' xlink:arcrole="http://www.w3.org/1999/xlink/properties/linkbase"/>'
    for href in hrefs
  )
  return f"<xs:annotation><xs:appinfo>{refs}</xs:appinfo></xs:annotation>"


def _types_schema(date: str, instance_location: str) -> str:
  namespace = f"{BASE}/{date}/in-bse-fin-types"
  return (
    f'{_SCHEMA_HEAD} xmlns:t="{namespace}" targetNamespace="{namespace}">\n'
    '<xs:import namespace="http://www.xbrl.org/2003/instance"'
    f' schemaLocation="{instance_location}"/>\n'
    '<xs:complexType name="flowItemType"><xs:simpleContent>'
    '<xs:restriction base="xbrli:stringItemType">'
    '<xs:enumeration value="Direct"/><xs:enumeration value="Indirect"/>'
    "</xs:restriction></xs:simpleContent></xs:complexType>\n"
    "</xs:schema>\n"
  )


def _concept_schema(date: str, concepts: tuple[str, ...]) -> str:
  namespace = f"{BASE}/{date}/in-bse-fin"
  types = f"{BASE}/{date}/in-bse-fin-types"
  monetary = "".join(
    f'<xs:element name="{name}" id="in-bse-fin_{name}"'
    ' type="xbrli:monetaryItemType" substitutionGroup="xbrli:item"'
    ' nillable="true" xbrli:periodType="duration"/>\n'
    for name in concepts
  )
  return (
    f'{_SCHEMA_HEAD} xmlns:t="{types}" targetNamespace="{namespace}"'
    ' elementFormDefault="qualified">\n'
    + _linkbase_refs(f"in-bse-fin-label-{date}.xml")
    + '<xs:import namespace="http://www.xbrl.org/2003/instance"'
    f' schemaLocation="{INSTANCE_XSD}"/>\n'
    f'<xs:import namespace="{types}" schemaLocation="in-bse-fin-types-{date}.xsd"/>\n'
    + monetary
    + '<xs:element name="CashFlowType" id="in-bse-fin_CashFlowType"'
    ' type="t:flowItemType" substitutionGroup="xbrli:item" nillable="true"'
    ' xbrli:periodType="duration"/>\n'
    "</xs:schema>\n"
  )


def _label_linkbase(date: str) -> str:
  return (
    _LINKBASE_HEAD + '<link:labelLink xlink:type="extended"'
    ' xlink:role="http://www.xbrl.org/2003/role/link">\n'
    '<link:loc xlink:type="locator" xlink:label="c"'
    f' xlink:href="in-bse-fin-{date}.xsd#in-bse-fin_Revenue"/>\n'
    '<link:label xlink:type="resource" xlink:label="l" xml:lang="en"'
    ' xlink:role="http://www.xbrl.org/2003/role/label">Made-up revenue</link:label>\n'
    '<link:labelArc xlink:type="arc" xlink:from="c" xlink:to="l"'
    ' xlink:arcrole="http://www.xbrl.org/2003/arcrole/concept-label"/>\n'
    "</link:labelLink></link:linkbase>\n"
  )


def _presentation_linkbase(date: str, concepts: tuple[str, ...]) -> str:
  # In a subfolder, pointing back up at the concept schema.
  href = f"../in-bse-fin-{date}.xsd#in-bse-fin_"
  parent, child = concepts[0], concepts[1]
  return (
    _LINKBASE_HEAD + '<link:presentationLink xlink:type="extended"'
    ' xlink:role="http://www.xbrl.org/2003/role/link">\n'
    f'<link:loc xlink:type="locator" xlink:label="p" xlink:href="{href}{parent}"/>\n'
    f'<link:loc xlink:type="locator" xlink:label="c" xlink:href="{href}{child}"/>\n'
    '<link:presentationArc xlink:type="arc" xlink:from="p" xlink:to="c"'
    ' xlink:arcrole="http://www.xbrl.org/2003/arcrole/parent-child" order="1"/>\n'
    "</link:presentationLink></link:linkbase>\n"
  )


def taxonomy_files(taxonomy: Taxonomy) -> dict[str, str]:
  """The files of one made-up taxonomy, by their path inside its folder."""
  date = DATES[taxonomy.key]
  concepts = CONCEPTS[taxonomy.key]
  instance = BARE_INSTANCE_XSD if date == "2018-03-31" else INSTANCE_XSD
  files = {
    f"in-bse-fin-types-{date}.xsd": _types_schema(date, instance),
    f"in-bse-fin-label-{date}.xml": _label_linkbase(date),
    f"Presentation/in-bse-fin-pre-{date}.xml": _presentation_linkbase(date, concepts),
    f"in-bse-fin-{date}.xsd": _concept_schema(date, concepts),
  }
  presentation = f"./Presentation/in-bse-fin-pre-{date}.xml"
  if taxonomy.entry == f"in-bse-fin-{date}.xsd":
    # The concept schema is the entry point, as in the NBFC folder.
    files[taxonomy.entry] = files[taxonomy.entry].replace(
      "</xs:appinfo>",
      f'<link:linkbaseRef xlink:type="simple" xlink:href="{presentation}"'
      ' xlink:arcrole="http://www.w3.org/1999/xlink/properties/linkbase"/>'
      "</xs:appinfo>",
    )
  else:
    namespace = f"{BASE}/{date}/in-bse-fin/in-bse-fin-ent"
    files[taxonomy.entry] = (
      f'{_SCHEMA_HEAD} targetNamespace="{namespace}">\n'
      + _linkbase_refs(presentation)
      + f'<xs:import namespace="{BASE}/{date}/in-bse-fin"'
      f' schemaLocation="./in-bse-fin-{date}.xsd"/>\n'
      "</xs:schema>\n"
    )
  return files


def zip_bytes(members: dict[str, str | bytes]) -> bytes:
  buffer = io.BytesIO()
  with ZipFile(buffer, "w") as archive:
    for name, content in members.items():
      archive.writestr(name, content)
  return buffer.getvalue()


@dataclass
class MiniArchive:
  """A made-up archive on disk and the registry records that pin it."""

  path: Path
  archive: Archive
  taxonomies: tuple[Taxonomy, ...]

  def taxonomy(self, key: str) -> Taxonomy:
    return next(t for t in self.taxonomies if t.key == key)


def mini_archive(
  folder: Path, extra: dict[str, dict[str, str]] | None = None
) -> MiniArchive:
  """Write the archive into ``folder``. ``extra`` adds members to an inner zip,
  keyed by the inner zip's name."""
  inner: dict[str, dict[str, str]] = {}
  for taxonomy in nse_registry.TAXONOMIES:
    members = inner.setdefault(taxonomy.inner_zip, {})
    for path, content in taxonomy_files(taxonomy).items():
      members[f"{taxonomy.folder}/{path}"] = content
  for name, members in (extra or {}).items():
    inner[name].update(members)
  # A folder the registry does not list, which a cache must leave alone.
  inner[nse_registry.TAXONOMIES[0].inner_zip][
    "Financial result - Ind AS/Ind AS Taxonomy_2019-03-30/unlisted.xsd"
  ] = "<unlisted/>"
  data = zip_bytes({name: zip_bytes(dict(m)) for name, m in inner.items()})
  folder.mkdir(parents=True, exist_ok=True)
  path = folder / "mini_archive.zip"
  path.write_bytes(data)
  archive = Archive(
    name="Taxonomy Archives",
    url=path.resolve().as_uri(),
    sha256=hashlib.sha256(data).hexdigest(),
    page=PAGE,
  )
  taxonomies = tuple(replace(t, archive=archive) for t in nse_registry.TAXONOMIES)
  return MiniArchive(path=path, archive=archive, taxonomies=taxonomies)


def filing(
  schema_refs: str | tuple[str, ...],
  date: str,
  concepts: tuple[str, ...] = ("Revenue",),
  extra: str = "",
) -> str:
  """A made-up results instance tagging ``concepts``."""
  refs = (schema_refs,) if isinstance(schema_refs, str) else schema_refs
  links = "".join(
    f'<link:schemaRef xlink:type="simple" xlink:href="{ref}"/>\n' for ref in refs
  )
  facts = "".join(
    f'<in-bse-fin:{name} contextRef="d" unitRef="u" decimals="0">100'
    f"</in-bse-fin:{name}>\n"
    for name in concepts
  )
  return (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"'
    ' xmlns:link="http://www.xbrl.org/2003/linkbase"'
    ' xmlns:xlink="http://www.w3.org/1999/xlink"'
    ' xmlns:iso4217="http://www.xbrl.org/2003/iso4217"'
    f' xmlns:in-bse-fin="{BASE}/{date}/in-bse-fin">\n'
    + links
    + '<xbrli:context id="d"><xbrli:entity>'
    '<xbrli:identifier scheme="http://example.invalid">1</xbrli:identifier>'
    "</xbrli:entity><xbrli:period><xbrli:startDate>2020-04-01</xbrli:startDate>"
    "<xbrli:endDate>2020-06-30</xbrli:endDate></xbrli:period></xbrli:context>\n"
    '<xbrli:unit id="u"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>\n'
    + facts
    + extra
    + "</xbrli:xbrl>\n"
  )
