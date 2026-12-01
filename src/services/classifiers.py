"""Classifier dropdown building.

The ALeRCE API returns one row per (classifier_name, classifier_version);
for the UI we want one entry per classifier_name with its class list. Priority
ordering matches the prototype so the "top" classifier lands first.
"""
from __future__ import annotations

import asyncio
from typing import Any

from . import alerce_client
from . import legacy_classifiers  # LEGACY-DB
from .survey_config import SC

# Lower = earlier in the dropdown. Unknown classifiers fall back to 999.
# The survey's `default_classifier` (in survey_config.py) should appear at
# the top so the form's pre-selection lines up with the first dropdown
# option a user would scan.
_PRIORITY: dict[str, dict[str, int]] = {
    "lsst": {
        "stamp_classifier_rubin_beta_20260421": 0,
        "stamp_classifier_rubin_beta": 1,
        "lc_classifier_top": 2,
        "lc_classifier_transient": 3,
        "lc_classifier_stochastic": 4,
        "lc_classifier_periodic": 5,
    },
    "ztf": {
        "lc_classifier_BHRF_forced_phot": 0,
        "lc_classifier_BHRF_forced_phot_top": 1,
        "lc_classifier_BHRF_forced_phot_transient": 2,
        "lc_classifier_BHRF_forced_phot_stochastic": 3,
        "lc_classifier_BHRF_forced_phot_periodic": 4,
        "lc_classifier": 5,
        "lc_classifier_top": 6,
        "lc_classifier_transient": 7,
        "lc_classifier_stochastic": 8,
        "lc_classifier_periodic": 9,
        "stamp_classifier": 10,
    },
}


def _format_name(raw: str) -> str:
    return raw.replace("_", " ").replace(" classifier", " classifier")


def tidy_classifiers(raw: Any, survey: str) -> list[dict[str, Any]]:
    """Dedupe by classifier_name, collect classes + versions, sort by priority.

    Each entry carries a `versions` list (in the order returned by the API)
    and a `latest_version` (lexicographic max). The latest is what the
    "Latest" option in the version dropdown sends to the upstream API; we
    pick lex-max because the version strings in production are mostly
    "N.N.N"-shaped, where lex order tracks chronology closely enough for
    a UI default. "Any" lets the user opt out by sending nothing.
    """
    rows = raw if isinstance(raw, list) else raw.get("classifiers", [])
    priorities = _PRIORITY.get(survey, {})
    cfg = SC(survey)

    by_name: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = row.get("classifier_name")
        if not name:
            continue
        # The multisurvey endpoint returns EVERY survey's classifiers in one
        # list, so without this the LSST dropdown also offered ZTF's.
        if not cfg.owns_classifier_row(row):
            continue
        classes = row.get("classes") or []
        version = row.get("classifier_version")
        entry = by_name.setdefault(
            name,
            {
                "classifier_name": name,
                "formatted_name": _format_name(name),
                "classes": [],
                "versions": [],
                "latest_version": None,
            },
        )
        # Merge class lists across versions, preserving order, no dupes.
        seen = set(entry["classes"])
        for c in classes:
            if c not in seen:
                entry["classes"].append(c)
                seen.add(c)
        if version and version not in entry["versions"]:
            entry["versions"].append(version)

    for entry in by_name.values():
        entry["latest_version"] = max(entry["versions"]) if entry["versions"] else None

    result = list(by_name.values())
    result.sort(key=lambda e: priorities.get(e["classifier_name"], 999))
    return result


async def get_tidy_classifiers(
    survey: str,
    *,
    include_legacy: bool = False,  # LEGACY-DB
) -> list[dict[str, Any]]:
    # LEGACY-DB: see get_probability_context for why a plain gather is safe.
    raw, legacy_raw = await asyncio.gather(
        alerce_client.get_classifiers(survey),
        legacy_classifiers.fetch_classifier_rows(
            survey=survey, enabled=include_legacy
        ),
    )
    entries = tidy_classifiers(raw, survey)
    if legacy_raw:  # LEGACY-DB
        entries = legacy_classifiers.append_legacy_only(
            entries, legacy_raw, survey=survey, tidy=tidy_classifiers
        )
    return entries
