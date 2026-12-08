/* Unit tests for the pure projection helpers in src/static/js/lightcurve.js.
 *
 * projectPoint is the single function every light-curve toggle funnels
 * through (Flux/Mag x Diff/Sci x App/Abs x Obs/Der x per-band offset), so it
 * is the highest-value client-side logic to pin down. The helpers are reached
 * via the window.__lcTest hook the script exposes for tests; loading the full
 * module under jsdom is fine because Chart.js is only referenced inside
 * functions, never at load time.
 */
import { beforeAll, describe, expect, test } from "vitest";
import { loadScript } from "./helpers/load.js";

let T;
// A representative detection: 1000 nJy diff flux, brighter 1200 nJy science
// flux, with symmetric flux errors.
const P = {
  flux: 1000, e_flux: 50,
  sci_flux: 1200, e_sci_flux: 60,
  mjd: 59000, identifier: "cand-1", has_stamp: true,
};

beforeAll(() => {
  loadScript("src/static/js/lightcurve.js");
  T = window.__lcTest;
});

describe("projectPoint — Flux/Mag axis", () => {
  test("flux mode passes nJy through with symmetric error bars", () => {
    const r = T.projectPoint(P, "flux", "diff", null, 0, 0);
    expect(r.y).toBeCloseTo(1000, 6);
    expect(r.yLo).toBeCloseTo(950, 6);
    expect(r.yHi).toBeCloseTo(1050, 6);
    // Identity metadata rides along for cross-panel selection.
    expect(r.identifier).toBe("cand-1");
    expect(r.has_stamp).toBe(true);
    expect(r.mjd).toBe(59000);
  });

  test("mag mode uses AB ZP 31.4 (1000 nJy → 23.9 mag)", () => {
    const r = T.projectPoint(P, "mag", "diff", null, 0, 0);
    expect(r.y).toBeCloseTo(23.9, 6);
  });

  test("mag error bars are asymmetric (faint side larger)", () => {
    const r = T.projectPoint(P, "mag", "diff", null, 0, 0);
    expect(r.yLo).toBeCloseTo(23.847027, 5); // bright side (flux+e)
    expect(r.yHi).toBeCloseTo(23.955691, 5); // faint side (flux−e)
    expect(r.yHi - r.y).toBeGreaterThan(r.y - r.yLo);
  });

  test("faint side goes to +Infinity when flux − e ≤ 0", () => {
    const r = T.projectPoint({ flux: 50, e_flux: 80, mjd: 1 }, "mag", "diff", null, 0, 0);
    expect(r.yHi).toBe(Infinity);
    expect(Number.isFinite(r.yLo)).toBe(true);
  });
});

describe("projectPoint — Diff/Sci source", () => {
  test("sci mode reads sci_flux (1200 nJy → 23.702 mag)", () => {
    const r = T.projectPoint(P, "mag", "sci", null, 0, 0);
    expect(r.y).toBeCloseTo(23.702047, 5);
  });
});

describe("projectPoint — extinction (Obs/Der)", () => {
  test("mag: extinction is an additive shift (m − A)", () => {
    const r = T.projectPoint(P, "mag", "diff", null, 0.5, 0);
    expect(r.y).toBeCloseTo(23.4, 6); // 23.9 − 0.5
  });

  test("flux: extinction is multiplicative 10^(0.4·A), errors scale too", () => {
    const r = T.projectPoint(P, "flux", "diff", null, 0.5, 0);
    expect(r.y).toBeCloseTo(1584.8932, 3); // 1000 · 10^0.2
    expect(r.e).toBeCloseTo(79.2447, 3); // SNR preserved
  });
});

describe("projectPoint — distance modulus (App/Abs)", () => {
  test("mag: μ is subtracted (M = m − μ)", () => {
    const r = T.projectPoint(P, "mag", "diff", 35, 0, 0);
    expect(r.y).toBeCloseTo(-11.1, 6); // 23.9 − 35
  });
});

describe("projectPoint — per-band offset", () => {
  test("mag: offset is added (m + Δ)", () => {
    const r = T.projectPoint(P, "mag", "diff", null, 0, 1);
    expect(r.y).toBeCloseTo(24.9, 6);
  });
});

describe("projectPoint — null guards", () => {
  test("non-positive flux in mag mode → null (log undefined)", () => {
    expect(T.projectPoint({ flux: -5, mjd: 1 }, "mag", "diff", null, 0, 0)).toBeNull();
  });
  test("missing flux → null", () => {
    expect(T.projectPoint({ flux: null, mjd: 1 }, "flux", "diff", null, 0, 0)).toBeNull();
  });
});

describe("mjdToUtcString — per-survey time scale", () => {
  test("ZTF MJD is treated as UTC", () => {
    expect(T.mjdToUtcString(59000, "ztf")).toBe("2020-05-31 00:00:00 UTC");
  });
  test("LSST MJD is TAI → 37 s earlier in UTC", () => {
    expect(T.mjdToUtcString(59000, "lsst")).toBe("2020-05-30 23:59:23 UTC");
  });
  test("non-finite MJD → empty string", () => {
    expect(T.mjdToUtcString(Infinity, "ztf")).toBe("");
    expect(T.mjdToUtcString(NaN, "lsst")).toBe("");
  });
});

describe("foldDataset", () => {
  test("emits each point twice, at phase and phase+1", () => {
    const out = T.foldDataset([{ x: 59000, y: 1 }], 10);
    expect(out).toHaveLength(2);
    expect(out[0].x).toBeCloseTo(0, 9);
    expect(out[1].x).toBeCloseTo(1, 9);
    expect(out[0].y).toBe(1);
  });
  test("non-positive period is a no-op", () => {
    const pts = [{ x: 1, y: 2 }];
    expect(T.foldDataset(pts, 0)).toBe(pts);
    expect(T.foldDataset(pts, -5)).toBe(pts);
  });
});

describe("marker / label helpers", () => {
  test("pointStyleFor: LSST=circle, ZTF=rect, unknown→circle", () => {
    expect(T.pointStyleFor("lsst")).toBe("circle");
    expect(T.pointStyleFor("ztf")).toBe("rect");
    expect(T.pointStyleFor("kmtnet")).toBe("circle");
  });
  test("surveyLabel maps known surveys, passes through empty", () => {
    expect(T.surveyLabel("lsst")).toBe("LSST");
    expect(T.surveyLabel("ztf")).toBe("ZTF");
    expect(T.surveyLabel("")).toBe("");
  });
  test("withAlpha appends an alpha byte to #RRGGBB, leaves other colors", () => {
    expect(T.withAlpha("#aabbcc", 0.1)).toBe("#aabbcc1a");
    expect(T.withAlpha("rgb(1,2,3)", 0.5)).toBe("rgb(1,2,3)");
  });
});

describe("projectModel — parametric overlay (magnitude input)", () => {
  test("mag axis: additive A + μ + offset, mirroring projectPoint", () => {
    expect(T.projectModel(20, "mag", null, 0, 0)).toBeCloseTo(20, 9);
    // 20 − A(0.3) − μ(35) + offset(0.1)
    expect(T.projectModel(20, "mag", 35, 0.3, 0.1)).toBeCloseTo(-15.2, 9);
  });

  test("flux axis: mag → nJy via AB ZP 31.4", () => {
    expect(T.projectModel(20, "flux", null, 0, 0)).toBeCloseTo(36307.8055, 3);
  });

  test("non-finite magnitude → null", () => {
    expect(T.projectModel(Infinity, "mag", null, 0, 0)).toBeNull();
    expect(T.projectModel(NaN, "flux", null, 0, 0)).toBeNull();
  });
});

describe("projectFluxModel — parametric overlay (flux input, e.g. GP)", () => {
  test("flux axis passes nJy through", () => {
    expect(T.projectFluxModel(5000, "flux", null, 0, 0)).toBeCloseTo(5000, 9);
  });

  test("mag axis converts via AB ZP 31.4", () => {
    expect(T.projectFluxModel(5000, "mag", null, 0, 0)).toBeCloseTo(22.152575, 5);
  });

  test("non-positive flux is a gap in mag mode but kept in flux mode", () => {
    expect(T.projectFluxModel(-3, "mag", null, 0, 0)).toBeNull();
    expect(T.projectFluxModel(-3, "flux", null, 0, 0)).toBe(-3);
  });
});

describe("spmFlux_mJy — Sánchez-Sáez+2021 model", () => {
  test("rise term vanishes exactly at t0 (only the plateau/fall remains)", () => {
    // At t = t0 the (1 − β^0) rise factor is 0; flux is the fall branch only.
    expect(T.spmFlux_mJy(5, 1.0, 0.5, 5, 20, 3, 15)).toBeCloseTo(0.000318, 5);
  });
  test("produces a finite positive flux past the rise", () => {
    const f = T.spmFlux_mJy(10, 1.0, 0.5, 5, 20, 3, 15);
    expect(Number.isFinite(f)).toBe(true);
    expect(f).toBeGreaterThan(0);
  });
});

describe("fleetMag — polynomial-rise model", () => {
  test("at dt = 0 reduces to m0 (exp(0) − 0 + m0)", () => {
    expect(T.fleetMag(0, 2, 0.1, 18, 0)).toBeCloseTo(19, 9); // 1 + 18
  });
  test("matches closed form away from t0", () => {
    // exp(0.5) − 2·0.1·5 + 18
    expect(T.fleetMag(5, 2, 0.1, 18, 0)).toBeCloseTo(18.648721, 5);
  });
});

describe("chartHasScienceFlux — Diff/Sci fallback gate", () => {
  const withRaw = (raw) => ({ $lcRaw: raw });

  test("false when every science flux is null or NaN", () => {
    expect(T.chartHasScienceFlux(withRaw({ bands: [{ points: [{ flux: 100, sci_flux: null }] }], fpBands: [] }))).toBe(false);
    expect(T.chartHasScienceFlux(withRaw({ bands: [{ points: [{ flux: 100, sci_flux: NaN }] }], fpBands: [] }))).toBe(false);
  });

  test("true when any detection has a finite science flux", () => {
    expect(T.chartHasScienceFlux(withRaw({ bands: [{ points: [{ sci_flux: 1234 }] }], fpBands: [] }))).toBe(true);
  });

  test("counts forced-photometry and cross-survey bands too", () => {
    expect(T.chartHasScienceFlux(withRaw({ bands: [], fpBands: [{ points: [{ sci_flux: 5 }] }] }))).toBe(true);
    expect(T.chartHasScienceFlux({ $lcRaw: {}, $lcXRaw: { bands: [{ points: [{ sci_flux: 9 }] }] } })).toBe(true);
  });

  test("false on an empty / not-yet-loaded chart", () => {
    expect(T.chartHasScienceFlux({})).toBe(false);
  });
});

describe("mjdEnvelope", () => {
  test("returns the global min/max MJD across bands, ignoring NaN", () => {
    const env = T.mjdEnvelope([
      { points: [{ mjd: 100 }, { mjd: 50 }] },
      { points: [{ mjd: 200 }, { mjd: NaN }] },
    ]);
    expect(env.min).toBe(50);
    expect(env.max).toBe(200);
  });
  test("empty input → null", () => {
    expect(T.mjdEnvelope([])).toBeNull();
  });
});

/* GP overlay kernel selection.
 *
 * The overlay menu carries one entry per gpimg time kernel ("gp" = Matérn-3/2,
 * "gp52" = Matérn-5/2). Both run the same machinery, so every GP code path
 * tests membership rather than equality, and the per-variant cache key folds
 * the kernel in beside the fold/science state — otherwise a 5/2 fit landing
 * after the user switched back to 3/2 would be drawn as the 3/2 curve.
 */
describe("GP overlay — kernel selection", () => {
  const chart = (overlay, extra = {}) => ({
    $lcOverlay: overlay, $lcFold: "off", $lcSource: "diff", $lcPeriod: 0, ...extra,
  });

  test("both menu values count as the GP overlay, nothing else does", () => {
    expect(T.isGpOverlay("gp")).toBe(true);
    expect(T.isGpOverlay("gp52")).toBe(true);
    for (const k of ["none", "spm", "fleet", "tde", undefined, null, ""]) {
      expect(T.isGpOverlay(k)).toBe(false);
    }
  });

  test("the menu value maps to the kernel the server is asked for", () => {
    expect(T.gpKernelOf(chart("gp"))).toBe("matern32");
    expect(T.gpKernelOf(chart("gp52"))).toBe("matern52");
    // A non-GP selection still yields a well-formed key rather than undefined.
    expect(T.gpKernelOf(chart("none"))).toBe("matern32");
  });

  test("the variant key carries the kernel alongside the display mode", () => {
    expect(T.gpDesiredKey(chart("gp"))).toBe("matern32|diff");
    expect(T.gpDesiredKey(chart("gp52"))).toBe("matern52|diff");
    expect(T.gpDesiredKey(chart("gp52", { $lcSource: "sci" }))).toBe("matern52|sci");
    expect(T.gpDesiredKey(chart("gp52", {
      $lcSource: "sci", $lcFold: "fold", $lcPeriod: 2.5,
    }))).toBe("matern52|sci|fold:2.5");
  });

  // Folding and the flux are independent axes: the fold period picks the
  // DOMAIN of the fit (phase vs time), not which flux is fitted. A folded
  // difference-flux overlay is the usual one on a variable star, so all four
  // combinations are real fits and each gets its own cache slot.
  test("folding in Diff mode is its own variant, not a dead end", () => {
    const folded = chart("gp52", { $lcFold: "fold", $lcPeriod: 2.5 });
    expect(T.gpDesiredKey(folded)).toBe("matern52|diff|fold:2.5");
    // ...and it cannot be confused with the folded SCIENCE fit of the same
    // object at the same period, which is a different fit of different data.
    expect(T.gpDesiredKey(folded))
      .not.toBe(T.gpDesiredKey(chart("gp52", {
        $lcFold: "fold", $lcPeriod: 2.5, $lcSource: "sci",
      })));
  });

  test("a bundle is keyed by the kernel it reports, not the one now selected", () => {
    expect(T.gpBundleKey({ kernel: "matern52", science: false })).toBe("matern52|diff");
    expect(T.gpBundleKey({ kernel: "matern52", science: true })).toBe("matern52|sci");
    expect(T.gpBundleKey({ kernel: "matern52", folded: true, period: 2.5, science: true }))
      .toBe("matern52|sci|fold:2.5");
    // A folded DIFF bundle is attributed to the folded Diff key, so it is
    // adopted on the folded Diff chart and nowhere else.
    expect(T.gpBundleKey({ kernel: "matern52", folded: true, period: 2.5 }))
      .toBe(T.gpDesiredKey(chart("gp52", { $lcFold: "fold", $lcPeriod: 2.5 })));
  });

  test("a bundle with no kernel field reads as the default kernel", () => {
    expect(T.gpBundleKey({ science: true })).toBe("matern32|sci");
  });

  test("the two kernels' fits never collide in the cache", () => {
    const a = T.gpDesiredKey(chart("gp", { $lcSource: "sci" }));
    const b = T.gpDesiredKey(chart("gp52", { $lcSource: "sci" }));
    expect(a).not.toBe(b);
    // ...and a 5/2 response can't be adopted while 3/2 is selected.
    expect(T.gpBundleKey({ kernel: "matern52", science: true })).not.toBe(a);
  });
});

/* ZTF DR in the GP fit.
 *
 * The GP fits what the chart plots, so the archival DR points join the fit
 * exactly while they are on screen — which means Sci mode only, since DR
 * carries no difference flux. That makes DR part of the variant key: toggling
 * it is a different fit, and the two stay cached side by side.
 */
describe("GP overlay — ZTF DR in the fit", () => {
  const chart = (extra = {}) => ({
    $lcOverlay: "gp", $lcFold: "off", $lcSource: "sci", $lcPeriod: 0,
    $lcDrShown: true, $lcDrBands: [{ name: "g", points: [{}] }], ...extra,
  });

  test("DR counts only when it is shown AND the fit is science flux", () => {
    expect(T.gpDrActive(chart())).toBe(true);
    expect(T.gpDrActive(chart({ $lcSource: "diff" }))).toBe(false);
    expect(T.gpDrActive(chart({ $lcDrShown: false }))).toBe(false);
    // Toggled on but the cone came back empty — nothing is plotted, so
    // nothing is fitted and the key must not claim otherwise.
    expect(T.gpDrActive(chart({ $lcDrBands: [] }))).toBe(false);
  });

  test("the variant key marks a DR fit apart from the same fit without it", () => {
    expect(T.gpDesiredKey(chart())).toBe("matern32|sci|dr");
    expect(T.gpDesiredKey(chart({ $lcDrShown: false }))).toBe("matern32|sci");
    expect(T.gpDesiredKey(chart({ $lcOverlay: "gp52" }))).toBe("matern52|sci|dr");
    expect(T.gpDesiredKey(chart({ $lcFold: "fold", $lcPeriod: 2.5 })))
      .toBe("matern32|sci|fold:2.5|dr");
  });

  test("Diff mode never asks for DR, however the button is set", () => {
    expect(T.gpDesiredKey(chart({ $lcSource: "diff" }))).toBe("matern32|diff");
    // Including while folded — the folded Diff fit is a real variant now, and
    // it still must not claim archival points the chart isn't drawing.
    expect(T.gpDesiredKey(chart({ $lcSource: "diff", $lcFold: "fold", $lcPeriod: 2.5 })))
      .toBe("matern32|diff|fold:2.5");
  });

  test("a bundle is keyed by the dr flag it reports", () => {
    expect(T.gpBundleKey({ kernel: "matern32", science: true, dr: true }))
      .toBe("matern32|sci|dr");
    expect(T.gpBundleKey({ kernel: "matern32", science: true, dr: false }))
      .toBe("matern32|sci");
    // A DR fit whose cone-search found nothing still answers the key the
    // chart is waiting on — the server echoes the request, not the outcome.
    expect(T.gpBundleKey({ kernel: "matern32", science: true, dr: true, n_dr: 0 }))
      .toBe(T.gpDesiredKey(chart()));
  });

  test("a bundle from a server that knows nothing of DR reads as no DR", () => {
    expect(T.gpBundleKey({ kernel: "matern32", science: true })).toBe("matern32|sci");
  });
});

/* The GP time length scale is reported in days in every view.
 *
 * A folded fit runs in phase space, so gpimg's `l_t_days` is a fraction of a
 * cycle there. The strip used to print it as "cyc", which reads as a claim
 * that the object is periodic — wrong for an AGN or blazar folded on a
 * meaningless pipeline period, and the Matérn kernel assumes no periodicity
 * at any time. gpLengthScaleDays converts back to days so the number means
 * the same thing in both views.
 */
describe("GP length scale is always in days", () => {
  test("an unfolded fit reports l_t_days unchanged", () => {
    expect(T.gpLengthScaleDays({ hyperparams: { l_t_days: 21.0 } })).toBeCloseTo(21.0, 9);
    expect(T.gpLengthScaleDays({ hyperparams: { l_t_days: 11.42 }, science: true }))
      .toBeCloseTo(11.42, 9);
  });

  test("a folded fit converts cycles back to days via the fold period", () => {
    // 0.25 cycles of a 4 d period is a 1 d correlation length.
    expect(T.gpLengthScaleDays(
      { folded: true, period: 4.0, hyperparams: { l_t_days: 0.25 } },
    )).toBeCloseTo(1.0, 9);
    expect(T.gpLengthScaleDays(
      { folded: true, period: 0.5423, hyperparams: { l_t_days: 0.08 } },
    )).toBeCloseTo(0.043384, 9);
  });

  test("the same physical scale reads the same folded or not", () => {
    const unfolded = T.gpLengthScaleDays({ hyperparams: { l_t_days: 2.0 } });
    const folded = T.gpLengthScaleDays(
      { folded: true, period: 8.0, hyperparams: { l_t_days: 0.25 } },
    );
    expect(folded).toBeCloseTo(unfolded, 9);
  });

  test("a missing or unusable period yields null rather than a wrong number", () => {
    // Null, not the raw cycle count: printing 0.25 as "0.25 d" would be a
    // silently wrong figure, which is worse than the strip showing "—".
    for (const period of [undefined, null, 0, -3, NaN, "abc"]) {
      expect(T.gpLengthScaleDays(
        { folded: true, period, hyperparams: { l_t_days: 0.25 } },
      )).toBeNull();
    }
  });

  test("a missing or non-finite length scale yields null", () => {
    expect(T.gpLengthScaleDays({ hyperparams: {} })).toBeNull();
    expect(T.gpLengthScaleDays({ hyperparams: { l_t_days: null } })).toBeNull();
    expect(T.gpLengthScaleDays({ hyperparams: { l_t_days: NaN } })).toBeNull();
    expect(T.gpLengthScaleDays({})).toBeNull();
    expect(T.gpLengthScaleDays(null)).toBeNull();
  });
});


describe("ZTF difference flux carries its sign (isdiffpos)", () => {
  // ZTF's psf_flux comes from magpsf, a magnitude and therefore positive; the
  // direction of the residual lives in isdiffpos. Plotting the unsigned value
  // mirrors every dimming epoch about zero — on ZTF17aaansag that was 554 of
  // 980 detections. LSST flux is already signed with isdiffpos = null.
  const neg = { flux: 500, e_flux: 10, sci_flux: 900, e_sci_flux: 20,
                mjd: 59000, isdiffpos: -1 };
  const pos = { ...neg, isdiffpos: 1 };
  const lsst = { ...neg, flux: -500, isdiffpos: null };

  test("signedDiffFlux applies isdiffpos", () => {
    expect(T.signedDiffFlux(neg)).toBe(-500);
    expect(T.signedDiffFlux(pos)).toBe(500);
    expect(T.signedDiffFlux(lsst)).toBe(-500);
    expect(T.signedDiffFlux({ flux: null })).toBe(null);
  });

  test("Diff × Flux plots a dimming below zero", () => {
    expect(T.projectPoint(neg, "flux", "diff", null, 0, 0).y).toBe(-500);
    expect(T.projectPoint(pos, "flux", "diff", null, 0, 0).y).toBe(500);
  });

  test("error bars straddle the signed value, not the mirrored one", () => {
    const r = T.projectPoint(neg, "flux", "diff", null, 0, 0);
    expect(r.yLo).toBe(-510);
    expect(r.yHi).toBe(-490);
  });

  test("Diff × Mag keeps |difference flux| — a negative has no AB magnitude", () => {
    // ZTF's magpsf IS the magnitude of the absolute difference, so this view
    // shows the size of the residual; signing it would drop the point.
    const m = T.projectPoint(neg, "mag", "diff", null, 0, 0);
    expect(m).not.toBeNull();
    expect(m.y).toBeCloseTo(T.projectPoint(pos, "mag", "diff", null, 0, 0).y, 12);
  });

  test("science flux is untouched by isdiffpos", () => {
    expect(T.projectPoint(neg, "flux", "sci", null, 0, 0).y).toBe(900);
  });
});
