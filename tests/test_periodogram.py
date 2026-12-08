"""Tests for services/periodogram.py — the fastperiod-backed period search.

Split deliberately in two. The shaping, clamping and payload logic runs
everywhere, because it is what a reviewer on any machine can break. The tests
that actually call the C core are skipped when fastperiod is absent, which is
the normal state off Linux x86-64 — and `test_fastperiod_is_installed_in_ci`
turns that skip into a failure when EXPLORER_REQUIRE_FASTPERIOD is set, so a
CI runner that quietly stopped providing the wheel is loud rather than green.
"""
from __future__ import annotations

import json
import math
import os

import numpy as np
import pytest

from src.services import periodogram as pg
from src.services import survey_config as sc

requires_fastperiod = pytest.mark.skipif(
    not pg.available(), reason="fastperiod is not installed (Linux x86-64 only)"
)


def test_fastperiod_is_installed_in_ci() -> None:
    """Fail, rather than skip, where the wheel is supposed to exist.

    The skips above are correct on a developer laptop and dangerous in CI: an
    ARM runner would silently exercise only the fallback and report green.
    """
    if not os.getenv("EXPLORER_REQUIRE_FASTPERIOD"):
        pytest.skip("EXPLORER_REQUIRE_FASTPERIOD not set")
    assert pg.available(), pg.unavailable_reason()


# --------------------------------------------------------------------------
# clamp_period_range
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "pmin,pmax,expect",
    [
        (None, None, (pg.PMIN_FLOOR, pg.PMAX_CEIL)),
        (1.0, 20.0, (1.0, 20.0)),
        (0.0, 1e9, (pg.PMIN_FLOOR, pg.PMAX_CEIL)),      # the hand-edited URL
        (-5.0, 10.0, (pg.PMIN_FLOOR, 10.0)),
        (100.0, 1.0, (pg.PMIN_FLOOR, pg.PMAX_CEIL)),    # inverted
        (float("nan"), 10.0, (pg.PMIN_FLOOR, 10.0)),
        (1e-9, 1e9, (pg.PMIN_FLOOR, pg.PMAX_CEIL)),
    ],
)
def test_clamp_period_range(pmin, pmax, expect) -> None:
    assert pg.clamp_period_range(pmin, pmax) == expect


def test_clamp_never_returns_an_empty_or_inverted_range() -> None:
    for a in (None, 0.0, -1.0, 1e-9, 0.5, 1e9, float("inf")):
        for b in (None, 0.0, -1.0, 1e-9, 0.5, 1e9, float("inf")):
            lo, hi = pg.clamp_period_range(a, b)
            assert pg.PMIN_FLOOR <= lo < hi <= pg.PMAX_CEIL


# --------------------------------------------------------------------------
# unavailable() — the contract the client depends on
# --------------------------------------------------------------------------

def test_unavailable_has_every_key_the_client_reads() -> None:
    b = pg.unavailable("nope")
    for key in (
        "available", "message", "retry_local", "engine", "method", "period",
        "alt_period", "doubled", "model", "n_harmonics", "periodogram",
        "dip_periodogram", "candidates", "n_points", "n_scanned", "thinned",
        "channels_used",
    ):
        assert key in b, key
    assert b["available"] is False
    assert b["periodogram"] == {"period": [], "power": []}
    assert b["dip_periodogram"] is None


def test_unavailable_round_trips_through_json() -> None:
    # The bundle is serialised by `tojson_compact` into an inline <script>.
    json.dumps(pg.unavailable("nope", oid="X", survey="lsst"))


def test_unavailable_echo_fields_are_merged() -> None:
    b = pg.unavailable("nope", oid="ZTF1", survey="ztf", include_fp=True)
    assert (b["oid"], b["survey"], b["include_fp"]) == ("ZTF1", "ztf", True)


def test_retry_local_defaults_true_and_can_be_turned_off() -> None:
    # True = "the server can't do this, the browser might".
    # False = "your inputs are wrong", where a local retry fails identically.
    assert pg.unavailable("x")["retry_local"] is True
    assert pg.unavailable("x", retry_local=False)["retry_local"] is False


# --------------------------------------------------------------------------
# _thin_trace — a payload guard that must not eat peaks
# --------------------------------------------------------------------------

def test_thin_trace_leaves_a_short_curve_alone() -> None:
    p = np.linspace(1.0, 10.0, 50)
    w = np.random.default_rng(0).random(50)
    px, pw, thinned = pg._thin_trace(p, w)
    assert thinned is False
    assert px == p.tolist() and pw == w.tolist()


def test_thin_trace_caps_the_point_count() -> None:
    p = np.logspace(-2, 3, 200_000)
    w = np.random.default_rng(0).random(200_000)
    px, pw, thinned = pg._thin_trace(p, w)
    assert thinned is True
    assert len(px) == len(pw) <= pg.MAX_TRACE_POINTS


def test_thin_trace_keeps_the_peak() -> None:
    """The whole point. Plain decimation would drop a narrow peak, which on a
    periodogram is the entire signal."""
    p = np.logspace(-2, 3, 200_000)
    w = np.full(200_000, 0.1)
    spike = 123_457
    w[spike] = 0.97
    px, pw, _ = pg._thin_trace(p, w)
    assert max(pw) == pytest.approx(0.97)
    # and it is still at the right period
    assert px[pw.index(max(pw))] == pytest.approx(p[spike], rel=1e-9)


def test_thin_trace_output_is_sorted_by_period() -> None:
    rng = np.random.default_rng(3)
    p = rng.permutation(np.logspace(-2, 3, 50_000))
    w = rng.random(50_000)
    px, _, _ = pg._thin_trace(p, w)
    assert px == sorted(px)


def test_thin_trace_handles_an_empty_curve() -> None:
    assert pg._thin_trace(np.array([]), np.array([])) == ([], [], False)


# --------------------------------------------------------------------------
# curve/candidate shaping
# --------------------------------------------------------------------------

def test_as_period_curve_inverts_frequency_and_drops_zeros() -> None:
    out = pg._as_period_curve(
        {"frequency": [0.0, 0.5, 2.0, float("nan")], "power": [9, 0.1, 0.2, 9]}
    )
    assert out is not None
    period, power = out
    assert period.tolist() == [2.0, 0.5]
    assert power.tolist() == [0.1, 0.2]


def test_as_period_curve_rejects_junk() -> None:
    assert pg._as_period_curve(None) is None
    assert pg._as_period_curve({}) is None
    assert pg._as_period_curve({"frequency": [1, 2], "power": [1]}) is None


def test_candidate_height_is_read_off_the_curve_not_the_score() -> None:
    """fastperiod scores are chi-squared units in the tens of thousands while
    the curve is a fraction in [0, 1]; using the score as a y coordinate would
    put every marker off the top of the panel."""
    harmonic = ([1.0, 2.0, 4.0], [0.1, 0.8, 0.2])
    out = pg._candidate_points(
        [{"period": 2.0, "score": 23258.6, "model": "rank1", "K": 16}],
        harmonic, None,
    )
    assert out[0]["y"] == pytest.approx(0.8)
    assert out[0]["score"] == pytest.approx(23258.6)
    assert out[0]["on_curve"] is True


def test_box_candidates_interpolate_on_the_dip_channel() -> None:
    harmonic = ([1.0, 2.0, 4.0], [0.1, 0.1, 0.1])
    dip = ([1.0, 2.0, 4.0], [0.5, 0.9, 0.5])
    out = pg._candidate_points(
        [{"period": 2.0, "score": 1.0, "model": "box1", "K": 1}], harmonic, dip
    )
    assert out[0]["y"] == pytest.approx(0.9)


def test_out_of_range_candidate_pins_to_the_axis_floor() -> None:
    out = pg._candidate_points(
        [{"period": 500.0, "score": 1.0, "model": "rank1", "K": 2}],
        ([1.0, 2.0], [0.3, 0.4]), None,
    )
    assert out[0]["on_curve"] is False
    assert 0 < out[0]["y"] < 0.1


def test_candidates_keep_their_rank_and_skip_junk() -> None:
    out = pg._candidate_points(
        [
            {"period": 2.0, "score": 3, "model": "rank1", "K": 1},
            "not a dict",
            {"period": None},
            {"period": -1.0},
            {"period": 4.0, "score": 1, "model": "full", "K": 2},
        ],
        ([1.0, 8.0], [0.5, 0.5]), None,
    )
    assert [c["rank"] for c in out] == [0, 4]
    assert [c["period"] for c in out] == [2.0, 4.0]


# --------------------------------------------------------------------------
# value_and_error — units, the error floor, and the ZTF sign
# --------------------------------------------------------------------------

def test_ztf_negative_difference_flux_keeps_its_sign() -> None:
    """ZTF reports |diff flux| with the sign in `isdiffpos`. Feeding the
    rectified value to a period search folds every dimming into a brightening
    and halves the apparent period of anything with unequal minima."""
    p = {"mjd": 1.0, "flux": 500.0, "e_flux": 10.0, "isdiffpos": -1}
    assert pg.value_and_error(p, "diff_flux", eps=None) == (-500.0, 10.0)
    p2 = dict(p, isdiffpos=1)
    assert pg.value_and_error(p2, "diff_flux", eps=None) == (500.0, 10.0)


def test_lsst_flux_is_already_signed_and_untouched() -> None:
    p = {"mjd": 1.0, "flux": -500.0, "e_flux": 10.0, "isdiffpos": None}
    assert pg.value_and_error(p, "diff_flux", eps=None) == (-500.0, 10.0)


def test_sci_mag_uses_the_ab_zero_point() -> None:
    p = {"mjd": 1.0, "sci_flux": 1000.0, "e_sci_flux": 10.0}
    v, e = pg.value_and_error(p, "sci_mag", eps=None)
    assert v == pytest.approx(31.4 - 2.5 * math.log10(1000.0))
    assert e == pytest.approx(10.0 / 1000.0 / (math.log(10) / 2.5))


def test_sci_modes_reject_non_positive_or_missing_flux() -> None:
    assert pg.value_and_error({"mjd": 1, "sci_flux": 0.0, "e_sci_flux": 1.0},
                              "sci_mag", eps=None) is None
    assert pg.value_and_error({"mjd": 1, "e_sci_flux": 1.0},
                              "sci_flux", eps=None) is None
    assert pg.value_and_error({"mjd": 1, "flux": 1.0, "e_flux": 0.0},
                              "diff_flux", eps=None) is None
    assert pg.value_and_error({"flux": 1.0, "e_flux": 1.0},
                              "diff_flux", eps=None) is None


@requires_fastperiod
def test_error_floor_only_applies_in_diff_mode_with_a_science_flux() -> None:
    base = {"mjd": 1.0, "flux": 100.0, "e_flux": 10.0, "sci_flux": 50_000.0,
            "e_sci_flux": 10.0}
    floored = pg.value_and_error(base, "diff_flux", eps=0.02)[1]
    plain = pg.value_and_error(base, "diff_flux", eps=None)[1]
    assert floored > plain == 10.0
    # No science flux to scale against -> the quoted error survives untouched.
    assert pg.value_and_error(
        {"mjd": 1.0, "flux": 100.0, "e_flux": 10.0}, "diff_flux", eps=0.02
    )[1] == 10.0
    # Science modes never get the floor.
    assert pg.value_and_error(base, "sci_flux", eps=0.02)[1] == 10.0


def test_error_floor_eps_comes_from_the_survey_config() -> None:
    assert pg.error_floor_eps("lsst") == sc.SC("lsst").diff_error_floor_eps
    assert pg.error_floor_eps("ztf") is None
    assert pg.error_floor_eps("nope") is None


# --------------------------------------------------------------------------
# find_period — guard rails, then the real thing
#
# The input-validation tests are gated on the engine too: when fastperiod is
# missing, find_period reports that *first* and sets retry_local=True, without
# looking at the input at all. That ordering is deliberate — the browser should
# retry locally whatever the inputs are — so asserting "too few points" there
# would be asserting the wrong contract.
# --------------------------------------------------------------------------

@requires_fastperiod
def test_no_channels_is_unavailable_not_an_exception() -> None:
    b = pg.find_period([], pmin=1.0, pmax=10.0)
    assert b["available"] is False
    assert b["retry_local"] is False      # the browser can't fix empty input


@requires_fastperiod
def test_too_few_points_is_unavailable_not_an_exception() -> None:
    chan = {"survey": "lsst", "band": "g", "code": 1,
            "mjd": [1.0, 2.0], "value": [1.0, 2.0], "error": [1.0, 1.0]}
    b = pg.find_period([chan], pmin=1.0, pmax=10.0)
    assert b["available"] is False
    assert "at least" in b["message"]


def _eclipsing_binary(period: float = 1.7, n: int = 220, seed: int = 7):
    """An eclipsing binary with unequal minima — the case where a periodogram's
    tallest peak is at P/2 and only the candidate ranking recovers P."""
    rng = np.random.default_rng(seed)
    t = np.sort(rng.uniform(0.0, 400.0, n))
    ph = (t / period) % 1.0
    y = (1000.0
         - 900.0 * np.exp(-0.5 * (np.minimum(ph, 1 - ph) / 0.03) ** 2)
         - 500.0 * np.exp(-0.5 * ((ph - 0.5) / 0.03) ** 2)
         + rng.normal(0.0, 20.0, n))
    code = rng.integers(0, 3, n)
    return [
        {"survey": "lsst", "band": "ugr"[c], "code": int(c),
         "mjd": t[code == c].tolist(),
         "value": y[code == c].tolist(),
         "error": [20.0] * int((code == c).sum())}
        for c in (0, 1, 2)
    ]


@requires_fastperiod
def test_recovers_the_full_eclipsing_binary_period() -> None:
    b = pg.find_period(_eclipsing_binary(1.7), pmin=0.1, pmax=50.0)
    assert b["available"] is True
    assert b["period"] == pytest.approx(1.7, rel=1e-3)


@requires_fastperiod
def test_the_reported_period_is_not_the_tallest_peak() -> None:
    """The regression that matters, and the reason this feature exists.

    Taking argmax of the periodogram — which is exactly what the in-browser
    engine did — returns P/2 here. If this test ever starts passing because
    the two agree, something has re-derived the period from the curve.
    """
    b = pg.find_period(_eclipsing_binary(1.7), pmin=0.1, pmax=50.0)
    curve = b["periodogram"]
    argmax_period = curve["period"][int(np.argmax(curve["power"]))]
    assert argmax_period == pytest.approx(0.85, rel=1e-2)   # P/2
    assert b["period"] == pytest.approx(1.7, rel=1e-3)      # the truth


@requires_fastperiod
def test_bundle_is_json_serialisable_with_no_numpy_left() -> None:
    b = pg.find_period(_eclipsing_binary(), pmin=0.1, pmax=50.0)
    json.dumps(b)   # would raise on a numpy array or scalar
    assert all(isinstance(x, float) for x in b["periodogram"]["period"][:20])


@requires_fastperiod
def test_curve_is_thinned_but_still_reports_what_was_scanned() -> None:
    b = pg.find_period(_eclipsing_binary(), pmin=0.025, pmax=1000.0)
    assert len(b["periodogram"]["period"]) <= pg.MAX_TRACE_POINTS
    assert b["n_scanned"] > len(b["periodogram"]["period"])
    assert b["thinned"] is True


@requires_fastperiod
def test_power_is_a_fraction_and_candidate_heights_sit_on_it() -> None:
    b = pg.find_period(_eclipsing_binary(), pmin=0.1, pmax=50.0)
    assert 0.0 <= min(b["periodogram"]["power"]) <= 1.0
    assert 0.0 <= max(b["periodogram"]["power"]) <= 1.0
    assert all(0.0 <= c["y"] <= 1.1 for c in b["candidates"])


@requires_fastperiod
def test_channels_used_reports_each_channel_separately() -> None:
    b = pg.find_period(_eclipsing_binary(), pmin=0.1, pmax=50.0)
    codes = [c["code"] for c in b["channels_used"]]
    assert codes == sorted(set(codes))      # no channel counted twice
    assert sum(c["n"] for c in b["channels_used"]) == b["n_points"]


@requires_fastperiod
def test_force_fallback_env_makes_the_server_unavailable(monkeypatch) -> None:
    """The switch that lets Linux CI exercise the in-browser engine."""
    monkeypatch.setenv(pg.FORCE_FALLBACK_ENV, "1")
    assert pg.available() is False
    assert pg.engine_label() == "in-browser MH-GLS"
    b = pg.find_period(_eclipsing_binary(), pmin=0.1, pmax=50.0)
    assert b["available"] is False
    assert b["retry_local"] is True        # the browser CAN do this one
