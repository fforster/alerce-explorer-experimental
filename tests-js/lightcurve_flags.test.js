/* The forced-photometry quality-flag toggle (services/fp_flags.py).
 *
 * The in-chart control is a clickable "flagged (N)" row in the light curve's
 * own legend. Its label and its very existence come from `countFlaggedRows`,
 * which is the part worth pinning down: it reads the RAW rows rather than the
 * drawn datasets, because hiding flagged points removes them from the
 * datasets. A count taken there would read zero the moment the toggle is on,
 * the legend row would disappear, and there would be no way to switch it back
 * off. These tests lock that property directly.
 */
import { beforeAll, describe, expect, test } from "vitest";
import { loadScript } from "./helpers/load.js";

let T;

beforeAll(() => {
  loadScript("src/static/js/lightcurve.js");
  T = window.__lcTest;
});

const band = (name, steps) => ({
  name,
  points: steps.map((step, i) => ({ mjd: 59000 + i, flux: 100, flag_step: step })),
});

describe("isFlagged", () => {
  test("a truthy step code is a flag", () => {
    for (const step of [1, 2, 3, 4, 5, 6]) {
      expect(T.isFlagged({ flag_step: step })).toBe(true);
    }
  });

  test("null, undefined and 0 are not", () => {
    expect(T.isFlagged({ flag_step: null })).toBe(false);
    expect(T.isFlagged({})).toBe(false);
    // Step codes are 1-based, so 0 is "no flag", not "step zero".
    expect(T.isFlagged({ flag_step: 0 })).toBe(false);
  });
});

describe("countFlaggedRows", () => {
  test("counts flagged forced-photometry rows across bands", () => {
    const chart = {
      $lcRaw: { fpBands: [band("g", [null, 2, 2]), band("r", [6, null])] },
    };
    expect(T.countFlaggedRows(chart)).toBe(3);
  });

  test("counts the cross-survey counterpart's rows too", () => {
    const chart = {
      $lcRaw: { fpBands: [band("g", [2, null])] },
      $lcXRaw: { fpBands: [band("g", [5, 5, null])] },
    };
    expect(T.countFlaggedRows(chart)).toBe(3);
  });

  test("detections are never counted — only forced photometry is flagged", () => {
    const chart = {
      $lcRaw: { bands: [band("g", [2, 2])], fpBands: [band("g", [null])] },
    };
    expect(T.countFlaggedRows(chart)).toBe(0);
  });

  test("zero on a clean object, so the legend row is not rendered at all", () => {
    expect(T.countFlaggedRows({ $lcRaw: { fpBands: [band("g", [null, null])] } })).toBe(0);
  });

  test("survives an empty or half-built chart without throwing", () => {
    expect(T.countFlaggedRows({})).toBe(0);
    expect(T.countFlaggedRows({ $lcRaw: null })).toBe(0);
    expect(T.countFlaggedRows({ $lcRaw: { fpBands: [{ name: "g" }] } })).toBe(0);
  });

  test("the count does NOT come from the drawn datasets", () => {
    // The regression this file exists for: with the toggle on, `data.datasets`
    // holds no flagged point at all. The count must be unmoved by that, or the
    // row vanishes and the toggle becomes one-way.
    const chart = {
      $lcHideFlagged: true,
      $lcRaw: { fpBands: [band("g", [2, 3, null])] },
      data: { datasets: [{ $kind: "fp", data: [{ mjd: 59002, flux: 100 }] }] },
    };
    expect(T.countFlaggedRows(chart)).toBe(2);
  });
});
