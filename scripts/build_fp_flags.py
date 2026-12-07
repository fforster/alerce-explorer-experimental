#!/usr/bin/env python3
"""Build the explorer's forced-photometry flag artifact from the lsst-real list.

Runs on a workstation that has the source file, NOT on the server. The output
is a ~2 MB file you scp to the instance; see DEPLOY.md.

Why this exists
---------------
The source list (`alerce_lsst_forced_flags.parquet`, 64 MB, 17.5 M rows) marks
every ALeRCE LSST forced point failing one of six quality criteria, tagged with
the FIRST criterion it fails. Steps 1-3 are exactly reproducible from fields the
ALeRCE API already returns, so the explorer recomputes those and this artifact
carries only steps 4-6 — the ones needing astrometric solutions the API does not
expose. That is 1.5 M ids instead of 17.5 M: ~2 MB instead of 64 MB, and ~13 MB
resident instead of ~140 MB on a 908 MB box.

Shipping the astrometric *inputs* instead was considered and rejected: the
solutions are 30.5 MB for 700 k visit-detectors, plus amp health, plus CCD
geometry, plus a reimplementation of the pixel mapping — 15x the space to
recompute an answer that is already known.

The step 1-3 constants travel in this file's header rather than being copied
into the explorer's source. Refreshing the artifact therefore refreshes the
criteria, which is the only real defence against the explorer's recomputation
drifting from `flag_all_forced.py`.

Format (gzip stream; numpy + stdlib only, deliberately NOT parquet — pyarrow is
not a dependency of the app and a ~100 MB wheel to read 2 MB would be absurd):

    b"FPFLAG\\x01"       8 bytes magic + version
    uint32               header length, little-endian
    header               JSON: constants, provenance, row count
    int64 x n            measurement ids, sorted, DELTA encoded (first absolute)
    uint8 x n            step code per id

Usage
-----
    python3 scripts/build_fp_flags.py \\
        --source ~/data/lsst_real_astrometry/flags_20261202/alerce_lsst_forced_flags.parquet \\
        --summary ~/data/lsst_real_astrometry/flags_20261202/summary.json \\
        --out data/fp_flags.bin.gz
"""

from __future__ import annotations

import argparse
import gzip
import json
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

MAGIC = b"FPFLAG\x01"

#: Steps the explorer recomputes itself; everything else must be shipped.
RECOMPUTED_STEPS = (1, 2, 3)

#: Deep-drilling-field centres. An object within DDF_RADIUS_DEG of one of these
#: uses the DDF error-cut statistics, else WFD. From the lsst-real packing
#: script; they are survey geometry, not tunables.
DDF_CENTRES = {
    "ELAIS-S1": [9.45, -44.0],
    "XMM-LSS": [35.708, -4.75],
    "ECDFS": [53.125, -28.1],
    "COSMOS": [150.1, 2.182],
    "EDFS_a": [58.9, -49.315],
    "EDFS_b": [63.6, -47.6],
}
DDF_RADIUS_DEG = 2.0

#: Rubin band index -> letter, as the ALeRCE forced-photometry endpoint reports
#: it in `band_map`. Lower-cased here because summary.json spells the reddest
#: band "Y" while the API says "y".
BAND_MAP = {"1": "g", "2": "r", "3": "i", "4": "z", "5": "y", "6": "u"}


def _error_cut_constants(summary: dict) -> dict:
    """Reshape summary.json's "DDF u" keys into {field: {band: {...}}}.

    Band letters are lower-cased so the explorer can index them with what the
    API returns. Note WFD legitimately has no u or y entry — a point in a band
    with no threshold simply cannot fail step 3, which is how the source
    pipeline behaves too.
    """
    out: dict[str, dict[str, dict[str, float]]] = {}
    for key, stats in summary["error_cut_band_statistics_nJy"].items():
        field, band = key.split()
        out.setdefault(field, {})[band.lower()] = {
            "sigma_fp": float(stats["sigma_fp"]),
            "median_plus_3mad": float(stats["median_plus_3mad"]),
        }
    return out


def build(source: Path, summary_path: Path, out: Path, *, max_offset: float) -> None:
    import pyarrow.parquet as pq  # build-time only; not an app dependency

    summary = json.loads(summary_path.read_text())

    table = pq.read_table(source, columns=["measurement_id", "step"])
    ids = np.asarray(table.column("measurement_id"), dtype=np.int64)
    steps = np.asarray(table.column("step"), dtype=np.uint8)
    total = ids.size

    keep = ~np.isin(steps, RECOMPUTED_STEPS)
    ids, steps = ids[keep], steps[keep]

    # Sorted ids are what makes the delta encoding small AND let the explorer
    # use np.searchsorted; both depend on this, so do not trust the source.
    order = np.argsort(ids, kind="stable")
    ids, steps = ids[order], steps[order]
    if np.any(np.diff(ids) <= 0):
        raise SystemExit("measurement_id is not unique — the lookup assumes it is")

    header = {
        "version": 1,
        "built": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": source.name,
        "source_mtime": datetime.fromtimestamp(
            source.stat().st_mtime, timezone.utc
        ).isoformat(timespec="seconds"),
        "n": int(ids.size),
        "source_rows": int(total),
        "shipped_steps": sorted({int(s) for s in np.unique(steps)}),
        "recomputed_steps": list(RECOMPUTED_STEPS),
        "step_labels": {str(k): v for k, v in summary["steps"].items()},
        # Everything below is what the explorer needs to recompute steps 1-3.
        # It lives here, not in the app's source, so the two cannot drift.
        "max_offset_arcsec": max_offset,
        "ddf_centres": DDF_CENTRES,
        "ddf_radius_deg": DDF_RADIUS_DEG,
        "band_map": BAND_MAP,
        "error_cut": _error_cut_constants(summary),
    }

    deltas = ids.copy()
    deltas[1:] = np.diff(ids)
    blob = json.dumps(header, separators=(",", ":")).encode()

    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wb", compresslevel=9) as fh:
        fh.write(MAGIC)
        fh.write(struct.pack("<I", len(blob)))
        fh.write(blob)
        fh.write(deltas.tobytes())
        fh.write(steps.tobytes())

    size = out.stat().st_size
    print(f"source      {total:>12,} flagged points   {source.stat().st_size / 1e6:7.1f} MB")
    print(f"shipped     {ids.size:>12,} (steps {header['shipped_steps']})   {size / 1e6:7.2f} MB")
    print(f"recomputed  {total - ids.size:>12,} (steps {list(RECOMPUTED_STEPS)})")
    print(f"resident    {(ids.nbytes + steps.nbytes) / 1e6:>12.1f} MB once loaded")
    print(f"-> {out}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--source", type=Path, required=True, help="alerce_lsst_forced_flags.parquet")
    p.add_argument("--summary", type=Path, help="summary.json (default: beside --source)")
    p.add_argument("--out", type=Path, default=Path("data/fp_flags.bin.gz"))
    p.add_argument(
        "--max-offset",
        type=float,
        default=0.2,
        help="step-2 threshold in arcsec; must match the --max-offset the source was built with",
    )
    args = p.parse_args(argv)
    summary = args.summary or args.source.parent / "summary.json"
    if not args.source.exists():
        print(f"no such source: {args.source}", file=sys.stderr)
        return 1
    if not summary.exists():
        print(f"no such summary: {summary}", file=sys.stderr)
        return 1
    build(args.source, summary, args.out, max_offset=args.max_offset)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
