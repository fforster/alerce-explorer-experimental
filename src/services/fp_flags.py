"""Quality flags for forced photometry.

Many LSST forced-photometry points are unreliable. The `lsst-real` project
publishes the authoritative list: every ALeRCE LSST forced point failing one of
six criteria, tagged with the FIRST one it fails (so the codes are mutually
exclusive, and a step 4-6 point is guaranteed to have passed 1-3).

    1  flux exactly 0 — a placeholder, not a measurement
    2  forced position > 0.2" from the object's mean position
    3  error above the band median+3MAD AND above sqrt(sigma_fp * |flux|)
    4  forced centre within 10 px of the CCD edge
    5  forced centre in a dead or intermittently dead amplifier
    6  no astrometric solution for the visit-detector (u band exempt)

**Steps 1-3 are recomputed here; only 4-6 are shipped.** Steps 1-3 need nothing
the ALeRCE API doesn't already return — `psfFlux`, the per-point `ra`/`dec`
against the object's `meanra`/`meandec`, and `psfFluxErr` against ten published
per-band constants. Steps 4-6 need a pixel position from a per-(visit, detector)
astrometric fit the API does not expose, so those ids must travel with the app.

The split is what makes this fit: 1.5 M ids instead of 17.5 M, ~2 MB on disk and
~13.6 MB resident instead of ~140 MB, on a box with 908 MB of RAM. Shipping the
astrometric *inputs* instead would be 30.5 MB plus amp health plus CCD geometry
plus a reimplementation of the pixel mapping — 15x the space to recompute an
answer already known. Verified exact on real data: for oid 314003014107006318,
recomputed steps 1-3 reproduced all 74 of the file's 1-3 rows with no false
positives and none missed.

Two consequences worth knowing:

* Recomputed steps stay **current** — step 2 follows today's mean position,
  where the shipped file froze it at the build date. That is usually what you
  want from a live explorer, but it does mean the explorer can disagree with the
  published list as positions move.
* Shipped steps only cover points that existed when the artifact was built. A
  forced point added since gets steps 1-3 but not 4-6 until the file is
  refreshed. Refreshing is a file copy, not a redeploy — see DEPLOY.md.

The **step 1-3 constants are read from the artifact's header, never hard-coded
here**, so refreshing the file refreshes the criteria and the explorer cannot
quietly drift from `flag_all_forced.py`.

Everything degrades to "nothing flagged": a missing, stale or malformed artifact
must never take down the light-curve panel. `ANALYTICS_ENABLED`-style opt-in is
deliberately not used — the artifact's presence is the switch.

The index
---------
The shipped ids are stored **sorted and delta-encoded**, and looked up with one
vectorised `np.searchsorted` per light curve: O(log n) per point, no per-point
Python. Sortedness is *verified at load*, not trusted — `searchsorted` on an
unsorted array returns a wrong position rather than raising, so a malformed
artifact would silently mis-flag points.

Measured on the real 1,505,758-id artifact, 800 probes (a large light curve):

    cold load (gzip + cumsum + verify)       50 ms   once per file version
    warm call (mtime stat only)              47 us
    searchsorted, probes unsorted           219 us
    searchsorted, probes pre-sorted         145 us   <- what this module does
    steps 1-3 recomputation (Python)        407 us
    whole flag_steps() call                 1.3 ms

A bucketed two-level index (O(1) bucket, then a narrow search) was built and
measured at **1597 us — 7x slower** — because numpy cannot vectorise a search
over per-element ranges, so it degenerates into a Python loop. Sorted array +
one vectorised call is the right structure here; the lookup is memory-bound on
a 12 MB array, which is why pre-sorting the probes (locality) beats a cleverer
index (fewer comparisons).
"""

from __future__ import annotations

import gzip
import json
import logging
import math
import os
import struct
import threading
from typing import Any, Iterable

import numpy as np

from .survey_config import SC

log = logging.getLogger(__name__)

MAGIC = b"FPFLAG\x01"

#: Where the artifact lives. Mounted into the container, not baked into the
#: image, so it can be refreshed without a rebuild.
ENV_PATH = "FP_FLAGS_PATH"

#: Shown in the tooltip. Overridden by the artifact's own labels when present.
FLAG_LABELS: dict[int, str] = {
    1: "flux exactly zero (placeholder, not a measurement)",
    2: "position more than 0.2\" from the object's mean position",
    3: "flux error above the band's error cut",
    4: "within 10 pixels of the CCD edge",
    5: "on a dead or intermittently dead amplifier",
    6: "no astrometric solution for this visit/detector",
}

_ARCSEC_PER_DEG = 3600.0


class _Artifact:
    """Parsed artifact: sorted ids + step codes + the recomputation constants."""

    __slots__ = ("ids", "steps", "header", "mtime", "path")

    def __init__(self, ids, steps, header, mtime, path):
        self.ids = ids
        self.steps = steps
        self.header = header
        self.mtime = mtime
        self.path = path


_lock = threading.Lock()
_cached: _Artifact | None = None
_cached_key: tuple[str, float] | None = None
_warned: set[str] = set()


def _warn_once(key: str, msg: str, *args: Any) -> None:
    if key not in _warned:
        _warned.add(key)
        log.warning(msg, *args)


def _parse(raw: bytes, path: str, mtime: float) -> _Artifact:
    if raw[: len(MAGIC)] != MAGIC:
        raise ValueError("bad magic — not an fp_flags artifact")
    pos = len(MAGIC)
    (hlen,) = struct.unpack_from("<I", raw, pos)
    pos += 4
    header = json.loads(raw[pos : pos + hlen])
    pos += hlen
    n = int(header["n"])

    deltas = np.frombuffer(raw, dtype=np.int64, count=n, offset=pos)
    pos += n * 8
    steps = np.frombuffer(raw, dtype=np.uint8, count=n, offset=pos)
    if steps.size != n:
        raise ValueError(f"truncated artifact: {steps.size} steps for {n} ids")

    # STRICTLY INCREASING is the index invariant, and it is checked here rather
    # than trusted. np.searchsorted on an unsorted array does not raise — it
    # returns a wrong position, so a malformed artifact would silently
    # mis-flag points instead of failing. Checking the deltas is the same test
    # as checking the ids, one pass, ~1 ms for 1.5 M rows.
    if n and (deltas[0] < 0 or (n > 1 and not np.all(deltas[1:] > 0))):
        raise ValueError("ids are not strictly increasing — the index would be wrong")

    # Deltas are gaps between sorted ids; cumsum rebuilds the absolute values.
    ids = np.cumsum(deltas)
    return _Artifact(ids, steps, header, mtime, path)


def _load() -> _Artifact | None:
    """Return the artifact, re-reading it when the file changes on disk.

    Lazy on purpose — never at import. The test tiers run with no artifact at
    all, and the e2e tier monkey-patches transports at import time (trap #16).
    """
    global _cached, _cached_key

    path = os.getenv(ENV_PATH, "").strip()
    if not path:
        return None
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        _warn_once(f"missing:{path}", "fp_flags: no artifact at %s — nothing flagged", path)
        return None

    key = (path, mtime)
    if _cached is not None and _cached_key == key:
        return _cached

    with _lock:
        if _cached is not None and _cached_key == key:
            return _cached
        try:
            with gzip.open(path, "rb") as fh:
                art = _parse(fh.read(), path, mtime)
        except Exception as exc:
            _warn_once(f"bad:{path}", "fp_flags: cannot read %s (%s) — nothing flagged", path, exc)
            _cached, _cached_key = None, key
            return None
        _cached, _cached_key = art, key
        log.info(
            "fp_flags: loaded %s ids (steps %s) from %s, %.1f MB resident",
            f"{art.ids.size:,}",
            art.header.get("shipped_steps"),
            path,
            (art.ids.nbytes + art.steps.nbytes) / 1e6,
        )
        return art


def labels() -> dict[int, str]:
    """Step -> human reason, preferring the artifact's own wording."""
    art = _load()
    out = dict(FLAG_LABELS)
    if art:
        for k, v in (art.header.get("step_labels") or {}).items():
            try:
                out[int(k)] = v
            except (TypeError, ValueError):
                continue
    return out


def _sep_arcsec(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    """Small-angle separation. Adequate here: the cut is 0.2"."""
    dra = (ra1 - ra2) * math.cos(math.radians(0.5 * (dec1 + dec2)))
    return math.hypot(dra, dec1 - dec2) * _ARCSEC_PER_DEG


def _field_for(header: dict, ra: float | None, dec: float | None) -> str:
    """DDF if the object sits inside a deep-drilling field, else WFD.

    The error-cut statistics differ between the two, and WFD has no u or y
    entry at all — a band with no threshold simply cannot fail step 3, which
    matches the source pipeline.
    """
    if ra is None or dec is None:
        return "WFD"
    radius = float(header.get("ddf_radius_deg", 2.0)) * _ARCSEC_PER_DEG
    for cra, cdec in (header.get("ddf_centres") or {}).values():
        if _sep_arcsec(ra, dec, float(cra), float(cdec)) < radius:
            return "DDF"
    return "WFD"


def _recomputed_step(
    point: dict[str, Any],
    *,
    header: dict,
    meanra: float | None,
    meandec: float | None,
    field: str,
) -> int | None:
    """Steps 1-3 for one normalized forced-photometry record, or None.

    Order matters: the source records the FIRST criterion a point fails, so the
    codes stay comparable only if we test them in the same order.
    """
    flux = point.get("psf_flux")

    # Step 1 — an exact zero is a placeholder the pipeline wrote, not a
    # measurement that happened to come out at zero.
    if flux == 0:
        return 1

    # Step 2 — the forced position wandered off the object.
    if meanra is not None and meandec is not None:
        ra, dec = point.get("ra"), point.get("dec")
        if ra is not None and dec is not None:
            limit = float(header.get("max_offset_arcsec", 0.2))
            if _sep_arcsec(float(ra), float(dec), meanra, meandec) > limit:
                return 2

    # Step 3 — the error is both an outlier for the band and above the shot
    # noise implied by the flux. Both conditions, not either.
    err = point.get("e_psf_flux")
    band = (point.get("band") or "").lower()
    stats = ((header.get("error_cut") or {}).get(field) or {}).get(band)
    if stats and err is not None and flux is not None:
        if err > stats["median_plus_3mad"] and err > math.sqrt(
            stats["sigma_fp"] * abs(float(flux))
        ):
            return 3

    return None


def flag_steps(
    points: Iterable[dict[str, Any]],
    *,
    survey: str,
    meanra: float | None = None,
    meandec: float | None = None,
) -> dict[str, int]:
    """Map identifier -> failing step for the forced-photometry points given.

    `points` are normalized records (see `services/normalize.py`), so the
    identifier is already the stringified `measurement_id` — which matters,
    since it exceeds 2^53 and only survives JSON as a string (trap #3).

    Returns {} for a survey with no flag list, for an unreadable artifact, or
    when nothing is flagged. Callers never need to handle an error.
    """
    try:
        if not SC(survey).fp_flags_enabled:
            return {}
    except ValueError:
        return {}

    art = _load()
    if art is None:
        return {}

    header = art.header
    field = _field_for(header, meanra, meandec)
    out: dict[str, int] = {}

    # Shipped steps 4-6: one vectorised binary search over the whole light
    # curve rather than a lookup per point.
    idents: list[str] = []
    numeric: list[int] = []
    for p in points:
        ident = p.get("identifier")
        if ident is None:
            continue
        step = _recomputed_step(
            p, header=header, meanra=meanra, meandec=meandec, field=field
        )
        if step is not None:
            out[str(ident)] = step
            continue  # first failure wins; 4-6 cannot apply to a 1-3 point
        try:
            numeric.append(int(ident))
            idents.append(str(ident))
        except (TypeError, ValueError):
            continue

    # `art.ids.size == 0` is legitimate — an artifact can be built from a list
    # with no shipped steps at all — and indexing an empty array would raise
    # on every light curve, so guard it rather than discover it in production.
    if numeric and art.ids.size:
        probe = np.asarray(numeric, dtype=np.int64)
        # Probes are pre-sorted so the binary searches walk the 12 MB id array
        # in order instead of jumping: measured 219 us -> 145 us including the
        # sort, for 800 probes over 1.5 M ids. The lookup is memory-bound, not
        # compare-bound, so locality is the whole game.
        order = np.argsort(probe, kind="stable")
        probe_sorted = probe[order]
        pos = np.clip(np.searchsorted(art.ids, probe_sorted), 0, art.ids.size - 1)
        hit = art.ids[pos] == probe_sorted
        # Iterate hits only — typically a small fraction, and this is the one
        # part that has to come back into Python.
        for k in np.nonzero(hit)[0]:
            out[idents[order[k]]] = int(art.steps[pos[k]])

    return out


def stats() -> dict[str, Any]:
    """Introspection for tests and a future health endpoint."""
    art = _load()
    if art is None:
        return {"loaded": False, "path": os.getenv(ENV_PATH, "") or None}
    return {
        "loaded": True,
        "path": art.path,
        "n": int(art.ids.size),
        "resident_bytes": int(art.ids.nbytes + art.steps.nbytes),
        "built": art.header.get("built"),
        "source": art.header.get("source"),
        "shipped_steps": art.header.get("shipped_steps"),
    }


def _reset_for_tests() -> None:
    global _cached, _cached_key
    with _lock:
        _cached, _cached_key = None, None
        _warned.clear()
