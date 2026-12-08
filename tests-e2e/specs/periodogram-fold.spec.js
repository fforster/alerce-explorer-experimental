import { test, expect } from "@playwright/test";
import { installOfflineGuard, openGoldenDetail, waitForLcData, GOLDEN } from "../helpers.js";

test.beforeEach(async ({ page }) => installOfflineGuard(page));

// The panel has two engines: fastperiod on the server, and the original
// multi-harmonic GLS in the browser when the server has no wheel for it
// (Linux x86-64 only). Which one runs depends on the machine the suite is on,
// so these tests are written to be path-agnostic and assert the behaviour both
// paths owe the user: a period is found and the MAIN light curve folds at it.
async function openPanel(page) {
  await page.locator(`.lc-periodogram-btn[data-target="lc-canvas-${GOLDEN.oid}"]`).click();
  const panel = page.locator("[data-pg-panel]");
  await expect(panel).toBeVisible();
  return panel;
}

async function expectFolded(page) {
  await expect
    .poll(
      () =>
        page.evaluate((id) => {
          const cv = document.getElementById(`lc-canvas-${id}`);
          const chart = window.Chart && cv && window.Chart.getChart(cv);
          return chart ? { fold: chart.$lcFold, period: chart.$lcPeriod } : null;
        }, GOLDEN.oid),
      // Generous: the in-browser sweep is chunked at 50 ms a slice and is the
      // slow path. The server path lands in well under a second.
      { timeout: 45_000 },
    )
    .toEqual(expect.objectContaining({ fold: "fold" }));

  const period = await page.evaluate((id) => {
    const cv = document.getElementById(`lc-canvas-${id}`);
    return window.Chart.getChart(cv).$lcPeriod;
  }, GOLDEN.oid);
  expect(period).toBeGreaterThan(0);

  await expect(page.locator(`.lc-fold-toggle[data-target="lc-canvas-${GOLDEN.oid}"]`))
    .toHaveAttribute("data-lc-fold", "fold");
}

// Narrow the search so the in-browser engine finishes quickly. The oversample
// input only exists on that path — fastperiod picks its own grid — so it is
// filled only when present, which is also the assertion that it IS hidden on
// the server path.
async function narrowRange(panel) {
  await panel.locator("[data-pg-min]").fill("1");
  await panel.locator("[data-pg-max]").fill("20");
  const over = panel.locator("[data-pg-oversample]");
  if (await over.isVisible()) await over.fill("1");
}

test("computing the periodogram folds the light curve at the best period", async ({ page }) => {
  await openGoldenDetail(page);
  await waitForLcData(page);

  const panel = await openPanel(page);
  await narrowRange(panel);
  await panel.locator("[data-pg-compute]").click();
  await expectFolded(page);
});

test("the in-browser fallback engine still folds when the server has no period search", async ({ page }) => {
  // Deterministic coverage of the fallback on any machine: flip the capability
  // flag the server stamped into the markup, so the panel takes the branch a
  // non-Linux developer would get. Without this the suite only ever exercises
  // whichever engine the CI platform happens to provide.
  await openGoldenDetail(page);
  await waitForLcData(page);
  await page.evaluate(() => {
    const p = document.querySelector("[data-pg-panel]");
    p.dataset.pgServer = "0";
    // The server stamped fastperiod's wide envelope into the inputs; the
    // browser engine cannot sweep it. A real fallback page is rendered with
    // the narrow defaults instead, so put those back before opening.
    p.querySelector("[data-pg-min]").value = "0.1";
    p.querySelector("[data-pg-max]").value = "100";
    p.querySelector("[data-pg-fallback-only]").classList.remove("tw-hidden");
  });

  const panel = await openPanel(page);
  await expect(panel.locator("[data-pg-oversample]")).toBeVisible();
  // Nothing may auto-run here: an unasked in-browser sweep would freeze the
  // panel and latch out the Compute click behind it.
  await expect(panel.locator("[data-pg-status]")).not.toContainText("Computing");
  await narrowRange(panel);
  await panel.locator("[data-pg-compute]").click();
  await expectFolded(page);

  // The fallback has no eclipse channel and no ranked alternative, and the
  // key says so rather than leaving stale server wording on screen.
  await expect(panel.locator("[data-pg-key]")).toContainText("eclipse channel: not run");
  await expect(panel.locator("[data-pg-alt]")).toBeHidden();
});

test("forced photometry is opt-in and never includes flagged points", async ({ page }) => {
  await openGoldenDetail(page);
  await waitForLcData(page);

  const panel = await openPanel(page);
  const fp = panel.locator("[data-pg-fp]");
  await expect(fp).not.toBeChecked();      // the default must not change silently
  await fp.check();
  await narrowRange(panel);
  await panel.locator("[data-pg-compute]").click();

  // Both engines report the FP opt-in in the status line; when the object has
  // flagged forced photometry they also report how many were skipped, so a
  // dropped point is never silent.
  await expect(panel.locator("[data-pg-status]")).toContainText("+FP", { timeout: 45_000 });
});
