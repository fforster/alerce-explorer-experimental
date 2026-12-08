"""Lightcurve fetch + normalization.

Returns difference-flux detections plus (where available) forced photometry.
Non-detections and the ZTF v2 mag_corr merge still land in a later slice.

Raw ALeRCE response shapes:
  LSST /lightcurve_api/lightcurve        → {"detections": [...]}
  LSST /lightcurve_api/forced-photometry → [...]
  ZTF  v1 objects/{oid}/lightcurve       → {"detections": [...], "non_detections": [...]}
  ZTF  v2 lightcurve/{oid}               → {"detections": [...], "forced_photometry": [...]}

FP records share the same per-survey field layout as detections, so we reuse
`normalize_det` rather than writing a parallel normalizer.
"""
from __future__ import annotations

import asyncio
import logging
from statistics import median
from typing import Any

import numpy as np

from . import alerce_client
from . import executors
from . import fp_flags
from . import gp as gp_service
from . import lc_cache
from . import periodogram as periodogram_service
from . import ztf_dr as ztf_dr_service
from .features import extract_parametric_fits, pick_default_version
from .normalize import normalize_dets
from .survey_config import SC

log = logging.getLogger(__name__)

# Cone radius (arcsec) for the cross-survey OID match. Both surveys publish
# astrometry good to ~0.1″ for bright objects; 3″ comfortably absorbs the
# worst-case mismatch (faint asteroids etc.) without pulling in unrelated
# neighbors at high galactic latitudes. Same default as the prototype.
XSURVEY_RADIUS_ARCSEC = 3.0


def _bucket_by_band(
    normalized: list[dict[str, Any]],
    cfg,
    flags: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Group normalized rows by band, drop rows missing mjd/flux, and order
    bands by the survey's canonical ordering so legend entries stay stable
    across objects."""
    bands: dict[str, list[dict[str, Any]]] = {}
    for d in normalized:
        if d.get("mjd") is None or d.get("psf_flux") is None:
            continue
        band = d.get("band") or "unknown"
        bands.setdefault(band, []).append(
            {
                "mjd": d["mjd"],
                # `flux` carries difference-flux (psf_flux on diff image);
                # `sci_flux` is the absolute science-image flux when the survey
                # exposes it. The client picks which to plot via the Diff/Sci
                # toggle; null sci_flux means "no science photometry for this
                # point" and the client skips it in Sci mode.
                "flux": d["psf_flux"],
                "e_flux": d.get("e_psf_flux"),
                "sci_flux": d.get("science_flux"),
                "e_sci_flux": d.get("e_science_flux"),
                # `identifier` + `has_stamp` let the client drive the stamps
                # panel from a chart click without another round trip.
                "identifier": d.get("identifier"),
                "has_stamp": d.get("has_stamp", False),
                # ZTF only: ±1 for brightening/dimming relative to the
                # reference. `flux` above is |diff flux| (converted from a
                # positive magnitude), so consumers that need the *signed*
                # diff flux (e.g. the FLEET overlay's anchor search, which
                # must match the extractor's `brightness > 1 µJy` signed
                # filter) multiply flux by this sign. None on LSST.
                "isdiffpos": d.get("isdiffpos"),
                # Per-detection astrometry — used by the position-residuals
                # panel, which now derives client-side from $lcRaw / $lcXRaw
                # so it inherits the LC's band/survey visibility toggles.
                # Pure pass-through; missing values stay null and the
                # consumer skips the row.
                "ra": d.get("ra"),
                "dec": d.get("dec"),
                # Quality flag for forced photometry: the step code of the
                # first criterion this point fails, else None. See
                # services/fp_flags.py. The point is kept and marked, not
                # dropped — the list exists to show WHY a point is bad.
                "flag_step": (flags or {}).get(str(d.get("identifier"))),
            }
        )
    ordered = [
        {"name": b, "points": sorted(bands[b], key=lambda p: p["mjd"])}
        for b in cfg.bands
        if b in bands
    ]
    for b, pts in bands.items():
        if b not in cfg.bands:
            ordered.append({"name": b, "points": sorted(pts, key=lambda p: p["mjd"])})
    return ordered


def shape_lightcurve(
    raw: dict[str, Any],
    *,
    survey: str,
    fp_raw: list[dict[str, Any]] | None = None,
    multiband_period: float | None = None,
    parametric_fits: dict[str, Any] | None = None,
    fp_flag_steps: dict[str, int] | None = None,
    fp_flag_labels: dict[int, str] | None = None,
) -> dict[str, Any]:
    cfg = SC(survey)
    det_bands = _bucket_by_band(normalize_dets(raw.get("detections") or [], survey), cfg)
    # Flags apply to forced photometry only — detections are never flagged by
    # the lsst-real criteria, by design.
    fp_bands = _bucket_by_band(normalize_dets(fp_raw or [], survey), cfg, fp_flag_steps)

    return {
        "survey": survey,
        "bands": det_bands,
        "forced_phot_bands": fp_bands,
        "n_det": sum(len(b["points"]) for b in det_bands),
        "n_fp": sum(len(b["points"]) for b in fp_bands),
        # Gates the client-side Diff/Sci toggle; LSST doesn't publish absolute
        # science flux so the toggle is hidden entirely there.
        "has_science_flux": cfg.has_science_flux,
        # `Multiband_period` from the ALeRCE feature table. When present + >0
        # the Fold button renders in the LC toolbar and the client folds all
        # detections by this period. None ⇒ button hidden (LSST or ZTF object
        # without a period-finding score yet).
        "multiband_period": multiband_period,
        # Parametric-fit params (SPM / FLEET / TDE tail) from the same feature
        # version the Fold button came from. Empty dict ⇒ no overlay picker is
        # rendered; per-overlay dict keyed by band lets the client hide
        # options that have no data.
        "parametric_fits": parametric_fits or {},
        # Forced-photometry quality flags (services/fp_flags.py). Empty
        # when the survey has no list or the artifact is absent, which is
        # how the client knows not to render the "Hide flagged" control.
        "n_fp_flagged": sum(
            1 for b in fp_bands for p in b["points"] if p.get("flag_step")
        ),
        "fp_flag_labels": {
            str(k): v for k, v in (fp_flag_labels or {}).items()
        },
    }


def _extract_fp(fp_resp: Any, survey: str) -> list[dict[str, Any]]:
    """Different FP endpoints ship FP records in different shapes."""
    if fp_resp is None:
        return []
    if isinstance(fp_resp, list):
        return fp_resp  # LSST forced-photometry endpoint returns a plain list
    if isinstance(fp_resp, dict):
        # ZTF v2 lightcurve response has forced_photometry as a sub-key.
        fps = fp_resp.get("forced_photometry") or fp_resp.get("forcedPhotometry") or []
        return fps if isinstance(fps, list) else []
    return []


def _merge_ztf_v2_corr(
    v1_dets: list[dict[str, Any]], fp_resp: Any
) -> list[dict[str, Any]]:
    """Overlay v2 mag_corr/e_mag_corr onto v1 detections, joined by candid.

    ZTF's v1 lightcurve almost always emits sigmapsf_corr = 100.0 (the
    "unreliable" sentinel), which normalize_ztf rejects — resulting in empty
    sci-mode error bars. The v2 endpoint (already fetched for FP) carries the
    reference-subtracted, flux-calibrated correction we actually want, so we
    join by candid (string compare for LSST safety even though ZTF candids
    fit in 64 bits) and patch v1's magpsf_corr/sigmapsf_corr before
    normalization. Silently no-ops when the v2 response is missing or not
    the expected shape — the panel still renders, just without sci errors.
    """
    if not isinstance(fp_resp, dict):
        return v1_dets
    v2_dets = fp_resp.get("detections") or []
    if not isinstance(v2_dets, list):
        return v1_dets
    v2_by_candid: dict[str, dict[str, Any]] = {}
    for d in v2_dets:
        if not isinstance(d, dict):
            continue
        cid = d.get("candid")
        if cid is not None:
            v2_by_candid[str(cid)] = d
    if not v2_by_candid:
        return v1_dets
    for d in v1_dets:
        cid = d.get("candid")
        if cid is None:
            continue
        v2 = v2_by_candid.get(str(cid))
        if v2 is None:
            continue
        # Only override when v2 actually supplies a value, so we don't wipe
        # a (rare) reliable v1 field with a None from v2.
        if v2.get("mag_corr") is not None:
            d["magpsf_corr"] = v2["mag_corr"]
        # Prefer e_mag_corr_ext (reference-flux-inclusive error): in practice
        # `e_mag_corr` itself is often also the 100.0 sentinel on ALeRCE
        # ZTF v2, while `e_mag_corr_ext` carries the usable value. Fall back
        # to e_mag_corr when _ext isn't present.
        e_corr = v2.get("e_mag_corr_ext")
        if e_corr is None:
            e_corr = v2.get("e_mag_corr")
        if e_corr is not None:
            d["sigmapsf_corr"] = e_corr
    return v1_dets


async def _fetch_fp(url: str | None) -> Any:
    if url is None:
        return None
    try:
        return await alerce_client._get(url)
    except Exception as e:
        # FP is optional: don't fail the whole light-curve panel if FP is down.
        log.warning("forced-photometry fetch failed (%s): %s", url, e)
        return None


def _extract_multiband_period(features: Any) -> float | None:
    """Pull `Multiband_period` out of the ZTF feature list.

    The endpoint bundles *every* extractor version ever run on the object
    (~5 versions per object), each with its own Multiband_period. We must
    pick the same version the features-table modal defaults to, or the user
    sees one period in the table and a different one under the folded light
    curve (the ZTF20acuwouz bug).

    Strategy: collect versions in first-seen order, delegate version
    selection to `pick_default_version` (shared with the modal), and return
    that version's Multiband_period. Non-positive / non-finite / missing
    values return None so the client hides the Fold button — matching what
    the modal would display as "—" for that same version.
    """
    if not isinstance(features, list):
        return None
    versions_seen: list[str] = []
    versions_set: set[str] = set()
    values: dict[str, float] = {}
    for row in features:
        if not isinstance(row, dict):
            continue
        version = row.get("version") or "—"
        if version not in versions_set:
            versions_set.add(version)
            versions_seen.append(version)
        if row.get("name") != "Multiband_period":
            continue
        v = row.get("value")
        try:
            p = float(v)
        except (TypeError, ValueError):
            continue
        if p > 0 and p == p:  # reject NaN / non-positive
            values[version] = p
    chosen = pick_default_version(versions_seen)
    if chosen is None:
        return None
    return values.get(chosen)


async def _fetch_features_bundle(
    url: str | None, *, survey: str
) -> tuple[float | None, dict[str, Any]]:
    """One features fetch, two outputs: the fold-period and the parametric
    fits overlay bundle. Both derive from the same "latest version" selected
    by `pick_default_version`, so they can't drift apart.

    Mirrors `_fetch_fp`'s error discipline: the light-curve panel must still
    render if the features endpoint is 404/down/slow. A failed fetch just
    means the Fold button and overlay picker stay hidden — not fatal.
    """
    if url is None:
        return None, {}
    try:
        raw = await alerce_client._get(url)
    except Exception as e:
        log.warning("features fetch failed (%s): %s", url, e)
        return None, {}
    period = _extract_multiband_period(raw)
    fits = extract_parametric_fits(raw, survey=survey)
    return period, fits


async def get_lightcurve(*, survey: str, oid: str) -> dict[str, Any]:
    """Detections-only LC fetch. The synchronous render path of the LC
    panel: just enough data to draw the diff-mode chart immediately. FP,
    features (Fold + parametric overlays), and object_info ride deferred
    /htmx/lc_* endpoints and update the chart in place when they arrive.
    """
    cfg = SC(survey)
    raw = await alerce_client._get(cfg.lightcurve_url(oid))
    if not isinstance(raw, dict):
        raise ValueError(f"Unexpected lightcurve response shape: {type(raw).__name__}")
    return shape_lightcurve(raw, survey=survey)


async def _fetch_lc_fp_bundle(*, survey: str, oid: str) -> dict[str, Any] | None:
    """Deferred FP fetch — returns a fresh `shape_lightcurve` payload that
    *also* re-merges v2 mag_corr into v1 detections (ZTF sci-mode error
    bars need this; the synchronous render skips it). The client replaces
    `bands` AND `fpBands` together so detections + FP stay self-consistent.

    Costs an extra LC fetch on top of FP, but they run in parallel so
    wall-clock is `max(LC, FP)` — same as the old all-in-one. None when
    the survey has no FP endpoint (LSST today still does, ZTF too).
    """
    cfg = SC(survey)
    fp_url = cfg.fp_url(oid) if cfg.has_forced_phot else None
    if fp_url is None:
        return None
    # The object record rides along only for the FP quality flags: step 2
    # compares each forced position against the object's mean position. It is
    # a third concurrent leg, so it costs no wall-clock, and a failure just
    # means step 2 can't be evaluated — never a broken panel.
    want_flags = cfg.fp_flags_enabled
    raw, fp_resp, obj = await asyncio.gather(
        alerce_client._get(cfg.lightcurve_url(oid)),
        _fetch_fp(fp_url),
        alerce_client.get_object(survey, oid) if want_flags else _none(),
        return_exceptions=True,
    )
    if isinstance(raw, Exception):
        raise raw
    if isinstance(fp_resp, Exception):
        fp_resp = None
    if isinstance(obj, Exception):
        log.warning("object fetch for FP flags failed (%s/%s): %s", survey, oid, obj)
        obj = None
    if not isinstance(raw, dict):
        raise ValueError(f"Unexpected lightcurve response shape: {type(raw).__name__}")
    if survey == "ztf" and isinstance(raw.get("detections"), list):
        raw["detections"] = _merge_ztf_v2_corr(raw["detections"], fp_resp)
    fp_raw = _extract_fp(fp_resp, survey)

    flag_steps: dict[str, int] = {}
    if want_flags:
        meanra = meandec = None
        if isinstance(obj, dict):
            meanra = obj.get("meanra")
            meandec = obj.get("meandec")
        flag_steps = fp_flags.flag_steps(
            normalize_dets(fp_raw, survey),
            survey=survey,
            meanra=meanra,
            meandec=meandec,
        )
    return shape_lightcurve(
        raw,
        survey=survey,
        fp_raw=fp_raw,
        fp_flag_steps=flag_steps,
        fp_flag_labels=fp_flags.labels() if want_flags else None,
    )


async def _none() -> None:
    """Placeholder leg so the gather above keeps a fixed shape."""
    return None


async def _fetch_lc_xsurvey_bundle(
    *, survey: str, oid: str
) -> dict[str, Any] | None:
    """Cross-survey LC bundle: find the same source on the *other* survey via
    cone-search on this object's RA/Dec, then fetch its detections + FP and
    return a `shape_lightcurve`-style payload (with the matched cross-survey
    `oid` stamped on so the client can label / link to it).

    Pipeline:
      1. `object_info` on the original survey → (ra, dec). No coords ⇒ None.
      2. Cone-search the other survey at that position (XSURVEY_RADIUS_ARCSEC).
         No hit ⇒ None.
      3. `get_lc_fp_bundle` on the matched OID — re-uses the existing LC + FP
         + ZTF v2 mag_corr merge so the cross-survey overlay has the same
         data quality as if the user had searched that survey directly.

    Tolerant: any exception in the chain logs + returns None — the LC panel
    must keep working even if the cross-survey lookup fails or times out.
    """
    # Imported lazily to avoid a circular dependency: object_info imports
    # `other_archives`, which doesn't pull lightcurve, but keeping the import
    # local is cheaper than restructuring just to satisfy module-load order.
    from . import object_info as object_info_service
    from . import object_list as object_list_service

    if survey == "lsst":
        other = "ztf"
    elif survey == "ztf":
        other = "lsst"
    else:
        return None
    try:
        info = await object_info_service.get_object_info(survey=survey, oid=oid)
    except Exception as e:
        log.warning("xsurvey: object_info failed (%s/%s): %s", survey, oid, e)
        return None
    if not isinstance(info, dict):
        return None
    ra = info.get("ra")
    dec = info.get("dec")
    if ra is None or dec is None:
        return None
    try:
        listing = await object_list_service.get_objects_list(
            survey=other,
            ra=float(ra),
            dec=float(dec),
            radius=XSURVEY_RADIUS_ARCSEC,
            page=1,
            page_size=1,
        )
    except Exception as e:
        log.warning(
            "xsurvey: %s conesearch failed (ra=%s, dec=%s): %s",
            other, ra, dec, e,
        )
        return None
    items = (listing or {}).get("items") or []
    if not items:
        return None
    other_oid = items[0].get("oid")
    if not other_oid:
        return None
    other_oid = str(other_oid)
    try:
        bundle = await get_lc_fp_bundle(survey=other, oid=other_oid)
    except Exception as e:
        log.warning(
            "xsurvey: get_lc_fp_bundle failed (%s/%s): %s",
            other, other_oid, e,
        )
        return None
    if not isinstance(bundle, dict):
        return None
    # Suppress empty matches: a hit with zero detections + zero FP isn't worth
    # adding a legend group for — keeps the LC clean when the conesearch
    # picks up a stub object on the other survey.
    if not bundle.get("bands") and not bundle.get("forced_phot_bands"):
        return None
    bundle = dict(bundle)
    bundle["oid"] = other_oid
    return bundle


async def get_lc_features_bundle(
    *, survey: str, oid: str
) -> dict[str, Any]:
    """Deferred features fetch — `Multiband_period` (drives the Fold button
    + the periodogram pipeline-period reference line) and the parametric-
    fit bundle (drives the overlay picker). Both pull from `pick_default_
    version` so they can't drift apart from the features-table modal.

    Returns `{multiband_period, parametric_fits}` with both empty when the
    features endpoint isn't configured (LSST) or the upstream call fails.
    """
    cfg = SC(survey)
    url = cfg.features_url(oid)
    if url is None:
        return {"multiband_period": None, "parametric_fits": {}}
    period, fits = await _fetch_features_bundle(url, survey=survey)
    return {"multiband_period": period, "parametric_fits": fits}


# The DR cone radius comes from the client (it must match the cone the DR
# button searched, or the fit and the plot would disagree). Clamp it to the
# same envelope `/api/ztf_dr` enforces so a hand-edited request can't turn the
# GP overlay into an unbounded archival query.
_DR_RADIUS_LIMITS = (0.1, 60.0)


def _clamp_dr_radius(radius: float | None) -> float:
    lo, hi = _DR_RADIUS_LIMITS
    try:
        r = float(radius)
    except (TypeError, ValueError):
        return ztf_dr_service.DEFAULT_RADIUS_ARCSEC
    if not (r == r) or r <= 0:  # NaN or non-positive
        return ztf_dr_service.DEFAULT_RADIUS_ARCSEC
    return min(max(r, lo), hi)


def _iter_points(
    bundle: dict[str, Any], key: str, *, skipped: dict[str, int] | None = None
):
    """Yield `(band_name, point)` for every row under `bundle[key]`
    (`"bands"` = detections, `"forced_phot_bands"` = forced photometry),
    **skipping any point that carries a forced-photometry quality flag**.

    This is the ONE place unreliable photometry is kept out of a fit. The GP
    reaches it through `_iter_band_points` below and the period search through
    `_assemble_period_channels`; neither re-implements the skip, so the rule
    cannot drift between them. Keeping flagged points out of the GP is also
    what keeps them out of the colour-evolution panel, which derives from the
    GP grid rather than from the light curve.

    Detections never carry a flag, by design — the lsst-real criteria describe
    forced photometry only — so this only ever bites FP. The chart still draws
    those points, marked grey, so the exclusion is visible rather than silent,
    and it is independent of the legend's "flagged" row, which is draw-only:
    a fit must never depend on a display toggle. See services/fp_flags.py and
    domain trap #21.

    `skipped`, when given, is incremented per band name with the number of
    flagged rows dropped. It exists so a caller can *report* the exclusion
    without re-testing `flag_step` itself — the period-search panel says how
    many points it dropped, and a second copy of the predicate out there is
    precisely how the two engines would come to disagree."""
    for band in bundle.get(key) or []:
        name = band.get("name")
        for p in band.get("points") or []:
            if p.get("flag_step"):
                if skipped is not None:
                    skipped[name] = skipped.get(name, 0) + 1
                continue
            yield name, p


def _iter_band_points(
    bundle: dict[str, Any], survey: str, key: str, flux_key: str, eflux_key: str
):
    """Yield (band_name, lambda_eff, mjd, flux, eflux) for every usable row —
    `_iter_points` plus the central-wavelength lookup the GP needs.

    Reads `flux_key` (`"flux"` for difference flux, `"sci_flux"` for science
    flux); rows missing the chosen flux are skipped, so a science-flux fit
    naturally drops difference-only epochs. Bands without a configured central
    wavelength (an `unknown` bucket) are skipped too — that requirement is the
    GP's alone, which is why it lives here and not in `_iter_points`: the
    period search is happy to use a band whose wavelength nobody configured."""
    wl = SC(survey).band_wavelengths
    signed = flux_key == "flux"
    for name, p in _iter_points(bundle, key):
        lam = wl.get(name)
        if lam is None:
            continue
        mjd = p.get("mjd")
        flux = p.get(flux_key)
        if mjd is None or flux is None:
            continue
        # ZTF reports |difference flux| with the direction in `isdiffpos`;
        # LSST's is already signed and carries isdiffpos=None. Fitting the
        # rectified value makes the GP chase a mirrored light curve, and —
        # worse — disagree with the points it is drawn over, which the chart
        # now signs too. Science flux is a real flux and is left alone.
        if signed and p.get("isdiffpos") == -1:
            flux = -flux
        yield name, lam, mjd, flux, p.get(eflux_key)


def _assemble_gp_series(
    sources: list[tuple[str, dict[str, Any]]], *, science: bool = False
) -> list[dict[str, Any]]:
    """Build the per-band {band, surveys, lambda_eff, mjd[], flux[], eflux[]}
    groups the GP consumes from one or more `shape_lightcurve` payloads.

    `science=True` fits the science flux (used for the folded fit, which only
    makes sense on the science light curve); otherwise the difference flux.

    The same band from different telescopes is pooled — ZTF g and LSST g trace
    the same part of the SED, so they become a single `g` group rather than two
    near-identical wavelength channels. This gives the GP more points per band
    directly; distinct band letters (g vs r vs i …) stay coupled through the
    kernel's wavelength axis. The group's `lambda_eff` is the mean of the
    contributing surveys' central wavelengths, and `surveys` records which
    telescopes fed it so the client can keep the curve tied to the legend.

    **Every point the chart is showing goes in.** Forced photometry used to be
    clipped to a ±30 d window around the detection span, because the dense
    O(N³) solve could not afford a transient's full FP history. gpimg is O(n),
    so that window only served to make the overlay disagree with the plot: the
    user saw FP epochs the fit had never been given. Points far from the
    detections carry large errors and are down-weighted on their own merits.
    Archival DR photometry rides in the same way — the caller appends it as
    another source, in science mode only (DR has no difference flux)."""
    flux_key, eflux_key = ("sci_flux", "e_sci_flux") if science else ("flux", "e_flux")

    groups: dict[str, dict[str, Any]] = {}

    def add(survey: str, name: str, lam: float, mjd: float, flux: float, eflux) -> None:
        g = groups.get(name)
        if g is None:
            g = groups[name] = {
                "band": name, "_wl": {}, "mjd": [], "flux": [], "eflux": [],
            }
        g["_wl"][survey] = lam  # one central wavelength per contributing survey
        g["mjd"].append(mjd)
        g["flux"].append(flux)
        g["eflux"].append(eflux)

    for survey, bundle in sources:
        for name, lam, mjd, flux, eflux in _iter_band_points(
            bundle, survey, "bands", flux_key, eflux_key
        ):
            add(survey, name, lam, mjd, flux, eflux)
        for name, lam, mjd, flux, eflux in _iter_band_points(
            bundle, survey, "forced_phot_bands", flux_key, eflux_key
        ):
            add(survey, name, lam, mjd, flux, eflux)

    series: list[dict[str, Any]] = []
    for g in groups.values():
        wl = g.pop("_wl")
        g["surveys"] = sorted(wl)
        g["lambda_eff"] = sum(wl.values()) / len(wl)
        series.append(g)
    return series


async def get_lc_fp_bundle(*, survey: str, oid: str) -> dict[str, Any] | None:
    """Cached front door to `_fetch_lc_fp_bundle` — see `services/lc_cache.py`.

    The detail view fetches this on load via `/htmx/lc_fp`; the GP overlay needs
    the identical `(survey, oid)` bundle when the user picks it. Memoizing here
    rather than at the call sites means every consumer shares one upstream fetch
    without any route change.
    """
    return await lc_cache.get_or_fetch(
        "lc_fp", survey, oid,
        lambda: _fetch_lc_fp_bundle(survey=survey, oid=oid),
    )


async def get_lc_xsurvey_bundle(
    *, survey: str, oid: str
) -> dict[str, Any] | None:
    """Cached front door to `_fetch_lc_xsurvey_bundle` — see `services/lc_cache.py`.

    Worth caching even harder than the FP bundle: this is a three-call pipeline
    (object_info → cone-search → LC + FP) and a `None` result (no counterpart) is
    cached too, so the GP path doesn't redo the whole lookup to rediscover that
    there is no cross-survey match.
    """
    return await lc_cache.get_or_fetch(
        "lc_xsurvey", survey, oid,
        lambda: _fetch_lc_xsurvey_bundle(survey=survey, oid=oid),
    )


async def get_lc_gp_bundle(
    *, survey: str, oid: str, fold_period: float | None = None, science: bool = False,
    kernel: str = gp_service.DEFAULT_KERNEL,
    dr: bool = False, ra: float | None = None, dec: float | None = None,
    dr_radius: float = ztf_dr_service.DEFAULT_RADIUS_ARCSEC,
) -> dict[str, Any]:
    """Deferred multi-band Gaussian-Process overlay fetch.

    Assembles **every point the light curve is plotting** — detections and the
    full forced-photometry series from this object *and* (best-effort) its
    cross-survey counterpart — maps each band to its central wavelength, and
    fits one joint GP over (time, wavelength); see `services/gp.py`. The flux
    fitted follows the client's display mode: difference flux by default,
    science flux when `science` is set. When `fold_period` is given the fit is
    done in phase space, and `science` is honoured there too — a folded
    *difference*-flux fit is the right overlay for a periodic transient-flux
    signal (an eclipsing binary's difference light curve folds just as well as
    its science one), so folding no longer implies science. The cross-survey
    lookup is wrapped so a failure there still yields a single-survey fit.

    `dr` folds the ZTF Data Release archival photometry into the fit, using the
    same cone (`ra`/`dec`/`dr_radius`) the toolbar's DR button searched, so the
    fit sees exactly the DR points on screen. It applies in **science mode
    only**: DR epochs are archival science photometry and carry no difference
    flux, which is also why the chart hides them in Diff mode. A DR failure is
    swallowed — the fit still happens, on the alert photometry alone.

    `kernel` selects the time kernel ("matern32" / "matern52"); it is echoed
    back in the bundle so the client can tell the two fits apart.
    Returns `{oid, available, grid, hyperparams, folded, period, science, dr,
    n_dr, ...}`; on any fatal error the caller renders an `available=false`
    fragment.
    """
    # get_lightcurve is detections-only; get_lc_fp_bundle returns the same
    # payload *with* forced_phot_bands populated (and the ZTF v2 mag_corr
    # merge). Fall back to detections-only if the survey has no FP endpoint.
    primary = await get_lc_fp_bundle(survey=survey, oid=oid)
    if primary is None:
        primary = await get_lightcurve(survey=survey, oid=oid)
    sources: list[tuple[str, dict[str, Any]]] = [(survey, primary)]

    try:
        xbundle = await get_lc_xsurvey_bundle(survey=survey, oid=oid)
    except Exception as e:  # pragma: no cover - network/lookup tolerance
        log.warning("lc_gp: xsurvey lookup failed (%s/%s): %s", survey, oid, e)
        xbundle = None
    if isinstance(xbundle, dict) and xbundle.get("survey"):
        sources.append((xbundle["survey"], xbundle))

    # Fit science flux when the client is in Sci mode; else difference flux,
    # the alert-native value. Folding is an INDEPENDENT axis: it chooses the
    # domain the fit runs in (phase vs time), not which flux is fitted. It
    # used to force science flux, which left the folded chart's most common
    # view — a variable star folded in difference flux — with no overlay at
    # all.
    use_science = bool(science)
    folding = fold_period is not None and fold_period > 0

    # DR rides along only in science mode, for the same reason the chart hides
    # it in Diff mode: archival photometry has no difference flux. `use_dr` is
    # decided from the request alone — never from whether the cone-search
    # succeeded — because the client keys its per-variant cache on the value we
    # echo back, and a fit it can't identify is a fit it will never display.
    use_dr = bool(dr) and use_science
    n_dr = 0
    if use_dr and ra is not None and dec is not None:
        try:
            dr_bundle = await ztf_dr_service.get_ztf_dr(
                ra=float(ra), dec=float(dec),
                radius=_clamp_dr_radius(dr_radius),
            )
            if dr_bundle.get("n_pts"):
                # DR is ZTF archival photometry, so it enters as a ZTF source
                # and its g/r/i pool with the alert bands of the same letter —
                # the same pooling ZTF g + LSST g already get.
                sources.append(("ztf", dr_bundle))
                n_dr = int(dr_bundle["n_pts"])
        except Exception as e:  # pragma: no cover - network tolerance
            log.warning("lc_gp: DR lookup failed (%s/%s): %s", survey, oid, e)
    # Difference flux is anchored at zero (a faded transient → 0 flux in every
    # band), so we standardize all bands by one global scale rather than per
    # band — otherwise a band with no data near an epoch reverts to its own
    # mean instead of following the bands that have gone to zero. Science flux
    # keeps per-band standardization. The regime follows the FLUX, not the fold
    # state: a folded difference-flux fit still has a physical zero to anchor
    # on, and `gp.fit_multiband_gp` takes the two as independent parameters.
    # The fit is CPU-bound and this route is served from the event loop, so run
    # it in a worker thread: gpimg releases the GIL for the whole solve, so the
    # loop keeps serving other requests instead of stalling behind it.
    # It goes on the *CPU* pool, not the default `to_thread` one, which the
    # ~20-call crossmatch batch saturates on a 2-vCPU box — that is what made a
    # 1.3 s fit take a minute on a freshly opened object. See services/executors.py.
    #
    # A FOLDED DIFFERENCE fit first aligns each survey's reference level, then
    # fits the pool once. See `_fit_cross_survey_aligned` for why.
    if folding and not use_science and len(sources) > 1:
        result = await _fit_cross_survey_aligned(
            sources, primary=survey, fold_period=fold_period, kernel=kernel,
        )
    else:
        result = await executors.run_cpu(
            gp_service.fit_multiband_gp,
            _assemble_gp_series(sources, science=use_science),
            fold_period=fold_period,
            per_band_scale=use_science,
            kernel=kernel,
        )
    result["oid"] = oid
    result["science"] = use_science
    result["dr"] = use_dr
    result["n_dr"] = n_dr
    return result


async def _fit_cross_survey_aligned(
    sources: list[tuple[str, dict[str, Any]]], *, primary: str,
    fold_period: float, kernel: str,
) -> dict[str, Any]:
    """One folded difference-flux GP over all surveys, their reference levels
    aligned away first.

    Difference flux is measured against each survey's OWN template, so for a
    PERSISTENT object (a variable star, an AGN — anything already present in
    the reference image) the two surveys' `g` differ by whatever their
    references differ by. Measured on ZTF17aaansag: ZTF g has median
    -124,502 nJy against LSST g's -557,900 — **433,000 nJy apart** for the
    same star over the same phases.

    Pooled raw and then FOLDED, that lands two populations on top of each
    other at every phase, and no smooth curve passes through a bimodal cloud.
    The fit's only escape is to shorten the correlation length until
    neighbouring phases decorrelate and let the jitter absorb the rest, which
    is exactly what it did: l_t pinned at the 0.02-cycle floor of
    `_PHASE_LS_BOUNDS` with jitter 0.330. The overlay came out visibly,
    wrongly oscillatory.

    The fix is to remove the step, not the pooling. Fitting each survey on its
    own would also give each a sane l_t, but it throws away the joint fit that
    is the whole point of this GP — and the bands that need it most are the
    sparse ones: ZTF i has ~50 points against LSST i's ~570, and on its own it
    has almost no curve to recover. So each (survey, band) series is shifted
    onto a common level first and ONE fit runs over the pool.

    **The step is measured between the two surveys' own GP curves, at the
    same phases.** A difference of raw medians — the first thing this did —
    only estimates a reference step if both surveys sampled the folded cycle
    the same way. They do not: ZTF and LSST observe on different cadences and
    in different seasons, so each survey's median is taken over its own
    mixture of phases, and whatever real variability sits between those
    mixtures is folded into the "reference" step and then subtracted from the
    data as if it were an instrumental offset. On an eclipsing binary that is
    the eclipse itself, weighted by who happened to observe during it.

    So each (survey, band) series is fitted on its own first — a single-band
    GP in the same phase space, same kernel — and the shift is the
    **inverse-variance-weighted median of the difference between the two
    posterior means**, evaluated on the shared phase grid (every folded fit
    grids on `linspace(0, 1, 300)`, so the two are directly comparable).
    Comparing curves instead of samples is what removes the cadence from the
    estimate.

    Two guards, both the user's point that only an overlap can measure this:
      * a phase counts only where **both** surveys have a point within their
        own fitted ℓ_t of it, wrapped across 0/1. Beyond ℓ_t the posterior is
        not informed by data; it is the zero-anchored prior, and differencing
        two priors measures nothing. Using each fit's own fitted length scale
        keeps this self-tuning rather than another constant.
      * the weights are 1/(σ_a² + σ_b²), the variance of the difference
        itself, so a phase the GPs are less sure about counts for less — a
        soft version of the same judgement, with no threshold to pick.
    A **weighted median** rather than a weighted mean: what remains after the
    masking is bandpass mismatch and real one-sided events, which are
    outliers, not noise.

    With fewer than `_ALIGN_MIN_SUPPORT` supported phases, or if either
    single-band fit fails, there is nothing to compare and the pair falls back
    to the difference of medians — reported as such in `align_method`, so a
    strip can say which estimate it is showing rather than implying the
    better one.

    The band is kept in whichever survey's frame the shift is measured
    against, so the pooled band stays on a real survey's level (and so the
    zero-anchored standardization keeps its meaning — `per_band_scale=False`
    pins the mean at 0 and divides by the pooled RMS about zero).

    For a TRANSIENT the two medians already agree, so the shifts come out
    near zero and this is close to a no-op — which is the point: the
    correction has to be the thing that is wrong (a reference level), not a
    thing that is right (the physical zero a transient's difference flux is
    anchored on).

    Scoped by the caller to the folded difference fit, and only when there is
    more than one survey. Unfolded, the same offset is far less damaging —
    the surveys largely occupy different stretches of the time axis, so a
    reference step reads as a slow trend the kernel can absorb rather than as
    a contradiction at a fixed coordinate — and in SCIENCE flux there is no
    reference at all.

    Once aligned, the surveys are **one band**, and the grid says so: one
    curve per band letter, not one per (survey, band). The fit already pools
    them — splitting the *output* back out was drawing the same posterior
    twice at two levels, which is a reference step the alignment exists to
    remove, put back on screen as two curves. It also doubled the legend and
    left the colour panel picking between duplicate band names.

    Each curve is therefore emitted in exactly one survey's frame, named in
    `align_survey`, and `_assemble_gp_series_aligned` chooses that frame as
    the **primary survey wherever it has the band** — because the client gives
    a merged curve the offset of a (survey, band) pair (trap #5), and the pair
    it can always resolve is the primary's. A band the primary does not have
    (LSST u/z/y under a ZTF primary) is in its own survey's frame, which is
    also the only offset that exists for it.
    """
    # The alignment now fits a GP per (survey, band) to measure the step, so
    # the assembly is itself CPU-bound and belongs on the CPU pool — not on
    # the event loop, and not on `to_thread`'s shared default (trap #19).
    groups, offsets, frames, methods = await executors.run_cpu(
        _assemble_gp_series_aligned, sources,
        primary=primary, fold_period=fold_period, kernel=kernel,
    )
    if not groups:
        return gp_service._unavailable(
            "No difference photometry available for a folded fit.", kernel
        )
    fit = await executors.run_cpu(
        gp_service.fit_multiband_gp, groups,
        fold_period=fold_period, per_band_scale=False, kernel=kernel,
    )
    if not fit.get("available") or not fit.get("grid"):
        return fit

    # One curve per band, each already sitting on its frame survey's level —
    # the frame had shift 0, so there is nothing to add back. Naming the frame
    # is what lets the client pick the right offset for the curve.
    for g in fit["grid"]:
        g["align_survey"] = frames.get(g["band"], primary)
        g["align_offsets"] = offsets.get(g["band"], {})
    fit["aligned"] = True
    fit["align_by_survey"] = offsets
    fit["align_method"] = methods
    fit["surveys"] = sorted({n for o in offsets.values() for n in o})
    return fit


#: Grid phases that must be covered by BOTH surveys before their GP curves
#: are differenced. Of 300, so this is 3% of the cycle — enough that the
#: weighted median is a statistic rather than one grid point's noise, and
#: small enough that a brief shared window still counts.
_ALIGN_MIN_SUPPORT = 10


#: A grid phase counts as constrained by a survey when its posterior standard
#: deviation has fallen to this fraction of the band's PRIOR one — i.e. the
#: data have removed 1 - 0.2² = 96% of the prior variance there. Scale-free,
#: and it needs no notion of distance: a phase far from every point reverts
#: to the prior by construction, whatever shape the cadence has.
#:
#: 0.2 is where the three cases separate cleanly. Measured on the synthetic
#: pair in `tests/test_lightcurve.py`, counting supported phases out of 300:
#:
#:     fraction        disjoint arcs   straddling cadences   full coverage
#:     0.5                        11                   100             300
#:     0.2                         0                    46             300
#:
#: At 0.5 — "half the prior", which sounds conservative — two arcs on
#: opposite sides of the cycle still scrape a dozen phases, because a fitted
#: ℓ_t at its 0.3-cycle cap reaches across the gap from both sides and meets
#: itself in the middle. Those phases are extrapolation on both curves at
#: once, which is exactly what must not be allowed to measure a level. That
#: reach is also why a phase WINDOW sized by ℓ_t cannot do this job at all:
#: two arcs on a circle are never more than half a cycle apart, so any ℓ_t
#: near the cap always finds "overlap" at the midpoint of the gap.
_ALIGN_SUPPORT_PRIOR_FRACTION = 0.2


def _weighted_median(values: "np.ndarray", weights: "np.ndarray") -> float:
    """The value where the sorted cumulative weight first reaches half."""
    order = np.argsort(values)
    v, w = values[order], weights[order]
    cum = np.cumsum(w)
    return float(v[int(np.searchsorted(cum, 0.5 * cum[-1]))])


def _fit_one(cell: dict[str, Any], band: str, survey: str, *,
             fold_period: float, kernel: str) -> dict[str, Any] | None:
    """A single-band folded GP over one (survey, band) series, used only to
    measure the reference step against another survey's curve."""
    fit = gp_service.fit_multiband_gp(
        [{
            "survey": survey, "surveys": [survey], "band": band,
            "lambda_eff": cell["lam"], "mjd": cell["mjd"],
            "flux": cell["flux"], "eflux": cell["eflux"],
        }],
        fold_period=fold_period, per_band_scale=False, kernel=kernel,
    )
    if not fit.get("available") or not fit.get("grid"):
        return None
    g = fit["grid"][0]
    lt = (fit.get("hyperparams") or {}).get("l_t_days")
    try:
        lt = float(lt)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(lt) or lt <= 0:
        return None
    prior = g.get("flux_prior_std")
    try:
        prior = float(prior)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(prior) or prior <= 0:
        return None
    return {
        "phase": np.asarray(g["mjd"], dtype=float),
        "mean": np.asarray(g["flux_mean"], dtype=float),
        "std": np.asarray(g["flux_std"], dtype=float),
        # What the posterior spread would be with no data at all — the yardstick
        # for whether a phase is constrained. See gp.py.
        "prior_std": prior,
        "l_t": lt,
    }


def _shift_from_curves(ref: dict[str, Any], other: dict[str, Any]) -> float | None:
    """The reference step between two per-survey GP curves of one band:
    the inverse-variance-weighted median of `other - ref`, over the phases
    both surveys actually constrain. `None` when they constrain too few.
    """
    if len(ref["phase"]) != len(other["phase"]):
        return None                       # not the same grid; refuse to guess
    # Constrained by data = the posterior has pulled well clear of the prior.
    # Required of BOTH surveys: differencing a curve against another survey's
    # prior would read that prior's zero as a reference step.
    support = np.ones(len(ref["phase"]), dtype=bool)
    for f in (ref, other):
        support &= f["std"] <= _ALIGN_SUPPORT_PRIOR_FRACTION * f["prior_std"]
    if int(support.sum()) < _ALIGN_MIN_SUPPORT:
        return None
    d = other["mean"][support] - ref["mean"][support]
    var = other["std"][support] ** 2 + ref["std"][support] ** 2
    # A zero variance would be a posterior with no spread at all; floor it
    # rather than divide by it, and fall back to a flat weighting if the whole
    # supported stretch comes back that way.
    w = np.where(var > 0, 1.0 / np.where(var > 0, var, 1.0), 0.0)
    if not np.isfinite(w).any() or w.sum() <= 0:
        w = np.ones_like(d)
    ok = np.isfinite(d) & np.isfinite(w)
    if int(ok.sum()) < _ALIGN_MIN_SUPPORT:
        return None
    shift = _weighted_median(d[ok], w[ok])
    return shift if np.isfinite(shift) else None


def _assemble_gp_series_aligned(
    sources: list[tuple[str, dict[str, Any]]], *, primary: str,
    fold_period: float, kernel: str,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, float]],
           dict[str, str], dict[str, dict[str, str]]]:
    """`_assemble_gp_series` for difference flux, with each survey's reference
    level removed before the pooling.

    Returns the pooled groups, `{band: {survey: shift}}` — the amount
    SUBTRACTED from each survey's points — `{band: frame survey}`, the survey
    whose level each pooled band ended up on (its own shift is 0 by
    construction, and the fitted curve comes back on that level), and
    `{band: {survey: "gp" | "median"}}`, how each shift was measured.

    The frame is the **primary survey** for every band it has, and the band's
    own survey otherwise. The alignment is a difference of medians either way,
    so the frame does not change how well the surveys are brought together —
    it only decides which level survives, and that has to be a level the
    client can look an offset up for (see `_fit_cross_survey_aligned`). Where
    the primary has no such band there is exactly one candidate anyway.
    """
    # (band, survey) -> rows, plus the per-survey central wavelength.
    cells: dict[tuple[str, str], dict[str, Any]] = {}
    for survey, bundle in sources:
        for key in ("bands", "forced_phot_bands"):
            for name, lam, mjd, flux, eflux in _iter_band_points(
                bundle, survey, key, "flux", "e_flux"
            ):
                c = cells.get((name, survey))
                if c is None:
                    c = cells[(name, survey)] = {
                        "lam": lam, "mjd": [], "flux": [], "eflux": [],
                    }
                c["mjd"].append(mjd)
                c["flux"].append(flux)
                c["eflux"].append(eflux)

    bands: dict[str, list[str]] = {}
    for name, survey in cells:
        bands.setdefault(name, []).append(survey)

    groups: list[dict[str, Any]] = []
    offsets: dict[str, dict[str, float]] = {}
    frames: dict[str, str] = {}
    methods: dict[str, dict[str, str]] = {}
    for name, surveys in bands.items():
        # Prefer the primary survey's frame; fall back to the best-sampled
        # one, whose phase coverage makes its median the most trustworthy
        # level available when the primary does not have this band at all.
        ref = (
            primary if primary in surveys
            else max(surveys, key=lambda sv: len(cells[(name, sv)]["flux"]))
        )
        ref_level = float(median(cells[(name, ref)]["flux"]))
        frames[name] = ref
        g = {"band": name, "mjd": [], "flux": [], "eflux": []}
        wl: dict[str, float] = {}
        offsets[name] = {}
        methods[name] = {}
        # One single-band fit per survey, so the step can be read off the
        # curves at matching phases rather than off two differently-sampled
        # medians. Only worth it where there is a second survey to compare to.
        curves: dict[str, dict[str, Any] | None] = {}
        if len(surveys) > 1:
            for survey in surveys:
                try:
                    curves[survey] = _fit_one(
                        cells[(name, survey)], name, survey,
                        fold_period=fold_period, kernel=kernel,
                    )
                except Exception as e:  # pragma: no cover - solver tolerance
                    log.warning("gp align: %s %s fit failed: %s", survey, name, e)
                    curves[survey] = None
        for survey in surveys:
            c = cells[(name, survey)]
            shift: float | None = 0.0 if survey == ref else None
            method = "ref" if survey == ref else "median"
            if shift is None and curves.get(ref) and curves.get(survey):
                shift = _shift_from_curves(curves[ref], curves[survey])
                if shift is not None:
                    method = "gp"
            if shift is None:
                # No shared phase coverage (or a fit that would not converge):
                # the curves cannot measure the step, so fall back to the
                # difference of medians and say so.
                shift = float(median(c["flux"])) - ref_level
            offsets[name][survey] = shift
            methods[name][survey] = method
            wl[survey] = c["lam"]
            g["mjd"].extend(c["mjd"])
            g["flux"].extend(v - shift for v in c["flux"])
            g["eflux"].extend(c["eflux"])
        g["surveys"] = sorted(wl)
        g["lambda_eff"] = sum(wl.values()) / len(wl)
        groups.append(g)
    return groups, offsets, frames, methods


# --------------------------------------------------------------------------
# Period search (services/periodogram.py)
# --------------------------------------------------------------------------

def parse_channels(spec: str | None) -> set[tuple[str, str]] | None:
    """Parse the client's visible-channel list, `"lsst:g,lsst:r,ztf:g"`.

    `None` (absent or empty) means "every channel", which is what a client
    that cannot enumerate the legend should get.

    The returned set is built **only from pairs that exist in SURVEY_CONFIG** —
    unknown tokens are dropped, not echoed. That matters beyond tidiness: the
    canonical form derived from this set is what the route sends back to the
    browser inside an inline `<script>`, and `tojson_compact` is a bare
    `json.dumps`, which does not escape `</script>`. Whitelisting here is what
    stops a crafted query parameter from becoming markup. See
    `canonical_channels`.
    """
    if not spec or not spec.strip():
        return None
    out: set[tuple[str, str]] = set()
    for token in spec.split(",")[:_MAX_CHANNEL_TOKENS]:
        token = token.strip().lower()
        if ":" not in token:
            continue
        survey, _, band = token.partition(":")
        try:
            cfg = SC(survey)
        except ValueError:
            continue
        if band in cfg.band_codes:
            out.add((survey, band))
    return out or None


def canonical_channels(allowed: set[tuple[str, str]] | None) -> str:
    """Render a parsed channel set back to its canonical string.

    Sorted and deduped so it is a stable cache key on both sides, and built
    from SURVEY_CONFIG entries rather than from user input so it is safe to
    embed in the fragment (see `parse_channels`).
    """
    if not allowed:
        return ""
    return ",".join(f"{s}:{b}" for s, b in sorted(allowed))


#: Bound on the client's channel list. Nine channels exist today; anything far
#: past that is a malformed or hostile query string, not a light curve.
_MAX_CHANNEL_TOKENS = 64


def _assemble_period_channels(
    sources: list[tuple[str, dict[str, Any]]],
    *,
    mode: str,
    include_fp: bool,
    allowed: set[tuple[str, str]] | None,
) -> list[dict[str, Any]]:
    """Build one fastperiod channel per (survey, band).

    **Not pooled by band letter**, unlike `_assemble_gp_series`: the GP's
    kernel axis is wavelength, so merging ZTF g into LSST g is the point
    there, whereas fastperiod gives each channel its own constant and
    amplitude and the two telescopes are better off apart. See
    `SurveyConfig.band_codes`.

    Detections and forced photometry for one band land in the **same** channel
    — one band code, one fitted constant — rather than two, which is what
    fastperiod's per-band model expects. Forced photometry rides along only
    when `include_fp`; flagged FP points never do, because every row here
    comes through `_iter_points`.

    `allowed` is the client's visible-channel whitelist (`None` = everything).
    Each returned channel also carries the counts the panel's status line
    needs, including how many flagged points were skipped — a silent drop is
    how a user ends up puzzled that their point count doesn't add up.
    """
    chans: dict[tuple[str, str], dict[str, Any]] = {}

    for survey, bundle in sources:
        if not isinstance(bundle, dict):
            continue
        eps = periodogram_service.error_floor_eps(survey) if mode == "diff_flux" else None
        codes = SC(survey).band_codes
        keys = ["bands"] + (["forced_phot_bands"] if include_fp else [])
        for key in keys:
            is_fp = key == "forced_phot_bands"

            def channel(name: str) -> dict[str, Any] | None:
                if (code := codes.get(name)) is None:
                    return None
                if allowed is not None and (survey, name) not in allowed:
                    return None
                c = chans.get((survey, name))
                if c is None:
                    c = chans[(survey, name)] = {
                        "survey": survey, "band": name, "code": code,
                        "mjd": [], "value": [], "error": [],
                        "n_det": 0, "n_fp": 0, "n_fp_flagged_skipped": 0,
                        "n_unusable": 0,
                    }
                return c

            # The flagged-point skip happens inside _iter_points and nowhere
            # else; `skipped` is how we learn what it dropped, so the counter
            # cannot drift away from the filter it reports on.
            skipped: dict[str, int] = {}
            for name, p in _iter_points(bundle, key, skipped=skipped):
                c = channel(name)
                if c is None:
                    continue
                ve = periodogram_service.value_and_error(p, mode, eps=eps)
                if ve is None:
                    # Most often a science-flux mode on a survey or epoch that
                    # has none — worth reporting, not worth failing.
                    c["n_unusable"] += 1
                    continue
                value, error = ve
                c["mjd"].append(float(p["mjd"]))
                c["value"].append(value)
                c["error"].append(error)
                c["n_fp" if is_fp else "n_det"] += 1
            for name, n in skipped.items():
                if (c := channel(name)) is not None:
                    c["n_fp_flagged_skipped"] += n

    return [chans[k] for k in sorted(chans)]


async def get_periodogram_bundle(
    *,
    survey: str,
    oid: str,
    mode: str = periodogram_service.DEFAULT_MODE,
    pmin: float | None = None,
    pmax: float | None = None,
    include_fp: bool = False,
    channels: str | None = None,
    oversample: int | None = None,
) -> dict[str, Any]:
    """Run one period search for an object and shape it for the panel.

    Reuses the already-memoized `get_lc_fp_bundle` / `get_lc_xsurvey_bundle`,
    so the expensive part — the upstream download — is shared with the detail
    view that has usually just fetched it. The scan itself is ~40 ms and is
    not cached server-side: keying a result on mode × range × channel set
    would be an unbounded key space against `lc_cache`'s 32-entry *memory*
    cap, evicting the light-curve bundles that actually matter. The browser
    caches per variant instead.

    `oversample` is accepted and echoed but **not used**: fastperiod chooses
    its own scan grid, and `find_period`'s periodogram is returned "exactly as
    scanned" so that the candidates and the curve come from one pass. Asking
    `fastperiod.periodogram()` for a finer curve would draw something the
    ranking never saw. The parameter survives only so the fallback engine's
    cache key and the server's are the same shape.
    """
    pmin, pmax = periodogram_service.clamp_period_range(pmin, pmax)
    if mode not in periodogram_service.MODES:
        mode = periodogram_service.DEFAULT_MODE
    allowed = parse_channels(channels)

    echo = {
        "oid": oid, "survey": survey, "mode": mode,
        "pmin": pmin, "pmax": pmax,
        "include_fp": bool(include_fp),
        # The canonical, whitelisted form — never the raw query value.
        "channels": canonical_channels(allowed),
        "oversample": int(oversample or 0),
    }

    if not periodogram_service.available():
        return periodogram_service.unavailable(
            periodogram_service.unavailable_reason(), **echo
        )

    primary = await get_lc_fp_bundle(survey=survey, oid=oid)
    if primary is None:
        primary = await get_lightcurve(survey=survey, oid=oid)
    sources: list[tuple[str, dict[str, Any]]] = [(survey, primary)]

    try:
        xbundle = await get_lc_xsurvey_bundle(survey=survey, oid=oid)
    except Exception as e:  # pragma: no cover - network/lookup tolerance
        log.warning("periodogram: xsurvey lookup failed (%s/%s): %s", survey, oid, e)
        xbundle = None
    if isinstance(xbundle, dict) and xbundle.get("survey"):
        sources.append((xbundle["survey"], xbundle))

    chans = _assemble_period_channels(
        sources, mode=mode, include_fp=bool(include_fp), allowed=allowed
    )

    result = await executors.run_cpu(
        periodogram_service.find_period, chans, pmin=pmin, pmax=pmax,
    )
    # Echo the REQUEST, never the outcome: the client attributes a response by
    # comparing these against the state it asked from. `include_fp` stays true
    # even if every forced-photometry point turned out to be flagged, or the
    # browser waits forever for a reply it has already received.
    result.update(echo)
    # Per-channel counts the status line reports (how many points, and how
    # many flagged ones were dropped). Separate from `channels_used`, which
    # only knows about what reached the solver.
    result["channel_stats"] = [
        {k: c[k] for k in
         ("survey", "band", "n_det", "n_fp", "n_fp_flagged_skipped", "n_unusable")}
        for c in chans
    ]
    return result
