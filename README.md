# ALeRCE Explorer (experimental, htmx)

Re-implementation of the ALeRCE Explorer using htmx + FastAPI + Jinja2 + Tailwind,
mirroring the patterns used in the production
[`alercebroker/web-services/multisurveys-apis`](https://github.com/alercebroker/web-services/tree/main/multisurveys-apis).

See `CLAUDE.md` for the overall design, reference implementations, and the
domain-specific traps (survey abstraction, 64-bit OIDs, ZTF→nJy normalization,
GLS periodogram, FITS rendering, etc.). See `RELEASES.md` for a
feature-by-feature comparison against the production ALeRCE explorers
(what is new here vs. parity).

## Status

Slices 1–6 plus radar, position residuals, probability, periodogram,
catsHTM crossmatch, airmass, and **cross-survey LC overlay** are live —
the in-app header now reads "ALeRCE multisurvey explorer". The detail
view renders, in parallel from a single row click: basic info, a Chart.js
light curve (flux/mag, diff/sci, apparent/absolute with Planck-2018
distance modulus, observed/dereddened with Fitzpatrick-1999 Milky-Way
extinction), science/template/difference stamps (in-browser FITS parsing
for LSST, PNG for ZTF), an Aladin Lite sky viewer with spec-z overlays
from 10 VizieR catalogs, a classifier radar, a position-residuals
scatter, and a catsHTM crossmatch panel that prefetches under the page.
LC ↔ stamps ↔ residuals selection is synced and **dispatches to the
right survey's stamp service** for cross-survey clicks.

**Cross-survey overlay.** When the LC arrives the panel cone-searches
the *other* survey at this object's RA/Dec (3″) via `/htmx/lc_xsurvey`
and overlays the matched counterpart on the same chart: LSST detections
render as filled circles, ZTF as filled squares, ZTF FP as apex-down
triangles (LSST FP stays apex-up). The legend groups by `(survey, kind)`
— headers like `LSST det:`, `LSST FP:`, `ZTF det:` toggle the whole
bucket as a unit; disabled bands dim to grey instead of strikethrough.
Visibility survives every Flux/Mag, Diff/Sci, App/Abs, Obs/Der, Fold
toggle via a `(survey, kind, label)` snapshot in `applyModes`. The
matched cross-survey OID surfaces in the basic-info panel as a clickable
link (`/?survey=<other>&oid=<other oid>`). The position-residuals
scatter, periodogram, and CSV download all derive from the live LC and
inherit the legend's visibility — toggling `LSST det:` in the LC
instantly drops every LSST point from the residuals + periodogram input
on the next compute.

**Basic-info panel.** 2-column layout, inline HMS/Deg coord toggle +
copy-icon (green ✓ feedback), Eq ↔ Gal ↔ Ecl coord-system cycler. A
bottom action row groups **Show features** (lazy-loaded modal: version/
band/filter picker + CSV download) and **Other archives**, with the
**Airmass** button on its own row. The feature-extractor version chosen
for the modal default is the same one used to fold the light curve and
to anchor parametric overlays, so the displayed `Multiband_period` and
the folding period can never disagree.

**Periodogram.** Toggles into the position-residuals slot from the LC
toolbar, runs when it opens, and folds the main chart at what it finds.
The search is **fastperiod** running server-side (`GET /htmx/periodogram`):
a compiled multiband C core that generates candidates from the harmonic
periodogram *and* from a separate eclipse channel, then ranks them by exact
Fourier and box model fits penalised by parameter count. The reported period
is therefore **often not the tallest peak** — on a detached eclipsing binary
the tallest peak is usually at half the true period — so the ranked
candidates are drawn on the curve as the explanation, each one clickable,
alongside the alternative in the P/2–P–2P family. A `‹ #k/n ›` stepper
walks that ranking, best first, so wherever a fold came from — a clicked
candidate, `alt`, `×2` — one arrow press reaches the ranking again and
getting back to the best period never needs a recompute. Detections feed it by
default; **+FP** adds forced photometry, and points that failed the
lsst-real quality criteria are never used. Each (survey, band) is its own
channel, so ZTF g and LSST g are not pooled here the way the GP pools them.
fastperiod publishes a Linux x86-64 wheel only; where it is absent the panel
falls back to the original in-browser multi-harmonic GLS
(Schwarzenberg-Czerny 1996; the family of P4J's MHAOV), which at each
frequency jointly fits an NH=4 Fourier model per band by weighted least
squares and sums χ² reductions across bands. Either way the inputs are the
surveys/bands currently visible in the LC legend; the status line lists the
bands actually consumed
(e.g. `LSST: g r · ZTF: g`). Defaults to **Sci mag** input, draws a
dashed reference line at the selected period plus a dotted line at the
feature table's `Multiband_period`, and snaps clicks within 24 px of a
peak. Selecting a period folds the main LC chart in place via
`window.lcSetFoldPeriod` — no separate folded-LC canvas.

**Deferred LC sub-fetches.** The LC htmx render is **detections-only on
the synchronous path** (~2-3 s vs. ~15 s before, when the slow TNS
bridge dominated). Four deferred fragments update the chart in place as
they land: `/htmx/lc_fp` (FP + ZTF v2 mag_corr re-merge → `lcSetBundle`),
`/htmx/lc_features` (Fold + parametric overlays → `lcSetFeatures`),
`/htmx/lc_info` (ra/dec → `lcSetCoords` → ZTF DR + IRSA E(B-V)
auto-fetch), and `/htmx/lc_xsurvey` (cross-survey counterpart →
`lcSetCrossSurvey`). The status strip self-collapses once every loader
has finished, handing the row's vertical space back to the chart. The
TNS lookup runs through a deferred `/htmx/tns_lookup` fragment from the
basic-info panel; on a match it fills the basic-info TNS row and
OOB-populates the LC redshift input via a tiny inline script.

**catsHTM crossmatch panel** prefetches on detail-view load (`hx-trigger=
"load"` instead of on-expand) so opening the collapsible is instant.
**Airmass panel** shares a grid cell with periodogram and position
residuals; mutually exclusive toggles.

**More overlays and tools.** A multi-band **Gaussian-Process** fit (ICM +
wavelength kernel, lazy-loaded via `/htmx/lc_gp`) and **parametric-fit
overlays** (SPM / FLEET / TDE-tail) draw over the LC and re-project through
every active Flux/Mag × Diff/Sci × App/Abs × Obs/Der × Fold toggle — except
that Diff/Sci and Fold change *what is fitted*, not just how it is drawn, so
each of the four combinations is its own fit (a folded difference-flux fit for
a variable star, a phase-space fit of the science curve, …), cached side by
side so switching back is instant. A
per-detection **AVRO metadata viewer** (`/htmx/avro`, ZTF), a **moving-object
detector** (LSST cone-search ±10′ / ±2 hr around the object, plotted in Aladin
to flag contemporaneous trails), **drag-to-resize panels** (persisted, per
object), and a working **Sesame name resolver** in the search form round out
the toolset. **LC data export** is a CSV carrying `survey` / `oid` / `candid`
columns and cross-survey rows, with 64-bit ids double-quoted so they survive
pandas/Excel. Search results paginate **without an upstream count** — the
Next page is inferred from page fullness, so ZTF searches move past page 1
without paying the API's expensive total.

## Install

```bash
# Python deps (Poetry)
poetry install

# Node deps (Tailwind CLI + Vitest/Playwright test tooling)
npm install

# Build the stylesheet (required before first run)
npm run build:css
```

## Run

```bash
poetry run uvicorn src.app:app --reload --port 8000
# or, with tailwind live-rebuild in another terminal:
npm run watch:css
```

Then open http://localhost:8000.

## Test

Three tiers: **pytest** (server services + route fragments, ~326 tests),
**Vitest + jsdom** (pure client-side JS logic, 112 tests), and **Playwright**
(end-to-end browser flows, 10 tests). All three run offline and are wired into
CI (`.github/workflows/tests.yml`).

Python (service layer + route fragments; upstream ALeRCE calls monkeypatched):

```bash
poetry run pytest
# or without poetry
PYTHONPATH=. pytest
```

Client-side JS (pure helpers under `src/static/js/`, run with Vitest + jsdom):

```bash
npm install        # first time, pulls vitest + jsdom
npm run test:js    # one-shot
npm run test:js:watch
```

The JS tests load each IIFE script into a jsdom `window` and assert on the
globals it exposes (see `tests-js/`). Coverage:

- `cosmology.js` — Planck-18 distance modulus
- `coords.js` — RA/Dec + date→MJD parsing
- `dust.js` — galactic latitude
- `lightcurve.js` — `projectPoint` (the Flux/Mag × Diff/Sci × App/Abs ×
  Obs/Der × offset projection), `foldDataset`, per-survey `mjdToUtcString`
  (incl. the LSST TAI offset), the parametric-overlay model evaluators
  (`projectModel`, `projectFluxModel`, `spmFlux_mJy`, `fleetMag`,
  `mjdEnvelope`), marker/label helpers — reached via the `window.__lcTest`
  hook the script exposes for tests
- `periodogram.js` — the fallback engine's multi-harmonic LS core
  (`mhPowerAtFreq` + `makeMhScratch`) and `findTopPeaks`, via
  `window.__pgTest`; the headline test injects a sinusoid of known period and
  confirms it is recovered. `periodogram_server.test.js` covers the input
  selection both engines share: the +FP opt-in, the flagged-point exclusion,
  the ZTF `isdiffpos` sign and the channel list sent to the server
- `selection.js` — cross-panel `setSelectedIdentifier` (state, survey-routed
  stamps dispatch, URL mirroring)
- `radar.js` — probability radar data shaping (`buildData`, `scaleForGroup`
  auto-zoom, `formatTick`, `findGroup`), via `window.__radarTest`
- `airmass.js` — the pure astronomy kit (`_jd`, `_lst`, `_altitude`,
  Pickering `_airmass`, `_angSep`, low-precision Sun/Moon ephemerides,
  `_moonPhase`) checked against textbook physics, via `window.__amTest`
- `specz.js` — the VizieR `parseVOTable` parser, via `window.__speczTest`
- `stamps.js` — the in-browser FITS pipeline + WCS math (`parseFitsHeader`,
  `readFitsImageData` with BZERO/BSCALE, `effectiveCDMatrix` across the CD /
  PC+CDELT / CROTA2 conventions, gnomonic `pixelToWorldTAN`,
  `computeStampFootprint`, `computeNorthAngle`, `zscaleStretch`), exercised
  against a hand-built synthetic FITS buffer, via `window.__stampsTest`

### End-to-end (Tier 3, Playwright)

Browser tests that drive the real app end to end. Beyond search → row click →
detail view → light-curve render, the suite covers the **Flux/Mag toggle**
re-projecting the data, the **periodogram** folding the main chart at its best
peak, **cross-panel selection** (clicking an LC point selects that detection),
a **host redshift** unlocking absolute magnitudes, and **dereddening** via a
manual E(B-V):

```bash
npm install
npx playwright install chromium   # first time
npm run test:e2e
```

These run **fully offline and deterministically**. Upstream ALeRCE/catsHTM
calls are served from recorded fixtures (`tests-e2e/fixtures/upstream/`) via a
record/replay httpx transport (`src/services/replay.py`), switched on for the
test server by `EXPLORER_REPLAY_DIR`. Browser-direct external calls (Aladin
CDN, IRSA dust, VizieR, stamp images) are blocked per-test by the offline
guard in `tests-e2e/helpers.js`; the app degrades gracefully without them.

To refresh the fixtures against the live API (needs network):

```bash
EXPLORER_REPLAY_DIR=tests-e2e/fixtures/upstream EXPLORER_RECORD=1 \
    PYTHONPATH=. python3 scripts/record_e2e_fixtures.py
```

## Layout

```
src/
  app.py                  FastAPI entrypoint
  routes/
    htmx.py               HTMLResponse endpoints (Jinja2 fragments)
    rest.py               JSON endpoints for client-side features
  services/
    survey_config.py      SC() dispatch + per-survey field remapping + extinction_r;
                          mjd_scale ("tai"/"utc") + TAI_MINUS_UTC_SECONDS = 37
                          for LSST midpointMjdTai → UTC conversion
    normalize.py          Raw detection → common schema (ZTF mag→nJy)
    safe_json.py          64-bit-OID-safe JSON parsing for LSST
    alerce_client.py      httpx client for the public ALeRCE API
    replay.py             record/replay httpx transport for the offline E2E suite
                          (no-op unless EXPLORER_REPLAY_DIR is set)
    object_list.py        build_search_params + ZTF↔LSST row normalization +
                          count-free pagination (next page inferred from page
                          fullness on the raw upstream row count, no total)
    object_info.py        Detail-view shaping for the basic-info panel
    avro.py               Per-detection AVRO metadata shaping (ZTF)
    probability.py        Classifier probabilities for the radar panel
    coord_residuals.py    (Δra, Δdec) shape_coord_residuals (now used only via
                          the programmatic API; the UI panel derives client-side
                          from the live LC chart, including cross-survey)
    coordinates.py        ra_to_hms / dec_to_dms / equatorial_to_galactic /
                          equatorial_to_ecliptic
    other_archives.py     External archive URL builders
    classifiers.py        Dedupe + merge classifier/class options
    crossmatch.py         catsHTM crossmatch fetch + per-catalog row shaping
    stamps.py             stamp picker context + per-survey URL templates
                          (stamp_url_templates_by_survey carries __OID__ + __IDENT__
                          placeholders so cross-survey clicks dispatch correctly);
                          _mjd_to_utc(mjd, scale) applies the TAI offset for LSST
    ztf_dr.py             ZTF DR archival cone-search
    lsst_neighbors.py     LSST cone-search (±10′, ±2 hr) for the moving-object /
                          contemporaneous-trail detector plotted in Aladin
    features.py           Feature-table fetch + pick_default_version (strict N.N.N picker,
                          shared with LC fold-period extractor)
    lightcurve.py         get_lightcurve (detections only) + get_lc_fp_bundle (FP +
                          v2 mag_corr re-merge) + get_lc_features_bundle
                          (Multiband_period + parametric_fits, deferred) +
                          get_lc_xsurvey_bundle (object_info → other-survey
                          conesearch (3″) → matched LC + FP for the overlay)
    gp.py                 Multi-band Gaussian-Process fit (ICM + wavelength kernel)
                          for the deferred /htmx/lc_gp overlay
    tns.py                ALeRCE TNS htmx-bridge proxy (now driven by /htmx/tns_lookup)
  templates/              Jinja2 partials, grouped by feature sub-area
                          (basic_information/, features/, object_detail/, lightcurve/,
                           stamps/, aladin/, radar/, coord_residuals/, periodogram/,
                           crossmatch/, airmass/, tns/, search_form/, ...)
                          Deferred LC fragments: lightcurve/lcFpFragment.html.jinja,
                          lightcurve/lcFeaturesFragment.html.jinja,
                          lightcurve/lcInfoFragment.html.jinja,
                          lightcurve/lcXSurveyFragment.html.jinja,
                          tns/tnsLookupFragment.html.jinja
  static/
    css/tailwind.css      Tailwind entry; compiles to main.css
    htmx/htmx.min.js      Self-hosted htmx 1.9.12
    chart-js/             Vendored Chart.js 4.x + zoom/pan plugins
    js/helpers.js         send_form_Data / send_pagination_data / ...
    js/selection.js       Cross-panel selection sync; setSelectedIdentifier(ident,
                          survey, oid) routes the stamps swap by survey so cross-
                          survey clicks hit the matching survey's stamp service
    js/lightcurve.js      Chart.js LC + cycle-button toggles + per-survey markers
                          (LSST=circle, ZTF=square; ZTF FP=apex-down triangle) +
                          (survey, kind, label) visibility memory across toggles +
                          lcSetCrossSurvey / lcSetBundle / lcSetFeatures / lcSetCoords
                          + lc:dataChanged & lc:visibilityChanged custom events;
                          mjdToUtcString(mjd, survey) subtracts TAI−UTC for LSST
    js/stamps.js          FITS + WCS + asinh stretch for LSST stamps;
                          updateStampsForIdentifier(ident, survey, oid) fills
                          __OID__ + __IDENT__ placeholders in per-survey templates
    js/aladin.js          Aladin Lite bootstrap + spec-z overlays
    js/radar.js           Classifier probability radar
    js/coord_residuals.js Position-residuals scatter — derives client-side from the
                          live LC chart's $lcRaw + $lcXRaw, filters by LC legend
                          visibility, re-renders on lc:dataChanged / lc:visibilityChanged
    js/airmass.js         Airmass curve (toggleAirmassPanel from basic-info)
    js/coords.js          Shared client-side coord parsing helpers
    js/object_nav.js      Page-of-OIDs prev/next/back nav in the global header
    js/cosmology.js       Planck-2018 distance modulus
    js/dust.js            IRSA dust-proxy client for E(B-V)
    js/specz.js           VizieR spec-z loader (10 catalogs)
    js/periodogram.js     Period-search panel: calls /htmx/periodogram (fastperiod),
                          falls back to its own multi-harmonic LS (chunked compute,
                          Cholesky solve per frequency per band; folds the main LC).
                          Inputs gated on the LC legend's band/survey visibility
                          (incl. cross-survey) so toggling LC bands changes the
                          periodogram input set on the next compute.
tests/                    pytest suite (service layer + route fragments)
tests-js/                 Vitest + jsdom unit tests for pure client-side JS
                          (window.__*Test hooks; see the Test section)
tests-e2e/                Playwright end-to-end tests + offline replay fixtures
                          (tests-e2e/fixtures/upstream/, helpers.js, specs/)
scripts/
  record_e2e_fixtures.py  Regenerate the E2E fixtures against the live API
```
