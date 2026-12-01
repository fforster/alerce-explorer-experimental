"""Legacy classifier DB merge — DELETE WITH src/services/legacy_classifiers.py.

The invariant under test throughout: the merge is ADDITIVE. There is no
"legacy only" mode. Legacy entries are appended, marked, and can never replace
a new-DB entry or displace its default.
"""
from __future__ import annotations

import pytest

from src.services import legacy_classifiers as legacy
from src.services.classifiers import tidy_classifiers
from src.services.probability import shape_probability_context


def _prow(classifier, version, class_name, prob):
    return {
        "classifier_name": classifier,
        "classifier_version": version,
        "class_name": class_name,
        "probability": prob,
    }


def _merge(new_rows, legacy_rows, *, survey="ztf", classifier=None):
    ctx = shape_probability_context(new_rows, survey=survey, classifier=classifier)
    return legacy.merge_probability_context(
        ctx,
        legacy_rows,
        survey=survey,
        classifier=classifier,
        shape=shape_probability_context,
    )


# --- fetch: three ways of saying "no legacy", none of them an exception ------


@pytest.mark.asyncio
async def test_disabled_makes_no_http_call_at_all(monkeypatch):
    async def boom(*a, **kw):  # pragma: no cover - must never run
        raise AssertionError("legacy fetch must not touch the network when off")

    monkeypatch.setattr("src.services.alerce_client._get", boom)
    assert await legacy.fetch_probability_rows(
        survey="ztf", oid="ZTF19abluyxo", enabled=False
    ) is None
    assert await legacy.fetch_classifier_rows(survey="ztf", enabled=False) is None


@pytest.mark.asyncio
async def test_lsst_has_no_legacy_db_so_the_flag_is_inert(monkeypatch):
    async def boom(*a, **kw):  # pragma: no cover
        raise AssertionError("LSST has no legacy DB to fetch")

    monkeypatch.setattr("src.services.alerce_client._get", boom)
    assert await legacy.fetch_probability_rows(
        survey="lsst", oid="314003014107006318", enabled=True
    ) is None
    assert await legacy.fetch_classifier_rows(survey="lsst", enabled=True) is None


@pytest.mark.asyncio
async def test_upstream_failure_degrades_to_none_instead_of_raising(monkeypatch):
    async def dead(*a, **kw):
        raise RuntimeError("legacy host unreachable")

    monkeypatch.setattr("src.services.alerce_client._get", dead)
    assert await legacy.fetch_probability_rows(
        survey="ztf", oid="ZTF19abluyxo", enabled=True
    ) is None
    assert await legacy.fetch_classifier_rows(survey="ztf", enabled=True) is None


# --- radar groups -----------------------------------------------------------


def test_same_name_different_version_keeps_both_with_legacy_last():
    """BHRF 2.2.0 (new) and 2.1.0 (legacy) are two different models."""
    ctx = _merge(
        [_prow("lc_classifier_BHRF_forced_phot", 220, "SNIa", 0.5)],
        [_prow("lc_classifier_BHRF_forced_phot", "2.1.0", "SNIa", 0.4)],
    )
    keys = [g["key"] for g in ctx["groups"]]
    assert keys == [
        "lc_classifier_BHRF_forced_phot v2.2.0",
        "lc_classifier_BHRF_forced_phot v2.1.0",
    ]
    assert ctx["groups"][1]["is_legacy"] is True
    assert ctx["groups"][1]["label"] == "lc_classifier_BHRF_forced_phot v2.1.0 (legacy)"


def test_identical_key_drops_the_legacy_copy():
    """Same name AND version is a true duplicate; the new DB wins."""
    ctx = _merge(
        [_prow("stamp_classifier", "1.0.4", "SN", 0.9)],
        [_prow("stamp_classifier", "1.0.4", "SN", 0.1)],
    )
    assert len(ctx["groups"]) == 1
    assert ctx["groups"][0]["is_legacy"] is False
    assert ctx["groups"][0]["classes"][0]["probability"] == 0.9


def test_legacy_only_classifiers_append_after_every_new_one():
    ctx = _merge(
        [
            _prow("lc_classifier_BHRF_forced_phot", 220, "SNIa", 0.5),
            _prow("stamp_classifier", "1.0.4", "SN", 0.3),
        ],
        [
            _prow("lc_classifier", "hierarchical_rf_1.1.0", "SNIbc", 0.3),
            _prow("LC_classifier_ATAT_forced_phot(beta)", "beta", "SNIa", 0.2),
        ],
    )
    flags = [g["is_legacy"] for g in ctx["groups"]]
    assert flags == [False, False, True, True], "legacy must never interleave"


def test_suffix_never_touches_key_or_classifier_name():
    """`key` is the <option> value radar.js matches on; `classifier_name`
    feeds the Back-to-results filter link. Neither may carry display text."""
    ctx = _merge([], [_prow("lc_classifier", "1.1.13", "SNIa", 0.5)])
    g = ctx["groups"][0]
    assert legacy.LEGACY_SUFFIX not in g["key"]
    assert legacy.LEGACY_SUFFIX not in g["classifier_name"]
    assert g["label"].endswith(legacy.LEGACY_SUFFIX)


def test_legacy_never_displaces_a_new_db_default():
    ctx = _merge(
        [_prow("lc_classifier_BHRF_forced_phot", 220, "SNIa", 0.5)],
        [_prow("lc_classifier", "1.1.13", "SNIbc", 0.9)],
    )
    assert ctx["default_key"] == "lc_classifier_BHRF_forced_phot v2.2.0"


def test_legacy_supplies_a_default_only_when_the_new_db_had_none():
    """The ZTF19abluyxo-shaped case, inverted: nothing in the new DB."""
    ctx = _merge([], [_prow("lc_classifier", "1.1.13", "SNIbc", 0.9)])
    assert ctx["default_key"] == "lc_classifier v1.1.13"


def test_merging_nothing_leaves_the_context_untouched():
    ctx = _merge([_prow("lc_classifier_BHRF_forced_phot", 220, "SNIa", 0.5)], [])
    assert len(ctx["groups"]) == 1
    assert ctx["groups"][0]["is_legacy"] is False


# --- search dropdown entries ------------------------------------------------


def _entries(new_names, legacy_names, survey="ztf"):
    new_rows = [{"classifier_name": n, "classes": ["SNIa"]} for n in new_names]
    legacy_rows = [{"classifier_name": n, "classes": ["SNIa"]} for n in legacy_names]
    return legacy.append_legacy_only(
        tidy_classifiers(new_rows, survey),
        legacy_rows,
        survey=survey,
        tidy=tidy_classifiers,
    )


def test_dropdown_appends_only_names_the_new_db_lacks():
    """A duplicate name would submit a byte-identical search (the version
    filter is disabled repo-wide), so only unseen names earn a row."""
    out = _entries(
        ["lc_classifier_BHRF_forced_phot", "stamp_classifier"],
        ["lc_classifier_BHRF_forced_phot", "stamp_classifier", "lc_classifier"],
    )
    names = [e["classifier_name"] for e in out]
    assert names.count("lc_classifier_BHRF_forced_phot") == 1
    assert names.count("stamp_classifier") == 1
    assert names[-1] == "lc_classifier"
    assert out[-1]["is_legacy"] is True


def test_dropdown_legacy_entries_sort_last_despite_priority():
    """`lc_classifier` has _PRIORITY rank 5 for ZTF — below stamp_classifier's
    10 — yet must still land at the bottom once it is legacy-sourced."""
    out = _entries(["stamp_classifier"], ["lc_classifier"])
    assert [e["classifier_name"] for e in out] == ["stamp_classifier", "lc_classifier"]


def test_dropdown_suffixes_display_name_but_not_the_filter_value():
    out = _entries([], ["lc_classifier"])
    assert out[0]["classifier_name"] == "lc_classifier"  # submitted to the API
    assert out[0]["formatted_name"].endswith(legacy.LEGACY_SUFFIX)


def test_dropdown_legacy_entry_keeps_its_class_list():
    """classes_select is a pure passthrough of data-classes, so a legacy-only
    classifier still needs its classes to reach the dependent dropdown."""
    out = _entries([], ["lc_classifier"])
    assert out[0]["classes"] == ["SNIa"]


def test_same_model_spelled_differently_is_still_a_duplicate():
    """The two DBs spell one model's version differently: legacy prefixes the
    classifier name and suffixes a channel. Comparing raw strings would show
    the same model twice."""
    ctx = _merge(
        [
            _prow("stamp_classifier", "1.0.4", "SN", 0.6),
            _prow("stamp_classifier_2025_beta", "2.1.1", "SN", 0.4),
        ],
        [
            _prow("stamp_classifier", "stamp_classifier_1.0.4", "SN", 0.1),
            _prow("stamp_classifier_2025_beta", "2.1.1_beta", "SN", 0.1),
        ],
    )
    assert [g["is_legacy"] for g in ctx["groups"]] == [False, False]


def test_a_genuinely_different_version_is_not_collapsed():
    """BHRF 2.1.0 vs 2.2.0 have different tokens and must both survive —
    this is the case the toggle exists for."""
    ctx = _merge(
        [_prow("lc_classifier_BHRF_forced_phot", 220, "SNIa", 0.5)],
        [_prow("lc_classifier_BHRF_forced_phot", "2.1.0", "SNIa", 0.4)],
    )
    assert [g["is_legacy"] for g in ctx["groups"]] == [False, True]


def test_a_version_with_no_dotted_number_falls_back_to_the_exact_key():
    ctx = _merge(
        [_prow("lc_classifier", "1.0.0", "SNIa", 0.5)],
        [_prow("lc_classifier", "beta", "SNIa", 0.4)],
    )
    assert [g["is_legacy"] for g in ctx["groups"]] == [False, True]


def test_self_describing_versions_drop_the_v_prefix():
    """"vhierarchical_rf_1.1.0" reads like a typo."""
    ctx = _merge([], [_prow("lc_classifier", "hierarchical_rf_1.1.0", "SNIa", 0.5)])
    assert ctx["groups"][0]["key"] == "lc_classifier hierarchical_rf_1.1.0"
    assert ctx["groups"][0]["label"] == "lc_classifier hierarchical_rf_1.1.0 (legacy)"


def test_packed_integer_versions_still_dedupe_against_legacy_strings():
    """Regression: the new API reports stamp_classifier as the integer 104,
    which only becomes "1.0.4" inside the key. Reading the raw field let
    legacy's "stamp_classifier_1.0.4" through as a false non-duplicate."""
    ctx = _merge(
        [_prow("stamp_classifier", 104, "SN", 0.6)],
        [_prow("stamp_classifier", "stamp_classifier_1.0.4", "SN", 0.1)],
    )
    assert [g["is_legacy"] for g in ctx["groups"]] == [False]


def test_digits_in_the_classifier_name_are_not_read_as_a_version():
    """`stamp_classifier_rubin_beta_20260421` must not match on "20260421"."""
    ctx = _merge(
        [_prow("stamp_classifier_rubin_beta_20260421", 202, "SN", 0.6)],
        [_prow("stamp_classifier_rubin_beta_20260421", "1.0.0", "SN", 0.1)],
    )
    assert [g["is_legacy"] for g in ctx["groups"]] == [False, True]
