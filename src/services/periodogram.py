"""Multiband period search, powered by the compiled `fastperiod` core.

One joint K-harmonic scan over all (survey, band) channels, followed by
fastperiod's own candidate ranking. The explorer used to compute a
multi-harmonic GLS in the browser; that code is still there and is still
reached (see `AVAILABLE` below), but it is now the fallback.

**The reported period is deliberately not the periodogram's tallest peak.**
fastperiod generates candidates from the harmonic periodogram *and* from an
eclipse (dip-event) channel, then ranks them by exact Fourier and box model
fits penalised by parameter count, arbitrating the P/2 - P - 2P family at
equal harmonic content. On a synthetic eclipsing binary with P = 1.7 d and
unequal minima, the curve's argmax sits at 0.8500 d — exactly P/2, the classic
half-period error — while `find_period` returns 1.7000 d. Anything in this
module or in the panel that "helpfully" re-derives the period from the curve
reintroduces precisely the bug the library exists to remove.

Three consequences shape the code below:

* `candidates` carry a score in **chi-squared units** (tens of thousands),
  while the curve's `power` is a fractional chi-squared reduction in [0, 1].
  They are not on one scale, so a candidate's plot height has to be read off
  the curve by interpolation — see `_candidate_points`.
* The scanned grid is large (measured: 143,461 samples for a 1800 d baseline
  over the default [0.025, 1000] d envelope, 5.9 MB of naive JSON) while the
  solve itself takes ~40 ms. `_thin_trace` is therefore a hard requirement of
  the payload, not an optimisation.
* Every array leaves here as a plain Python list, so the bundle survives
  `tojson_compact` on the way to the browser.

Flagged forced-photometry points never reach this module: the exclusion lives
in `lightcurve._iter_points`, the single place that drops them (trap #21).
"""
from __future__ import annotations

import logging
import math
import os
from typing import Any

import numpy as np

from .survey_config import SC

log = logging.getLogger(__name__)

# fastperiod ships ONLY a manylinux_2_17 x86-64 wheel and no sdist, so the
# import genuinely fails on a macOS or ARM machine — that is a supported state,
# not an error, and the panel falls back to its in-browser GLS. `except
# Exception` rather than `except ImportError` on purpose: the package reaches
# its C core through ctypes, so a wheel present without libgomp1 fails at
# CDLL time with OSError, which must degrade exactly the same way.
try:  # pragma: no cover - import-time platform branch
    import fastperiod  # type: ignore
except Exception as _import_error:  # pragma: no cover - ditto
    fastperiod = None  # type: ignore[assignment]
    _IMPORT_ERROR = str(_import_error)
else:
    _IMPORT_ERROR = ""

#: Escape hatch for tests and CI. Linux CI would otherwise only ever exercise
#: the fastperiod path, leaving the fallback — which every non-Linux developer
#: actually runs — untested. Not a feature flag; nothing in the UI sets it.
FORCE_FALLBACK_ENV = "EXPLORER_PERIODOGRAM_FORCE_FALLBACK"


def _force_fallback() -> bool:
    return bool(os.getenv(FORCE_FALLBACK_ENV, "").strip())


def available() -> bool:
    """Whether the server can run a period search at all.

    Read through a function, not a module constant, so a test can set the
    environment variable after import.
    """
    return fastperiod is not None and not _force_fallback()


def _installed_version() -> str:
    """fastperiod exposes no `__version__`, so read it from the distribution
    metadata. Best-effort: the label is cosmetic and must never raise."""
    try:
        from importlib.metadata import version

        return version("fastperiod")
    except Exception:  # pragma: no cover - metadata absent
        return ""


def engine_label() -> str:
    if not available():
        return "in-browser MH-GLS"
    return f"fastperiod {_installed_version()}".strip()


def unavailable_reason() -> str:
    if fastperiod is None:
        return (
            "fastperiod is not installed on the server "
            f"({_IMPORT_ERROR or 'import failed'}). It publishes a Linux "
            "x86-64 wheel only."
        )
    if _force_fallback():
        return f"{FORCE_FALLBACK_ENV} is set."
    return ""


#: fastperiod's own default period envelope, in days. Requests are clamped to
#: it: a hand-edited `pmin=0&pmax=1e9` must not become an unbounded scan, and
#: `asyncio.wait_for` cannot cancel a C call once it has started, so the work
#: has to be bounded before the call rather than interrupted during it.
PMIN_FLOOR = 0.025
PMAX_CEIL = 1000.0

#: Below this, a period search is not meaningful and fastperiod may not fit.
MIN_POINTS = 10

#: Payload guard on the emitted curve. The scan keeps every sample; only what
#: crosses the wire is thinned. Chart.js cannot draw 143k points into a 300 px
#: panel anyway, and the box has 908 MB of RAM.
MAX_TRACE_POINTS = 4000

#: fastperiod's single-object call is given one thread deliberately: the
#: `run_cpu` pool already bounds concurrency to the core count, and nesting an
#: OpenMP region inside a pool worker on a 2-vCPU box oversubscribes it. See
#: services/executors.py and domain trap #19.
NTHREADS = 1

#: Input domains the panel can ask for. `diff_flux` is fastperiod's native
#: input and the default; the other two exist because they were already in the
#: panel and are genuinely useful for variable stars.
MODES = ("diff_flux", "sci_flux", "sci_mag")
DEFAULT_MODE = "diff_flux"

#: AB zero point, nJy. Mirrors `ABZP_NJY` in static/js/periodogram.js — the two
#: cannot share a constant, so they must be changed together.
ABZP_NJY = 31.4
_LN10_OVER_2P5 = math.log(10) / 2.5

#: Models fastperiod reports on a candidate. The box families are the eclipse
#: channel's, and are interpolated against `dip_periodogram` rather than the
#: harmonic curve.
_BOX_MODELS = ("box1", "box2")


def clamp_period_range(
    pmin: float | None, pmax: float | None
) -> tuple[float, float]:
    """Clamp a requested period range into fastperiod's envelope.

    Non-finite, non-positive and inverted inputs all collapse to the full
    envelope rather than raising: the panel's number inputs are user-editable
    and a typo should widen the search, never 500 the fragment.
    """
    lo = PMIN_FLOOR if pmin is None else float(pmin)
    hi = PMAX_CEIL if pmax is None else float(pmax)
    if not math.isfinite(lo) or lo <= 0:
        lo = PMIN_FLOOR
    if not math.isfinite(hi) or hi <= 0:
        hi = PMAX_CEIL
    lo = min(max(lo, PMIN_FLOOR), PMAX_CEIL)
    hi = min(max(hi, PMIN_FLOOR), PMAX_CEIL)
    if hi <= lo:
        lo, hi = PMIN_FLOOR, PMAX_CEIL
    return lo, hi


def unavailable(
    message: str, *, retry_local: bool = True, **echo: Any
) -> dict[str, Any]:
    """A fully-shaped bundle with `available: False`.

    Same contract as `gp._unavailable`: the client is never handed a payload
    missing keys it reads. `retry_local` tells the panel whether falling back
    to the in-browser engine could help — true for "the server can't do this"
    and false for "your inputs are wrong", where a local recompute of the same
    bad inputs would just fail again more slowly.
    """
    bundle: dict[str, Any] = {
        "available": False,
        "message": message,
        "retry_local": retry_local,
        "engine": engine_label(),
        "method": "",
        "period": None,
        "alt_period": None,
        "doubled": False,
        "model": "",
        "n_harmonics": None,
        "periodogram": {"period": [], "power": []},
        "dip_periodogram": None,
        "candidates": [],
        "n_points": 0,
        "n_scanned": 0,
        "thinned": False,
        "channels_used": [],
    }
    bundle.update(echo)
    return bundle


def _thin_trace(
    period: np.ndarray, power: np.ndarray
) -> tuple[list[float], list[float], bool]:
    """Downsample a scanned curve to at most `MAX_TRACE_POINTS`, log-uniformly
    in period, **keeping each bucket's maximum**.

    Plain decimation would drop narrow peaks — which, on a periodogram, is the
    entire signal. Bucketing by log-period matches the panel's logarithmic x
    axis, so the drawn curve is uniformly sampled in the coordinate the user
    actually sees. The ranking never sees this: it runs on the full grid inside
    fastperiod, and the thinning happens only on the way out.
    """
    n = int(period.size)
    if n == 0:
        return [], [], False
    if n <= MAX_TRACE_POINTS:
        return period.tolist(), power.tolist(), False

    order = np.argsort(period, kind="stable")
    p_sorted = period[order]
    w_sorted = power[order]

    # Bucket index per sample, uniform in log10(period).
    lo, hi = float(p_sorted[0]), float(p_sorted[-1])
    if not (lo > 0 and hi > lo):  # degenerate: fall back to even decimation
        step = max(1, n // MAX_TRACE_POINTS)
        return p_sorted[::step].tolist(), w_sorted[::step].tolist(), True
    edges = np.logspace(math.log10(lo), math.log10(hi), MAX_TRACE_POINTS + 1)
    idx = np.clip(np.searchsorted(edges, p_sorted, side="right") - 1,
                  0, MAX_TRACE_POINTS - 1)

    # Index of the maximum power within each occupied bucket.
    best = np.full(MAX_TRACE_POINTS, -1, dtype=np.int64)
    # np.maximum.at-style reduction without a Python loop: sort by (bucket,
    # power) and take the last entry of each bucket run.
    pick = np.lexsort((w_sorted, idx))
    b_sorted = idx[pick]
    last = np.ones(b_sorted.size, dtype=bool)
    last[:-1] = b_sorted[1:] != b_sorted[:-1]
    best[b_sorted[last]] = pick[last]
    keep = np.sort(best[best >= 0])
    return p_sorted[keep].tolist(), w_sorted[keep].tolist(), True


def _as_period_curve(block: Any) -> tuple[np.ndarray, np.ndarray] | None:
    """Convert a fastperiod {frequency, power} block to (period, power).

    Period, not frequency, because the panel's x axis is logarithmic in period
    — converting here removes a 1/f loop from the browser and lets `_thin_trace`
    bucket in the plotted coordinate. Zero/non-finite frequencies are dropped
    rather than turned into infinities.
    """
    if not isinstance(block, dict):
        return None
    freq = np.asarray(block.get("frequency"), dtype=np.float64).ravel()
    power = np.asarray(block.get("power"), dtype=np.float64).ravel()
    if freq.size == 0 or freq.size != power.size:
        return None
    ok = np.isfinite(freq) & (freq > 0) & np.isfinite(power)
    if not ok.any():
        return None
    return 1.0 / freq[ok], power[ok]


def _interp_power(
    period: float, curve: tuple[list[float], list[float]] | None
) -> float | None:
    """Height of a candidate marker: the curve's power at that period.

    fastperiod reports a candidate's `score` in chi-squared units (tens of
    thousands) while the curve is a fraction in [0, 1], so the score cannot be
    used as a y coordinate. Interpolating in log-period is the honest way to
    put the marker *on* the curve it came from. Returns None when the period
    lies outside the drawn range, and the caller pins the marker to the axis
    floor rather than inventing a height.
    """
    if not curve or not curve[0] or not (period and period > 0):
        return None
    xs, ys = curve
    lx = math.log(period)
    axs = np.log(np.asarray(xs, dtype=np.float64))
    if lx < axs[0] or lx > axs[-1]:
        return None
    return float(np.interp(lx, axs, np.asarray(ys, dtype=np.float64)))


def _candidate_points(
    raw: Any,
    harmonic: tuple[list[float], list[float]] | None,
    dip: tuple[list[float], list[float]] | None,
) -> list[dict[str, Any]]:
    """Shape `candidates` for the panel, best first, with a plot height.

    Box/eclipse candidates are interpolated against the dip channel they came
    from, not the harmonic curve, so a marker never claims a height on a curve
    that did not produce it.
    """
    out: list[dict[str, Any]] = []
    for rank, c in enumerate(raw or []):
        if not isinstance(c, dict):
            continue
        p = c.get("period")
        try:
            p = float(p)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(p) or p <= 0:
            continue
        model = str(c.get("model") or "")
        curve = dip if model in _BOX_MODELS else harmonic
        y = _interp_power(p, curve)
        out.append({
            "rank": rank,
            "period": p,
            "score": float(c.get("score") or 0.0),
            "model": model,
            "K": int(c.get("K") or 0),
            # 0.02 keeps an out-of-range marker visible at the axis floor
            # instead of silently vanishing or claiming a made-up height.
            "y": 0.02 if y is None else y,
            "on_curve": y is not None,
        })
    return out


def find_period(
    channels: list[dict[str, Any]], *, pmin: float, pmax: float
) -> dict[str, Any]:
    """Run one multiband period search over the prepared channels.

    `channels` is `_assemble_period_channels`'s output: one entry per
    (survey, band), each with a fastperiod band `code` and parallel `mjd` /
    `value` / `error` lists. Times stay in each survey's own MJD scale — per
    trap #13 the 37 s TAI-UTC offset can shift a phase but never the recovered
    period, and converting would make this disagree with the chart's x axis.

    No per-channel mean subtraction happens here, unlike the in-browser
    fallback: fastperiod fits its own constant per band, so pre-centring would
    be redundant and would fight the error floor. That is the one place the two
    engines legitimately preprocess differently.
    """
    if not available():
        return unavailable(unavailable_reason())

    usable = [c for c in channels if c.get("mjd")]
    if not usable:
        return unavailable(
            "No usable photometry in the selected bands.", retry_local=False
        )

    t = np.concatenate([np.asarray(c["mjd"], dtype=np.float64) for c in usable])
    y = np.concatenate([np.asarray(c["value"], dtype=np.float64) for c in usable])
    dy = np.concatenate([np.asarray(c["error"], dtype=np.float64) for c in usable])
    band = np.concatenate([
        np.full(len(c["mjd"]), int(c["code"]), dtype=np.int32) for c in usable
    ])

    good = np.isfinite(t) & np.isfinite(y) & np.isfinite(dy) & (dy > 0)
    t, y, dy, band = t[good], y[good], dy[good], band[good]
    if t.size < MIN_POINTS:
        return unavailable(
            f"Only {int(t.size)} usable points; need at least {MIN_POINTS}.",
            retry_local=False,
        )

    # Monotone input is kinder to the C scan and costs nothing here.
    order = np.argsort(t, kind="stable")
    t, y, dy, band = t[order], y[order], dy[order], band[order]

    try:
        r = fastperiod.find_period(
            t, band, y, dy,
            pmin=float(pmin), pmax=float(pmax),
            nthreads=NTHREADS,
            return_periodogram=True,
        )
    except Exception as e:  # pragma: no cover - library failure tolerance
        log.exception("fastperiod.find_period failed")
        return unavailable(f"Period search failed: {e}")

    harmonic_raw = _as_period_curve(r.get("periodogram"))
    dip_raw = _as_period_curve(r.get("dip_periodogram"))

    n_scanned = 0
    harmonic: tuple[list[float], list[float]] | None = None
    thinned = False
    if harmonic_raw is not None:
        n_scanned = int(harmonic_raw[0].size)
        px, py, thinned = _thin_trace(*harmonic_raw)
        harmonic = (px, py)

    dip: tuple[list[float], list[float]] | None = None
    if dip_raw is not None:
        dx, dy_, dthin = _thin_trace(*dip_raw)
        dip = (dx, dy_)
        thinned = thinned or dthin

    period = r.get("period")
    period = float(period) if period and math.isfinite(float(period)) else None
    alt = r.get("alt_period")
    alt = float(alt) if alt and math.isfinite(float(alt)) else None
    if period is None:
        return unavailable("fastperiod could not fit a period to this object.")

    return {
        "available": True,
        "message": "",
        "retry_local": False,
        "engine": engine_label(),
        "method": "fastperiod (Fourier + eclipse ranking)",
        "period": period,
        "alt_period": alt,
        # True when the eclipse prior doubled candidates[0] — i.e. exactly the
        # half-period rescue. Surfaced so the panel can say so rather than
        # leaving the user to wonder why the period isn't the top candidate.
        "doubled": bool(r.get("doubled")),
        "model": str(r.get("model") or ""),
        "n_harmonics": int(r.get("K") or 0),
        "periodogram": {
            "period": harmonic[0] if harmonic else [],
            "power": harmonic[1] if harmonic else [],
        },
        "dip_periodogram": (
            {"period": dip[0], "power": dip[1]} if dip else None
        ),
        "candidates": _candidate_points(r.get("candidates"), harmonic, dip),
        "n_points": int(t.size),
        "n_scanned": n_scanned,
        "thinned": thinned,
        "channels_used": [
            {k: c[k] for k in ("survey", "band", "code") if k in c}
            | {"n": len(c["mjd"])}
            for c in usable
        ],
    }


def value_and_error(
    point: dict[str, Any], mode: str, *, eps: float | None
) -> tuple[float, float] | None:
    """One point's (value, error) in the requested input domain, or None.

    `eps` is the survey's `diff_error_floor_eps`; it applies to difference flux
    only, and only where a positive science flux exists to scale it — the
    second argument of `fastperiod.error_floor` is the TOTAL (science) flux,
    not the difference flux, which is an easy and silent thing to get wrong.
    """
    mjd = point.get("mjd")
    if mjd is None:
        return None

    if mode == "sci_mag":
        f, e = point.get("sci_flux"), point.get("e_sci_flux")
        if f is None or e is None or f <= 0 or e <= 0:
            return None
        return ABZP_NJY - 2.5 * math.log10(f), e / f / _LN10_OVER_2P5

    if mode == "sci_flux":
        f, e = point.get("sci_flux"), point.get("e_sci_flux")
        if f is None or e is None or e <= 0:
            return None
        return float(f), float(e)

    f, e = point.get("flux"), point.get("e_flux")
    if f is None or e is None or e <= 0:
        return None
    # ZTF reports |difference flux| with the sign in `isdiffpos`; LSST flux is
    # already signed and carries isdiffpos=None. Feeding the rectified value to
    # a period search folds every dimming into a brightening and halves the
    # apparent period of anything with unequal minima.
    f = float(f) * (-1.0 if point.get("isdiffpos") == -1 else 1.0)
    e = float(e)
    if eps and available():
        total = point.get("sci_flux")
        if total is not None and math.isfinite(float(total)) and float(total) > 0:
            e = float(fastperiod.error_floor(
                np.asarray([e]), np.asarray([float(total)]), eps=eps
            )[0])
    return f, e


def error_floor_eps(survey: str) -> float | None:
    """The configured difference-flux error floor for a survey, or None."""
    try:
        return SC(survey).diff_error_floor_eps
    except ValueError:
        return None
