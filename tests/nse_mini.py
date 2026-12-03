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
  results = [t for t in nse_registry.TAXONOMIES if t.key in CONCEPTS]
  for taxonomy in results:
    assert taxonomy.inner_zip is not None
    members = inner.setdefault(taxonomy.inner_zip, {})
    for path, content in taxonomy_files(taxonomy).items():
      members[f"{taxonomy.folder}/{path}"] = content
  for name, members in (extra or {}).items():
    inner[name].update(members)
  # A folder the registry does not list, which a cache must leave alone.
  inner["Taxonomy Archives/Financial result - Ind AS.zip"][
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
  taxonomies = tuple(replace(t, archive=archive) for t in results)
  return MiniArchive(path=path, archive=archive, taxonomies=taxonomies)


# -- Integrated filings (Finance), in-capmkt ---------------------------------
# The shapes copied from NSE's packages: one bare schemaRef name
# (in-capmkt-ent-<date>.xsd) for every family, the family only in the entry
# point's namespace, a core/ folder whose namespace is shared by the families but
# whose content is not, an entry point one folder down that reaches core/ by
# ``../``, and the package's own META-INF at the zip root (2026) or the taxonomy
# two folders down an inner zip of the pinned archive (2025).

SEBI = "http://www.sebi.gov.in/xbrl"
FAMILIES = ("IndAS", "Banking", "NBFC", "OtherThanBank")
CAPMKT_DATES = ("2025-01-31", "2026-01-31")
CAPMKT_REF = "in-capmkt-ent-{date}.xsd"


def capmkt_namespace(family: str, date: str) -> str:
  """The entry point's namespace, which a filing declares: it names the family."""
  return f"{SEBI}/IntegratedFinance_{family}/{date}/in-capmkt/in-capmkt-ent"


def capmkt_core_namespace(date: str) -> str:
  return f"{SEBI}/{date}/in-capmkt"


def capmkt_concepts(family: str) -> tuple[str, str]:
  """``Revenue`` in every family's core, and one concept only this family's has."""
  return ("Revenue", f"{family}Only")


def capmkt_files(family: str, date: str) -> dict[str, str]:
  """One made-up in-capmkt taxonomy, by path inside the package."""
  core = capmkt_core_namespace(date)
  folder = f"IntegratedFinance_{family}"
  entry = capmkt_namespace(family, date)
  concepts = capmkt_concepts(family)
  elements = "".join(
    f'<xs:element name="{name}" id="in-capmkt_{name}"'
    ' type="xbrli:monetaryItemType" substitutionGroup="xbrli:item"'
    ' nillable="true" xbrli:periodType="duration"/>\n'
    for name in concepts
  )
  return {
    "core/in-capmkt.xsd": (
      f'{_SCHEMA_HEAD} targetNamespace="{core}" elementFormDefault="qualified">\n'
      '<xs:import namespace="http://www.xbrl.org/2003/instance"'
      f' schemaLocation="{INSTANCE_XSD}"/>\n' + elements + "</xs:schema>\n"
    ),
    "core/in-capmkt-lab.xml": (
      _LINKBASE_HEAD + '<link:labelLink xlink:type="extended"'
      ' xlink:role="http://www.xbrl.org/2003/role/link">\n'
      '<link:loc xlink:type="locator" xlink:label="c"'
      ' xlink:href="in-capmkt.xsd#in-capmkt_Revenue"/>\n'
      '<link:label xlink:type="resource" xlink:label="l" xml:lang="en"'
      ' xlink:role="http://www.xbrl.org/2003/role/label">Made-up revenue</link:label>\n'
      '<link:labelArc xlink:type="arc" xlink:from="c" xlink:to="l"'
      ' xlink:arcrole="http://www.xbrl.org/2003/arcrole/concept-label"/>\n'
      "</link:labelLink></link:linkbase>\n"
    ),
    f"{folder}/in-capmkt-pre-{date}.xml": (
      _LINKBASE_HEAD + '<link:presentationLink xlink:type="extended"'
      ' xlink:role="http://www.xbrl.org/2003/role/link">\n'
      '<link:loc xlink:type="locator" xlink:label="p"'
      f' xlink:href="../core/in-capmkt.xsd#in-capmkt_{concepts[0]}"/>\n'
      '<link:loc xlink:type="locator" xlink:label="c"'
      f' xlink:href="../core/in-capmkt.xsd#in-capmkt_{concepts[1]}"/>\n'
      '<link:presentationArc xlink:type="arc" xlink:from="p" xlink:to="c"'
      ' xlink:arcrole="http://www.xbrl.org/2003/arcrole/parent-child" order="1"/>\n'
      "</link:presentationLink></link:linkbase>\n"
    ),
    f"{folder}/{CAPMKT_REF.format(date=date)}": (
      f'{_SCHEMA_HEAD} targetNamespace="{entry}">\n'
      + _linkbase_refs(f"in-capmkt-pre-{date}.xml", "../core/in-capmkt-lab.xml")
      + f'<xs:import namespace="{core}" schemaLocation="../core/in-capmkt.xsd"/>\n'
      "</xs:schema>\n"
    ),
    # NSE's own package files, which the resolver does not use.
    "META-INF/taxonomyPackage.xml": (
      '<?xml version="1.0" encoding="utf-8"?>\n'
      '<tp:taxonomyPackage xmlns:tp="http://xbrl.org/2016/taxonomy-package">'
      f"<tp:identifier>{SEBI}/{date}</tp:identifier></tp:taxonomyPackage>\n"
    ),
    "META-INF/catalog.xml": (
      '<catalog xmlns="urn:oasis:names:tc:entity:xmlns:xml:catalog">'
      f'<rewriteURI rewritePrefix="../" uriStartString="{SEBI}/{date}/"/></catalog>\n'
    ),
  }


def family_and_date(taxonomy: Taxonomy) -> tuple[str, str]:
  """(family, date) out of a registered in-capmkt record's namespace."""
  assert taxonomy.namespace is not None
  family, date = taxonomy.namespace.removeprefix(f"{SEBI}/IntegratedFinance_").split(
    "/"
  )[:2]
  return family, date


@dataclass
class MiniCapmkt:
  """Made-up archives for every registered in-capmkt record, and the records
  pinning them: one archive of inner zips for 2025-01-31, as in NSE's "Taxonomy
  Archives", and one package zip per family for 2026-01-31."""

  taxonomies: tuple[Taxonomy, ...]
  paths: dict[str, Path]

  def taxonomy(self, family: str, date: str) -> Taxonomy:
    return next(t for t in self.taxonomies if family_and_date(t) == (family, date))

  def path(self, taxonomy: Taxonomy) -> Path:
    """The zip ``xbrlkit cache taxonomy add`` takes for ``taxonomy``."""
    return self.paths[taxonomy.archive.sha256]


def mini_capmkt(folder: Path) -> MiniCapmkt:
  """Write the made-up in-capmkt archives into ``folder``."""
  folder.mkdir(parents=True, exist_ok=True)
  records = [t for t in nse_registry.TAXONOMIES if t.namespace is not None]
  # The 2025 records share one archive of inner zips.
  inner: dict[str, dict[str, str | bytes]] = {}
  for t in records:
    if t.inner_zip is not None:
      members = inner.setdefault(t.inner_zip, {})
      for path, content in capmkt_files(*family_and_date(t)).items():
        members[f"{t.folder}/{path}"] = content
  data = zip_bytes({name: zip_bytes(m) for name, m in inner.items()})
  shared = folder / "mini_capmkt_archive.zip"
  shared.write_bytes(data)
  paths = {hashlib.sha256(data).hexdigest(): shared}
  taxonomies: list[Taxonomy] = []
  for t in records:
    if t.inner_zip is None:
      family, date = family_and_date(t)
      package: dict[str, str | bytes] = dict(capmkt_files(family, date))
      package[f"Taxonomy_Integrated Filing Finance ({family}).xlsx"] = b"not a taxonomy"
      data_one = zip_bytes(package)
      path = folder / f"mini_{family}_{date}.zip"
      path.write_bytes(data_one)
      digest = hashlib.sha256(data_one).hexdigest()
      paths[digest] = path
    else:
      path, digest = shared, hashlib.sha256(data).hexdigest()
    archive = Archive(
      name=t.archive.name, url=path.resolve().as_uri(), sha256=digest, page=PAGE
    )
    taxonomies.append(replace(t, archive=archive))
  return MiniCapmkt(taxonomies=tuple(taxonomies), paths=paths)


def capmkt_filing(
  family: str,
  date: str,
  concepts: tuple[str, ...] | None = None,
  *,
  schema_ref: str | None = None,
  declared: tuple[str, ...] | None = None,
) -> str:
  """A made-up integrated filing: the entry point's namespace declared (or the
  ``declared`` ones instead), a bare schemaRef, facts in the core namespace."""
  names = capmkt_concepts(family) if concepts is None else concepts
  ref = schema_ref or CAPMKT_REF.format(date=date)
  namespaces = declared or (capmkt_namespace(family, date),)
  extra = "".join(f' xmlns:ent{i}="{ns}"' for i, ns in enumerate(namespaces))
  facts = "".join(
    f'<in-capmkt:{name} contextRef="d" unitRef="u" decimals="0">100</in-capmkt:{name}>\n'
    for name in names
  )
  return (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"'
    ' xmlns:link="http://www.xbrl.org/2003/linkbase"'
    ' xmlns:xlink="http://www.w3.org/1999/xlink"'
    ' xmlns:iso4217="http://www.xbrl.org/2003/iso4217"'
    f' xmlns:in-capmkt="{capmkt_core_namespace(date)}"{extra}>\n'
    f'<link:schemaRef xlink:type="simple" xlink:href="{ref}"/>\n'
    '<xbrli:context id="d"><xbrli:entity>'
    '<xbrli:identifier scheme="http://example.invalid">1</xbrli:identifier>'
    "</xbrli:entity><xbrli:period><xbrli:startDate>2025-04-01</xbrli:startDate>"
    "<xbrli:endDate>2025-06-30</xbrli:endDate></xbrli:period></xbrli:context>\n"
    '<xbrli:unit id="u"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>\n'
    + facts
    + "</xbrli:xbrl>\n"
  )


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
