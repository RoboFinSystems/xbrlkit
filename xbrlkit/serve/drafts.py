"""Authoring over the session: a report drafted a table at a time.

A draft is a :class:`~xbrlkit.draft.ReportDraft` the session holds beside its
loaded filings. After every change the model is rebuilt and put in the session
under the draft's id, so every reading tool works on it as it stands, and the
draft's rows are saved, so a restart loses nothing.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from ..author import ConceptRow, EntityRow, LineRow, SectionRow, SumRow
from ..check import check_report as _check_report
from ..draft import DraftError, DraftHeader, ReportDraft, RoleSection, Table
from ..locate import LocateError, locate
from ..namespaces import ENTITY_SCHEME
from .session import FilingSession, LoadedFiling, SourceError
from .tools import ToolError

DRAFT_SUFFIX = ".draft.json"
MAX_PROBLEMS = 25


def _path(out_dir: Path, report_id: str) -> Path:
  safe = "".join(c if c.isalnum() or c in "-_." else "-" for c in report_id)
  return out_dir / "drafts" / f"{safe}{DRAFT_SUFFIX}"


def _draft(session: FilingSession, report: str | None) -> ReportDraft:
  drafts = session.drafts
  if report:
    hit = drafts.get(report)
    if hit is None:
      raise ToolError(
        f"No draft {report!r}; drafts: {sorted(drafts) or 'none'}. "
        "Call start_report first."
      )
    return hit
  if len(drafts) == 1:
    return next(iter(drafts.values()))
  raise ToolError(
    "Name the draft with `report`." if drafts else "No draft. Call start_report first."
  )


def _settle(
  session: FilingSession, draft: ReportDraft, out_dir: Path
) -> dict[str, Any]:
  """Save the draft, rebuild its model into the session, and say where the
  report stands."""
  path = _path(out_dir, draft.header.report_id)
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(draft.to_json(), encoding="utf-8")
  try:
    model = draft.build()
  except DraftError as exc:
    raise ToolError(str(exc)) from exc
  session.put(draft.header.report_id, model, str(path))
  return _standing(draft, check=draft.check(model), model=model)


def _standing(draft: ReportDraft, *, check: Any, model: Any) -> dict[str, Any]:
  verdict = check.to_dict()
  problems = verdict.pop("problems")
  unplaced = draft.unplaced(model)
  out: dict[str, Any] = {
    "report": draft.header.report_id,
    "sections": len({n.role_uri for n in model.networks if n.kind == "presentation"}),
    "check": verdict,
    "problems": problems[:MAX_PROBLEMS],
  }
  if len(problems) > MAX_PROBLEMS:
    out["problems_omitted"] = len(problems) - MAX_PROBLEMS
  if unplaced:
    out["unplaced"] = unplaced[:MAX_PROBLEMS]
    out["unplaced_count"] = len(unplaced)
    out["unplaced_note"] = (
      "No section takes these facts: add a section that lists the concept "
      "and declares the breakdown, or correct the breakdown."
    )
  return out


def start_report(
  session: FilingSession,
  out_dir: Path,
  *,
  report_id: str,
  entity_name: str,
  entity_identifier: str | None = None,
  entity_scheme: str | None = None,
  period_end: date | None = None,
  form: str | None = None,
  taxonomy: str | None = None,
  attributed_to: str | None = None,
  namespaces: dict[str, str] | None = None,
  sum_members: bool = False,
  sum_axes: list[str] | None = None,
  resume: bool = False,
) -> dict[str, Any]:
  report_id = report_id.strip()
  if not report_id:
    raise ToolError("report_id is empty.")
  path = _path(out_dir, report_id)
  loaded: LoadedFiling | None = session.get(taxonomy) if taxonomy else None
  if path.is_file() and not resume:
    raise ToolError(
      f"A draft {report_id!r} is saved at {path}. Pass `resume: true` to go on "
      "with it, or choose another report_id."
    )
  if resume:
    if not path.is_file():
      raise ToolError(f"No saved draft {report_id!r} at {path}.")
    text = path.read_text(encoding="utf-8")
    try:
      draft = ReportDraft.from_json(text)
      if loaded is None and draft.taxonomy_source:
        loaded = _reload(session, draft.taxonomy_source)
      if loaded is not None:
        draft = ReportDraft.from_json(text, loaded.model)
        draft.taxonomy_source = loaded.source
    except DraftError as exc:
      raise ToolError(f"{path} could not be read: {exc}") from exc
    # What a resume is given is added to what the draft was started with.
    draft.header.namespaces.update(namespaces or {})
    if sum_axes or sum_members:
      draft.header.sum_members = sum_axes or True
  else:
    draft = ReportDraft(
      DraftHeader(
        report_id=report_id,
        entity=EntityRow(
          identifier=entity_identifier or report_id,
          scheme=entity_scheme or ENTITY_SCHEME,
          name=entity_name,
        ),
        period_end=period_end,
        form=form,
        attributed_to=attributed_to,
        namespaces=namespaces or {},
        sum_members=sum_axes or sum_members,
      ),
      loaded.model if loaded else None,
      loaded.source if loaded else None,
    )
  session.drafts[report_id] = draft
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(draft.to_json(), encoding="utf-8")
  out: dict[str, Any] = {
    "report": report_id,
    "resumed": resume,
    "saved": str(path),
    "taxonomy": loaded.id if loaded else None,
    "facts": len(draft.facts),
    "sections": len(draft.sections) + len(draft.roles),
    "next": (
      "add_section for each statement or table, then add_facts a page at a "
      "time. The draft is not a loaded filing until it holds a fact."
    ),
  }
  if draft.facts:
    out.update(_settle(session, draft, out_dir))
  return out


def _reload(session: FilingSession, source: str) -> LoadedFiling | None:
  for filing in session.all():
    if filing.source == source:
      return filing
  try:
    return session.load(source)
  except SourceError:
    return None


def add_section(
  session: FilingSession,
  out_dir: Path,
  *,
  report: str | None = None,
  role: str | None = None,
  name: str | None = None,
  block_type: str | None = None,
  head: str | None = None,
  lines: list[LineRow] | None = None,
  sums: list[SumRow] | None = None,
  concepts: list[ConceptRow] | None = None,
) -> dict[str, Any]:
  draft = _draft(session, report)
  if bool(role) == bool(name):
    raise ToolError(
      "Give `role` to take a section from the taxonomy, or `name` for one of "
      "your own; not both."
    )
  out: dict[str, Any] = {"report": draft.header.report_id}
  try:
    if concepts:
      draft.declare(concepts)
    if role:
      block = draft.adopt(RoleSection(role=role, lines=lines or [], sums=sums or []))
      out["section"] = {
        "role": block.role_uri,
        "id": block.id,
        "name": block.name,
        "lines": len(block.concepts),
        "axes": [
          {
            "axis": axis.qname,
            "typed": axis.typed,
            "default": axis.default,
            "members": axis.members,
          }
          for axis in block.axes
        ],
      }
      out["note"] = (
        "A fact goes in this section when its concept is one of the role's "
        "lines and every axis it names is listed here. `statement` on the "
        "taxonomy lists the role's lines. A taxonomy may require an axis on "
        "every fact (a closed table with no usable default); xbrlkit does not "
        "read that from the taxonomy, so follow the taxonomy's own guidance."
      )
    else:
      draft.add_section(
        SectionRow(
          name=name or "",
          block_type=block_type,
          head=head,
          lines=lines or [],
          sums=sums or [],
        )
      )
      out["section"] = {"name": name, "lines": len(lines or [])}
  except DraftError as exc:
    raise ToolError(str(exc)) from exc
  if draft.facts:
    out.update(_settle(session, draft, out_dir))
  else:
    path = _path(out_dir, draft.header.report_id)
    path.write_text(draft.to_json(), encoding="utf-8")
  return out


def add_facts(
  session: FilingSession,
  out_dir: Path,
  *,
  table: Table,
  report: str | None = None,
  concepts: list[ConceptRow] | None = None,
  pdf: str | None = None,
) -> dict[str, Any]:
  draft = _draft(session, report)
  located = None
  if pdf is not None:
    if table.page is None:
      raise ToolError("Give the table's `page` to find its values in the PDF.")
    path = Path(pdf).expanduser()
    if not path.is_file():
      raise ToolError(f"No PDF at {pdf}.")
    try:
      located = locate(
        path, table.page, [(row.label, list(row.values)) for row in table.rows]
      )
    except LocateError as exc:
      raise ToolError(str(exc)) from exc
  try:
    if concepts:
      draft.declare(concepts)
    receipt = draft.add_table(table, located.boxes if located else None)
  except DraftError as exc:
    return {
      "report": draft.header.report_id,
      "added": 0,
      "refused": exc.problems[:MAX_PROBLEMS],
      "refused_count": len(exc.problems),
      "note": "Nothing in this table was added. Correct it and send it again.",
    }
  if located is not None:
    receipt["boxed"] = len(located.boxes)
    if located.unplaced:
      receipt["not_boxed"] = [
        {
          "row": table.rows[r - 1].label or table.rows[r - 1].concept or r,
          "column": c,
          "value": table.rows[r - 1].values[c - 1],
          "why": why,
        }
        for (r, c), why in sorted(located.unplaced.items())
      ][:MAX_PROBLEMS]
      receipt["not_boxed_count"] = len(located.unplaced)
      receipt["not_boxed_note"] = (
        "These values were added without a box. One not printed on the page "
        "is usually a misread value or the wrong page: check it against the "
        "page and send the row again."
      )
  return {**receipt, **_settle(session, draft, out_dir)}


def remove_facts(
  session: FilingSession, out_dir: Path, *, batch: int, report: str | None = None
) -> dict[str, Any]:
  draft = _draft(session, report)
  removed = draft.remove_batch(batch)
  if not removed:
    raise ToolError(f"Batch {batch} holds no facts.")
  out: dict[str, Any] = {"report": draft.header.report_id, "removed": removed}
  if draft.facts:
    out.update(_settle(session, draft, out_dir))
  else:
    session.discard(draft.header.report_id)
    _path(out_dir, draft.header.report_id).write_text(draft.to_json(), encoding="utf-8")
  return out


def check_report(
  lf: LoadedFiling,
  *,
  dimensional: bool = True,
  sum_members: bool = False,
  require_source: bool = False,
  require_box: bool = False,
) -> dict[str, Any]:
  verdict = _check_report(
    lf.model,
    dimensional=dimensional,
    sum_members=sum_members,
    require_source=require_source,
    require_box=require_box,
  ).to_dict()
  problems = verdict.pop("problems")
  out: dict[str, Any] = {
    "filing": lf.id,
    **verdict,
    "problems": problems[:MAX_PROBLEMS],
  }
  if len(problems) > MAX_PROBLEMS:
    out["problems_omitted"] = len(problems) - MAX_PROBLEMS
  return out
