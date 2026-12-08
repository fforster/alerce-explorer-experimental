/* Input selection for the period search — the half of periodogram.js that
 * both engines share.
 *
 * The numerics live in periodogram.test.js, which now pins the FALLBACK
 * engine. What is tested here is which points get handed to whichever engine
 * runs: the forced-photometry opt-in, the flagged-point exclusion, the ZTF
 * difference-flux sign, and the channel list sent to the server. Those are
 * the parts where the two paths could silently disagree.
 */
import { beforeAll, describe, expect, test } from "vitest";
import { loadScript } from "./helpers/load.js";

let T;

beforeAll(() => {
  loadScript("src/static/js/periodogram.js");
  T = window.__pgTest;
});

// A minimal stand-in for the LC chart: periodogram.js only ever reads
// $lcRaw / $lcXRaw / $lcSurvey and asks about dataset visibility.
function fakeChart({ bands = {}, fpBands = {}, x = null, hidden = [] } = {}) {
  const datasets = [];
  for (const name of Object.keys(bands)) {
    datasets.push({ $kind: "det", $survey: "lsst", $band: name, label: name });
  }
  for (const name of Object.keys(fpBands)) {
    datasets.push({ $kind: "fp", $survey: "lsst", $band: name, label: `${name} (FP)` });
  }
  if (x) {
    for (const name of Object.keys(x.bands || {})) {
      datasets.push({ $kind: "det", $survey: x.survey, $band: name, label: name });
    }
    for (const name of Object.keys(x.fpBands || {})) {
      datasets.push({ $kind: "fp", $survey: x.survey, $band: name, label: `${name} (FP)` });
    }
  }
  const toList = (o) => Object.entries(o).map(([name, points]) => ({ name, points }));
  return {
    $lcSurvey: "lsst",
    $lcRaw: { bands: toList(bands), fpBands: toList(fpBands) },
    $lcXRaw: x ? { survey: x.survey, bands: toList(x.bands || {}), fpBands: toList(x.fpBands || {}) } : null,
    data: { datasets },
    isDatasetVisible(i) {
      const ds = datasets[i];
      return !hidden.some((h) => h.kind === ds.$kind && h.survey === ds.$survey && h.band === ds.$band);
    },
  };
}

const pt = (mjd, over = {}) => ({
  mjd, flux: 100, e_flux: 10, sci_flux: 500, e_sci_flux: 20,
  isdiffpos: null, ...over,
});

describe("isUsablePoint — the flagged-point rule", () => {
  test("a flagged point is never usable", () => {
    expect(T.isUsablePoint(pt(1, { flag_step: 5 }))).toBe(false);
    expect(T.isUsablePoint(pt(1, { flag_step: 1 }))).toBe(false);
  });

  test("an unflagged point with a finite MJD is", () => {
    expect(T.isUsablePoint(pt(1))).toBe(true);
    expect(T.isUsablePoint(pt(1, { flag_step: null }))).toBe(true);
    expect(T.isUsablePoint(pt(NaN))).toBe(false);
  });
});

describe("signedDiffFlux — ZTF reports |diff flux|", () => {
  test("isdiffpos = -1 flips the sign", () => {
    expect(T.signedDiffFlux({ flux: 500, isdiffpos: -1 })).toBe(-500);
  });
  test("isdiffpos = 1 and LSST's null both leave it alone", () => {
    expect(T.signedDiffFlux({ flux: 500, isdiffpos: 1 })).toBe(500);
    expect(T.signedDiffFlux({ flux: -500, isdiffpos: null })).toBe(-500);
  });
});

describe("isBandVisible", () => {
  test("matches FP datasets on $band, not the '(FP)' label", () => {
    const c = fakeChart({ bands: { g: [] }, fpBands: { g: [] },
                          hidden: [{ kind: "fp", survey: "lsst", band: "g" }] });
    expect(T.isBandVisible(c, "lsst", "g", "det")).toBe(true);
    expect(T.isBandVisible(c, "lsst", "g", "fp")).toBe(false);
  });

  test("an unknown pair counts as visible", () => {
    const c = fakeChart({ bands: { g: [] } });
    expect(T.isBandVisible(c, "lsst", "zzz", "det")).toBe(true);
  });
});

describe("visibleChannels", () => {
  test("lists each (survey, band) once, across both surveys", () => {
    const c = fakeChart({ bands: { g: [], r: [] },
                          x: { survey: "ztf", bands: { g: [] } } });
    expect(T.visibleChannels(c, false).map((x) => `${x.survey}:${x.band}`))
      .toEqual(["lsst:g", "lsst:r", "ztf:g"]);
  });

  test("a band hidden in the LC legend is dropped", () => {
    const c = fakeChart({ bands: { g: [], r: [] },
                          hidden: [{ kind: "det", survey: "lsst", band: "r" }] });
    expect(T.visibleChannels(c, false).map((x) => x.band)).toEqual(["g"]);
  });

  test("FP visibility is a second, independent gate", () => {
    const c = fakeChart({ bands: { g: [], r: [] }, fpBands: { g: [], r: [] },
                          hidden: [{ kind: "fp", survey: "lsst", band: "r" }] });
    const got = T.visibleChannels(c, true);
    expect(got.find((x) => x.band === "g").fp).toBe(true);
    expect(got.find((x) => x.band === "r").fp).toBe(false);
  });

  test("an FP-only band joins when +FP is on, else it is unreachable", () => {
    const c = fakeChart({ bands: { g: [] }, fpBands: { z: [] } });
    expect(T.visibleChannels(c, false).map((x) => x.band)).toEqual(["g"]);
    expect(T.visibleChannels(c, true).map((x) => x.band)).toEqual(["g", "z"]);
  });
});

describe("channelsParam", () => {
  test("is sorted and stable, so it can key a cache on both sides", () => {
    const a = T.channelsParam([{ survey: "ztf", band: "r" }, { survey: "lsst", band: "g" }]);
    const b = T.channelsParam([{ survey: "lsst", band: "g" }, { survey: "ztf", band: "r" }]);
    expect(a).toBe("lsst:g,ztf:r");
    expect(a).toBe(b);
  });
});

describe("getDetDataByBand", () => {
  test("forced photometry is absent until asked for", () => {
    const c = fakeChart({ bands: { g: [pt(1), pt(2)] }, fpBands: { g: [pt(3)] } });
    expect(T.getDetDataByBand(c, "diff_flux", false)[0].mjd.length).toBe(2);
    expect(T.getDetDataByBand(c, "diff_flux", true)[0].mjd.length).toBe(3);
  });

  test("detections and FP for one band share a single channel", () => {
    const c = fakeChart({ bands: { g: [pt(1)] }, fpBands: { g: [pt(2)] } });
    const out = T.getDetDataByBand(c, "diff_flux", true);
    expect(out.length).toBe(1);
  });

  test("flagged FP never enters, and is counted for the status line", () => {
    const c = fakeChart({
      bands: { g: [pt(1)] },
      fpBands: { g: [pt(2), pt(3, { flag_step: 5 }), pt(4, { flag_step: 2 })] },
    });
    const out = T.getDetDataByBand(c, "diff_flux", true);
    expect(out[0].mjd.length).toBe(2);
    expect(out.nFlaggedSkipped).toBe(2);
  });

  test("the flag filter does NOT depend on the draw-only hide toggle", () => {
    // $lcHideFlagged governs what the light curve draws (trap #21). A fit
    // whose inputs moved with a display toggle would change under a user who
    // was only tidying the plot.
    const mk = (hide) => {
      const c = fakeChart({ bands: { g: [pt(1)] },
                            fpBands: { g: [pt(2), pt(3, { flag_step: 5 })] } });
      c.$lcHideFlagged = hide;
      return T.getDetDataByBand(c, "diff_flux", true)[0].mjd.length;
    };
    expect(mk(false)).toBe(2);
    expect(mk(true)).toBe(2);
  });

  test("the ZTF sign reaches the residuals", () => {
    const c = fakeChart({ bands: { g: [pt(1, { flux: 500, isdiffpos: -1 }),
                                      pt(2, { flux: 500, isdiffpos: 1 })] } });
    const out = T.getDetDataByBand(c, "diff_flux", false)[0];
    // Residuals are mean-subtracted, so check the separation rather than the
    // absolute values: rectified input would make these two identical.
    expect(out.resid[0]).toBeCloseTo(-500, 6);
    expect(out.resid[1]).toBeCloseTo(500, 6);
  });

  test("a hidden FP group drops FP but keeps the detections", () => {
    const c = fakeChart({ bands: { g: [pt(1)] }, fpBands: { g: [pt(2)] },
                          hidden: [{ kind: "fp", survey: "lsst", band: "g" }] });
    expect(T.getDetDataByBand(c, "diff_flux", true)[0].mjd.length).toBe(1);
  });

  test("sci_mag drops epochs with no science flux", () => {
    const c = fakeChart({ bands: { g: [pt(1), pt(2, { sci_flux: null })] } });
    expect(T.getDetDataByBand(c, "sci_mag", false)[0].mjd.length).toBe(1);
  });
});

describe("panel mode accessors", () => {
  const panel = (ds) => ({ dataset: ds });

  test("the default input domain is diff flux", () => {
    expect(T.currentMode(panel({}))).toBe("diff_flux");
    expect(T.currentMode(panel({ fluxType: "nonsense" }))).toBe("diff_flux");
    expect(T.currentMode(panel({ fluxType: "sci_mag" }))).toBe("sci_mag");
  });

  test("forced photometry is opt-in", () => {
    expect(T.includeFp(panel({}))).toBe(false);
    expect(T.includeFp(panel({ pgFp: "0" }))).toBe(false);
    expect(T.includeFp(panel({ pgFp: "1" }))).toBe(true);
  });
});

describe("falling back must not inherit fastperiod's period envelope", () => {
  // fastperiod sweeps [0.025, 1000] d in ~40 ms; the browser engine over the
  // same range is ~580k frequencies, chunked at 50 ms a slice. Dropping to
  // the fallback with those numbers still in the boxes starts a sweep the
  // user never asked for — which is exactly how the e2e fallback spec first
  // timed out.
  const panel = (lo, hi) => {
    const el = document.createElement("div");
    el.innerHTML = `<input data-pg-min value="${lo}"><input data-pg-max value="${hi}">`;
    return el;
  };

  test("a server-wide range is pulled back, and reported", () => {
    const p = panel("0.025", "1000");
    expect(T.narrowRangeForFallback(p)).toBe("0.1–100");
    expect(p.querySelector("[data-pg-min]").value).toBe("0.1");
    expect(p.querySelector("[data-pg-max]").value).toBe("100");
  });

  test("a range the user already narrowed is left exactly alone", () => {
    const p = panel("1", "20");
    expect(T.narrowRangeForFallback(p)).toBe("");
    expect(p.querySelector("[data-pg-min]").value).toBe("1");
    expect(p.querySelector("[data-pg-max]").value).toBe("20");
  });

  test("only the offending end is moved", () => {
    const p = panel("5", "1000");
    expect(T.narrowRangeForFallback(p)).toBe("5–100");
    expect(p.querySelector("[data-pg-min]").value).toBe("5");
  });
});
