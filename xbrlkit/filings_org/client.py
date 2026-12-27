"""The public index of filings that are not on EDGAR.

`filings.xbrl.org <https://filings.xbrl.org>`_ is XBRL International's index of
filings outside the SEC — ESEF annual financial reports and the national
regimes that publish through it. It is open, it asks for no key, and it speaks
JSON:API, so one adapter reaches every country in it at once rather than one
per national filing authority.

What it is *not* is a complete picture of Europe. Germany has nothing in it —
the Bundesanzeiger does not share — and the largest slice cannot be loaded even
though it is indexed: Ukraine's filings depend on a national taxonomy host that
does not resolve at all. Denmark's cite a national taxonomy whose host answers
404 beside the ESEF one, and load without the facts tagged against it. The
self-contained ESEF packages, which is most of the rest, load.

The identifier here is the **LEI**, not a ticker or a CIK, and a filing's own
id is the index's ``fxo_id`` — entity, period, taxonomy, country and a
sequence, e.g. ``213800H2PQMIF3OVZY47-2022-03-31-ESEF-GB-0``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlencode

import requests

from xbrlkit.config import CONFIG, Config

logger = logging.getLogger(__name__)

# How patient a request is: tries, the pause that grows between them, and the
# least time one try is given whatever the configured timeout.
_ATTEMPTS = 4
_BACKOFF_SECONDS = 5.0
_MIN_TIMEOUT = 120.0


@dataclass(frozen=True)
class EntityRecord:
  """A filer as the index knows it: an LEI and a name."""

  identifier: str
  name: str = ""


@dataclass(frozen=True)
class FilingRecord:
  """One filing in the index, and where its files are."""

  fxo_id: str
  country: str = ""
  period_end: str = ""
  package_url: str = ""
  report_url: str = ""
  json_url: str = ""
  entity: EntityRecord | None = None
  error_count: int = 0
  inconsistency_count: int = 0
  warning_count: int = 0
  # The index's own record of the filing: its row id, when the report was
  # published, when the index added and last processed it, and the package's
  # SHA-256. Timestamps are the index's strings (``2026-12-17 17:06:00``).
  index_id: str = ""
  published: str = ""
  date_added: str = ""
  processed: str = ""
  sha256: str = ""

  @property
  def entity_identifier(self) -> str:
    return self.entity.identifier if self.entity else ""

  @property
  def has_package(self) -> bool:
    """Whether the filing ships as a taxonomy package.

    Without one the report must resolve its taxonomy over the network, which
    is exactly what fails for the national-GAAP regimes whose host is gone.
    """
    return bool(self.package_url)


class FilingsOrgClient:
  """Read-only client for the filings.xbrl.org JSON:API."""

  def __init__(self, config: Config = CONFIG, per_sec: float | None = None) -> None:
    self.config = config
    self._min_interval = 1.0 / (per_sec or config.rate_limit_per_sec)
    self._last_request = 0.0
    self._session = requests.Session()

  # -- transport --------------------------------------------------------------

  def _get(self, path: str, **query: str) -> dict[str, Any]:
    """One GET against the index, paced and with JSON:API's own media type.

    ``path`` is a path under the index, or an absolute URL: a page's ``next``
    link comes back absolute.
    """
    url = path if path.startswith("http") else f"{self.config.filings_base_url}{path}"
    if query:
      url = f"{url}?{urlencode(query)}"
    resp = self._request(
      url, {**self.config.headers, "Accept": "application/vnd.api+json"}
    )
    return resp.json()

  def _request(
    self, url: str, headers: dict[str, str], timeout: float = _MIN_TIMEOUT
  ) -> requests.Response:
    """One paced GET, tried again when the index is slow or drops it.

    The index is slow and drops connections: a listing page can take over a
    minute, and the same request often succeeds on the next try. A request is
    retried a few times before its failure is the answer; a 4xx is an answer
    at once.
    """
    timeout = max(self.config.request_timeout, timeout)
    for attempt in range(1, _ATTEMPTS + 1):
      wait = self._min_interval - (time.monotonic() - self._last_request)
      if wait > 0:
        time.sleep(wait)
      try:
        resp = self._session.get(url, headers=headers, timeout=timeout)
        self._last_request = time.monotonic()
        if resp.status_code < 500 or attempt == _ATTEMPTS:
          resp.raise_for_status()
          return resp
        reason = f"HTTP {resp.status_code}"
      except (requests.ConnectionError, requests.Timeout) as exc:
        self._last_request = time.monotonic()
        if attempt == _ATTEMPTS:
          raise
        reason = type(exc).__name__
      logger.warning(
        "filings.xbrl.org: %s on attempt %d of %d, retrying", reason, attempt, _ATTEMPTS
      )
      time.sleep(_BACKOFF_SECONDS * attempt)
    raise AssertionError("unreachable")  # the last attempt returns or raises

  # -- reads ------------------------------------------------------------------

  def filings(
    self,
    country: str | None = None,
    period_end: str | None = None,
    limit: int = 25,
    newest_first: bool = True,
  ) -> list[FilingRecord]:
    """Filings in the index, most recent period first by default."""
    query: dict[str, str] = {"page[size]": str(max(1, limit)), "include": "entity"}
    if country:
      query["filter[country]"] = country.upper()
    if period_end:
      query["filter[period_end]"] = period_end
    if newest_first:
      query["sort"] = "-period_end"
    return _records(self._get("/api/filings", **query))

  def iter_filings(
    self,
    country: str | None = None,
    added_since: str | None = None,
    page_size: int = 100,
  ) -> Iterator[FilingRecord]:
    """Every filing in the index, the most recently added first, a page at a
    time: the listing a mirror of the index is built from.

    ``added_since`` (an index timestamp, ``date_added`` of the newest filing
    already held) ends the walk at the first filing added at or before it, so
    a second pass reads only what is new. The index adds a late filing with a
    fresh ``date_added`` whatever period it reports, which is why the walk is
    ordered by that and not by period.
    """
    query: dict[str, str] = {
      "page[size]": str(max(1, page_size)),
      "include": "entity",
      "sort": "-date_added",
    }
    if country:
      query["filter[country]"] = country.upper()
    payload = self._get("/api/filings", **query)
    while True:
      for record in _records(payload):
        if added_since and record.date_added and record.date_added <= added_since:
          return
        yield record
      following = (payload.get("links") or {}).get("next")
      if not following:
        return
      payload = self._get(str(following))

  def filing(self, fxo_id: str) -> FilingRecord:
    """One filing by its index id."""
    found = _records(
      self._get("/api/filings", **{"filter[fxo_id]": fxo_id, "include": "entity"})
    )
    if not found:
      raise LookupError(f"No filing {fxo_id!r} in the index at filings.xbrl.org")
    return found[0]

  def entity(self, lei: str) -> EntityRecord:
    """A filer by LEI."""
    payload = self._get(f"/api/entities/{lei}")
    data = payload.get("data")
    if not isinstance(data, dict):
      raise LookupError(f"No entity {lei!r} in the index at filings.xbrl.org")
    return _entity(data)

  def entity_filings(self, lei: str, limit: int = 25) -> list[FilingRecord]:
    """Everything one filer has filed, most recent period first."""
    payload = self._get(f"/api/entities/{lei}/filings", **{"page[size]": str(limit)})
    found = _records(payload)
    known = self.entity(lei)
    dated = sorted(found, key=lambda f: f.period_end or "", reverse=True)
    return [
      FilingRecord(**{**vars(record), "entity": record.entity or known})
      for record in dated
    ]

  def latest_filing(self, lei: str, today: date | None = None) -> FilingRecord:
    """The filer's most recent filing.

    A period that has not ended yet is not the latest filing, it is a mistake:
    one Finnish filer's index entry reports a period ending in 2031, and
    sorting on the period alone hands that back as their newest report. Future
    periods are passed over unless every filing has one.
    """
    found = self.entity_filings(lei, limit=100)
    if not found:
      raise LookupError(f"{lei} has no filings in the index at filings.xbrl.org")
    now = (today or date.today()).isoformat()
    ended = [f for f in found if f.period_end and f.period_end <= now]
    return ended[0] if ended else found[0]


# -- JSON:API shapes -------------------------------------------------------------


def _records(payload: dict[str, Any]) -> list[FilingRecord]:
  """The filings in one JSON:API payload, with their entities attached."""
  entities = {
    item.get("id"): _entity(item)
    for item in payload.get("included") or []
    if item.get("type") == "entity"
  }
  data = payload.get("data")
  rows = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
  found: list[FilingRecord] = []
  for row in rows:
    if not isinstance(row, dict):
      continue
    attributes = row.get("attributes") or {}
    link = ((row.get("relationships") or {}).get("entity") or {}).get("data") or {}
    found.append(
      FilingRecord(
        fxo_id=str(attributes.get("fxo_id") or ""),
        country=str(attributes.get("country") or ""),
        period_end=str(attributes.get("period_end") or ""),
        package_url=str(attributes.get("package_url") or ""),
        report_url=str(attributes.get("report_url") or ""),
        json_url=str(attributes.get("json_url") or ""),
        entity=entities.get(link.get("id")),
        error_count=int(attributes.get("error_count") or 0),
        inconsistency_count=int(attributes.get("inconsistency_count") or 0),
        warning_count=int(attributes.get("warning_count") or 0),
        index_id=str(row.get("id") or ""),
        published=str(attributes.get("published") or ""),
        date_added=str(attributes.get("date_added") or ""),
        processed=str(attributes.get("processed") or ""),
        sha256=str(attributes.get("sha256") or ""),
      )
    )
  return found


def _entity(item: dict[str, Any]) -> EntityRecord:
  attributes = item.get("attributes") or {}
  return EntityRecord(
    identifier=str(attributes.get("identifier") or item.get("id") or ""),
    name=str(attributes.get("name") or ""),
  )


__all__ = ["EntityRecord", "FilingRecord", "FilingsOrgClient"]
