"""ZTF legacy (pre-multisurvey) classifier database — TEMPORARY, DELETE ME.

Everything in the explorer that reads the old ALeRCE classifier/probability DB
lives in this one file. It is opt-in (the "Include legacy" checkbox) and purely
additive — there is no "legacy only" mode:

    checkbox off  ->  new DB only                       (the default)
    checkbox on   ->  new DB + legacy, legacy marked and listed last

The new DB always wins a true duplicate. Legacy entries never replace anything,
never stand alone, and never displace the default selection.

These models are being deprecated. When they go, this is a delete, not an edit.

REMOVAL CHECKLIST — `grep -rn LEGACY-DB src tests tests-e2e` should come back
empty when you are done:

  0. Rehearse it first on a throwaway branch — the script does steps 1-9
     mechanically and the suite tells you whether it worked:
         python3 scripts/rehearse_legacy_removal.py && python3 -m pytest -q
  1. Delete this file, tests/test_legacy_classifiers.py and
     scripts/rehearse_legacy_removal.py.
  2. survey_config.py — delete `legacy_prob_url_template`,
     `legacy_classifiers_url`, `legacy_prob_url()`, `has_legacy_db()` and the
     two ZTF values.
  3. probability.py::get_probability_context — drop the `include_legacy`
     kwarg, the import, the gather (back to a single awaited `_get`) and the
     merge block.
  4. classifiers.py::get_tidy_classifiers — the same four deletions.
     Optionally prune the now-dead legacy names from _PRIORITY["ztf"]
     (lc_classifier, lc_classifier_{top,transient,stochastic,periodic}).
  5. routes/htmx.py — drop `include_legacy` from index(), search_form(),
     list_objects(), detail() and probability(), from `_share_url`, and
     `has_legacy_db`/`include_legacy` from the template contexts.
  6. templates/index.html.jinja + main_table_objects/objects_table.html.jinja
     — one `filter_qs` line each.
  7. templates/search_form/form.html.jinja — the checkbox block, its <style>
     rule, and the `hx-include="#include-legacy"` line on each survey button
     (all delimited or marked; the button hx-get URLs stay as they are).
  8. templates/object_detail/container.html.jinja — the `include_legacy`
     query param and the `legacy:changed from:body` trigger token.
  9. static/js/helpers.js — the include_legacy line in send_form_Data.
 10. Delete the legacy cases from tests/test_{probability,classifiers,routes}.py
     and tests-e2e/specs/legacy-toggle.spec.js, plus the legacy-host fixtures
     (GET-api-alerce-online-ztf-v1-classifiers-*.json and
     GET-api-alerce-online-ztf-v1-objects-*-probabilities-*.json).

NOT part of this feature, leave them alone: the `label` and `is_legacy` fields
on groups and classifier entries (label == key, is_legacy == False without
this module), `_format_version`, and `classifier_survey_ids`.

One thing deliberately outlives the code: `?include_legacy=1` in old shared
links. FastAPI ignores undeclared query params, so such a link degrades to the
default view — which after retirement is the only truth there is.

Design note — why the shapers are injected rather than imported: this module
reuses `shape_probability_context` and `tidy_classifiers`, while those modules
call into this one. Importing both ways is a cycle, and a function-body import
would hide it. Taking the shaper as an argument keeps the dependency arrow
pointing one way and leaves nothing here to unpick on retirement day.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Callable

from . import alerce_client
from .survey_config import SC

log = logging.getLogger(__name__)

#: Appended to the DISPLAY text of a legacy-sourced entry. Never to its `key`
#: or `classifier_name` — those are identities and filter values.
LEGACY_SUFFIX = " (legacy)"


_SEMVER = re.compile(r"(\d+(?:\.\d+)+)")


def _version_token(group: dict[str, Any]) -> str | None:
    """The dotted number inside a version string, for duplicate detection only.

    The two databases spell the same model's version differently — legacy
    prefixes the classifier name ("stamp_classifier_1.0.4" vs "1.0.4") and
    suffixes a channel ("2.1.1_beta" vs "2.1.1"). Comparing the raw strings
    would let the same model appear twice, which is exactly what "the new DB
    always wins" is meant to prevent.

    Only ever used to decide whether to DROP a legacy group; display always
    uses the raw version, so nothing here can invent a version a DB never
    reported. Returns None when there is no dotted number, in which case the
    caller falls back to the exact key and keeps the entry.
    """
    # Read it off `key`, not `classifier_version`: the new API reports a packed
    # integer (104) that only becomes "1.0.4" inside the key. Strip the
    # classifier name first so a name carrying its own digits
    # ("stamp_classifier_rubin_beta_20260421") can't be mistaken for a version.
    name = group.get("classifier_name") or ""
    tail = str(group.get("key") or "").removeprefix(name)
    match = _SEMVER.search(tail)
    return match.group(1) if match else None


# --- fetching ---------------------------------------------------------------
#
# Both fetchers answer `None` rather than raising, for three distinct reasons:
# the caller didn't ask for legacy, the survey has no legacy DB (LSST), or the
# legacy host is unreachable. None of those should take down a panel whose
# primary data source answered fine, and keeping the tolerance here means it
# disappears with the module instead of leaving a try/except behind.


async def fetch_probability_rows(
    *, survey: str, oid: str, enabled: bool
) -> list[Any] | None:
    """Legacy probability rows for one object, or None."""
    if not enabled:
        return None
    url = SC(survey).legacy_prob_url(oid)
    if url is None:
        return None
    try:
        raw = await alerce_client._get(url)
    except Exception:
        log.warning("legacy probabilities unavailable for %s/%s", survey, oid)
        return None
    return raw if isinstance(raw, list) else None


async def fetch_classifier_rows(*, survey: str, enabled: bool) -> list[Any] | None:
    """The legacy classifier list for one survey, or None."""
    if not enabled:
        return None
    url = SC(survey).legacy_classifiers_url
    if url is None:
        return None
    try:
        raw = await alerce_client._get(url)
    except Exception:
        log.warning("legacy classifier list unavailable for %s", survey)
        return None
    return raw if isinstance(raw, list) else None


# --- the two call-site entry points -----------------------------------------
#
# Each is a single statement at the call site that takes the already-built
# result and returns it enriched, so retirement is a pure block deletion with
# nothing to put back. That is deliberately preferred over gathering the two
# fetches concurrently: the legacy fetch now runs after the primary one, which
# costs latency only on the opted-in path, in exchange for a removal that
# cannot be got wrong.


async def merge_probability_context_into(
    ctx: dict[str, Any],
    *,
    survey: str,
    oid: str,
    classifier: str | None,
    enabled: bool,
    shape: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Fetch and fold the legacy radar groups into `ctx`; a no-op when off."""
    rows = await fetch_probability_rows(survey=survey, oid=oid, enabled=enabled)
    if not rows:
        return ctx
    return merge_probability_context(
        ctx, rows, survey=survey, classifier=classifier, shape=shape
    )


async def append_legacy_classifiers(
    entries: list[dict[str, Any]],
    *,
    survey: str,
    enabled: bool,
    tidy: Callable[[Any, str], list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Fetch and append the legacy dropdown entries; a no-op when off."""
    rows = await fetch_classifier_rows(survey=survey, enabled=enabled)
    if not rows:
        return entries
    return append_legacy_only(entries, rows, survey=survey, tidy=tidy)


# --- merging ----------------------------------------------------------------


def merge_probability_context(
    ctx: dict[str, Any],
    legacy_raw: Any,
    *,
    survey: str,
    classifier: str | None,
    shape: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Append legacy radar groups to `ctx`, marked and last.

    A classifier present in both DBs usually differs by version (BHRF 2.2.0 new
    vs 2.1.0 legacy); those are two genuinely different models and BOTH are
    kept, the legacy one below. Only an exact `key` collision — same name AND
    same version — is a true duplicate, and there the new DB wins.

    Appending is the whole sort: `shape_probability_context` does no group-level
    ordering, so there is no comparator to extend.
    """
    legacy_ctx = shape(legacy_raw, survey=survey, classifier=classifier)

    seen = {g["key"] for g in ctx["groups"]}
    seen_models = set()
    for g in ctx["groups"]:
        token = _version_token(g)
        if token is not None:
            seen_models.add((g["classifier_name"], token))
    appended: list[dict[str, Any]] = []
    for group in legacy_ctx["groups"]:
        if group["key"] in seen:
            continue  # the new DB already has this exact model+version
        token = _version_token(group)
        if token is not None and (group["classifier_name"], token) in seen_models:
            # Same model, differently spelled version (legacy
            # "stamp_classifier_1.0.4" / "2.1.1_beta" vs new "1.0.4" / "2.1.1").
            # A genuinely different version — BHRF 2.1.0 vs 2.2.0 — has a
            # different token and is kept.
            continue
        group["is_legacy"] = True
        group["label"] = group["key"] + LEGACY_SUFFIX
        appended.append(group)

    ctx["groups"] = ctx["groups"] + appended

    # Legacy may supply a default only when the new DB supplied none at all —
    # i.e. it has nothing for this object, or a `?classifier=` deep-link matched
    # no new group. It must never displace a new-DB default.
    if ctx.get("default_key") is None and appended:
        ctx["default_key"] = legacy_ctx["default_key"] or appended[0]["key"]

    return ctx


def append_legacy_only(
    entries: list[dict[str, Any]],
    legacy_raw: Any,
    *,
    survey: str,
    tidy: Callable[[Any, str], list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Append the classifier names the new DB doesn't have, marked and last.

    Unlike the radar, the search dropdown is keyed by classifier NAME alone —
    the version filter is disabled repo-wide because ZTF's list_objects returns
    zero rows for any value (see search_form/form.html.jinja). So a second entry
    for a name the new DB already has would submit a byte-identical search;
    only names absent from the new DB earn a row.

    Appending AFTER tidy_classifiers has priority-sorted is what pins these to
    the bottom, and it is why the stale legacy names still sitting in
    _PRIORITY["ztf"] stay harmless instead of hoisting `lc_classifier` above
    the current models.
    """
    known = {e["classifier_name"] for e in entries}
    appended: list[dict[str, Any]] = []
    for entry in tidy(legacy_raw, survey):
        if entry["classifier_name"] in known:
            continue
        entry["is_legacy"] = True
        # formatted_name is display text; classifier_name is the submitted
        # filter value and stays bare.
        entry["formatted_name"] = entry["formatted_name"] + LEGACY_SUFFIX
        appended.append(entry)

    return entries + appended
