"""The NSE results taxonomies xbrlkit knows how to resolve. Data only.

Indian exchange results filings name their schema by a bare file name
(``Ind-AS_entry_point_2020-03-31.xsd``), with no URL to fetch it from. This
registry says which taxonomy that name means and where its files are inside the
one archive NSE publishes them in. Nothing of NSE's is shipped here: only the
archive's address, its SHA-256, and names of files inside it. The archive is
cached by :mod:`xbrlkit.parse.taxonomy_cache`.

The address carries a date stamp, so NSE will replace the file at some point.
A download that does not match the pinned hash is refused; this registry is then
updated on purpose.

Only taxonomies a real filing has verified are listed. Another family is another
:class:`Taxonomy` record.

The integrated filing (Finance) taxonomies, ``in-capmkt``, give one bare name
(``in-capmkt-ent-2026-01-31.xsd``) to four families whose files differ, so a
record of theirs also carries the entry point's namespace, which the filing
declares and which names the family. NSE's file name for a filing does not.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Archive:
  """A published zip of taxonomies, pinned by its SHA-256."""

  name: str
  url: str
  sha256: str
  # The page a person downloads the archive from in a browser.
  page: str


@dataclass(frozen=True)
class Taxonomy:
  """One taxonomy inside an archive, and the ``schemaRef`` names selecting it."""

  # Also the taxonomy's folder name in the cache.
  key: str
  title: str
  family: str
  archive: Archive
  # The zip inside the archive (``None``: the archive is the taxonomy's own
  # zip), and the taxonomy's folder inside that zip (``""``: its root).
  inner_zip: str | None
  folder: str
  # The entry point's path inside that folder.
  entry: str
  # The bare file names a filing's schemaRef may use for it: the entry file,
  # and any older name that loads against the same taxonomy.
  schema_refs: tuple[str, ...]
  # When set, a filing selects this record only if it also declares this
  # namespace: for names that more than one family uses.
  namespace: str | None = None


NSE_TAXONOMY_ARCHIVES = Archive(
  name="Taxonomy Archives",
  url=(
    "https://nsearchives.nseindia.com//web/mediaattachment/2026-07/"
    "Taxonomy_Archives_20260731164437.zip"
  ),
  sha256="b5fcb7e20e3bee034c58c45af8f19a3425d7a524938b5c09190a6651043ff182",
  page="https://www.nseindia.com/static/companies-listing/xbrl-information",
)

# A filing declaring a namespace under this prefix is a financial-results filing
# in one of these taxonomies, registered here or not.
RESULTS_NAMESPACE_PREFIX = "http://www.bseindia.com/xbrl/fin/"
# Likewise for an integrated filing (Finance): the prefix of the entry point's
# namespace, ``<prefix><family>/<date>/in-capmkt/in-capmkt-ent``.
INTEGRATED_NAMESPACE_PREFIX = "http://www.sebi.gov.in/xbrl/IntegratedFinance_"

_IND_AS_ZIP = "Taxonomy Archives/Financial result - Ind AS.zip"
_NBFC_ZIP = "Taxonomy Archives/Financial result - NBFC.zip"

# The page NSE lists the 2026 integrated filing packages on.
_NSE_XBRL_PAGE = "https://www.nseindia.com/companies-listing/xbrl-information"

# Family as in the namespace: the name NSE gives it in the 2025 archive, and the
# 2026 package's file name and SHA-256.
_INTEGRATED = (
  (
    "IndAS",
    "Ind As",
    "Taxonomy_Integrated_Filing_Finance_IndAS_20261125173619",
    "690fa57d8e6c50297bd79cc2a7e42775ea5005c985d77b1c38bcd042962c15f5",
  ),
  (
    "Banking",
    "Banking",
    "Taxonomy_Integrated_Filing_Finance_Banking_20261125175019",
    "37a2b001d26b955e2d4e47e038887a569c3d723bbb4202ba4411c2e5e65260f9",
  ),
  (
    "NBFC",
    "NBFC",
    "Taxonomy_Integrated_Filing_Finance_NBFC_20261125175214",
    "64be51c31c3858342b8650bbbb6ec0f894c7b2fa8a13bed5906cea05c7193073",
  ),
  (
    "OtherThanBank",
    "Other Than Bank",
    "Taxonomy_Integrated_Filing_Finance_Other_Than_Banks_20261125173722",
    "fcb8254212c771e951b6633a5e95d747770af9a62cd3859c5be69688310efb13",
  ),
)


def _integrated(
  family: str, date: str, archive: Archive, inner_zip: str | None, folder: str
) -> Taxonomy:
  return Taxonomy(
    key=f"in-capmkt-{family.lower()}-{date}",
    title=f"NSE integrated filing (Finance), {family}, {date}",
    family=family,
    archive=archive,
    inner_zip=inner_zip,
    folder=folder,
    entry=f"IntegratedFinance_{family}/in-capmkt-ent-{date}.xsd",
    schema_refs=(f"in-capmkt-ent-{date}.xsd",),
    namespace=(f"{INTEGRATED_NAMESPACE_PREFIX}{family}/{date}/in-capmkt/in-capmkt-ent"),
  )


# 2025-01-31: inside the pinned "Taxonomy Archives", one inner zip per family.
_INTEGRATED_2025 = tuple(
  _integrated(
    family,
    "2025-01-31",
    NSE_TAXONOMY_ARCHIVES,
    f"Taxonomy Archives/Integrated filing (Finance) - {name}.zip",
    f"Integrated filing (Finance) - {name}/"
    f"Integrated filing (Finance) _{name}_2025-01-31",
  )
  for family, name, _, _ in _INTEGRATED
)

# 2026-01-31: one zip per family, which is the taxonomy package itself.
_INTEGRATED_2026 = tuple(
  _integrated(
    family,
    "2026-01-31",
    Archive(
      name=file_name,
      url=(
        f"https://nsearchives.nseindia.in//web/mediaattachment/2026-11/{file_name}.zip"
      ),
      sha256=sha256,
      page=_NSE_XBRL_PAGE,
    ),
    None,
    "",
  )
  for family, _, file_name, sha256 in _INTEGRATED
)

TAXONOMIES: tuple[Taxonomy, ...] = (
  Taxonomy(
    key="indas-2018-03-31",
    title="NSE financial results, Ind AS, 2018-03-31",
    family="Ind AS",
    archive=NSE_TAXONOMY_ARCHIVES,
    inner_zip=_IND_AS_ZIP,
    folder="Financial result - Ind AS/Ind AS Taxonomy_2018-03-31",
    entry="Ind-AS_entry_point_2018-03-31.xsd",
    schema_refs=(
      "Ind-AS_entry_point_2018-03-31.xsd",
      # Filings name a 2017 entry point that loads against the 2018 taxonomy.
      "Ind-AS_entry_point_2017-03-31.xsd",
    ),
  ),
  Taxonomy(
    key="indas-2020-03-31",
    title="NSE financial results, Ind AS, 2020-03-31",
    family="Ind AS",
    archive=NSE_TAXONOMY_ARCHIVES,
    inner_zip=_IND_AS_ZIP,
    folder="Financial result - Ind AS/Ind AS Taxonomy_2020-03-31",
    entry="Ind-AS_entry_point_2020-03-31.xsd",
    schema_refs=("Ind-AS_entry_point_2020-03-31.xsd",),
  ),
  Taxonomy(
    key="nbfc-2020-03-31",
    title="NSE financial results, NBFC, 2020-03-31",
    family="NBFC",
    archive=NSE_TAXONOMY_ARCHIVES,
    inner_zip=_NBFC_ZIP,
    folder="Financial result - NBFC/NBFC Taxonomy_2020-03-31",
    entry="in-bse-fin-2020-03-31.xsd",
    # The Ind AS 2020 folder holds a file of this name too; a filing that names
    # it in its schemaRef is an NBFC filing.
    schema_refs=("in-bse-fin-2020-03-31.xsd",),
  ),
  *_INTEGRATED_2025,
  *_INTEGRATED_2026,
)

__all__ = (
  "INTEGRATED_NAMESPACE_PREFIX",
  "NSE_TAXONOMY_ARCHIVES",
  "RESULTS_NAMESPACE_PREFIX",
  "TAXONOMIES",
  "Archive",
  "Taxonomy",
)
