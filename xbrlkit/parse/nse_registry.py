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
  # The zip inside the archive, and the taxonomy's folder inside that zip.
  inner_zip: str
  folder: str
  entry: str
  # The bare file names a filing's schemaRef may use for it: the entry file,
  # and any older name that loads against the same taxonomy.
  schema_refs: tuple[str, ...]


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

_IND_AS_ZIP = "Taxonomy Archives/Financial result - Ind AS.zip"
_NBFC_ZIP = "Taxonomy Archives/Financial result - NBFC.zip"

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
)

__all__ = (
  "NSE_TAXONOMY_ARCHIVES",
  "RESULTS_NAMESPACE_PREFIX",
  "TAXONOMIES",
  "Archive",
  "Taxonomy",
)
