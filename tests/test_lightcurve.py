"""Tests for shape_lightcurve: bucketing, band ordering, unit handling."""
from __future__ import annotations

import math

from src.services.lightcurve import (
    _extract_multiband_period,
    _merge_ztf_v2_corr,
    shape_lightcurve,
)


def _ztf_det(mjd, fid, magpsf, sigmapsf=0.05, candid="100"):
    return {
        "mjd": mjd, "fid": fid, "magpsf": magpsf,
        "sigmapsf": sigmapsf, "candid": candid, "isdiffpos": 1,
    }


def _lsst_det(mjd, band_int, flux, flux_err=10.0, measurement_id=1):
    return {
        "mjd": mjd, "band": band_int,
        "band_map": {"1": "g", "2": "r", "3": "i", "4": "z", "5": "y", "6": "u"},
        "psfFlux": flux, "psfFluxErr": flux_err,
        "measurement_id": measurement_id,
    }


def test_ztf_bucket_by_band_and_convert_mag_to_njy():
    raw = {"detections": [
        _ztf_det(60000.0, 1, 20.0, candid="1"),
        _ztf_det(60001.0, 2, 19.0, candid="2"),
        _ztf_det(60002.0, 1, 19.5, candid="3"),
    ]}
    out = shape_lightcurve(raw, survey="ztf")
    band_names = [b["name"] for b in out["bands"]]
    # ZTF bands appear in survey canonical order g, r, i
    assert band_names == ["g", "r"]
    assert out["n_det"] == 3
    # mag 20 → 10^((31.4-20)/2.5) ≈ 36307.8 nJy
    g_first = out["bands"][0]["points"][0]
    assert math.isclose(g_first["flux"], 10 ** ((31.4 - 20.0) / 2.5), rel_tol=1e-9)


def test_ztf_points_sorted_by_mjd():
    raw = {"detections": [
        _ztf_det(60005.0, 1, 20.0, candid="b"),
        _ztf_det(60001.0, 1, 20.0, candid="a"),
    ]}
    out = shape_lightcurve(raw, survey="ztf")
    assert [p["mjd"] for p in out["bands"][0]["points"]] == [60001.0, 60005.0]


def test_ztf_drops_rows_missing_mag_or_mjd():
    raw = {"detections": [
        _ztf_det(60000.0, 1, 20.0, candid="1"),
        {"mjd": 60001.0, "fid": 2, "candid": "2"},         # no magpsf
        {"fid": 1, "magpsf": 20.0, "candid": "3"},          # no mjd
    ]}
    out = shape_lightcurve(raw, survey="ztf")
    assert out["n_det"] == 1


def test_lsst_passes_flux_through_and_resolves_band_letter():
    raw = {"detections": [
        _lsst_det(60000.0, 1, 1234.5),
        _lsst_det(60001.0, 4, 500.0),
    ]}
    out = shape_lightcurve(raw, survey="lsst")
    # LSST canonical order is u,g,r,i,z,y so g comes before z
    band_names = [b["name"] for b in out["bands"]]
    assert band_names == ["g", "z"]
    assert out["bands"][0]["points"][0]["flux"] == 1234.5
    assert out["bands"][1]["points"][0]["flux"] == 500.0


def test_empty_detections_returns_zero_count():
    out = shape_lightcurve({"detections": []}, survey="lsst")
    assert out["n_det"] == 0
    assert out["bands"] == []
    assert out["n_fp"] == 0
    assert out["forced_phot_bands"] == []


def test_identifier_preserved_as_string():
    raw = {"detections": [_ztf_det(60000.0, 1, 20.0, candid=12345)]}
    out = shape_lightcurve(raw, survey="ztf")
    p = out["bands"][0]["points"][0]
    assert p["identifier"] == "12345"


def test_has_stamp_flag_propagates_from_upstream():
    raw = {"detections": [
        {**_ztf_det(60000.0, 1, 20.0, candid="1"), "has_stamp": True},
        {**_ztf_det(60001.0, 1, 20.0, candid="2"), "has_stamp": False},
        _ztf_det(60002.0, 1, 20.0, candid="3"),  # has_stamp missing → False
    ]}
    out = shape_lightcurve(raw, survey="ztf")
    flags = [p["has_stamp"] for p in out["bands"][0]["points"]]
    assert flags == [True, False, False]


def test_lsst_identifier_uses_measurement_id():
    raw = {"detections": [_lsst_det(60000.0, 1, 1000.0, measurement_id=9123456789012345)]}
    out = shape_lightcurve(raw, survey="lsst")
    assert out["bands"][0]["points"][0]["identifier"] == "9123456789012345"


def test_ztf_sci_flux_propagated_from_mag_corr():
    raw = {"detections": [{
        "mjd": 60000.0, "fid": 1,
        "magpsf": 20.0, "sigmapsf": 0.05,
        "magpsf_corr": 19.8, "sigmapsf_corr": 0.04,
        "candid": "1", "isdiffpos": 1,
    }]}
    out = shape_lightcurve(raw, survey="ztf")
    p = out["bands"][0]["points"][0]
    assert p["sci_flux"] == math.pow(10.0, (31.4 - 19.8) / 2.5)
    assert p["e_sci_flux"] is not None and p["e_sci_flux"] > 0


def test_ztf_sci_flux_none_when_mag_corr_missing():
    raw = {"detections": [_ztf_det(60000.0, 1, 20.0, candid="1")]}
    out = shape_lightcurve(raw, survey="ztf")
    p = out["bands"][0]["points"][0]
    assert p["sci_flux"] is None
    assert p["e_sci_flux"] is None


def test_has_science_flux_reflects_survey_capability():
    # Both surveys publish science (absolute) flux — ZTF via magpsf_corr, LSST
    # via scienceFlux — so the toggle is available on both.
    raw = {"detections": [_ztf_det(60000.0, 1, 20.0, candid="1")]}
    assert shape_lightcurve(raw, survey="ztf")["has_science_flux"] is True
    raw_lsst = {"detections": [_lsst_det(60000.0, 1, 1000.0)]}
    assert shape_lightcurve(raw_lsst, survey="lsst")["has_science_flux"] is True


def test_lsst_fp_buckets_into_forced_phot_bands():
    raw = {"detections": [_lsst_det(60000.0, 1, 1000.0)]}
    fp = [
        _lsst_det(59999.0, 1, 50.0, measurement_id=10),
        _lsst_det(59998.0, 2, 30.0, measurement_id=11),
    ]
    out = shape_lightcurve(raw, survey="lsst", fp_raw=fp)
    assert out["n_fp"] == 2
    fp_names = [b["name"] for b in out["forced_phot_bands"]]
    assert fp_names == ["g", "r"]
    # Detections are independent of FP.
    assert out["n_det"] == 1
    assert [b["name"] for b in out["bands"]] == ["g"]


def test_ztf_fp_converts_mag_to_njy_same_as_detections():
    raw = {"detections": []}
    fp = [_ztf_det(60000.0, 1, 20.0, candid=999)]
    out = shape_lightcurve(raw, survey="ztf", fp_raw=fp)
    import math as _m
    assert out["n_fp"] == 1
    assert _m.isclose(
        out["forced_phot_bands"][0]["points"][0]["flux"],
        10 ** ((31.4 - 20.0) / 2.5),
        rel_tol=1e-9,
    )


def test_fp_none_is_same_as_no_fp():
    raw = {"detections": [_lsst_det(60000.0, 1, 1000.0)]}
    a = shape_lightcurve(raw, survey="lsst", fp_raw=None)
    b = shape_lightcurve(raw, survey="lsst", fp_raw=[])
    assert a == b
    assert a["n_fp"] == 0


def test_merge_ztf_v2_corr_overrides_sentinel_sigmapsf():
    """v1's 100.0 sigmapsf_corr sentinel blocks sci-mode error bars; the v2
    lightcurve carries the real correction and should win the join."""
    v1 = [{
        "mjd": 60000.0, "fid": 1,
        "magpsf": 20.0, "sigmapsf": 0.05,
        "magpsf_corr": 19.8, "sigmapsf_corr": 100.0,  # sentinel → would reject
        "candid": "abc123", "isdiffpos": 1,
    }]
    fp_resp = {
        "detections": [
            {"candid": "abc123", "mag_corr": 19.7, "e_mag_corr": 0.04},
        ],
        "forced_photometry": [],
    }
    merged = _merge_ztf_v2_corr(list(v1), fp_resp)
    assert merged[0]["sigmapsf_corr"] == 0.04
    assert merged[0]["magpsf_corr"] == 19.7


def test_merge_ztf_v2_corr_prefers_e_mag_corr_ext():
    """On ALeRCE ZTF v2, `e_mag_corr` itself is often the 100.0 sentinel and
    `e_mag_corr_ext` carries the real error — checked against live data for
    ZTF18aaylgug. Take _ext when both are present."""
    v1 = [{
        "mjd": 60000.0, "fid": 2, "magpsf": 19.99, "sigmapsf": 0.15,
        "magpsf_corr": 17.55, "sigmapsf_corr": 100.0,
        "candid": "527220614415010003", "isdiffpos": -1,
    }]
    fp_resp = {"detections": [{
        "candid": "527220614415010003",
        "mag_corr": 17.55,
        "e_mag_corr": 100.0,           # sentinel again
        "e_mag_corr_ext": 0.016424736,  # the value we want
    }]}
    merged = _merge_ztf_v2_corr(list(v1), fp_resp)
    assert merged[0]["sigmapsf_corr"] == 0.016424736


def test_merge_ztf_v2_corr_joins_by_candid_string():
    """Candid comparison uses string conversion so int/str shapes both work
    (belt-and-braces for the LSST-OID-safety pattern, though ZTF candids
    fit in 64 bits)."""
    v1 = [{"mjd": 1.0, "fid": 1, "magpsf": 20.0,
           "magpsf_corr": 20.0, "sigmapsf_corr": 100.0, "candid": 12345}]
    fp_resp = {"detections": [
        {"candid": "12345", "mag_corr": 19.9, "e_mag_corr": 0.03},
    ]}
    merged = _merge_ztf_v2_corr(list(v1), fp_resp)
    assert merged[0]["sigmapsf_corr"] == 0.03


def test_merge_ztf_v2_corr_noops_on_missing_v2_match():
    """Detections with no v2 counterpart keep their v1 fields untouched
    (including the sentinel — downstream normalization still rejects it)."""
    v1 = [{"mjd": 1.0, "fid": 1, "magpsf": 20.0,
           "magpsf_corr": 20.0, "sigmapsf_corr": 100.0, "candid": "only-in-v1"}]
    fp_resp = {"detections": [
        {"candid": "something-else", "mag_corr": 19.9, "e_mag_corr": 0.03},
    ]}
    merged = _merge_ztf_v2_corr(list(v1), fp_resp)
    assert merged[0]["sigmapsf_corr"] == 100.0


def test_merge_ztf_v2_corr_noops_on_bad_fp_shape():
    v1 = [{"mjd": 1.0, "fid": 1, "magpsf": 20.0, "candid": "x"}]
    assert _merge_ztf_v2_corr(v1, None) is v1
    assert _merge_ztf_v2_corr(v1, []) is v1
    assert _merge_ztf_v2_corr(v1, {"detections": "not a list"}) is v1


def test_multiband_period_threads_into_shape():
    raw = {"detections": [_ztf_det(60000.0, 1, 20.0, candid="1")]}
    out = shape_lightcurve(raw, survey="ztf", multiband_period=1.234567)
    assert out["multiband_period"] == 1.234567


def test_multiband_period_defaults_to_none():
    """Surveys without a features endpoint (LSST) or objects without a
    period-finding score shouldn't surface the Fold button — None sentinel."""
    out = shape_lightcurve({"detections": []}, survey="lsst")
    assert out["multiband_period"] is None


def test_extract_multiband_period_finds_named_row():
    features = [
        {"name": "Amplitude", "value": 0.5, "fid": 1},
        {"name": "Multiband_period", "value": 2.345, "fid": 12},
        {"name": "Period_fit", "value": 0.001, "fid": 12},
    ]
    assert _extract_multiband_period(features) == 2.345


def test_extract_multiband_period_rejects_sentinels():
    # None / negative / NaN / non-numeric should all map to None so the
    # client hides the Fold button instead of folding at junk.
    assert _extract_multiband_period([{"name": "Multiband_period", "value": None}]) is None
    assert _extract_multiband_period([{"name": "Multiband_period", "value": -1.0}]) is None
    assert _extract_multiband_period([{"name": "Multiband_period", "value": float("nan")}]) is None
    assert _extract_multiband_period([{"name": "Multiband_period", "value": "n/a"}]) is None


def test_extract_multiband_period_missing_row_is_none():
    assert _extract_multiband_period([{"name": "Amplitude", "value": 0.5}]) is None
    assert _extract_multiband_period([]) is None
    assert _extract_multiband_period(None) is None
    assert _extract_multiband_period({"not": "a list"}) is None


def test_extract_multiband_period_picks_latest_version():
    """The feature endpoint bundles every extractor version ever run, each
    with its own Multiband_period. The API appends newest last, and the
    features-table modal defaults to the last version — the folding period
    must match that, or the user sees two different periods for one object
    (seen in the wild on ZTF20acuwouz)."""
    features = [
        {"name": "Multiband_period", "value": 0.465, "fid": 12,
         "version": "lc_classifier_1.2.1-P"},
        {"name": "Multiband_period", "value": 0.112, "fid": 12,
         "version": "lc_classifier_1.2.1-P-transitional"},
        {"name": "Multiband_period", "value": 1.0, "fid": 12, "version": "23.12.26a85"},
        {"name": "Multiband_period", "value": 10.22, "fid": 12, "version": "25.0.1a8"},
        {"name": "Multiband_period", "value": 10.16, "fid": 12, "version": "27.5.6"},
    ]
    assert _extract_multiband_period(features) == 10.16


def test_extract_multiband_period_hides_when_preferred_version_has_no_period():
    """If the preferred (pattern-ranked) version's Multiband_period is
    NaN/None, return None so the Fold button is hidden. Matches the
    features-table modal, which would render "—" for that version and the
    user shouldn't see a button folding at some other version's period."""
    features = [
        {"name": "Multiband_period", "value": 1.5, "version": "25.0.0"},
        {"name": "Multiband_period", "value": float("nan"), "version": "27.5.6"},
    ]
    # 27.5.6 ranks above 25.0.0 by (first, second) DESC; its value is NaN.
    assert _extract_multiband_period(features) is None


def test_extract_multiband_period_ignores_older_versions_with_larger_value():
    """Pattern-aware version picking beats simple "last-seen wins". An
    older `lc_classifier_1.2.1-P` value must not be picked over the
    newer `27.5.6` value (the ZTF20acuwouz case)."""
    features = [
        # Order intentionally scrambled to prove we don't rely on list order.
        {"name": "Multiband_period", "value": 10.16, "version": "27.5.6"},
        {"name": "Multiband_period", "value": 0.465, "version": "lc_classifier_1.2.1-P"},
        {"name": "Multiband_period", "value": 1.0, "version": "23.12.26a85"},
    ]
    assert _extract_multiband_period(features) == 10.16


def test_get_lightcurve_core_does_not_fetch_features_or_fp(monkeypatch):
    """Core LC fetch is detections-only — keeps the synchronous /htmx/lightcurve
    response fast (~2 s instead of ~15 s, which the slow TNS bridge dominated).
    Features and FP are now deferred via /htmx/lc_features and /htmx/lc_fp."""
    import asyncio

    from src.services import alerce_client, lightcurve as lc_mod

    calls: list[str] = []

    async def fake_get(url: str):
        calls.append(url)
        return {"detections": [_ztf_det(60000.0, 1, 20.0, candid="1")]}

    monkeypatch.setattr(alerce_client, "_get", fake_get)
    out = asyncio.run(lc_mod.get_lightcurve(survey="ztf", oid="ZTF20abcxyz"))
    assert out["n_det"] == 1
    # No FP, no features — those land via the deferred bundles.
    assert out["multiband_period"] is None
    assert out["parametric_fits"] == {}
    assert all("features" not in u for u in calls)
    assert all("v2" not in u for u in calls)


def test_get_lc_features_bundle_threads_period_and_fits(monkeypatch):
    """One features fetch populates both Multiband_period (Fold button) and
    the parametric-fits bundle. The "single fetch, two outputs" invariant
    is what keeps the periodogram pipeline-period reference line and the
    overlay picker from drifting apart from the modal."""
    import asyncio

    from src.services import alerce_client, lightcurve as lc_mod

    feature_calls = 0

    async def fake_get(url: str):
        nonlocal feature_calls
        if "features" in url:
            feature_calls += 1
            return [
                {"name": "Multiband_period", "value": 3.14, "fid": 12, "version": "27.5.6"},
                {"name": "SPM_A", "value": 0.5, "fid": 1, "version": "27.5.6"},
                {"name": "SPM_beta", "value": 0.3, "fid": 1, "version": "27.5.6"},
                {"name": "SPM_t0", "value": 5.0, "fid": 1, "version": "27.5.6"},
                {"name": "SPM_gamma", "value": 2.0, "fid": 1, "version": "27.5.6"},
                {"name": "SPM_tau_rise", "value": 1.0, "fid": 1, "version": "27.5.6"},
                {"name": "SPM_tau_fall", "value": 10.0, "fid": 1, "version": "27.5.6"},
            ]
        return {}

    monkeypatch.setattr(alerce_client, "_get", fake_get)
    out = asyncio.run(lc_mod.get_lc_features_bundle(survey="ztf", oid="ZTF20abcxyz"))
    assert feature_calls == 1
    assert out["multiband_period"] == 3.14
    assert out["parametric_fits"]["spm"]["g"]["A"] == 0.5


def test_get_lc_features_bundle_tolerates_failure(monkeypatch):
    """A broken features endpoint produces an empty bundle — Fold + overlay
    picker stay hidden, panel stays up."""
    import asyncio

    from src.services import alerce_client, lightcurve as lc_mod

    async def fake_get(url: str):
        raise RuntimeError("features endpoint down")

    monkeypatch.setattr(alerce_client, "_get", fake_get)
    out = asyncio.run(lc_mod.get_lc_features_bundle(survey="ztf", oid="ZTF20abcxyz"))
    assert out == {"multiband_period": None, "parametric_fits": {}}


def test_get_lc_features_bundle_empty_for_lsst(monkeypatch):
    """LSST has no features endpoint configured, so the bundle skips the
    fetch entirely and returns the same empty shape."""
    import asyncio

    from src.services import alerce_client, lightcurve as lc_mod

    called = False

    async def fake_get(url: str):
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(alerce_client, "_get", fake_get)
    out = asyncio.run(lc_mod.get_lc_features_bundle(survey="lsst", oid="lsst-oid-1"))
    assert out == {"multiband_period": None, "parametric_fits": {}}
    assert not called


def test_get_lc_fp_bundle_reshapes_with_v2_corr_merge(monkeypatch):
    """The deferred FP fetch re-fetches the v1 LC alongside FP and re-merges
    v2 mag_corr — that's the only path to valid ZTF sci-mode error bars."""
    import asyncio

    from src.services import alerce_client, lightcurve as lc_mod

    async def fake_get(url: str):
        if "v2" in url:
            return {
                "detections": [{"candid": "1", "mag_corr": 19.5,
                                "e_mag_corr_ext": 0.04}],
                "forced_photometry": [],
            }
        # ZTF v1 lightcurve
        return {"detections": [
            _ztf_det(60000.0, 1, 20.0, sigmapsf=100.0, candid="1"),
        ]}

    monkeypatch.setattr(alerce_client, "_get", fake_get)
    out = asyncio.run(lc_mod.get_lc_fp_bundle(survey="ztf", oid="ZTF20abcxyz"))
    # v2 mag_corr/e_mag_corr_ext made it through to the band's e_sci_flux.
    g_pt = out["bands"][0]["points"][0]
    assert g_pt["e_sci_flux"] is not None
    assert g_pt["e_sci_flux"] > 0


def test_shape_lightcurve_picks_up_merged_e_sci_flux_end_to_end():
    """Full flow: bad v1 sigmapsf_corr + good v2 e_mag_corr → e_sci_flux
    makes it through the pipeline so the client-side error-bar plugin has
    something to draw in sci mode."""
    from src.services.lightcurve import get_lightcurve  # noqa: F401

    # Exercise the merge via shape_lightcurve directly (get_lightcurve is
    # network-bound). The route-level merge is covered separately.
    v1 = [{
        "mjd": 60000.0, "fid": 1,
        "magpsf": 20.0, "sigmapsf": 0.05,
        "magpsf_corr": 19.8, "sigmapsf_corr": 100.0,
        "candid": "cand-1", "isdiffpos": 1,
    }]
    fp_resp = {
        "detections": [{"candid": "cand-1", "mag_corr": 19.8, "e_mag_corr": 0.04}],
        "forced_photometry": [],
    }
    merged_v1 = _merge_ztf_v2_corr(list(v1), fp_resp)
    out = shape_lightcurve({"detections": merged_v1}, survey="ztf")
    p = out["bands"][0]["points"][0]
    assert p["e_sci_flux"] is not None and p["e_sci_flux"] > 0


# ── Cross-survey bundle (LSST ↔ ZTF photometry overlay) ────────────────────

def test_get_lc_xsurvey_bundle_lsst_to_ztf(monkeypatch):
    """LSST primary → conesearch ZTF → return ZTF detections shaped as a
    standard bundle, with the matched ZTF oid stamped on so the client can
    label the legend group."""
    import asyncio

    from src.services import lightcurve as lc_mod
    from src.services import object_info as object_info_mod
    from src.services import object_list as object_list_mod

    async def fake_object_info(*, survey: str, oid: str):
        assert (survey, oid) == ("lsst", "313888627082919999")
        return {"ra": 150.17067, "dec": 1.36823}

    async def fake_get_objects_list(**kwargs):
        # Conesearch on the *other* survey (ZTF) at the LSST coords.
        assert kwargs["survey"] == "ztf"
        assert kwargs["radius"] == lc_mod.XSURVEY_RADIUS_ARCSEC
        return {"items": [{"oid": "ZTF17aabhbva"}]}

    async def fake_fp_bundle(*, survey: str, oid: str):
        # Pretend the matched ZTF object has one g detection.
        assert (survey, oid) == ("ztf", "ZTF17aabhbva")
        return {
            "survey": "ztf",
            "bands": [{"name": "g", "points": [{
                "mjd": 60000.0, "flux": 1000.0, "e_flux": 50.0,
                "sci_flux": None, "e_sci_flux": None,
                "identifier": "1", "has_stamp": False, "isdiffpos": 1,
            }]}],
            "forced_phot_bands": [],
            "n_det": 1, "n_fp": 0, "has_science_flux": True,
            "multiband_period": None, "parametric_fits": {},
        }

    monkeypatch.setattr(object_info_mod, "get_object_info", fake_object_info)
    monkeypatch.setattr(object_list_mod, "get_objects_list", fake_get_objects_list)
    monkeypatch.setattr(lc_mod, "get_lc_fp_bundle", fake_fp_bundle)

    out = asyncio.run(
        lc_mod.get_lc_xsurvey_bundle(survey="lsst", oid="313888627082919999")
    )
    assert out is not None
    assert out["survey"] == "ztf"
    assert out["oid"] == "ZTF17aabhbva"
    assert out["bands"][0]["name"] == "g"


def test_get_lc_xsurvey_bundle_ztf_to_lsst(monkeypatch):
    """Same in reverse: ZTF primary picks LSST as the cone-search target."""
    import asyncio

    from src.services import lightcurve as lc_mod
    from src.services import object_info as object_info_mod
    from src.services import object_list as object_list_mod

    async def fake_object_info(*, survey: str, oid: str):
        return {"ra": 150.17067, "dec": 1.36823}

    seen_other = []

    async def fake_get_objects_list(**kwargs):
        seen_other.append(kwargs["survey"])
        return {"items": [{"oid": "313888627082919999"}]}

    async def fake_fp_bundle(*, survey: str, oid: str):
        return {
            "survey": "lsst",
            "bands": [{"name": "r", "points": [{
                "mjd": 60005.0, "flux": 800.0, "e_flux": 40.0,
                "sci_flux": 7000.0, "e_sci_flux": 50.0,
                "identifier": "m1", "has_stamp": True, "isdiffpos": None,
            }]}],
            "forced_phot_bands": [],
            "n_det": 1, "n_fp": 0, "has_science_flux": True,
            "multiband_period": None, "parametric_fits": {},
        }

    monkeypatch.setattr(object_info_mod, "get_object_info", fake_object_info)
    monkeypatch.setattr(object_list_mod, "get_objects_list", fake_get_objects_list)
    monkeypatch.setattr(lc_mod, "get_lc_fp_bundle", fake_fp_bundle)

    out = asyncio.run(
        lc_mod.get_lc_xsurvey_bundle(survey="ztf", oid="ZTF17aabhbva")
    )
    assert seen_other == ["lsst"]
    assert out["survey"] == "lsst"
    assert out["oid"] == "313888627082919999"


def test_get_lc_xsurvey_bundle_returns_none_when_no_coords(monkeypatch):
    """object_info without ra/dec ⇒ no conesearch, no bundle."""
    import asyncio

    from src.services import lightcurve as lc_mod
    from src.services import object_info as object_info_mod
    from src.services import object_list as object_list_mod

    list_called = False

    async def fake_object_info(*, survey: str, oid: str):
        return {"ra": None, "dec": None}

    async def fake_get_objects_list(**kwargs):
        nonlocal list_called
        list_called = True
        return {"items": []}

    monkeypatch.setattr(object_info_mod, "get_object_info", fake_object_info)
    monkeypatch.setattr(object_list_mod, "get_objects_list", fake_get_objects_list)

    out = asyncio.run(
        lc_mod.get_lc_xsurvey_bundle(survey="lsst", oid="x")
    )
    assert out is None
    assert not list_called


def test_get_lc_xsurvey_bundle_returns_none_when_no_match(monkeypatch):
    """Empty conesearch result ⇒ None (no bundle, no FP fetch)."""
    import asyncio

    from src.services import lightcurve as lc_mod
    from src.services import object_info as object_info_mod
    from src.services import object_list as object_list_mod

    fp_called = False

    async def fake_object_info(*, survey: str, oid: str):
        return {"ra": 10.0, "dec": 20.0}

    async def fake_get_objects_list(**kwargs):
        return {"items": []}

    async def fake_fp_bundle(*, survey: str, oid: str):
        nonlocal fp_called
        fp_called = True
        return {}

    monkeypatch.setattr(object_info_mod, "get_object_info", fake_object_info)
    monkeypatch.setattr(object_list_mod, "get_objects_list", fake_get_objects_list)
    monkeypatch.setattr(lc_mod, "get_lc_fp_bundle", fake_fp_bundle)

    out = asyncio.run(
        lc_mod.get_lc_xsurvey_bundle(survey="lsst", oid="x")
    )
    assert out is None
    assert not fp_called


def test_get_lc_xsurvey_bundle_skips_empty_match(monkeypatch):
    """Match with zero detections + zero FP isn't worth a legend group —
    return None so the legend stays clean."""
    import asyncio

    from src.services import lightcurve as lc_mod
    from src.services import object_info as object_info_mod
    from src.services import object_list as object_list_mod

    async def fake_object_info(*, survey: str, oid: str):
        return {"ra": 10.0, "dec": 20.0}

    async def fake_get_objects_list(**kwargs):
        return {"items": [{"oid": "ZTF99stub"}]}

    async def fake_fp_bundle(*, survey: str, oid: str):
        return {"survey": "ztf", "bands": [], "forced_phot_bands": [],
                "n_det": 0, "n_fp": 0}

    monkeypatch.setattr(object_info_mod, "get_object_info", fake_object_info)
    monkeypatch.setattr(object_list_mod, "get_objects_list", fake_get_objects_list)
    monkeypatch.setattr(lc_mod, "get_lc_fp_bundle", fake_fp_bundle)

    out = asyncio.run(
        lc_mod.get_lc_xsurvey_bundle(survey="lsst", oid="x")
    )
    assert out is None


def test_assemble_gp_series_keeps_every_forced_photometry_epoch():
    """Forced photometry used to be clipped to ±30 d around the detection span
    — a cost guard for the dense O(N³) solve. gpimg is O(n), so the clip only
    made the overlay disagree with the plot: the chart drew FP epochs the fit
    had never seen. Every FP point now goes in, however far from the
    detections. Det + FP for the same band merge into one group."""
    from src.services.lightcurve import _assemble_gp_series

    bundle = {
        "survey": "ztf",
        "bands": [{"name": "g", "points": [
            {"mjd": 100.0, "flux": 500.0, "e_flux": 40.0},
            {"mjd": 130.0, "flux": 900.0, "e_flux": 40.0},
        ]}],
        "forced_phot_bands": [{"name": "g", "points": [
            {"mjd": 50.0, "flux": 5.0, "e_flux": 10.0},    # 50 d before first
            {"mjd": 75.0, "flux": 8.0, "e_flux": 10.0},
            {"mjd": 115.0, "flux": 700.0, "e_flux": 30.0},
            {"mjd": 155.0, "flux": 50.0, "e_flux": 20.0},
            {"mjd": 200.0, "flux": 2.0, "e_flux": 10.0},   # 70 d after last
        ]}],
    }
    series = _assemble_gp_series([("ztf", bundle)])
    assert len(series) == 1
    g = series[0]
    assert g["band"] == "g" and g["surveys"] == ["ztf"]
    assert sorted(g["mjd"]) == [50.0, 75.0, 100.0, 115.0, 130.0, 155.0, 200.0]


def test_assemble_gp_series_pools_dr_into_the_alert_bands():
    """DR arrives as another ZTF source, so its g/r/i merge into the alert
    bands of the same letter rather than opening new wavelength channels —
    the kernel's wavelength axis only carries distinct filters."""
    from src.services.lightcurve import _assemble_gp_series

    alerts = {"survey": "ztf", "forced_phot_bands": [], "bands": [
        {"name": "g", "points": [{"mjd": 100.0, "sci_flux": 500.0, "e_sci_flux": 40.0}]},
    ]}
    dr = {"bands": [
        {"name": "g", "points": [{"mjd": 10.0, "sci_flux": 480.0, "e_sci_flux": 35.0}]},
        {"name": "r", "points": [{"mjd": 11.0, "sci_flux": 700.0, "e_sci_flux": 35.0}]},
    ]}
    series = _assemble_gp_series([("ztf", alerts), ("ztf", dr)], science=True)
    by_band = {g["band"]: g for g in series}
    assert sorted(by_band) == ["g", "r"]
    assert sorted(by_band["g"]["mjd"]) == [10.0, 100.0]
    assert by_band["g"]["surveys"] == ["ztf"]


def test_assemble_gp_series_skips_bands_without_wavelength():
    """An `unknown` band has no central wavelength → it can't sit on the
    kernel's wavelength axis and is dropped."""
    from src.services.lightcurve import _assemble_gp_series

    bundle = {
        "survey": "ztf",
        "bands": [
            {"name": "g", "points": [{"mjd": 100.0, "flux": 500.0, "e_flux": 40.0}]},
            {"name": "unknown", "points": [{"mjd": 100.0, "flux": 5.0, "e_flux": 1.0}]},
        ],
        "forced_phot_bands": [],
    }
    series = _assemble_gp_series([("ztf", bundle)])
    assert [g["band"] for g in series] == ["g"]


def test_assemble_gp_series_pools_same_band_across_telescopes():
    """The same band letter from two telescopes is pooled into one group (ZTF g
    + LSST g → a single `g`), recording both contributing surveys and averaging
    their central wavelengths. Distinct letters would stay separate."""
    from src.services.lightcurve import _assemble_gp_series
    from src.services.survey_config import SC

    lsst = {"survey": "lsst", "forced_phot_bands": [],
            "bands": [{"name": "g", "points": [{"mjd": 100.0, "flux": 500.0, "e_flux": 40.0}]}]}
    ztf = {"survey": "ztf", "forced_phot_bands": [],
           "bands": [{"name": "g", "points": [{"mjd": 101.0, "flux": 480.0, "e_flux": 35.0}]}]}
    series = _assemble_gp_series([("lsst", lsst), ("ztf", ztf)])

    # One pooled group, both surveys, both points.
    assert len(series) == 1
    g = series[0]
    assert g["band"] == "g"
    assert g["surveys"] == ["lsst", "ztf"]
    assert sorted(g["mjd"]) == [100.0, 101.0]
    # Wavelength is the mean of the two telescopes' g central wavelengths.
    expected = (SC("lsst").band_wavelengths["g"] + SC("ztf").band_wavelengths["g"]) / 2
    assert g["lambda_eff"] == expected


def test_assemble_gp_series_uses_science_flux_when_requested():
    """A folded fit (science=True) reads sci_flux/e_sci_flux and drops epochs
    that have only difference flux."""
    from src.services.lightcurve import _assemble_gp_series

    bundle = {
        "survey": "ztf",
        "bands": [{"name": "g", "points": [
            {"mjd": 100.0, "flux": 500.0, "e_flux": 40.0, "sci_flux": 9000.0, "e_sci_flux": 60.0},
            {"mjd": 101.0, "flux": 480.0, "e_flux": 35.0, "sci_flux": None, "e_sci_flux": None},
        ]}],
        "forced_phot_bands": [],
    }
    sci = _assemble_gp_series([("ztf", bundle)], science=True)
    assert len(sci) == 1
    g = sci[0]
    # Only the epoch with sci_flux survives, and the value is the science flux.
    assert g["mjd"] == [100.0]
    assert g["flux"] == [9000.0]
    assert g["eflux"] == [60.0]
    # Difference-flux assembly (default) keeps both epochs at their diff flux.
    diff = _assemble_gp_series([("ztf", bundle)])
    assert sorted(diff[0]["flux"]) == [480.0, 500.0]


# ── GP bundle: ZTF DR in the fit ─────────────────────────────────────────────
#
# The GP fits what the chart plots. DR is the one overlay the server doesn't
# already hold: the toolbar's DR button cone-searches it from the browser, so
# when the fit needs it the server repeats that same cone (memoized, so in
# practice it is the browser's own request being reused).

import asyncio  # noqa: E402  (the file imports lazily per-test; the GP bundle
                 # tests below all need it, so hoist it here once)


def _gp_bundle_env(monkeypatch, dr_points=2, dr_raises=False):
    """Stub the three upstream fetches get_lc_gp_bundle makes, and record the
    cone the DR lookup was asked for. Returns that record."""
    import src.services.lightcurve as lc_mod

    seen: dict = {"dr_calls": []}

    async def fake_fp(*, survey, oid):
        return {"survey": survey, "oid": oid,
                "bands": [{"name": "g", "points": [
                    {"mjd": 100.0 + i, "flux": 500.0, "e_flux": 40.0,
                     "sci_flux": 9000.0, "e_sci_flux": 50.0} for i in range(8)]}],
                "forced_phot_bands": []}

    async def fake_x(*, survey, oid):
        return None

    async def fake_dr(*, ra, dec, radius):
        seen["dr_calls"].append((ra, dec, radius))
        if dr_raises:
            raise RuntimeError("DR upstream down")
        return {"bands": [{"name": "g", "points": [
            {"mjd": 10.0 + i, "sci_flux": 8800.0, "e_sci_flux": 60.0}
            for i in range(dr_points)]}], "n_pts": dr_points}

    monkeypatch.setattr(lc_mod, "get_lc_fp_bundle", fake_fp)
    monkeypatch.setattr(lc_mod, "get_lc_xsurvey_bundle", fake_x)
    monkeypatch.setattr(lc_mod.ztf_dr_service, "get_ztf_dr", fake_dr)
    return seen


def test_gp_bundle_includes_dr_in_science_mode(monkeypatch):
    import src.services.lightcurve as lc_mod

    seen = _gp_bundle_env(monkeypatch, dr_points=3)
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="ZTF1", science=True, dr=True, ra=10.5, dec=-3.25,
    ))
    assert out["dr"] is True
    assert out["n_dr"] == 3
    assert out["n_points"] == 11           # 8 detections + 3 DR epochs
    assert seen["dr_calls"] == [(10.5, -3.25, 1.5)]


def test_gp_bundle_ignores_dr_in_difference_mode(monkeypatch):
    """DR has no difference flux — the chart hides it in Diff mode, so the fit
    must not go looking for it either."""
    import src.services.lightcurve as lc_mod

    seen = _gp_bundle_env(monkeypatch)
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="ZTF1", science=False, dr=True, ra=10.5, dec=-3.25,
    ))
    assert out["dr"] is False
    assert out["n_dr"] == 0
    assert seen["dr_calls"] == []          # no cone-search at all


def test_gp_bundle_dr_flag_survives_a_failed_cone_search(monkeypatch):
    """The client keys its per-variant cache on the echoed `dr`, so the flag
    reports what was *asked for*, not whether the archive answered. Echo
    `false` here and the fit comes back under a key the chart isn't waiting
    on — it would spin forever."""
    import src.services.lightcurve as lc_mod

    _gp_bundle_env(monkeypatch, dr_raises=True)
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="ZTF1", science=True, dr=True, ra=10.5, dec=-3.25,
    ))
    assert out["dr"] is True               # the variant the client asked for
    assert out["n_dr"] == 0                # ...with nothing actually added
    assert out["available"] is True        # the alert photometry still fits


def _record_fit(monkeypatch):
    """Capture the arguments get_lc_gp_bundle hands the fitter, without fitting.

    What matters here is the pairing of `fold_period` with `per_band_scale` and
    the echoed `science` — not the numerics, which `tests/test_gp.py` covers.
    """
    import src.services.lightcurve as lc_mod

    calls: list[dict] = []

    def fake_fit(series, **kw):
        calls.append({"series": series, **kw})
        return {"available": True, "grid": [], "cov_offdiag": {},
                "hyperparams": {}, "kernel": kw.get("kernel"),
                "folded": bool(kw.get("fold_period")),
                "period": kw.get("fold_period"), "n_points": 0, "n_bands": 0}

    monkeypatch.setattr(lc_mod.gp_service, "fit_multiband_gp", fake_fit)
    return calls


def test_folding_does_not_force_science_flux(monkeypatch):
    """A folded fit in Diff mode fits DIFFERENCE flux, in phase space.

    Folding used to imply science flux, which left the most common folded view
    — a variable star folded in Diff — with no overlay at all. The fold period
    picks the fit's *domain*; `science` picks the flux. They are independent.
    """
    import src.services.lightcurve as lc_mod

    _gp_bundle_env(monkeypatch)
    calls = _record_fit(monkeypatch)
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="ZTF1", fold_period=0.7289, science=False,
    ))
    assert out["science"] is False         # echoed back as asked, so the
    assert out["folded"] is True          # client can key its cache on both
    assert calls[0]["fold_period"] == 0.7289
    # Standardization follows the FLUX, not the fold: difference flux has a
    # physical zero in every band, folded or not, so it stays zero-anchored.
    assert calls[0]["per_band_scale"] is False
    # ...and the flux handed over is the difference flux, not sci_flux (9000).
    assert calls[0]["series"][0]["flux"][0] == 500.0


def test_a_folded_science_fit_still_standardizes_per_band(monkeypatch):
    import src.services.lightcurve as lc_mod

    _gp_bundle_env(monkeypatch)
    calls = _record_fit(monkeypatch)
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="ZTF1", fold_period=0.7289, science=True,
    ))
    assert out["science"] is True
    assert calls[0]["per_band_scale"] is True
    assert calls[0]["series"][0]["flux"][0] == 9000.0


# --- the folded difference fit aligns the surveys, then fits them jointly ---
#
# Difference flux is measured against each survey's own template, so for a
# persistent object the two surveys' `g` sit at different zero points.
# Measured on ZTF17aaansag: ZTF g median -124,502 nJy vs LSST g -557,900, i.e.
# 433,000 apart. Pooled raw and then FOLDED, that is two populations at every
# phase, and the fit escapes by collapsing l_t to its floor (0.0200 cycles,
# jitter 0.330). Fitting each survey separately also cures that, but throws
# away the joint fit the sparse bands depend on (ZTF i has ~50 points against
# LSST i's ~570), so the levels are aligned away and ONE fit runs over the
# pool.

#: The reference difference between the two surveys' templates, in nJy.
_REF_GAP = 433_000.0


def _two_survey_env(monkeypatch, *, ztf_extra_bands=(), lsst_extra_bands=()):
    """Primary ZTF + a cross-survey LSST counterpart of the same star, whose
    difference flux sits _REF_GAP lower because its template is brighter."""
    import src.services.lightcurve as lc_mod

    def bundle(survey, base, extra):
        def pts(level):
            # A little variability so the median is a real statistic, and an
            # odd count so it lands on a sample rather than between two.
            return [{"mjd": 100.0 + i, "flux": level + (i % 5) * 10.0,
                     "e_flux": 40.0, "sci_flux": 9000.0, "e_sci_flux": 50.0}
                    for i in range(9)]
        names = ["g", *extra]
        return {"survey": survey, "oid": "X",
                "bands": [{"name": n, "points": pts(base)} for n in names],
                "forced_phot_bands": []}

    async def fake_fp(*, survey, oid):
        return bundle("ztf", 500.0, ztf_extra_bands)

    async def fake_x(*, survey, oid):
        return bundle("lsst", 500.0 - _REF_GAP, lsst_extra_bands)

    monkeypatch.setattr(lc_mod, "get_lc_fp_bundle", fake_fp)
    monkeypatch.setattr(lc_mod, "get_lc_xsurvey_bundle", fake_x)

    calls: list[dict] = []

    def fake_fit(series, **kw):
        calls.append({"series": series, **kw})
        # The real folded fit grids on linspace(0, 1, 300) whatever it is
        # given, and the alignment differences two such grids — so the stub
        # has to answer on that grid too, flat at each band's own level.
        phases = [i / 299.0 for i in range(300)]

        def level(g):
            f = sorted(g["flux"])
            return float(f[len(f) // 2])

        return {"available": True, "kernel": kw.get("kernel"),
                "grid": [{"survey": "", "surveys": g.get("surveys"), "band": g["band"],
                          "lambda_eff": 4800.0, "mjd": phases,
                          "flux_mean": [level(g)] * 300,
                          "flux_std": [10.0] * 300,
                          # Well above flux_std, so every phase reads as
                          # constrained by data (see gp.py::flux_prior_std).
                          "flux_prior_std": 1_000.0}
                         for g in series],
                "cov_offdiag": {"g|r": [0.5]},
                "hyperparams": {"l_t_days": 0.2, "sigma_f": 1.0, "jitter": 0.1},
                "n_points": sum(len(g["mjd"]) for g in series),
                "n_bands": len(series), "folded": bool(kw.get("fold_period")),
                "period": kw.get("fold_period")}

    monkeypatch.setattr(lc_mod.gp_service, "fit_multiband_gp", fake_fit)
    return calls


def test_a_folded_difference_fit_aligns_the_surveys_then_fits_once(monkeypatch):
    import src.services.lightcurve as lc_mod

    calls = _two_survey_env(monkeypatch)
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="X", fold_period=0.7289, science=False,
    ))
    # ONE fit over the pool — the joint fit is the point of this GP, and the
    # sparse bands are exactly the ones that need it. The others are the
    # single-band fits the ALIGNMENT measures the reference step from, one per
    # (survey, band): they inform the shift and nothing else.
    pooled_calls = [c for c in calls if len(c["series"][0].get("surveys") or []) > 1]
    assert len(pooled_calls) == 1
    assert len(calls) == 3                      # 2 measurement + 1 joint
    pooled = pooled_calls[0]["series"]
    assert [g["band"] for g in pooled] == ["g"]
    assert pooled[0]["surveys"] == ["lsst", "ztf"]
    assert len(pooled[0]["flux"]) == 18          # both surveys' points
    # ...and the step between them is gone: aligned, the pooled band has one
    # population, not two _REF_GAP apart.
    assert max(pooled[0]["flux"]) - min(pooled[0]["flux"]) < 100.0


def test_the_aligned_band_is_kept_in_the_primary_surveys_frame(monkeypatch):
    """The client looks a merged curve's offset up by (survey, band), and the
    pair it can always resolve is the primary's — so that is the level the
    pooled band keeps, with its own shift 0 by construction."""
    import src.services.lightcurve as lc_mod

    _two_survey_env(monkeypatch)
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="X", fold_period=0.7289, science=False,
    ))
    assert out["align_by_survey"]["g"] == {"ztf": 0.0, "lsst": -_REF_GAP}
    assert out["grid"][0]["align_survey"] == "ztf"
    # And it came from the curves, not the fallback.
    assert out["align_method"]["g"] == {"ztf": "ref", "lsst": "gp"}


def test_a_band_the_primary_lacks_is_framed_in_its_own_survey(monkeypatch):
    """There is exactly one candidate frame then — and exactly one offset the
    client can look up for it."""
    import src.services.lightcurve as lc_mod

    _two_survey_env(monkeypatch, lsst_extra_bands=("u",))
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="X", fold_period=0.7289, science=False,
    ))
    frames = {g["band"]: g["align_survey"] for g in out["grid"]}
    assert frames == {"g": "ztf", "u": "lsst"}
    assert out["align_by_survey"]["u"] == {"lsst": 0.0}


def test_the_aligned_surveys_come_back_as_one_curve_per_band(monkeypatch):
    """Aligned, the two surveys ARE one band. Emitting a copy per survey put
    the reference step the alignment had just removed back on the screen as
    two curves — and doubled the legend, and left the colour panel choosing
    between duplicate band names."""
    import src.services.lightcurve as lc_mod

    _two_survey_env(monkeypatch, ztf_extra_bands=("r",), lsst_extra_bands=("r",))
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="X", fold_period=0.7289, science=False,
    ))
    assert out["aligned"] is True
    bands = [g["band"] for g in out["grid"]]
    assert sorted(bands) == ["g", "r"]
    # No duplicate band names: the colour panel keys by name and would
    # silently keep whichever copy came last.
    assert len(bands) == len(set(bands))
    # The shifts are still reported — they estimate how far apart the two
    # surveys' reference images are, which is worth seeing in the strip.
    assert out["align_by_survey"]["r"] == {"ztf": 0.0, "lsst": -_REF_GAP}


def test_a_transient_is_left_alone_by_the_alignment(monkeypatch):
    """The correction has to be the thing that is wrong — a reference level —
    not the physical zero a transient's difference flux is anchored on. With
    an empty reference both surveys measure the same quantity, their medians
    agree, and the shifts come out at zero."""
    import src.services.lightcurve as lc_mod

    _two_survey_env(monkeypatch)
    import src.services.lightcurve as m

    async def same_level(*, survey, oid):
        b = await m.get_lc_fp_bundle(survey=survey, oid=oid)
        return {**b, "survey": "lsst"}

    monkeypatch.setattr(lc_mod, "get_lc_xsurvey_bundle", same_level)
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="X", fold_period=0.7289, science=False,
    ))
    assert set(out["align_by_survey"]["g"].values()) == {0.0}


def test_only_the_folded_difference_fit_aligns(monkeypatch):
    """Unfolded, the surveys largely occupy different stretches of the time
    axis, so a reference step reads as a slow trend the kernel absorbs rather
    than as a contradiction at one coordinate; in science flux there is no
    reference at all. Both keep the plain pooled fit."""
    import src.services.lightcurve as lc_mod

    for kw in (dict(fold_period=0.7289, science=True),   # folded, science
               dict(science=False),                      # unfolded, difference
               dict(science=True)):                      # unfolded, science
        calls = _two_survey_env(monkeypatch)
        out = asyncio.run(lc_mod.get_lc_gp_bundle(survey="ztf", oid="X", **kw))
        assert out.get("aligned") is not True, kw
        assert len(calls) == 1, kw
        # The raw pool, with the template step still in it where it is
        # harmless — and no per-survey copies of the curve.
        assert out["grid"][0]["surveys"] == ["lsst", "ztf"]
        assert len(out["grid"]) == 1, kw


def test_a_single_survey_folded_difference_fit_is_unchanged(monkeypatch):
    """Nothing to align: one plain pooled fit, no `aligned` flag, and the
    client stays on the simple path (one curve per band, the primary
    survey's offset)."""
    import src.services.lightcurve as lc_mod

    _gp_bundle_env(monkeypatch)        # no cross-survey counterpart
    calls = _record_fit(monkeypatch)
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="ZTF1", fold_period=0.7289, science=False,
    ))
    assert out.get("aligned") is not True
    assert len(calls) == 1


def test_the_aligned_bundle_names_the_surveys_it_pooled(monkeypatch):
    """The strip reports the alignment, so it needs to say across what."""
    import src.services.lightcurve as lc_mod

    _two_survey_env(monkeypatch, lsst_extra_bands=("r", "i"))
    out = asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="X", fold_period=0.7289, science=False,
    ))
    assert sorted(out["surveys"]) == ["lsst", "ztf"]
    # One curve per band letter across both surveys: ZTF g + LSST g r i.
    assert sorted(g["band"] for g in out["grid"]) == ["g", "i", "r"]


def test_gp_bundle_clamps_a_hand_edited_dr_radius(monkeypatch):
    import src.services.lightcurve as lc_mod

    seen = _gp_bundle_env(monkeypatch)
    asyncio.run(lc_mod.get_lc_gp_bundle(
        survey="ztf", oid="ZTF1", science=True, dr=True, ra=1.0, dec=2.0,
        dr_radius=9999.0,
    ))
    assert seen["dr_calls"][0][2] == 60.0


# --- forced-photometry quality flags (services/fp_flags.py) -----------------

#: normalize_lsst reads the band letter from each record's own band_map, the
#: way the forced-photometry endpoint ships it.
_BAND_MAP = {"1": "g", "2": "r", "3": "i", "4": "z", "5": "y", "6": "u"}


def _fp_bundle_with_flags():
    """A shape_lightcurve payload with one clean and one flagged FP point."""
    from src.services.lightcurve import shape_lightcurve

    raw = {"detections": []}
    fp = [
        {"mjd": 60000.0, "band": 2, "band_map": _BAND_MAP, "psfFlux": 100.0,
         "psfFluxErr": 5.0, "measurement_id": 111, "ra": 150.0, "dec": 2.0},
        {"mjd": 60001.0, "band": 2, "band_map": _BAND_MAP, "psfFlux": 200.0,
         "psfFluxErr": 5.0, "measurement_id": 222, "ra": 150.0, "dec": 2.0},
    ]
    return shape_lightcurve(
        raw, survey="lsst", fp_raw=fp, fp_flag_steps={"222": 4},
        fp_flag_labels={4: "near the CCD edge"},
    )


def test_flag_step_rides_through_to_the_client():
    b = _fp_bundle_with_flags()
    pts = [p for band in b["forced_phot_bands"] for p in band["points"]]
    assert {p["identifier"]: p["flag_step"] for p in pts} == {"111": None, "222": 4}
    assert b["n_fp_flagged"] == 1
    assert b["fp_flag_labels"] == {"4": "near the CCD edge"}


def test_flagged_points_are_kept_not_dropped():
    """The whole design is show-and-mark; dropping them server-side would make
    the point count change silently."""
    b = _fp_bundle_with_flags()
    assert b["n_fp"] == 2


def test_flagged_points_are_excluded_from_the_gp_input():
    """The one place the exclusion happens — and therefore what keeps bad
    photometry out of the colour panel too, since that derives from the GP."""
    from src.services.lightcurve import _iter_band_points

    b = _fp_bundle_with_flags()
    got = list(_iter_band_points(b, "lsst", "forced_phot_bands", "flux", "e_flux"))
    assert [row[2] for row in got] == [60000.0]


def test_unflagged_bundle_feeds_every_point_to_the_gp():
    from src.services.lightcurve import _iter_band_points, shape_lightcurve

    b = shape_lightcurve(
        {"detections": []}, survey="lsst",
        fp_raw=[{"mjd": 60000.0, "band": 2, "band_map": _BAND_MAP,
                 "psfFlux": 100.0, "psfFluxErr": 5.0,
                 "measurement_id": 111, "ra": 150.0, "dec": 2.0}],
    )
    got = list(_iter_band_points(b, "lsst", "forced_phot_bands", "flux", "e_flux"))
    assert len(got) == 1
    assert b["n_fp_flagged"] == 0


# ==========================================================================
# Period-search channel assembly (feeds services/periodogram.py)
# ==========================================================================

from src.services.lightcurve import (  # noqa: E402
    _assemble_period_channels,
    canonical_channels,
    parse_channels,
)


def _pt(mjd, flux=100.0, **kw):
    p = {"mjd": mjd, "flux": flux, "e_flux": 10.0,
         "sci_flux": 500.0, "e_sci_flux": 20.0, "isdiffpos": None}
    p.update(kw)
    return p


def _src(survey, bands=None, fp=None):
    return (survey, {
        "bands": [{"name": n, "points": p} for n, p in (bands or {}).items()],
        "forced_phot_bands": [{"name": n, "points": p} for n, p in (fp or {}).items()],
    })


def test_channels_are_per_survey_and_band_never_pooled():
    """The opposite of _assemble_gp_series, which pools ZTF g onto LSST g
    because its kernel axis is wavelength. fastperiod's band index is just a
    channel, so the telescopes stay apart."""
    out = _assemble_period_channels(
        [_src("lsst", {"g": [_pt(1.0)]}), _src("ztf", {"g": [_pt(2.0)]})],
        mode="diff_flux", include_fp=False, allowed=None,
    )
    assert [(c["survey"], c["band"], c["code"]) for c in out] == [
        ("lsst", "g", 1), ("ztf", "g", 6),
    ]


def test_forced_photometry_is_absent_unless_asked_for():
    src = _src("lsst", {"g": [_pt(1.0)]}, {"g": [_pt(2.0), _pt(3.0)]})
    off = _assemble_period_channels([src], mode="diff_flux",
                                    include_fp=False, allowed=None)
    assert (off[0]["n_det"], off[0]["n_fp"]) == (1, 0)
    on = _assemble_period_channels([src], mode="diff_flux",
                                   include_fp=True, allowed=None)
    assert (on[0]["n_det"], on[0]["n_fp"]) == (1, 2)


def test_detections_and_fp_share_one_channel():
    """One band code, one fitted constant — fastperiod models a band once."""
    out = _assemble_period_channels(
        [_src("lsst", {"g": [_pt(1.0)]}, {"g": [_pt(2.0)]})],
        mode="diff_flux", include_fp=True, allowed=None,
    )
    assert len(out) == 1
    assert len(out[0]["mjd"]) == 2


def test_flagged_forced_photometry_never_enters_and_is_counted():
    out = _assemble_period_channels(
        [_src("lsst", {"g": [_pt(1.0)]},
              {"g": [_pt(2.0), _pt(3.0, flag_step=5), _pt(4.0, flag_step=2)]})],
        mode="diff_flux", include_fp=True, allowed=None,
    )
    assert out[0]["n_fp"] == 1
    assert out[0]["n_fp_flagged_skipped"] == 2
    assert 3.0 not in out[0]["mjd"] and 4.0 not in out[0]["mjd"]


def test_the_visible_channel_whitelist_is_honoured():
    out = _assemble_period_channels(
        [_src("lsst", {"g": [_pt(1.0)], "r": [_pt(2.0)]}),
         _src("ztf", {"g": [_pt(3.0)]})],
        mode="diff_flux", include_fp=False, allowed={("lsst", "g"), ("ztf", "g")},
    )
    assert [(c["survey"], c["band"]) for c in out] == [("lsst", "g"), ("ztf", "g")]


def test_ztf_difference_flux_sign_reaches_the_channel():
    out = _assemble_period_channels(
        [_src("ztf", {"g": [_pt(1.0, flux=500.0, isdiffpos=-1),
                            _pt(2.0, flux=500.0, isdiffpos=1)]})],
        mode="diff_flux", include_fp=False, allowed=None,
    )
    assert out[0]["value"] == [-500.0, 500.0]


def test_sci_mag_mode_drops_epochs_with_no_science_flux_and_counts_them():
    out = _assemble_period_channels(
        [_src("lsst", {"g": [_pt(1.0), _pt(2.0, sci_flux=None)]})],
        mode="sci_mag", include_fp=False, allowed=None,
    )
    assert len(out[0]["mjd"]) == 1
    assert out[0]["n_unusable"] == 1


def test_bands_with_no_fastperiod_code_are_dropped():
    out = _assemble_period_channels(
        [_src("lsst", {"g": [_pt(1.0)], "unknown": [_pt(2.0)]})],
        mode="diff_flux", include_fp=False, allowed=None,
    )
    assert [c["band"] for c in out] == ["g"]


def test_parse_channels_canonicalises_and_whitelists():
    # Unknown surveys, unknown bands and junk tokens are dropped rather than
    # echoed — the parsed set is what gets embedded in an inline <script>.
    got = parse_channels("ZTF:g, lsst:r,lsst:r,nope:g,lsst:zz,garbage")
    assert got == {("ztf", "g"), ("lsst", "r")}
    assert canonical_channels(got) == "lsst:r,ztf:g"


def test_parse_channels_treats_absent_as_everything():
    assert parse_channels(None) is None
    assert parse_channels("") is None
    assert parse_channels("   ") is None
    assert parse_channels("nothing:valid") is None
    assert canonical_channels(None) == ""


def test_parse_channels_cannot_smuggle_markup():
    """`tojson_compact` is a bare json.dumps and the fragment uses |safe, so a
    raw echo of this value would close the script tag. Only whitelisted pairs
    survive, so nothing to echo."""
    assert parse_channels("lsst:g</script><script>alert(1)</script>") is None
    assert "<" not in canonical_channels(parse_channels("lsst:g,<x>"))


def test_parse_channels_caps_the_token_count():
    assert parse_channels(",".join(["lsst:g"] * 5000)) == {("lsst", "g")}


def test_gp_input_signs_ztf_difference_flux():
    """ZTF reports |difference flux| with the direction in isdiffpos. Fitting
    the rectified value makes the GP chase a mirrored light curve and disagree
    with the points it is drawn over, which the chart signs."""
    from src.services.lightcurve import _iter_band_points

    bundle = {"bands": [{"name": "g", "points": [
        {"mjd": 1.0, "flux": 500.0, "e_flux": 10.0, "isdiffpos": -1},
        {"mjd": 2.0, "flux": 500.0, "e_flux": 10.0, "isdiffpos": 1},
    ]}]}
    got = [f for _, _, _, f, _ in
           _iter_band_points(bundle, "ztf", "bands", "flux", "e_flux")]
    assert got == [-500.0, 500.0]


def test_gp_input_leaves_science_flux_alone():
    """Science flux is a real flux; isdiffpos says nothing about it."""
    from src.services.lightcurve import _iter_band_points

    bundle = {"bands": [{"name": "g", "points": [
        {"mjd": 1.0, "sci_flux": 900.0, "e_sci_flux": 20.0, "isdiffpos": -1},
    ]}]}
    got = [f for _, _, _, f, _ in
           _iter_band_points(bundle, "ztf", "bands", "sci_flux", "e_sci_flux")]
    assert got == [900.0]


def test_gp_input_leaves_lsst_signed_flux_alone():
    from src.services.lightcurve import _iter_band_points

    bundle = {"bands": [{"name": "g", "points": [
        {"mjd": 1.0, "flux": -500.0, "e_flux": 10.0, "isdiffpos": None},
    ]}]}
    got = [f for _, _, _, f, _ in
           _iter_band_points(bundle, "lsst", "bands", "flux", "e_flux")]
    assert got == [-500.0]


# --------------------------------------------------------------------------
# The reference-step estimator itself, against the real gpimg core.
# --------------------------------------------------------------------------

_INJECTED_GAP = 50_000.0


def _phase_sampled_cells(*, ztf_phases, lsst_phases, period=0.5, gap=_INJECTED_GAP):
    """Two surveys watching one eclipsing-ish variable, each on its own
    phases, whose difference flux is offset by `gap` because their reference
    images differ. The variability is large compared to the gap, which is
    exactly when a difference of medians stops measuring the gap."""
    import numpy as np

    def cell(phases, offset):
        ph = np.asarray(phases, dtype=float)
        # A sharp minimum near phase 0.5 — the eclipse a one-sided cadence
        # would miss, and the reason a median is not a level.
        flux = -200_000.0 - 400_000.0 * np.exp(-0.5 * ((ph - 0.5) / 0.06) ** 2)
        return {
            "lam": 4800.0,
            "mjd": (ph * period).tolist(),          # phase → mjd at this period
            "flux": (flux + offset).tolist(),
            "eflux": [2_000.0] * len(ph),
        }

    return cell(ztf_phases, 0.0), cell(lsst_phases, gap)


def test_the_reference_step_is_measured_between_the_two_gp_curves():
    """Both surveys cover the whole cycle here, so the curves agree about the
    shape and their difference is the injected reference step."""
    import numpy as np
    import src.services.lightcurve as lc_mod

    dense = np.linspace(0.0, 1.0, 120, endpoint=False)
    ztf, lsst = _phase_sampled_cells(ztf_phases=dense, lsst_phases=dense + 0.004)
    a = lc_mod._fit_one(ztf, "g", "ztf", fold_period=0.5, kernel="matern32")
    b = lc_mod._fit_one(lsst, "g", "lsst", fold_period=0.5, kernel="matern32")
    assert a and b
    shift = lc_mod._shift_from_curves(a, b)
    assert shift is not None
    assert abs(shift - _INJECTED_GAP) < 0.15 * _INJECTED_GAP


def test_a_cadence_that_straddles_the_eclipse_defeats_the_median_not_the_curves():
    """THE case this exists for. ZTF's phases avoid the eclipse and LSST's sit
    in it, so the two medians describe different parts of the light curve and
    their difference is dominated by real variability — it reports a step many
    times the true one, and subtracting it would deform the pooled band. The
    curves are compared at matching phases, so they are not fooled."""
    import numpy as np
    from statistics import median
    import src.services.lightcurve as lc_mod

    ztf_phases = np.linspace(0.0, 0.34, 60)          # out of eclipse
    lsst_phases = np.linspace(0.30, 0.70, 60)        # through it
    ztf, lsst = _phase_sampled_cells(
        ztf_phases=ztf_phases, lsst_phases=lsst_phases)

    # The medians do not merely lose precision, they change SIGN: LSST's
    # median sits inside the eclipse and ZTF's does not, so the step comes out
    # at -45,400 for a true +50,000. Subtracting that would pull the two
    # surveys further apart than leaving them alone.
    naive = median(lsst["flux"]) - median(ztf["flux"])
    assert naive < 0 < _INJECTED_GAP

    a = lc_mod._fit_one(ztf, "g", "ztf", fold_period=0.5, kernel="matern32")
    b = lc_mod._fit_one(lsst, "g", "lsst", fold_period=0.5, kernel="matern32")
    assert a and b
    shift = lc_mod._shift_from_curves(a, b)
    assert shift is not None
    # Measured where both posteriors are pinned, which is around the 0.30-0.34
    # overlap: 50,167 against a true 50,000, a 0.3% error where the medians
    # were out by 191%.
    assert abs(shift - _INJECTED_GAP) < 0.05 * _INJECTED_GAP


def test_disjoint_phase_coverage_measures_nothing_and_says_so():
    """Differencing two curves where one of them is only its own prior would
    invent a step. With no shared phases there is nothing to compare, so the
    estimator declines and the caller falls back to the median."""
    import numpy as np
    import src.services.lightcurve as lc_mod

    ztf, lsst = _phase_sampled_cells(
        ztf_phases=np.linspace(0.00, 0.15, 40),
        lsst_phases=np.linspace(0.60, 0.75, 40),
    )
    a = lc_mod._fit_one(ztf, "g", "ztf", fold_period=0.5, kernel="matern32")
    b = lc_mod._fit_one(lsst, "g", "lsst", fold_period=0.5, kernel="matern32")
    assert a and b
    # The fitted length scale is capped at 0.3 cycles, so a 0.45-cycle gap
    # between the two coverages cannot be bridged by either posterior.
    assert lc_mod._shift_from_curves(a, b) is None


def test_the_weighted_median_follows_the_weights():
    """A plain median would take the middle value; weighting pulls it to where
    the variance says the information is."""
    import numpy as np
    import src.services.lightcurve as lc_mod

    v = np.array([0.0, 1.0, 10.0])
    assert lc_mod._weighted_median(v, np.array([1.0, 1.0, 1.0])) == 1.0
    assert lc_mod._weighted_median(v, np.array([1.0, 0.01, 0.01])) == 0.0
    assert lc_mod._weighted_median(v, np.array([0.01, 0.01, 1.0])) == 10.0

