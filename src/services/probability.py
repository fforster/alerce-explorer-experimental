"""Radar-plot probability context.

ALeRCE's probability endpoint returns a flat list — one row per
(classifier_name, classifier_version, class_name). The UI wants a radar plot
per classifier+version, with a picker to swap between them client-side, so
we group here and let the template embed the whole payload as JSON.
"""
from __future__ import annotations

import asyncio
from typing import Any

from . import alerce_client
from . import legacy_classifiers  # LEGACY-DB
from .survey_config import SC


def _format_version(version: Any) -> Any:
    """Render the multisurvey API's packed integer versions as dotted strings.

    That endpoint reports a version as an integer — 220, 104, 211, 201, 202 —
    while the classifiers endpoint spells the same models "2.2.0", "1.0.4",
    "2.1.1", "2.0.1", "2.0.2". Verified identical for all five, so a 3-digit
    value is unpacked digit-per-component.

    Deliberately narrow: 2-digit and 4+-digit values are ambiguous and
    unattested, and strings ("2.1.0", "hierarchical_rf_1.1.0") are already in
    the right form. Anything that isn't exactly three digits is returned
    verbatim, so an unexpected shape degrades to the raw value rather than to a
    wrong one.
    """
    text = str(version)
    if len(text) == 3 and text.isdigit():
        return ".".join(text)
    return version


def _group_key(row: dict[str, Any]) -> str:
    name = row.get("classifier_name") or "?"
    version = _format_version(row.get("classifier_version"))
    if not version:
        return name
    # The "v" prefix only makes sense for a bare number. Some versions are
    # self-describing strings ("hierarchical_rf_1.1.0", "stamp_classifier_1.0.0")
    # and "vhierarchical_rf_1.1.0" reads like a typo.
    text = str(version)
    return f"{name} v{text}" if text[:1].isdigit() else f"{name} {text}"


def shape_probability_context(
    raw: Any, *, survey: str, classifier: str | None = None
) -> dict[str, Any]:
    """Group raw probability rows by classifier+version; pick a default.

    `classifier` is an optional override (as passed through from a deep-link
    URL) — when present, the group whose `classifier_name` matches wins the
    `default_key` slot, so the radar opens on the classifier the user linked
    to rather than the survey's default.

    Output:
      {
        "groups": [
          {"key": "lc_classifier v...", "classifier_name": "...",
           "classifier_version": "...",
           "classes": [{"class_name": "...", "probability": 0.42,
                         "is_max": bool}, ...]},
          ...
        ],
        "default_key": "<one of the keys>" or None,
      }
    """
    rows = raw if isinstance(raw, list) else []
    by_key: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not row.get("class_name"):
            continue
        key = _group_key(row)
        group = by_key.setdefault(
            key,
            {
                "key": key,
                # What the picker DISPLAYS. Always set, and equal to `key`
                # unless something (today: the legacy merge) needs to annotate
                # an entry. Kept separate because `key` is the identity the
                # <option> value and radar.js::findGroup match on, and
                # `classifier_name` is a real filter value that feeds the
                # Back-to-results link — neither may carry display text.
                "label": key,
                "is_legacy": False,
                "classifier_name": row.get("classifier_name"),
                "classifier_version": row.get("classifier_version"),
                "classes": [],
            },
        )
        group["classes"].append(
            {
                "class_name": row["class_name"],
                "probability": row.get("probability"),
            }
        )

    groups: list[dict[str, Any]] = []
    for group in by_key.values():
        # Order classes within a group by descending probability so the radar
        # reads consistently between classifiers. Mark the max so the
        # renderer can highlight it.
        group["classes"].sort(key=lambda c: (c["probability"] or 0.0), reverse=True)
        if group["classes"]:
            top = group["classes"][0]["probability"]
            for c in group["classes"]:
                c["is_max"] = c["probability"] == top
        groups.append(group)

    # Default selection, in order of preference:
    #   1. explicit `classifier` override (from a deep-link URL)
    #   2. the survey's primary classifier
    #   3. the first group we see
    default_key: str | None = None
    if classifier:
        default_key = next(
            (g["key"] for g in groups if g["classifier_name"] == classifier), None
        )
    if default_key is None:
        default_name = SC(survey).default_classifier
        default_key = next(
            (g["key"] for g in groups if g["classifier_name"] == default_name), None
        )
    if default_key is None and groups:
        default_key = groups[0]["key"]

    return {"groups": groups, "default_key": default_key}


async def get_probability_context(
    *,
    survey: str,
    oid: str,
    classifier: str | None = None,
    include_legacy: bool = False,  # LEGACY-DB
) -> dict[str, Any]:
    cfg = SC(survey)
    # LEGACY-DB: the two fetches run concurrently, so opting into legacy costs
    # max() rather than sum() of the two upstream timeouts. A plain gather is
    # safe because fetch_probability_rows answers None instead of raising —
    # the required fetch still propagates, the optional one cannot break the
    # panel, and that tolerance is deleted along with legacy_classifiers.
    raw, legacy_raw = await asyncio.gather(
        alerce_client._get(cfg.prob_url(oid)),
        legacy_classifiers.fetch_probability_rows(
            survey=survey, oid=oid, enabled=include_legacy
        ),
    )
    ctx = shape_probability_context(raw, survey=survey, classifier=classifier)
    if legacy_raw:  # LEGACY-DB
        ctx = legacy_classifiers.merge_probability_context(
            ctx,
            legacy_raw,
            survey=survey,
            classifier=classifier,
            shape=shape_probability_context,
        )
    return ctx
