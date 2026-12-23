"""The company's KPI list: which documents count, proposing the list, keeping it up each quarter."""
from __future__ import annotations

import re
from datetime import date, timedelta

from .. import ai
from ..domain.sectors import sector_hint, sector_of
from ..ai import AiResponseError, Spec
from ..ops.control import ControlError
from ..readers.extract import _listed_kpi
from ..sources.base import FilingRef
from ..readers.segment_income import GROUP_KEY as INCOME_GROUP
from ..documents.image_pages import picture_pages
from ..quality.reasons import OUTSIDE_REPORTED_PERIODS, has, without
from ..rules.classify import classify_by_rules
from ..rules.titles import OWN_AXIS_PREFIX, breakdown_names, keep_titles
from . import left_out
from ..quality import list_checks
from ..store import FilingReading
from ..xbrl import XbrlCandidate
from .shared import AI_GROUP_PREFIX, _DONE, _days, _identity_text, only_adds

# The audit retires a KPI only after this many quarters without a figure for it.
RETIRE_AFTER = 3

# The quarters a refresh or a scheduled run covers; Read filings reaches further (40).
REFRESH_QUARTERS = 20
_NOT_EARNINGS = "classified as not an earnings document"
_CLASSIFIED_PAST_COVER = "classified past the cover 2"  # 2: covers written with &nbsp; too
_BY_RULES = "classified by rules"
# Classified with any page pictures it has read (documents/image_pages.py): a deck of pictures had only its cover to show.
_CLASSIFIED_PICTURES = "classified with its page pictures read"
_PICTURE_EXCERPT_PAGES = 2

def keep_current_groups(proposed: Spec, current: Spec) -> Spec:
    """A re-proposed list never silently drops a group the current list tracks (TSMC's platform and geography once
    vanished on a re-read); only the quarterly audit retires what a company stopped reporting. A group it tracks keeps
    its title (rules/titles.py)."""
    keys = {group.key for group in proposed.groups}
    labels = {(group.kind, group.label.lower()) for group in proposed.groups}
    kept = [group for group in current.groups
            if group.key not in keys and (group.kind, group.label.lower()) not in labels]
    proposed_groups = [group.model_dump() for group in proposed.groups]
    titled = keep_titles(proposed_groups, [group.model_dump() for group in current.groups])
    if not kept and titled == proposed_groups:
        return proposed
    groups = [*titled, *(group.model_dump() for group in kept)]
    return Spec.model_validate({"groups": groups[:ai.MAX_GROUPS], "names": proposed.names})

_REVENUE_SUFFIX = re.compile(r"(?<=.)(netrevenues?|revenues?|netsales|sales)$")

def repeats_xbrl(group, covered: list[set[str]]) -> bool:
    """Whether a group (of any kind) names the same rows as a breakdown the company still tags in XBRL (Meta's Family
    of Apps and Reality Labs, once added as "metrics"): read by code with its whole history, never again from
    releases."""
    # XBRL breakdowns are amounts: lines in another unit name the same rows but measure something else (Caterpillar's
    # dealer retail sales growth by region beside its sales by region). Shares of a breakdown (a mix) still repeat it.
    if group.kind != "mix" and not any(kpi.unit == "currency" for kpi in group.kpis):
        return False
    # A subtotal row the release adds ("Total Optum" beside its three segments, UnitedHealth) does not make it new.
    # "Agents and Infra Revenue" is the 10-Q's "Agents and Infra" (Microsoft's release names each line so).
    names = {_REVENUE_SUFFIX.sub("", _identity_text(kpi.label)) for kpi in group.kpis
             if kpi.key != group.total_kpi and not _identity_text(kpi.label).startswith("total")}
    tagged = [{_REVENUE_SUFFIX.sub("", member) for member in members} for members in covered]
    # Lines of one breakdown beside its segment's total from another (SpaceX's "SI revenues" beside its two lines).
    return len(names) >= 2 and (any(names <= members for members in tagged)
                                or (names <= set().union(*tagged) and any(len(names & members) >= 2 for members in tagged)))


def without_xbrl_repeats(spec: Spec, covered: list[set[str]], keep: Spec | None = None) -> Spec:
    """A proposed list without groups that repeat a breakdown still tagged in XBRL; a group the current list already
    has stays (the owner or the audit's history decides it)."""
    kept_keys = {group.key for group in keep.groups} if keep else set()
    groups = [group for group in spec.groups if group.key in kept_keys or not repeats_xbrl(group, covered)]
    if len(groups) == len(spec.groups):
        return spec
    return Spec.model_validate({"groups": [group.model_dump() for group in groups], "names": spec.names})


def apply_maintenance(spec: Spec, answer: ai.Maintenance, covered: list[set[str]] = (), cap: bool = True) -> Spec | None:
    """The list with the audit's additions and retirements, or None when nothing changes. Existing keys keep their
    meaning; a new key that collides with an existing one is ignored; a group that repeats a breakdown the company
    still tags in XBRL is not added."""
    groups = [group.model_copy(deep=True) for group in spec.groups]
    by_key = {group.key: group for group in groups}
    changed = False
    for group_key, kpis in answer.add_kpis.items():
        group = by_key.get(group_key)
        if group is None:
            continue
        existing = {kpi.key for kpi in group.kpis}
        for kpi in kpis:
            unit_ok = group.kind == "metric" or kpi.unit == ("percent" if group.kind == "mix" else "currency")
            if kpi.key not in existing and unit_ok and len(group.kpis) < ai.MAX_KPIS_PER_GROUP:
                group.kpis.append(kpi)
                existing.add(kpi.key)
                changed = True
    amounts = {_dimension(group.label) for group in groups if group.kind == "revenue_breakdown"}
    for group in answer.add_groups:
        if group.kind == "mix" and _dimension(group.label) in amounts:
            continue  # shares of a breakdown already tracked as amounts add nothing (TSMC's technology mix)
        if repeats_xbrl(group, list(covered)):
            continue
        if group.key not in by_key and len(groups) < ai.MAX_GROUPS:
            groups.append(group)
            by_key[group.key] = group
            changed = True
    for retired in answer.retire:
        group_key, _, kpi_key = retired.partition(".")
        group = by_key.get(group_key)
        if group and kpi_key and len(group.kpis) > 1 and any(kpi.key == kpi_key for kpi in group.kpis):
            group.kpis = [kpi for kpi in group.kpis if kpi.key != kpi_key]
            if group.total_kpi == kpi_key:
                group.total_kpi = None
            changed = True
    if not changed:
        return None
    return ai.normalize_spec(Spec.model_validate({"groups": [group.model_dump() for group in groups], "names": spec.names}), cap=cap)


MAX_DRAFT_ADDITIONS = 12


def limit_additions(answer: ai.Maintenance, most: int) -> ai.Maintenance:
    """An audit's additions kept to `most` lines, in the order it gave them: lines of existing groups first."""
    left, add_kpis, add_groups = most, {}, []
    for group_key, kpis in answer.add_kpis.items():
        if left <= 0:
            break
        add_kpis[group_key], left = kpis[:left], left - len(kpis[:left])
    for group in answer.add_groups:
        if left <= 0:
            break
        kpis = group.kpis[:left]
        if kpis:
            add_groups.append(group.model_copy(update={"kpis": kpis}))
            left -= len(kpis)
    return answer.model_copy(update={"add_kpis": add_kpis, "add_groups": add_groups})


def _dimension(label: str) -> str:
    """What a breakdown splits revenue by: "Revenue by Technology Mix" and "Revenue by Technology" → "technology"."""
    words = re.sub(r"\b(wafer|net|revenue|sales|by|mix|share|shares|of|the)\b", " ", label.lower())
    return " ".join(words.split())



class KpiListUpkeep:
    """The company's KPI list: which documents count, proposing the list, keeping it up each quarter."""

    def _curate(self, candidate: XbrlCandidate):
        """The reasoning reader picks the rows that make up revenue; the same rows are reused for later filings with the same rows."""
        cache_key = (candidate.key, ",".join(sorted(candidate.members))[:2000])  # stored under the same key
        if cache_key in self._curations:
            return candidate.group(self._curations[cache_key])  # The reasoning reader's choice, kept between runs
        rows = "\n".join(f"- {key}: {label} = {value:,.0f}" for key, (label, value) in candidate.members.items())
        data = (f"Breakdown: {candidate.label} ({candidate.concept})\nReported total revenue: {candidate.total:,.0f}\n"
                f"Rows (member key: label = amount):\n{rows}")
        try:
            answer = self._ask(ai.prompt(self.company, "(XBRL facts, listed below)", ai.CURATE_TASK, data),
                               "curate", ai.Curation, thinking_first=True, model="flash")
        except AiResponseError:
            return None
        self._curations[cache_key] = answer.members
        self.store.curation(candidate.key, cache_key[1], answer.members)
        return candidate.group(answer.members)

    def _is_earnings_document(self, ref: FilingRef) -> bool:
        if ref.confirmed:
            return True
        previous = self.filings.get(ref.accession)
        own = any(self.source.is_own_document(exhibit) for exhibit in ref.exhibits)
        notes = (previous or {}).get("notes") or []
        # A deck of pictures classified on its cover alone (Ambev's results presentation) is classified again with them.
        pictures = self._picture_excerpt(ref) if not previous or (_NOT_EARNINGS in notes and _CLASSIFIED_PICTURES not in notes) else ""
        if previous and not pictures and not (own and _NOT_EARNINGS in notes and _CLASSIFIED_PAST_COVER not in notes):
            if _NOT_EARNINGS in notes and _CLASSIFIED_PICTURES not in notes:  # looked at for pictures once: none
                self.store.record(FilingReading(ref, "skipped", notes=[*notes, _CLASSIFIED_PICTURES]))
            return _NOT_EARNINGS not in notes
        excerpt = self.source.classification_excerpt(ref) + (f"\n\nIts page pictures, as OCR reads them:\n{pictures}" if pictures else "")
        # Titles that say plainly what the filing is need no AI; the AI decides only when they say both or neither.
        kind = classify_by_rules(excerpt)
        if kind is None:
            try:
                kind = self._ask(ai.prompt(self.company, excerpt, ai.CLASSIFY_TASK),
                                 "classify", ai.Classification, thinking_first=False, model="flash").kind
            except (AiResponseError, ControlError):
                return False  # nothing is recorded, so the next run classifies it again
            by_rules = []
        else:
            by_rules = [_BY_RULES]
        if kind == "other":
            self.store.record(FilingReading(ref, "skipped", notes=[
                _NOT_EARNINGS, *([_CLASSIFIED_PAST_COVER] if own else []), _CLASSIFIED_PICTURES, *by_rules]))
            return False
        return True

    def _picture_excerpt(self, ref: FilingRef, chars: int = 1_500) -> str:
        """The opening page pictures of an exhibit that is only pictures, as DeepSeek's OCR reads them: what the classifier
        is shown in place of text it does not have. No figure is taken from it."""
        if not callable(getattr(self.control, "ocr", None)):
            return ""
        from .loading import _fetch_page

        for exhibit in ref.exhibits[:4]:
            pages = picture_pages(self.source.exhibit_html(exhibit) or "", exhibit.url)
            texts = []
            for _tag, source in pages[:_PICTURE_EXCERPT_PAGES]:
                try:
                    texts.append(self._page_ocr("text_recognition", source.rsplit("/", 1)[-1], _fetch_page(source)))
                except Exception:  # noqa: BLE001 - classified on its cover, as before
                    continue
            if texts:
                return re.sub(r"<｜[^｜]*｜>|\s+", " ", " ".join(texts)).strip()[:chars]
        return ""

    def _spec(self, row: dict | None, releases: list[FilingRef]) -> tuple[Spec | None, int, bool]:
        # A list the owner edited (Quotiva Review) is kept as edited, even on a forced run.
        if row and (not self.force or row.get("owner_edited_at")):
            stored = Spec.model_validate({"groups": row["groups"], "names": row.get("names") or {}})
            spec, version = self._capped(stored, owner=bool(row.get("owner_edited_at"))), int(row["version"])
            if not row.get("owner_edited_at"):
                # A group the extractor listed from a release read before its report (Microsoft's new segments, listed
                # an hour before the 10-Q tagged them) goes once the report's XBRL gives the same rows.
                cleaned = without_xbrl_repeats(spec, [] if self.profile.foreign else self._current_xbrl_members())
                if cleaned is not spec:
                    self.store.write(self._set_aside_dropped(spec, cleaned))
                    self._leave_out(left_out.dropped(spec, cleaned, left_out.REASON_XBRL))
                    spec = cleaned
            if spec.model_dump() != stored.model_dump():
                # A stored list that breaks the rules is repaired once; its filings are then read with the new version.
                version += 1
                self._store_spec(spec, row.get("names") or {}, version,
                                 row.get("source_accession") or (releases[-1].accession if releases else "normalized"))
                self.log(f"{self.symbol}: KPI list v{version}: groups that repeat XBRL or cannot reconcile were changed")
            return spec, version, False
        if not releases:
            return None, 0, False
        latest = releases[-1]
        latest_quarter = [ref for ref in releases if ref.period_end == latest.period_end]
        if self.profile.foreign:
            # A foreign issuer's report follows its release by weeks (TSMC's consolidated report, with every breakdown
            # table, a month after a short release and slide images): a list written in between named only Wafer
            # Shipments. The quarter before is read too, so the list sees a full quarter's documents.
            earlier = sorted({ref.period_end for ref in releases if ref.period_end < latest.period_end})
            if earlier:
                latest_quarter = [ref for ref in releases if ref.period_end == earlier[-1]] + latest_quarter
        breakdowns = self._xbrl_breakdowns()
        # Foreign issuers tag XBRL only once a year, so their quarterly breakdowns must still come from releases.
        covered = [] if self.profile.foreign else [
            f"{group['label']}: {', '.join(group['members'].values())}" for group in breakdowns.values()
        ]
        to_name = [
            f"- {key}: {group['label']}{'' if key.startswith(OWN_AXIS_PREFIX) else ' [title fixed; rows only]'} ("
            + "; ".join(f"{member} = {label}" for member, label in group["members"].items()) + ")"
            for key, group in breakdowns.items()
        ]
        try:
            document = self._document(*latest_quarter)
            text = self._prompt_document(document, None)
            # Reasoning first: the KPI list and names shape every later quarter.
            current = Spec.model_validate({"groups": row["groups"]}) if row else None
            spec = self._ask(ai.prompt(self.company, text, ai.PROPOSE_TASK, ai.propose_data(covered, to_name, current, sector_hint(sector_of(self.profile.sic)))),
                             "propose", Spec, thinking_first=True, model="flash")
        except Exception as error:  # noqa: BLE001
            self.result.errors.append(f"KPI list: {error}"[:300])
            return None, 0, False
        self._leave_out(left_out.from_propose(spec))
        if current is not None:
            spec = keep_current_groups(spec, current)
        # A group the owner kept stays; one the extractor itself listed that repeats an XBRL breakdown (Amazon's product
        # and service sales, listed before XBRL tagged them as a view) goes.
        proposed = spec
        spec = without_xbrl_repeats(spec, [] if self.profile.foreign else self._current_xbrl_members(),
                                    keep=current if getattr(self, "_owner_edited", False) else None)
        self._leave_out(left_out.dropped(proposed, spec, left_out.REASON_XBRL))
        self.store.write(self._set_aside_dropped(current, spec))
        spec = self._capped(spec)
        if row is None and getattr(self, "draft_audit", False):
            spec = self._audit_draft(spec, document)
        # Names may only rename breakdowns and members that exist; titles follow rules/titles.py, and stored ones stay.
        names = breakdown_names(spec.names, breakdowns, (row or {}).get("names"))
        version = (int(row["version"]) if row else 0) + 1
        if row is None:  # a first list: what its sector keeps and its document names, if the list lacks it, is left out
            self._leave_out(list_checks.sector_lines_missing(getattr(sector_of(self.profile.sic), "key", None),
                                                             text if isinstance(text, str) else "", spec))
        self._store_spec(spec, names, version, latest.accession)
        self.names = names
        self.log(f"{self.symbol}: KPI list v{version} with {sum(len(g.kpis) for g in spec.groups)} KPIs")
        return spec, version, True

    def _set_aside_dropped(self, before: Spec | None, after: Spec) -> list[dict]:
        """Figures of a group the list no longer has because it repeats an XBRL breakdown are set aside, as the template
        page's save does, so the breakdown is not shown twice (once from XBRL, once as releases' leftover rows)."""
        if before is None:
            return []
        covered = [] if self.profile.foreign else self._current_xbrl_members()
        kept = {group.key for group in after.groups}
        dropped = {f"{AI_GROUP_PREFIX}{group.key}" for group in before.groups
                   if group.key not in kept and repeats_xbrl(group, covered)}
        if not dropped:
            return []
        aside = [{**value, "validation_status": "rejected", "notes": ["repeats a breakdown read from XBRL"]}
                 for value in self.values.values()
                 if value["group_key"] in dropped and value["method"] in ("ai", "derived") and value["validation_status"] != "rejected"]
        if aside:
            self.log(f"{self.symbol}: {len(aside)} values of {', '.join(sorted(dropped))} set aside (repeats XBRL)")
        return aside

    def _capped(self, spec: Spec, owner: bool = False) -> Spec:
        """normalize_spec, with any KPI the cap took off recorded for the run summary. A list the owner edited keeps
        every line: only its one-part breakdowns become metrics."""
        normalized = ai.normalize_spec(spec, cap=not owner)
        kept = {(g.key, k.key) for g in normalized.groups for k in g.kpis}
        trimmed = [f"{g.key}.{k.key}" for g in spec.groups for k in g.kpis
                   if (g.key, k.key) not in kept and not any(k.key == other.key for other in
                                                              next((n.kpis for n in normalized.groups if n.kind == "metric"), []))]
        if trimmed:
            self._leave_out([line for line in left_out.dropped(spec, normalized, left_out.REASON_CAP)
                             if f"{line['group']}.{line['key']}" in trimmed])
            self.result.trimmed_kpis = sorted(set(self.result.trimmed_kpis) | set(trimmed))
            self.log(f"{self.symbol}: KPI cap left out {', '.join(trimmed[:10])}")
        return normalized

    def _audit_draft(self, spec: Spec, document) -> Spec:
        """A new company's first list, audited once on the same documents before it is stored: additions only, up to
        MAX_DRAFT_ADDITIONS lines, through the audit's own rules (apply_maintenance), the XBRL-repeat check and the cap.
        Production lists grew through quarterly audits before the owner's edits (JPMorgan 38 to 54 lines); a first
        draft had none."""
        self.result.draft_before_audit = [group.model_dump() for group in spec.groups]
        data = f"KPI list:\n{ai.kpi_lines(spec)}\n\nCaptured for this quarter:\n- nothing yet (a first list)"
        try:
            answer = self._ask(ai.prompt(self.company, self._prompt_document(document, spec), ai.MAINTAIN_TASK, data),
                               "maintain", ai.Maintenance, thinking_first=True, model="flash")
        except (AiResponseError, ControlError, ValueError) as error:
            self.result.errors.append(f"KPI list draft audit: {error}"[:300])
            return spec
        answer = limit_additions(answer.model_copy(update={"retire": []}), MAX_DRAFT_ADDITIONS)
        covered = [] if self.profile.foreign else self._current_xbrl_members()
        updated = apply_maintenance(spec, answer, covered)
        if updated is None:
            return spec
        cleaned = without_xbrl_repeats(updated, covered)
        self._leave_out(left_out.dropped(updated, cleaned, left_out.REASON_XBRL))
        audited = self._capped(cleaned)
        self.result.draft_audit_added = sum(len(g.kpis) for g in audited.groups) - sum(len(g.kpis) for g in spec.groups)
        self.log(f"{self.symbol}: draft audit added {self.result.draft_audit_added} KPIs")
        return audited

    def _maintain(self, spec: Spec, version: int, latest_quarter: list[FilingRef]) -> tuple[Spec, int] | None:
        """The reasoning reader audits the newest quarter against the list: KPIs the documents report that the list lacks, and KPIs the
        company stopped reporting. Additions only extend the list; existing keys never change meaning."""
        document = self._document(*latest_quarter)
        period_end = max(ref.period_end for ref in latest_quarter).isoformat()
        captured = sorted(
            f"- {v['group_key'].removeprefix(AI_GROUP_PREFIX)}.{v['kpi_key']} ({v['group_label']} / {v['kpi_label']}) = {v['value']}"
            for v in self.values.values() if v["method"] == "ai" and abs(_days(v["period_end"], period_end)) <= 12
        )
        data = f"KPI list:\n{ai.kpi_lines(spec)}\n\nCaptured for this quarter:\n" + ("\n".join(captured) or "- nothing")
        try:
            answer = self._ask(ai.prompt(self.company, self._prompt_document(document, spec), ai.MAINTAIN_TASK, data),
                               "maintain", ai.Maintenance, thinking_first=True, model="flash")
            if getattr(self, "_owner_edited", False):
                # The owner decides what an edited list tracks: the audit may suggest additions, never retirements, and
                # never a line the owner took off.
                answer = answer.model_copy(update={"retire": [], "add_kpis": self._not_taken_off(spec, answer.add_kpis)})
            elif answer.retire:
                # One quarter without a KPI (a table left out, a reading missed) is not the company dropping it.
                answer = answer.model_copy(update={"retire": self._long_absent(answer.retire, period_end)})
            covered = [] if self.profile.foreign else self._current_xbrl_members()
            updated = apply_maintenance(spec, answer, covered, cap=not getattr(self, "_owner_edited", False))
            retired = set(answer.retire)
            for line in left_out.dropped(spec, updated, left_out.REASON_RETIRED, "audit"):
                gone = f"{line['group']}.{line['key']}" in retired
                self._leave_out([line if gone else {**line, "reason": left_out.REASON_CAP, "source": "rule"}])
            if updated is not None:
                added = Spec.model_validate({"groups": [group.model_dump() for group in answer.add_groups
                                                        if group.key not in {g.key for g in spec.groups}][:ai.MAX_GROUPS]})
                self._leave_out(left_out.dropped(added, updated, left_out.REASON_NOT_ADDED))
            if not getattr(self, "_owner_edited", False):
                # The extractor's own repeats of an XBRL breakdown go, whether or not the audit changed anything else.
                cleaned = without_xbrl_repeats(updated or spec, covered)
                self._leave_out(left_out.dropped(updated or spec, cleaned, left_out.REASON_XBRL))
                updated = cleaned if cleaned is not spec else updated
        except (AiResponseError, ControlError, ValueError) as error:
            self.result.errors.append(f"KPI list audit: {error}"[:300])
            return None
        if updated is None:
            return None
        # The audit's additions are kept to the cap like any list, except on a list the owner edited.
        updated = self._capped(updated, owner=getattr(self, "_owner_edited", False))
        if updated.model_dump() == spec.model_dump():
            return None
        self.store.write(self._set_aside_dropped(spec, updated))
        self._store_spec(updated, self.names, version + 1, latest_quarter[-1].accession)
        self.log(f"{self.symbol}: KPI list v{version + 1} after audit ({sum(len(g.kpis) for g in updated.groups)} KPIs)")
        return updated, version + 1

    def _not_taken_off(self, spec: Spec, additions: dict) -> dict:
        """An edited list's audit additions, less each key its group stored figures under that the list no longer has: a
        line taken off, which only the owner adds back (Adobe's `productivity`, a rename of a line the owner kept under its
        old key, 2026-12-10: added again, the customer groups would count it twice). Each is left out with the reason."""
        stored = {(value["group_key"], value["kpi_key"]) for value in self.values.values()}
        groups = {group.key: group for group in spec.groups}
        kept: dict = {}
        for group_key, kpis in additions.items():
            for kpi in kpis:
                if (group_key in groups and (f"{AI_GROUP_PREFIX}{group_key}", kpi.key) in stored
                        and all(listed.key != kpi.key for listed in groups[group_key].kpis)):
                    self._leave_out([left_out.entry(groups[group_key], kpi, left_out.REASON_REMOVED, "audit")])
                    self.log(f"{self.symbol}: audit addition {group_key}.{kpi.key} not made: the list took it off before")
                else:
                    kept.setdefault(group_key, []).append(kpi)
        return kept

    def _list_bounds(self, spec: Spec | dict | None) -> None:
        """What the store keeps the list's figures to: each KPI's reported periods (since/until), and each breakdown's
        total line and parents, so a new figure that overshoots its period's total is held (store.py). A stored list
        (its row) is read as it stands; one that does not parse bounds nothing until it is settled."""
        if isinstance(spec, dict):
            try:
                spec = Spec.model_validate({"groups": spec.get("groups") or [], "names": spec.get("names") or {}})
            except ValueError:
                return
        if spec is None:
            return
        self.store.windows = {(f"{AI_GROUP_PREFIX}{group.key}", kpi.key): (kpi.since, kpi.until)
                              for group in spec.groups for kpi in group.kpis if kpi.since or kpi.until}
        self.store.breakdowns = {f"{AI_GROUP_PREFIX}{group.key}": (group.total_kpi, {
            (f"{AI_GROUP_PREFIX}{group.key}", kpi.key): kpi.parent for kpi in group.kpis if kpi.parent})
            for group in spec.groups if group.kind == "revenue_breakdown"}

    def _apply_windows(self, spec: Spec) -> None:
        """Each listed KPI's reported periods, kept by the store; figures already stored outside them, which the owner has
        not decided on, are set aside with the reason (JPMorgan's advisors under an older definition)."""
        self._list_bounds(spec)
        # A period the owner opened again (a window widened or cleared): what was set aside for it comes back to review.
        back = [value for value in self.values.values() if value["validation_status"] == "rejected"
                and has(value.get("notes"), "outside_periods") and not value.get("owner_decision")
                and self.store._in_window({**value, "validation_status": "verified"})]
        if back:
            self.store.write([{**value, "validation_status": "needs_review",
                               "notes": without(value["notes"], "outside_periods")} for value in back])
            self.log(f"{self.symbol}: {len(back)} readings back to review: their KPI's reported periods now include them")
        if not self.store.windows:
            return
        outside = [value for value in self.values.values()
                   if value["validation_status"] != "rejected" and not value.get("owner_decision")
                   and not self.store._in_window(value)]
        if outside:
            self.store.write([{**value, "validation_status": "rejected",
                               "notes": [*(value.get("notes") or []), OUTSIDE_REPORTED_PERIODS]} for value in outside])
            self.log(f"{self.symbol}: {len(outside)} stored readings outside their KPI's reported periods set aside")

    def _long_absent(self, keys: list[str], newest: str) -> list[str]:
        """The KPIs among `keys` with no figure (read or held for review) in the newest RETIRE_AFTER quarters: only those
        may be retired. A KPI never read at all counts as absent."""
        cutoff = (date.fromisoformat(newest[:10]) - timedelta(days=91 * RETIRE_AFTER - 20)).isoformat()
        recent = {f"{v['group_key'].removeprefix(AI_GROUP_PREFIX)}.{v['kpi_key']}" for v in self.values.values()
                  if v["validation_status"] != "rejected" and v["fiscal_period"] != "FY" and v["period_end"] >= cutoff}
        kept = [key for key in keys if key not in recent]
        if len(kept) < len(keys):
            self.log(f"{self.symbol}: audit retirements kept for now (reported within {RETIRE_AFTER} quarters): "
                     f"{', '.join(key for key in keys if key in recent)}")
        return kept

    def _leave_out(self, lines: list[dict]) -> None:
        """Lines this run's list leaves out, sent with the next list it stores (steps/left_out.py)."""
        self.__dict__.setdefault("_left_out", []).extend(lines)

    def _store_spec(self, spec: Spec, names: dict, version: int, accession: str) -> None:
        lines = left_out.merge(self.__dict__.pop("_left_out", []), self.__dict__.get("previous_left_out"), spec)
        # Checks no longer flag a list (they feed Left out): an empty one clears a flag stored before 2026-11-18.
        self.store.spec({"version": version, "groups": [group.model_dump() for group in spec.groups], "names": names,
                         "sourceAccession": accession, "leftOut": lines, "checks": []})
        self.previous_left_out = lines

    def _xbrl_breakdowns(self) -> dict[str, dict]:
        """Each XBRL breakdown's latest title and members (key → label)."""
        latest: dict[str, str] = {}
        for value in self.values.values():
            if value["method"] == "xbrl" and value["group_key"] != INCOME_GROUP and value["period_end"] >= latest.get(value["group_key"], ""):
                latest[value["group_key"]] = value["period_end"]
        breakdowns: dict[str, dict] = {}
        for value in sorted(self.values.values(), key=lambda item: item["kpi_order"]):
            if value["method"] == "xbrl" and value["period_end"] == latest.get(value["group_key"]):
                group = breakdowns.setdefault(value["group_key"], {"label": value["group_label"], "members": {}})
                group["members"][value["kpi_key"]] = value["kpi_label"]
        return breakdowns

    def _current_xbrl_members(self) -> list[set[str]]:
        """The member names of each XBRL breakdown the company still tags (its latest quarter within ~4 months of the
        newest XBRL figure): a list need not read these from releases. One the company stopped tagging (Meta's
        advertising and other revenue, to 2021) is not here, so its later quarters can come from releases."""
        newest = max((value["period_end"] for value in self.values.values() if value["method"] == "xbrl"), default=None)
        if newest is None:
            return []
        latest: dict[str, str] = {}
        for value in self.values.values():
            if value["method"] == "xbrl" and value["period_end"] >= latest.get(value["group_key"], ""):
                latest[value["group_key"]] = value["period_end"]
        return [{_identity_text(label) for label in group["members"].values()}
                for key, group in self._xbrl_breakdowns().items() if abs(_days(latest[key], newest)) <= 125]

    def _carry_owner_additions(self, spec: Spec, version: int, previous: dict | None, releases: list[FilingRef]) -> None:
        """When the owner only added KPIs (a new list version that keeps every KPI of the one before), older quarters
        keep their readings and move to the new version; only the last four quarters are read for the additions, as
        the audit's additions are. A run reaching past a refresh's window (the page's Read filings, ten years) reads the
        additions in every quarter it covers: a KPI's history (Meta's Facebook DAUs, reported to 2023)."""
        if not previous or int(previous.get("version") or 0) >= version or not releases or self.quarters > REFRESH_QUARTERS:
            return
        try:
            before = Spec.model_validate({"groups": previous.get("groups") or [], "names": {}})
        except ValueError:
            return
        if not only_adds(before, spec):
            return
        latest_end = max(ref.period_end for ref in releases if ref.period_end) if any(ref.period_end for ref in releases) else None
        if latest_end is None:
            return
        cutoff = latest_end - timedelta(days=370)
        carried = 0
        for ref in releases:
            filing = self.filings.get(ref.accession) or {}
            if ref.period_end and ref.period_end < cutoff and filing.get("spec_version") == int(previous["version"]):
                self._carry_to_version(ref, version)
                carried += 1
        if carried:
            self.log(f"{self.symbol}: owner added KPIs; {carried} older filings kept, the last four quarters read again")

    def _carry_to_version(self, ref: FilingRef, version: int) -> None:
        filing = self.filings.get(ref.accession)
        if not filing or filing.get("status") not in _DONE:
            return
        # A complete checkpoint: the request check requires the filing's identity, not only what changed.
        carried = {"accession": ref.accession, "form": ref.form, "filed_at": ref.filed.isoformat(),
                   "document_role": ref.role, "source_url": ref.source_url, "period_end": filing.get("period_end"),
                   "spec_version": version, "status": filing["status"], "attempts": max(1, filing.get("attempts") or 1),
                   "value_count": filing.get("value_count", 0), "notes": filing.get("notes") or []}
        self.store.carry(carried)

    def _adopt_listed_keys(self, spec: Spec) -> list[dict]:
        """Stored rows of a table read whole move to the key of the listed KPI they are ("3-nanometer" → nm3), the key a
        row-by-row reading uses, so one quarter never holds a figure twice and years line up for Q4. No AI involved."""
        groups = {AI_GROUP_PREFIX + group.key: group for group in spec.groups}
        moved = []
        for v in list(self.values.values()):
            group = groups.get(v["group_key"])
            if group is None or v["method"] != "ai" or v["validation_status"] == "rejected":
                continue
            kpi = _listed_kpi(group, v["kpi_label"]) or _listed_kpi(group, v["kpi_key"])
            if kpi is None or kpi.key == v["kpi_key"]:
                continue
            target = self.values.get((v["group_key"], kpi.key, v["fiscal_year"], v["fiscal_period"]))
            if target and target["validation_status"] == "verified" and v["validation_status"] != "verified":
                moved.append({**v, "validation_status": "rejected", "notes": [f"same figure as {kpi.key}"]})
                continue
            moved.append({**v, "kpi_key": kpi.key, "kpi_label": kpi.label})
            moved.append({**v, "validation_status": "rejected", "notes": [f"continued as {kpi.key}"]})
        return moved
