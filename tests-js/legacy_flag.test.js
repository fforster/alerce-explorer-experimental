/* LEGACY-DB — delete with src/services/legacy_classifiers.py.
 *
 * `send_legacy_flag` decides whether a panel asks for the retiring classifier
 * DB. It is read by htmx through `hx-vals='js:{...send_legacy_flag()}'`.
 *
 * The regression that makes this file exist: the helper used to take the
 * element as a parameter and read `data-include-legacy` off it. htmx 1.9 does
 * NOT bind `this` to the element when evaluating hx-vals, so that parameter
 * was always undefined and every deep link — the whole reason the flag is in
 * the URL — silently rendered its radar with legacy OFF. Caught only by
 * loading a shared link in production; ticking the checkbox by hand, which is
 * what local testing did, takes the other branch and hides it entirely.
 *
 * So: the no-argument, no-checkbox path is the one that matters here.
 */
import { beforeEach, describe, expect, test } from "vitest";
import { loadScript } from "./helpers/load.js";

beforeEach(() => {
  document.body.innerHTML = "";
  try {
    sessionStorage.clear();
  } catch {}
  loadScript("src/static/js/helpers.js");
});

const flag = () => window.send_legacy_flag();

describe("send_legacy_flag", () => {
  test("reads the server's seed when no checkbox exists yet", () => {
    // A deep link loads the sidebar and the detail panels concurrently, so the
    // radar can fire before #include-legacy is in the DOM.
    document.body.innerHTML = `<div data-include-legacy="1"></div>`;
    expect(flag()).toEqual({ include_legacy: 1 });
  });

  test("a seed of 0 asks for nothing", () => {
    document.body.innerHTML = `<div data-include-legacy="0"></div>`;
    expect(flag()).toEqual({});
  });

  test("takes no element argument, because htmx passes none", () => {
    // Guards the exact regression: if the implementation goes back to reading
    // the seed off a parameter, this fails while everything else still passes.
    expect(window.send_legacy_flag.length).toBe(0);
    document.body.innerHTML = `<div data-include-legacy="1"></div>`;
    expect(window.send_legacy_flag(undefined)).toEqual({ include_legacy: 1 });
  });

  test("the live checkbox wins over the seed", () => {
    document.body.innerHTML = `
      <input type="checkbox" id="include-legacy">
      <div data-include-legacy="1"></div>`;
    expect(flag()).toEqual({});

    document.getElementById("include-legacy").checked = true;
    expect(flag()).toEqual({ include_legacy: 1 });
  });

  test("remembers the checkbox so a survey switch keeps it", () => {
    // LSST renders no checkbox, so returning to ZTF must not lose the flag.
    document.body.innerHTML = `<input type="checkbox" id="include-legacy" checked>`;
    document.getElementById("include-legacy").checked = true;
    expect(flag()).toEqual({ include_legacy: 1 });

    document.body.innerHTML = "";
    expect(flag()).toEqual({ include_legacy: 1 });
  });

  test("defaults to off with no checkbox, no seed and no memory", () => {
    expect(flag()).toEqual({});
  });

  test("send_form_Data carries the flag", () => {
    document.body.innerHTML = `
      <div id="form-search" data-survey="ztf"></div>
      <input type="checkbox" id="include-legacy">`;
    expect(window.send_form_Data().include_legacy).toBeUndefined();

    document.getElementById("include-legacy").checked = true;
    expect(window.send_form_Data().include_legacy).toBe(1);
  });
});
