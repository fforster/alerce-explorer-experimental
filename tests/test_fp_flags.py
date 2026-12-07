"""Forced-photometry quality flags — see src/services/fp_flags.py.

Two kinds of test here:

* offline unit tests over a tiny artifact built in a tmp_path, which is what
  CI runs; and
* one *integration* test that re-derives steps 1-3 against the real lsst-real
  source file and the live API, skipped automatically when either is absent.
  That one is the regression that matters: the explorer reimplements three of
  the project's criteria, and this is what catches them drifting apart.
"""
from __future__ import annotations

import gzip
import json
import os
import struct
from pathlib import Path

import numpy as np
import pytest

from src.services import fp_flags

SOURCE = Path(
    "/home/fforster/data/lsst_real_astrometry/flags_20261202/"
    "alerce_lsst_forced_flags.parquet"
)
SUMMARY = SOURCE.parent / "summary.json"

CONSTANTS = {
    "max_offset_arcsec": 0.2,
    "ddf_radius_deg": 2.0,
    "ddf_centres": {"COSMOS": [150.1, 2.182], "ECDFS": [53.125, -28.1]},
    "band_map": {"1": "g", "2": "r"},
    "error_cut": {
        "DDF": {"r": {"sigma_fp": 256.63, "median_plus_3mad": 569.44}},
        "WFD": {"r": {"sigma_fp": 274.73, "median_plus_3mad": 580.65}},
    },
    "step_labels": {"4": "near the CCD edge"},
}


def _write_artifact(path: Path, ids, steps, *, header_extra=None, sort=True):
    ids = np.asarray(ids, dtype=np.int64)
    steps = np.asarray(steps, dtype=np.uint8)
    if sort:
        order = np.argsort(ids, kind="stable")
        ids, steps = ids[order], steps[order]
    header = {"version": 1, "n": int(ids.size), **CONSTANTS, **(header_extra or {})}
    deltas = ids.copy()
    if ids.size > 1:
        deltas[1:] = np.diff(ids)
    blob = json.dumps(header).encode()
    with gzip.open(path, "wb") as fh:
        fh.write(fp_flags.MAGIC)
        fh.write(struct.pack("<I", len(blob)))
        fh.write(blob)
        fh.write(deltas.tobytes())
        fh.write(steps.tobytes())
    return path


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    """Every test starts with no artifact and no cached load."""
    monkeypatch.delenv(fp_flags.ENV_PATH, raising=False)
    fp_flags._reset_for_tests()
    yield
    fp_flags._reset_for_tests()


def _pt(ident, **kw):
    base = {
        "identifier": str(ident),
        "psf_flux": 100.0,
        "e_psf_flux": 10.0,
        "band": "r",
        "ra": 150.1,
        "dec": 2.182,
    }
    base.update(kw)
    return base


# --- degradation: none of these may raise, all return {} --------------------


def test_no_artifact_configured_flags_nothing():
    assert fp_flags.flag_steps([_pt(1)], survey="lsst") == {}
    assert fp_flags.stats()["loaded"] is False


def test_missing_file_flags_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv(fp_flags.ENV_PATH, str(tmp_path / "absent.bin.gz"))
    assert fp_flags.flag_steps([_pt(1)], survey="lsst") == {}


def test_corrupt_file_flags_nothing(monkeypatch, tmp_path):
    bad = tmp_path / "bad.bin.gz"
    bad.write_bytes(b"not gzip at all")
    monkeypatch.setenv(fp_flags.ENV_PATH, str(bad))
    assert fp_flags.flag_steps([_pt(1)], survey="lsst") == {}


def test_wrong_magic_flags_nothing(monkeypatch, tmp_path):
    bad = tmp_path / "bad.bin.gz"
    with gzip.open(bad, "wb") as fh:
        fh.write(b"NOPE\x00\x00\x00\x00" + struct.pack("<I", 2) + b"{}")
    monkeypatch.setenv(fp_flags.ENV_PATH, str(bad))
    assert fp_flags.flag_steps([_pt(1)], survey="lsst") == {}


def test_unsorted_ids_are_rejected_rather_than_mis_flagging(monkeypatch, tmp_path):
    """searchsorted does not raise on an unsorted array, it answers WRONG.

    So the loader verifies the invariant; a file that breaks it must flag
    nothing rather than flag the wrong points.
    """
    path = tmp_path / "unsorted.bin.gz"
    _write_artifact(path, [500, 100, 300], [4, 5, 6], sort=False)
    monkeypatch.setenv(fp_flags.ENV_PATH, str(path))
    assert fp_flags.flag_steps([_pt(100)], survey="lsst") == {}


# --- the index --------------------------------------------------------------


def test_shipped_ids_are_looked_up(monkeypatch, tmp_path):
    path = tmp_path / "a.bin.gz"
    _write_artifact(path, [10, 20, 30, 40], [4, 5, 6, 4])
    monkeypatch.setenv(fp_flags.ENV_PATH, str(path))
    got = fp_flags.flag_steps(
        [_pt(10), _pt(25), _pt(30), _pt(999)], survey="lsst"
    )
    assert got == {"10": 4, "30": 6}


def test_lookup_is_order_independent(monkeypatch, tmp_path):
    """The implementation pre-sorts probes for locality, then maps back; a
    wrong inverse permutation would attach steps to the wrong points."""
    path = tmp_path / "a.bin.gz"
    ids = list(range(1000, 2000, 7))
    steps = [4 + (i % 3) for i in range(len(ids))]
    _write_artifact(path, ids, steps)
    monkeypatch.setenv(fp_flags.ENV_PATH, str(path))
    expected = {str(i): s for i, s in zip(ids, steps)}

    shuffled = list(reversed(ids))
    got = fp_flags.flag_steps([_pt(i) for i in shuffled], survey="lsst")
    assert got == expected


def test_reloads_when_the_file_changes(monkeypatch, tmp_path):
    path = tmp_path / "a.bin.gz"
    _write_artifact(path, [10], [4])
    monkeypatch.setenv(fp_flags.ENV_PATH, str(path))
    assert fp_flags.flag_steps([_pt(10), _pt(11)], survey="lsst") == {"10": 4}

    _write_artifact(path, [11], [5])
    os.utime(path, (0, 0))  # force a different mtime
    assert fp_flags.flag_steps([_pt(10), _pt(11)], survey="lsst") == {"11": 5}


def test_survey_without_a_flag_list_is_a_no_op(monkeypatch, tmp_path):
    path = tmp_path / "a.bin.gz"
    _write_artifact(path, [10], [4])
    monkeypatch.setenv(fp_flags.ENV_PATH, str(path))
    assert fp_flags.flag_steps([_pt(10)], survey="ztf") == {}
    assert fp_flags.flag_steps([_pt(10)], survey="nonsense") == {}


# --- the recomputed steps ---------------------------------------------------


def test_step_1_exact_zero_flux(monkeypatch, tmp_path):
    monkeypatch.setenv(fp_flags.ENV_PATH, str(_write_artifact(tmp_path / "a.bin.gz", [], [])))
    assert fp_flags.flag_steps([_pt(1, psf_flux=0)], survey="lsst") == {"1": 1}
    # a tiny but non-zero flux is a measurement, not a placeholder
    assert fp_flags.flag_steps([_pt(1, psf_flux=1e-9)], survey="lsst") == {}


def test_step_2_position_offset(monkeypatch, tmp_path):
    monkeypatch.setenv(fp_flags.ENV_PATH, str(_write_artifact(tmp_path / "a.bin.gz", [], [])))
    near = _pt(1, ra=150.1, dec=2.182)
    far = _pt(2, ra=150.1 + 0.3 / 3600.0, dec=2.182)
    got = fp_flags.flag_steps([near, far], survey="lsst", meanra=150.1, meandec=2.182)
    assert got == {"2": 2}


def test_step_2_needs_a_mean_position(monkeypatch, tmp_path):
    """A failed object fetch must not silently flag everything."""
    monkeypatch.setenv(fp_flags.ENV_PATH, str(_write_artifact(tmp_path / "a.bin.gz", [], [])))
    far = _pt(2, ra=170.0, dec=2.182)
    assert fp_flags.flag_steps([far], survey="lsst") == {}


def test_step_3_needs_both_conditions(monkeypatch, tmp_path):
    monkeypatch.setenv(fp_flags.ENV_PATH, str(_write_artifact(tmp_path / "a.bin.gz", [], [])))
    kw = {"meanra": 150.1, "meandec": 2.182}  # inside COSMOS -> DDF
    # err above median+3MAD (569.44) but below sqrt(256.63 * 1e6) = 16020
    assert fp_flags.flag_steps([_pt(1, e_psf_flux=600.0, psf_flux=1e6)], survey="lsst", **kw) == {}
    # above both
    assert fp_flags.flag_steps([_pt(1, e_psf_flux=600.0, psf_flux=100.0)], survey="lsst", **kw) == {"1": 3}


def test_step_3_band_without_a_threshold_cannot_fail(monkeypatch, tmp_path):
    """WFD has no u/y statistics; a band with no threshold is not flaggable,
    matching the source pipeline."""
    monkeypatch.setenv(fp_flags.ENV_PATH, str(_write_artifact(tmp_path / "a.bin.gz", [], [])))
    # Keep it ON the mean position, or step 2 fires first and step 3 is
    # never reached — the criteria are ordered.
    pt = _pt(1, band="u", e_psf_flux=1e9, psf_flux=1.0, ra=200.0, dec=-40.0)
    assert fp_flags.flag_steps([pt], survey="lsst", meanra=200.0, meandec=-40.0) == {}


def test_first_failure_wins(monkeypatch, tmp_path):
    """A zero-flux point far from the mean position is step 1, not step 2 —
    the codes are only comparable to the source if the order matches."""
    monkeypatch.setenv(fp_flags.ENV_PATH, str(_write_artifact(tmp_path / "a.bin.gz", [], [])))
    pt = _pt(1, psf_flux=0, ra=160.0, dec=2.182)
    assert fp_flags.flag_steps([pt], survey="lsst", meanra=150.1, meandec=2.182) == {"1": 1}


def test_a_recomputed_point_is_never_looked_up_in_the_shipped_ids(monkeypatch, tmp_path):
    """Steps 4-6 cannot apply to a point that already failed 1-3, because the
    source records only the FIRST failure."""
    path = _write_artifact(tmp_path / "a.bin.gz", [10], [4])
    monkeypatch.setenv(fp_flags.ENV_PATH, str(path))
    got = fp_flags.flag_steps([_pt(10, psf_flux=0)], survey="lsst")
    assert got == {"10": 1}


def test_labels_prefer_the_artifact(monkeypatch, tmp_path):
    monkeypatch.setenv(fp_flags.ENV_PATH, str(_write_artifact(tmp_path / "a.bin.gz", [], [])))
    assert fp_flags.labels()[4] == "near the CCD edge"
    assert 6 in fp_flags.labels()  # falls back to the built-in wording


# --- the regression that matters -------------------------------------------


@pytest.mark.skipif(not SOURCE.exists(), reason="lsst-real source file not present")
def test_recomputed_steps_still_match_the_source_list():
    """Re-derive steps 1-3 for real objects and compare to the published file.

    This is the guard against the explorer's copy of the criteria drifting
    from `flag_all_forced.py`. It needs the source file and the network, so it
    skips on CI and runs on a workstation.
    """
    pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq
    import urllib.request

    summary = json.loads(SUMMARY.read_text())
    header = {
        "max_offset_arcsec": 0.2,
        "ddf_radius_deg": 2.0,
        "ddf_centres": {
            "ELAIS-S1": [9.45, -44.0], "XMM-LSS": [35.708, -4.75],
            "ECDFS": [53.125, -28.1], "COSMOS": [150.1, 2.182],
            "EDFS_a": [58.9, -49.315], "EDFS_b": [63.6, -47.6],
        },
        "error_cut": {},
    }
    for key, st in summary["error_cut_band_statistics_nJy"].items():
        field, band = key.split()
        header["error_cut"].setdefault(field, {})[band.lower()] = st

    oid = 314003014107006318
    tb = pq.read_table(SOURCE, filters=[("oid", "=", oid)],
                       columns=["measurement_id", "step"])
    actual = {
        str(m): s
        for m, s in zip(tb.column("measurement_id").to_pylist(),
                        tb.column("step").to_pylist())
        if s in (1, 2, 3)
    }

    obj = json.load(urllib.request.urlopen(
        f"https://api-lsst.alerce.online/object_api/object?survey_id=lsst&oid={oid}",
        timeout=90))
    fp = json.load(urllib.request.urlopen(
        "https://api-lsst.alerce.online/lightcurve_api/forced-photometry"
        f"?survey_id=lsst&oid={oid}", timeout=120))

    field = fp_flags._field_for(header, obj["meanra"], obj["meandec"])
    predicted = {}
    for p in fp:
        rec = {
            "identifier": str(p["measurement_id"]),
            "psf_flux": p["psfFlux"],
            "e_psf_flux": p["psfFluxErr"],
            "band": p["band_map"][str(p["band"])].lower(),
            "ra": p["ra"],
            "dec": p["dec"],
        }
        step = fp_flags._recomputed_step(
            rec, header=header, meanra=obj["meanra"], meandec=obj["meandec"],
            field=field,
        )
        if step is not None:
            predicted[rec["identifier"]] = step

    assert predicted == actual, (
        f"recomputation drifted: {len(predicted)} predicted vs {len(actual)} in the file"
    )
