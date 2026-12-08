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

/* The per-band Offset's arithmetic follows the AXIS.
 *
 * The control exists to push bands apart on the axis that is drawn, so the
 * shift has to be in that axis's units. A magnitude Δ becomes the factor
 * 10^(−0.4Δ) on a flux axis, which separates SCIENCE flux (strictly
 * positive) perfectly well — and cannot separate DIFFERENCE flux at all,
 * because that straddles zero and a factor maps 0 → 0: every band just gets
 * taller or shorter about the same zero line. So Diff × Flux adds a flux.
 */
describe("per-band Offset — which arithmetic the axis gets", () => {
  test("only a difference-FLUX axis is additive", () => {
    expect(T.offsetIsAdditive("flux", "diff")).toBe(true);
    expect(T.offsetIsAdditive("flux", "sci")).toBe(false);
    expect(T.offsetIsAdditive("mag", "diff")).toBe(false);
    expect(T.offsetIsAdditive("mag", "sci")).toBe(false);
  });

  test("an unspecified source keeps the multiplicative behaviour", () => {
    // A caller that forgets to thread sourceMode must not silently flip the
    // regime — it degrades to what the chart did before this existed.
    expect(T.offsetIsAdditive("flux", undefined)).toBe(false);
  });

  test("Diff × Flux: Δ is ADDED, and the error is left alone", () => {
    const p = { mjd: 1, flux: 1000, e_flux: 50, isdiffpos: 1 };
    const r = T.projectPoint(p, "flux", "diff", null, 0, 250);
    expect(r.y).toBeCloseTo(1250, 9);
    expect(r.e).toBeCloseTo(50, 9);        // a shift cannot change the SNR
    expect(r.yLo).toBeCloseTo(1200, 9);
    expect(r.yHi).toBeCloseTo(1300, 9);
  });

  test("a band that crosses zero really is separated, not just stretched", () => {
    // The whole point. Under the old factor both of these stayed on opposite
    // sides of zero, however large the offset got; a point AT zero never
    // moved at all.
    const at = (flux) =>
      T.projectPoint({ mjd: 1, flux, isdiffpos: 1 }, "flux", "diff", null, 0, 500).y;
    expect(at(0)).toBeCloseTo(500, 9);
    expect(at(-200)).toBeCloseTo(300, 9);
    expect(at(200)).toBeCloseTo(700, 9);
    // ...all three on the same side of zero, i.e. the band moved.
    for (const f of [0, -200, 200]) expect(at(f)).toBeGreaterThan(0);
  });

  test("Sci × Flux keeps the multiplicative Δ, errors and all", () => {
    const p = { mjd: 1, sci_flux: 1000, e_sci_flux: 50 };
    const r = T.projectPoint(p, "flux", "sci", null, 0, 1);
    const k = Math.pow(10, -0.4);           // 10^(−0.4·Δ)
    expect(r.y).toBeCloseTo(1000 * k, 6);
    expect(r.e).toBeCloseTo(50 * k, 6);     // SNR preserved
  });

  test("the overlays shift exactly like the points under them", () => {
    // A GP or parametric curve that kept the old factor while the detections
    // moved additively would float off its own data.
    expect(T.projectFluxModel(1000, "flux", "diff", null, 0, 250)).toBeCloseTo(1250, 9);
    expect(T.projectFluxModel(1000, "flux", "sci", null, 0, 1))
      .toBeCloseTo(1000 * Math.pow(10, -0.4), 6);
    // projectModel takes a magnitude in; 23.9 mag ≡ 1000 nJy at ZP 31.4.
    expect(T.projectModel(23.9, "flux", "diff", null, 0, 250)).toBeCloseTo(1250, 6);
  });
});

/* The Δ map itself. */
describe("computeOffsetMap — the per-band Δ", () => {
  const band = (name, fluxes) => ({
    name, points: fluxes.map((f, i) => ({ mjd: i, flux: f, isdiffpos: 1, sci_flux: f })),
  });
  const chart = (bands, extra = {}) => ({
    $lcOffset: "on", $lcOffsetCenter: "median", $lcOffsetStep: 0.5,
    $lcSurvey: "lsst", $lcRaw: { bands, fpBands: [] }, ...extra,
  });
  // In difference mode the key is "<survey>:<band>" — see offsetKeyFor.
  const L = (b) => `lsst:${b}`;

  test("off → an empty map, so every Δ degenerates to 0", () => {
    const c = chart([band("g", [1, 2, 3])], { $lcOffset: "off" });
    expect(T.computeOffsetMap(c, "flux", "diff", {}, null).size).toBe(0);
  });

  test("Diff × Flux: Δ is in nJy and spreads by rank", () => {
    // Two zero-centred bands with the same spread: centring moves neither,
    // so the whole separation is the rank term, split symmetrically about 0
    // by the mean-subtraction pass.
    const c = chart([band("g", [-100, 0, 100]), band("r", [-100, 0, 100])]);
    const m = T.computeOffsetMap(c, "flux", "diff", {}, null);
    // g is rank 1, r is rank 2 — one step apart, and a step is 0.5 of the
    // robust spread (here 200 nJy), so 50 nJy either side of zero.
    expect(m.get(L("g")) - m.get(L("r"))).toBeCloseTo(100, 6);
    expect(m.get(L("g"))).toBeCloseTo(50, 6);
    expect(m.get(L("r"))).toBeCloseTo(-50, 6);
  });

  test("the same chart in Mag mode still gets magnitudes", () => {
    const c = chart([band("g", [100, 200, 300]), band("r", [100, 200, 300])]);
    const m = T.computeOffsetMap(c, "mag", "diff", {}, null);
    // One 0.5-mag step between adjacent ranks, centred on zero.
    expect(m.get(L("g")) - m.get(L("r"))).toBeCloseTo(0.5, 6);
  });

  test("the flux Δ scales with the data, so it works on any object", () => {
    const small = chart([band("g", [-1, 0, 1]), band("r", [-1, 0, 1])]);
    const big = chart([band("g", [-1e6, 0, 1e6]), band("r", [-1e6, 0, 1e6])]);
    const a = T.computeOffsetMap(small, "flux", "diff", {}, null);
    const b = T.computeOffsetMap(big, "flux", "diff", {}, null);
    expect(b.get(L("g")) / a.get(L("g"))).toBeCloseTo(1e6, 3);
  });

  test("the separation unit clears the WIDEST band, not the typical one", () => {
    // Otherwise a band several times wider than its neighbour stays on top
    // of it at step = 1.
    const pool = new Map([["g", [-10, 0, 10]], ["r", [-1000, 0, 1000]]]);
    expect(T.robustFluxScale(pool)).toBeCloseTo(2000, 6);
  });

  test("a degenerate pool still yields a usable scale, never 0", () => {
    expect(T.robustFluxScale(new Map([["g", [500]]]))).toBeCloseTo(500, 6);
    expect(T.robustFluxScale(new Map([["g", [0, 0]]]))).toBe(1);
    expect(T.robustFluxScale(new Map())).toBe(1);
  });
});

/* Difference flux is referenced to each survey's own template.
 *
 * So LSST g and ZTF g are the same BAND of two different quantities, sitting
 * at two different zero points. Pooling them into one Δ cannot align them:
 * it shifts both by the same amount and leaves the reference difference in
 * place — and the pooled centring statistic was a mixture of the two zero
 * points to begin with. Science flux is absolute and keeps one shared Δ.
 */
describe("computeOffsetMap — cross-survey bands in difference mode", () => {
  const band = (name, fluxes) => ({
    name, points: fluxes.map((f, i) => ({ mjd: i, flux: f, isdiffpos: 1, sci_flux: f })),
  });
  // Same band, same variability, two templates 500 nJy apart.
  const crossChart = (extra = {}) => ({
    $lcOffset: "on", $lcOffsetCenter: "median", $lcOffsetStep: 0,
    $lcSurvey: "lsst",
    $lcRaw: { bands: [band("g", [-100, 0, 100])], fpBands: [] },
    $lcXRaw: { survey: "ztf", bands: [band("g", [400, 500, 600])], fpBands: [] },
    ...extra,
  });

  test("each survey's band is centred on its OWN reference", () => {
    const m = T.computeOffsetMap(crossChart(), "flux", "diff", {}, null);
    expect(m.has("lsst:g")).toBe(true);
    expect(m.has("ztf:g")).toBe(true);
    // The two Δ differ by exactly the 500 nJy between the two templates,
    // which is what brings the two curves together on the axis.
    expect(m.get("lsst:g") - m.get("ztf:g")).toBeCloseTo(500, 6);
  });

  test("...so the two surveys' points land on top of each other", () => {
    const m = T.computeOffsetMap(crossChart(), "flux", "diff", {}, null);
    const y = (flux, survey) => T.projectPoint(
      { mjd: 1, flux, isdiffpos: 1 }, "flux", "diff", null, 0, m.get(`${survey}:g`)).y;
    // The median epoch of each survey, both now at the same height.
    expect(y(0, "lsst")).toBeCloseTo(y(500, "ztf"), 6);
  });

  test("one shared Δ could not have done that", () => {
    // The regression this locks: with a single band-keyed Δ the reference
    // difference survives untouched, so the two curves stay 500 nJy apart
    // however the offset is set.
    const shared = 1234;
    const y = (flux) => T.projectPoint(
      { mjd: 1, flux, isdiffpos: 1 }, "flux", "diff", null, 0, shared).y;
    expect(y(500) - y(0)).toBeCloseTo(500, 6);
  });

  test("the band letter still sets the rank, so g stays one slot", () => {
    // Both surveys' g share a stack slot; only their centring differs.
    const c = crossChart({ $lcOffsetStep: 0.5 });
    c.$lcRaw.bands.push(band("r", [-100, 0, 100]));
    const m = T.computeOffsetMap(c, "flux", "diff", {}, null);
    const spread = T.robustFluxScale(new Map([
      ["lsst:g", [-100, 0, 100]], ["ztf:g", [400, 500, 600]],
      ["lsst:r", [-100, 0, 100]],
    ]));
    // g (rank 1) and r (rank 2) are one step apart...
    expect(m.get("lsst:g") - m.get("lsst:r")).toBeCloseTo(0.5 * spread, 6);
    // ...while the two g entries differ ONLY by their references.
    expect(m.get("lsst:g") - m.get("ztf:g")).toBeCloseTo(500, 6);
  });

  test("science flux keeps one Δ per band across both surveys", () => {
    // An absolute measurement: the two surveys' g are the same quantity, and
    // a residual difference between them is real photometry, not a reference.
    const m = T.computeOffsetMap(crossChart(), "flux", "sci", {}, null);
    expect(m.has("g")).toBe(true);
    expect(m.has("lsst:g")).toBe(false);
  });

  test("a band the primary survey does not observe still finds a Δ", () => {
    // Overlays look up the PRIMARY survey's Δ, but a GP band is pooled
    // across surveys, and under a ZTF primary the LSST-only u/z/y have no
    // ztf: entry at all. Falling through to 0 would drop those curves at
    // the chart's zero line while their own detections sat elsewhere.
    const m = new Map([["ztf:g", 1], ["lsst:g", 2], ["lsst:z", 7]]);
    expect(T.offsetLookup(m, "ztf", "g", "diff")).toBe(1);  // primary wins
    expect(T.offsetLookup(m, "ztf", "z", "diff")).toBe(7);  // z → LSST's
    // A band nobody observed, and a missing map, are still 0 rather than
    // undefined — the projectors treat Δ as a number unconditionally.
    expect(T.offsetLookup(m, "ztf", "q", "diff")).toBe(0);
    expect(T.offsetLookup(null, "ztf", "g", "diff")).toBe(0);
    // Science mode keys by band alone, so there is nothing to fall back to.
    expect(T.offsetLookup(new Map([["g", 3]]), "ztf", "g", "sci")).toBe(3);
  });

  test("the key follows the SOURCE, not the axis", () => {
    // The reference is a property of the photometry, so Diff × Mag splits
    // by survey too even though its offset is still a magnitude.
    expect(T.offsetKeyFor("ztf", "g", "diff")).toBe("ztf:g");
    expect(T.offsetKeyFor("ztf", "g", "sci")).toBe("g");
    // A dataset with no survey stamped still gets a stable, distinct key.
    expect(T.offsetKeyFor(undefined, "g", "diff")).toBe(":g");
  });
});

describe("formatOffsetDelta — the legend suffix", () => {
  test("a magnitude Δ keeps one decimal", () => {
    expect(T.formatOffsetDelta(-0.5, "mag")).toBe("0.5");
  });

  test("a flux Δ goes to 3 significant figures, exponent when large", () => {
    expect(T.formatOffsetDelta(123.456, "flux")).toBe("123");
    expect(T.formatOffsetDelta(-245000, "flux")).toBe("2.45e5");
    expect(T.formatOffsetDelta(0, "flux")).toBe("0");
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
    expect(T.projectModel(20, "mag", "diff", null, 0, 0)).toBeCloseTo(20, 9);
    // 20 − A(0.3) − μ(35) + offset(0.1)
    expect(T.projectModel(20, "mag", "diff", 35, 0.3, 0.1)).toBeCloseTo(-15.2, 9);
  });

  test("flux axis: mag → nJy via AB ZP 31.4", () => {
    expect(T.projectModel(20, "flux", "diff", null, 0, 0)).toBeCloseTo(36307.8055, 3);
  });

  test("non-finite magnitude → null", () => {
    expect(T.projectModel(Infinity, "mag", "diff", null, 0, 0)).toBeNull();
    expect(T.projectModel(NaN, "flux", "diff", null, 0, 0)).toBeNull();
  });
});

describe("projectFluxModel — parametric overlay (flux input, e.g. GP)", () => {
  test("flux axis passes nJy through", () => {
    expect(T.projectFluxModel(5000, "flux", "diff", null, 0, 0)).toBeCloseTo(5000, 9);
  });

  test("mag axis converts via AB ZP 31.4", () => {
    expect(T.projectFluxModel(5000, "mag", "diff", null, 0, 0)).toBeCloseTo(22.152575, 5);
  });

  test("non-positive flux is a gap in mag mode but kept in flux mode", () => {
    expect(T.projectFluxModel(-3, "mag", "diff", null, 0, 0)).toBeNull();
    expect(T.projectFluxModel(-3, "flux", "diff", null, 0, 0)).toBe(-3);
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

describe("computeOffsetMap — centring on the GP's measured reference step", () => {
  const band = (name, fluxes) => ({
    name, points: fluxes.map((f, i) => ({ mjd: i, flux: f, isdiffpos: 1, sci_flux: f })),
  });
  // ZTF's epochs catch the bright half of the cycle, LSST's the faint half,
  // and the two templates are 500 nJy apart. Each survey's OWN median is
  // therefore a mixture of its own coverage, not a reference level: the
  // medians are 1000 apart where the true step is 500.
  const straddled = (gp) => ({
    $lcOffset: "on", $lcOffsetCenter: "median", $lcOffsetStep: 0,
    $lcSurvey: "ztf", $lcFold: "fold", $lcPeriod: 0.5,
    $lcRaw: { bands: [band("g", [900, 1000, 1100])], fpBands: [] },
    $lcXRaw: { survey: "lsst", bands: [band("g", [-100, 0, 100])], fpBands: [] },
    $lcGp: gp,
  });
  const alignedGp = (extra = {}) => ({
    available: true, aligned: true, folded: true, science: false, period: 0.5,
    align_by_survey: { g: { ztf: 0, lsst: -500 } },
    grid: [{ band: "g", align_survey: "ztf" }],
    ...extra,
  });

  test("the step comes from the GP, not from each survey's own median", () => {
    const m = T.computeOffsetMap(straddled(alignedGp()), "flux", "diff", {}, null);
    // LSST's points sit 500 below ZTF's frame, so its Δ must be 500 higher —
    // NOT the 1000 its own median would have asked for.
    expect(m.get("lsst:g") - m.get("ztf:g")).toBeCloseTo(500, 6);
  });

  test("...which is what lands both surveys on the one merged curve", () => {
    const m = T.computeOffsetMap(straddled(alignedGp()), "flux", "diff", {}, null);
    const y = (flux, survey) => T.projectPoint(
      { mjd: 1, flux, isdiffpos: 1 }, "flux", "diff", null, 0, m.get(`${survey}:g`)).y;
    // One epoch of each survey that IS the same point of the light curve:
    // ZTF 900 against LSST 900-500 = 400. They coincide.
    expect(y(900, "ztf")).toBeCloseTo(y(400, "lsst"), 6);
  });

  test("without the GP it falls back to each series' own statistic", () => {
    const m = T.computeOffsetMap(straddled(null), "flux", "diff", {}, null);
    expect(m.get("lsst:g") - m.get("ztf:g")).toBeCloseTo(1000, 6);
  });

  test("the shifts are only applied to the state they were measured on", () => {
    const d = (chart) => {
      const m = T.computeOffsetMap(chart, "flux", "diff", {}, null);
      return m.get("lsst:g") - m.get("ztf:g");
    };
    // A fit for another period, an unfolded chart, or a science-flux fit says
    // nothing about this axis — each falls back to the per-series statistic.
    expect(d(straddled(alignedGp({ period: 0.9 })))).toBeCloseTo(1000, 6);
    expect(d(straddled(alignedGp({ science: true })))).toBeCloseTo(1000, 6);
    expect(d({ ...straddled(alignedGp()), $lcFold: "off" })).toBeCloseTo(1000, 6);
    expect(d(straddled(alignedGp({ aligned: false })))).toBeCloseTo(1000, 6);
  });

  test("a magnitude axis gets no part of it — a flux step is not a mag step", () => {
    // Diff x Mag keys per survey too (the key follows the SOURCE), but the
    // shift is a flux and would be meaningless added to a magnitude.
    const m = T.computeOffsetMap(straddled(alignedGp()), "mag", "diff", {}, null);
    expect(T.offsetIsAdditive("mag", "diff")).toBe(false);
    // Both keys exist and neither was moved by the GP's nJy step.
    expect(m.has("lsst:g")).toBe(true);
    expect(m.has("ztf:g")).toBe(true);
  });

  test("the step is scaled into the sample's units, not added raw", () => {
    // fluxesOfBand multiplies by 10^(0.4(A+mu)); the shift is raw nJy, so it
    // has to travel through the same factor or the two disagree by it.
    const ext = { g: 0.5 };
    const mu = 2.0;
    const m = T.computeOffsetMap(straddled(alignedGp()), "flux", "diff", ext, mu);
    const scale = Math.pow(10, 0.4 * (0.5 + 2.0));
    expect(m.get("lsst:g") - m.get("ztf:g")).toBeCloseTo(500 * scale, 4);
  });
});
