/* Candidate navigation — the "‹ #k/n ›" stepper.
 *
 * The bug this exists for: `alt` was a one-way jump. Nothing walked back to
 * the ranked best period, so recovering it meant recomputing. The stepper
 * makes every period the panel can offer a position in ONE rank-ordered
 * list, which is what makes every move reversible — so these tests pin the
 * list, the position, and specifically the ways a position can be LOST.
 */
import { beforeAll, beforeEach, describe, expect, test, vi } from "vitest";
import { loadScript } from "./helpers/load.js";

let T;

beforeAll(() => {
  loadScript("src/static/js/periodogram.js");
  T = window.__pgTest;
});

// The real markup's shape, trimmed to what the stepper and selectPeriod
// touch. selectPeriod walks up from the canvas with closest(), so the canvas
// has to genuinely live inside the panel.
function panelFixture() {
  document.body.innerHTML = `
    <div data-pg-panel data-lc-target="lc-canvas-X">
      <canvas class="periodogram-canvas"></canvas>
      <input data-pg-period />
      <span data-pg-display></span>
      <span data-pg-step class="tw-hidden">
        <button data-pg-prev></button>
        <span data-pg-rank></span>
        <button data-pg-next></button>
      </span>
    </div>`;
  const panel = document.querySelector("[data-pg-panel]");
  return {
    panel,
    canvas: panel.querySelector("canvas"),
    step: panel.querySelector("[data-pg-step]"),
    prev: panel.querySelector("[data-pg-prev]"),
    next: panel.querySelector("[data-pg-next]"),
    rank: panel.querySelector("[data-pg-rank]"),
    display: panel.querySelector("[data-pg-display]"),
  };
}

// Three ranked candidates, best first — and deliberately NOT in period
// order, because the stepper walks the ranking, not the x axis.
const CANDS = [
  { rank: 0, period: 1.7, score: 48000, model: "full", K: 16, y: 0.5 },
  { rank: 1, period: 0.85, score: 47000, model: "box1", K: 4, y: 0.9 },
  { rank: 2, period: 3.4, score: 31000, model: "full", K: 16, y: 0.2 },
];

let F;
beforeEach(() => {
  F = panelFixture();
  window.lcSetFoldPeriod = vi.fn();
});

describe("candIndexFor", () => {
  test("resolves a candidate's own period to its rank", () => {
    T.setCandidates(F.panel, CANDS);
    expect(T.candIndexFor(F.panel, 1.7)).toBe(0);
    expect(T.candIndexFor(F.panel, 0.85)).toBe(1);
    expect(T.candIndexFor(F.panel, 3.4)).toBe(2);
  });

  test("a value a hair off a candidate is NOT that candidate", () => {
    // ×2 of candidate #1 lands at 3.4 here only because the fixture is tidy;
    // on real data the fitted 2P differs from 2×P in the 7th digit. A
    // tolerance loose enough to absorb that would report "#3" for a period
    // that is not candidate #3's fitted value — mislabelling what is folded.
    T.setCandidates(F.panel, CANDS);
    expect(T.candIndexFor(F.panel, 1.7 * (1 + 1e-6))).toBe(-1);
    expect(T.candIndexFor(F.panel, 1.70001)).toBe(-1);
  });

  test("is -1 with no list at all, rather than throwing", () => {
    expect(T.candIndexFor(F.panel, 1.7)).toBe(-1);
  });

  test("drops candidates with a non-positive period", () => {
    T.setCandidates(F.panel, [{ period: 0 }, { period: -1 }, ...CANDS]);
    expect(T.candIndexFor(F.panel, 1.7)).toBe(0);
  });
});

describe("the stepper's label and arrows", () => {
  test("stays hidden when the engine produced fewer than two candidates", () => {
    T.setCandidates(F.panel, [CANDS[0]]);
    expect(F.step.classList.contains("tw-hidden")).toBe(true);
    T.setCandidates(F.panel, []);
    expect(F.step.classList.contains("tw-hidden")).toBe(true);
  });

  test("appears and reads #1/3 once a period is selected", () => {
    T.setCandidates(F.panel, CANDS);
    expect(F.step.classList.contains("tw-hidden")).toBe(false);
    T.stepCandidate(F.panel, +1); // from off-list → #1
    expect(F.rank.textContent).toBe("#1/3");
  });

  test("disables ‹ at the best and › at the worst, never both", () => {
    T.setCandidates(F.panel, CANDS);
    T.stepCandidate(F.panel, +1);
    expect(F.prev.disabled).toBe(true);
    expect(F.next.disabled).toBe(false);
    T.stepCandidate(F.panel, +1);
    T.stepCandidate(F.panel, +1);
    expect(F.rank.textContent).toBe("#3/3");
    expect(F.prev.disabled).toBe(false);
    expect(F.next.disabled).toBe(true);
  });

  test("leaves both arrows live while off the list, so there is a way back", () => {
    T.setCandidates(F.panel, CANDS);
    expect(F.rank.textContent).toBe("—/3");
    expect(F.prev.disabled).toBe(false);
    expect(F.next.disabled).toBe(false);
  });
});

describe("stepping", () => {
  test("walks rank order, not period order", () => {
    T.setCandidates(F.panel, CANDS);
    T.stepCandidate(F.panel, +1);
    expect(F.panel.dataset.pgSelectedPeriod).toBe("1.7");
    T.stepCandidate(F.panel, +1);
    // 0.85 is SHORTER than 1.7: "next" means worse-ranked, not longer.
    expect(F.panel.dataset.pgSelectedPeriod).toBe("0.85");
    T.stepCandidate(F.panel, -1);
    expect(F.panel.dataset.pgSelectedPeriod).toBe("1.7");
  });

  test("clamps at both ends instead of wrapping", () => {
    T.setCandidates(F.panel, CANDS);
    T.stepCandidate(F.panel, +1);
    T.stepCandidate(F.panel, -1);
    T.stepCandidate(F.panel, -1);
    expect(F.rank.textContent).toBe("#1/3");
    for (let i = 0; i < 6; i++) T.stepCandidate(F.panel, +1);
    expect(F.rank.textContent).toBe("#3/3");
  });

  test("from off-list, EITHER arrow returns to the best-ranked", () => {
    // This is the whole point: ×2 / ÷2 / manual entry leave the ranking, and
    // before the stepper existed there was no way back short of recomputing.
    T.setCandidates(F.panel, CANDS);
    for (const delta of [+1, -1]) {
      T.stepCandidate(F.panel, +1);
      T.stepCandidate(F.panel, +1);          // now #2
      T.setCandidates(F.panel, CANDS);       // list unchanged…
      delete F.panel.dataset.pgCandIndex;    // …but the fold moved off it
      T.stepCandidate(F.panel, delta);
      expect(F.panel.dataset.pgSelectedPeriod).toBe("1.7");
      expect(F.rank.textContent).toBe("#1/3");
    }
  });

  test("does nothing at all with no candidates", () => {
    T.stepCandidate(F.panel, +1);
    expect(F.panel.dataset.pgSelectedPeriod).toBeUndefined();
    expect(window.lcSetFoldPeriod).not.toHaveBeenCalled();
  });

  test("folds the main light curve at each step", () => {
    T.setCandidates(F.panel, CANDS);
    T.stepCandidate(F.panel, +1);
    T.stepCandidate(F.panel, +1);
    expect(window.lcSetFoldPeriod.mock.calls).toEqual([
      ["lc-canvas-X", 1.7], ["lc-canvas-X", 0.85],
    ]);
  });
});

describe("the readout", () => {
  test("names the model a candidate was ranked by", () => {
    T.setCandidates(F.panel, CANDS);
    T.stepCandidate(F.panel, +1);
    expect(F.display.textContent).toContain("#1 full K=16");
    T.stepCandidate(F.panel, +1);
    expect(F.display.textContent).toContain("#2 box1 K=4");
  });

  test("carries no rank tag for an off-list period, and the label drops to —", () => {
    T.setCandidates(F.panel, CANDS);
    T.stepCandidate(F.panel, +1);
    expect(F.rank.textContent).toBe("#1/3");
    // What ×2 / ÷2 / manual entry do: land somewhere nobody ranked.
    T.selectPeriod(F.canvas, 0.123);
    expect(F.display.textContent).toBe("P = 0.1230000000 d");
    expect(F.display.textContent).not.toContain("#");
    expect(F.rank.textContent).toBe("—/3");
    expect(F.panel.dataset.pgCandIndex).toBeUndefined();
  });

  test("a selection landing exactly on a candidate regains its rank", () => {
    T.setCandidates(F.panel, CANDS);
    T.selectPeriod(F.canvas, 0.123);
    expect(F.rank.textContent).toBe("—/3");
    T.selectPeriod(F.canvas, 3.4);
    expect(F.rank.textContent).toBe("#3/3");
    expect(F.display.textContent).toContain("#3 full K=16");
  });

  test("describeCandidate omits K when there isn't one", () => {
    expect(T.describeCandidate({ model: "box2", K: 0 })).toBe("box2");
    expect(T.describeCandidate({ model: "full", K: 16 })).toBe("full K=16");
    expect(T.describeCandidate(null)).toBe("");
  });
});

describe("the ranked alternative sits BESIDE the list, not in it", () => {
  // Measured on ZTF17aaansag: fastperiod reports alt_period as 2 x
  // candidates[0].period to the last bit, while the independently FITTED 2P
  // candidate differs at 4.5e-8. Same physical period, two numbers. These are
  // those real values, so a future tolerance change has to argue with data.
  const BEST = 0.7289090302409253;
  const FITTED_2P = 1.4578181264316856;
  const ALT = 1.4578180604818507;           // === BEST * 2

  const LIVE = [
    { rank: 0, period: BEST, score: 48000, model: "full", K: 6, y: 0.5 },
    { rank: 1, period: FITTED_2P, score: 47900, model: "full", K: 16, y: 0.4 },
  ];

  test("alt_period really is 2x the best, and really is not the 2P candidate", () => {
    expect(ALT).toBe(BEST * 2);
    expect(Math.abs(ALT - FITTED_2P) / ALT).toBeGreaterThan(1e-8);
    expect(Math.abs(ALT - FITTED_2P) / ALT).toBeLessThan(1e-6);
  });

  test("so it does not resolve to a rank \u2014 widening the tolerance would lie", () => {
    T.setCandidates(F.panel, LIVE);
    expect(T.candIndexFor(F.panel, ALT)).toBe(-1);
  });

  test("and is named `alt/n` rather than dismissed as off-list", () => {
    F.panel.dataset.pgAltPeriod = String(ALT);
    T.setCandidates(F.panel, LIVE);
    T.selectPeriod(F.canvas, ALT);
    expect(F.rank.textContent).toBe("alt/2");
    expect(F.display.textContent).toBe("P = 1.457818060 d \u00b7 alt");
    expect(F.rank.title).toContain("8th digit");
  });

  test("x2 / manual entry elsewhere still reads \u2014/n, not alt", () => {
    F.panel.dataset.pgAltPeriod = String(ALT);
    T.setCandidates(F.panel, LIVE);
    T.selectPeriod(F.canvas, 0.123);
    expect(F.rank.textContent).toBe("\u2014/2");
    expect(F.display.textContent).not.toContain("alt");
  });

  test("either arrow steps from alt into the list at #1", () => {
    F.panel.dataset.pgAltPeriod = String(ALT);
    T.setCandidates(F.panel, LIVE);
    for (const delta of [+1, -1]) {
      T.selectPeriod(F.canvas, ALT);
      expect(F.rank.textContent).toBe("alt/2");
      T.stepCandidate(F.panel, delta);
      expect(F.rank.textContent).toBe("#1/2");
      expect(F.panel.dataset.pgSelectedPeriod).toBe(String(BEST));
    }
  });

  test("isAltPeriod is false with no alternative on the panel", () => {
    expect(T.isAltPeriod(F.panel, 1.4578180604818507)).toBe(false);
  });

  test("the reported period and candidate #1 DO match, so the panel opens on #1", () => {
    // 6e-11 apart on real data: inside the tolerance, unlike the alt gap.
    T.setCandidates(F.panel, LIVE);
    expect(T.candIndexFor(F.panel, 0.728909030197605)).toBe(0);
  });
});

describe("peakToCandidate", () => {
  test("gives the fallback engine's peaks the server's candidate shape", () => {
    // One list on both engines is what keeps the stepper, the ✕ markers and
    // the colour key from disagreeing about how many candidates there are.
    const peaks = [{ x: 2.0, y: 1.0 }, { x: 1.0, y: 0.4 }];
    const cands = peaks.map(T.peakToCandidate);
    expect(cands).toEqual([
      { rank: 0, period: 2.0, y: 1.0, score: 1.0, model: "gls", K: 4, on_curve: true },
      { rank: 1, period: 1.0, y: 0.4, score: 0.4, model: "gls", K: 4, on_curve: true },
    ]);
    T.setCandidates(F.panel, cands);
    T.stepCandidate(F.panel, +1);
    expect(F.rank.textContent).toBe("#1/2");
  });
});
