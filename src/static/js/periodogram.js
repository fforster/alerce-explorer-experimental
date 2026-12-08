/* Multi-band, multi-harmonic LS periodogram panel.
 *
 * Reads (MJD, flux, eflux) from the live LC chart's `chart.$lcRaw` —
 * never re-fetches data, never holds its own copy. At each frequency,
 * fits *jointly* an NH-harmonic Fourier model per band (own constant +
 * own a_k, b_k for k=1…NH) by weighted least squares, and sums per-band
 * χ² reductions. This is the Schwarzenberg-Czerny 1996 multi-harmonic
 * statistic used by P4J's MHAOV on the production pipeline — strictly
 * better than our previous "sum of single-sinusoid GLS at f, 2f, …" on
 * objects whose true period sits near a yearly window-function alias
 * (the alias frequency carries spurious power at all its harmonics
 * too, so a *sum* of single-sinusoid powers can't break the tie; only a
 * joint fit, where harmonics must phase-lock to the same fundamental,
 * does). Frequency grid is Rayleigh-spaced (`df = 1/(oversample · T)`,
 * matching astropy's autopower convention). Selecting a period folds
 * the *main* LC chart via `window.lcSetFoldPeriod` — no internal folded
 * canvas.
 *
 * Panel toggling: `togglePeriodogramPanel(canvasId)` flips the
 * coord-residuals slot and the periodogram slot's `tw-hidden` classes so
 * they share the same grid cell. The first toggle is also when the
 * periodogram chart can first measure its container — Chart.js needs a
 * resize event after a `display: none → block` transition.
 */
(function () {
  const charts = new WeakMap(); // canvas → Chart instance for the periodogram

  // Three input modes for the GLS:
  //   diff_flux  — difference flux (nJy), the alert-stream native value
  //   sci_flux   — science flux (nJy), when the survey publishes it
  //   sci_mag    — AB magnitude derived from sci_flux (ABZP = 31.4); the
  //                natural domain for variable-star periodicity, where
  //                amplitudes are roughly band-independent
  //
  // Each cycles to the next on the toolbar button.
  const FLUX_MODES = ["diff_flux", "sci_flux", "sci_mag"];
  // Difference flux is fastperiod's native input and what its benchmarks use,
  // so it leads. The panel used to default to sci_mag, which remains a good
  // choice for variable stars and is one click away.
  const DEFAULT_FLUX_MODE = "diff_flux";
  const FLUX_LABELS = { diff_flux: "Diff flux", sci_flux: "Sci flux", sci_mag: "Sci mag" };
  const ABZP_NJY = 31.4;
  const LN10_OVER_2P5 = Math.log(10) / 2.5;

  // Resolve a (survey, bandName) pair to its Chart.js detection dataset and
  // ask the chart whether it's still visible. Visibility is the user's hook
  // for excluding a band/survey from the periodogram: hiding an LC legend
  // entry hides it from us too. Unknown pairs (no matching dataset) are
  // treated as visible — better to include data than to silently drop it.
  // `kind` is "det" or "fp". Matching is on `ds.$band`, NOT `ds.label`:
  // forced-photometry datasets are labelled "g (FP)" while `$band` is plain
  // "g" on both kinds, so label matching would never find an FP dataset.
  function isBandVisible(lcChart, survey, bandName, kind) {
    const datasets = lcChart && lcChart.data && lcChart.data.datasets;
    if (!datasets) return true;
    const want = kind || "det";
    for (let i = 0; i < datasets.length; i++) {
      const ds = datasets[i];
      if (ds.$kind !== want || ds.$survey !== survey) continue;
      if ((ds.$band || ds.label) !== bandName) continue;
      return lcChart.isDatasetVisible(i);
    }
    return true;
  }

  // Flagged forced photometry is NEVER an input, on either engine.
  //
  // Deliberately independent of `chart.$lcHideFlagged`: that legend row is
  // draw-only (domain trap #21), and a fit whose inputs depended on a display
  // toggle would silently change under a user who was only tidying the plot.
  // The server enforces the same rule in lightcurve._iter_points.
  function isUsablePoint(p) {
    return !!p && isFinite(p.mjd) && !p.flag_step;
  }

  // ZTF reports |difference flux|, with the sign in `isdiffpos`; LSST flux is
  // already signed and carries isdiffpos=null. Rectified flux folds every
  // dimming into a brightening, which halves the apparent period of exactly
  // the eclipsing binaries a period search is most often pointed at. The same
  // correction is applied server-side in periodogram.value_and_error.
  function signedDiffFlux(p) {
    return p.flux == null ? null : p.flux * (p.isdiffpos === -1 ? -1 : 1);
  }

  // Every (survey, band) channel the LC is currently showing, with whether
  // its forced photometry is showing too. Both engines derive their input set
  // from this one function, so the server is asked for exactly the channels
  // the in-browser fallback would have used.
  function visibleChannels(lcChart, includeFp) {
    const out = [];
    if (!lcChart) return out;
    const seen = new Set();
    const sources = [];
    if (lcChart.$lcRaw) {
      sources.push({ survey: lcChart.$lcSurvey || "", raw: lcChart.$lcRaw });
    }
    if (lcChart.$lcXRaw && lcChart.$lcXRaw.survey) {
      sources.push({ survey: lcChart.$lcXRaw.survey, raw: lcChart.$lcXRaw });
    }
    for (const src of sources) {
      const names = [];
      for (const b of (src.raw.bands || [])) names.push(b.name);
      // An FP-only band has no detection dataset at all; it still joins when
      // +FP is on, or a band with only forced photometry would be unreachable.
      if (includeFp) for (const b of (src.raw.fpBands || [])) names.push(b.name);
      for (const name of names) {
        if (!name) continue;
        const key = src.survey + ":" + name;
        if (seen.has(key)) continue;
        seen.add(key);
        if (!isBandVisible(lcChart, src.survey, name, "det")) continue;
        out.push({
          survey: src.survey,
          band: name,
          fp: !!includeFp && isBandVisible(lcChart, src.survey, name, "fp"),
        });
      }
    }
    return out;
  }

  // "lsst:g,lsst:r,ztf:g" — sorted and deduped so the client and the server
  // agree on one canonical string, which doubles as the per-variant cache key.
  function channelsParam(channels) {
    return channels.map((c) => `${c.survey}:${c.band}`).sort().join(",");
  }

  function surveyLabel(s) {
    return s === "lsst" ? "LSST" : (s === "ztf" ? "ZTF" : (s || ""));
  }

  function currentMode(panel) {
    return FLUX_MODES.includes(panel.dataset.fluxType)
      ? panel.dataset.fluxType : DEFAULT_FLUX_MODE;
  }

  // Opt-in: forced photometry is off until the user ticks it, so no existing
  // result changes under anyone. Flagged FP is excluded either way.
  function includeFp(panel) {
    return panel.dataset.pgFp === "1";
  }

  // Pull (MJD, value, error) tuples from the LC chart, *grouped by band*
  // and *filtered to the bands currently visible in the LC legend* — that
  // visibility is the user's lever for including/excluding a survey or a
  // band from the multi-harmonic fit. Cross-survey detections (the matched
  // counterpart from $lcXRaw) feed into the same pool, so a click on the
  // LC legend's "LSST:" or "ZTF:" header instantly drops or adds half the
  // input. Each band's inverse-variance-weighted mean is subtracted in
  // place so the residuals are centered; per-band arrays let the GLS fit a
  // separate sinusoid per band at each frequency (see `compute`).
  function getDetDataByBand(lcChart, mode, includeFp) {
    const sources = [];
    const primarySurvey = lcChart.$lcSurvey || "";
    if (lcChart.$lcRaw) {
      sources.push({ survey: primarySurvey, raw: lcChart.$lcRaw });
    }
    if (lcChart.$lcXRaw && lcChart.$lcXRaw.survey) {
      sources.push({ survey: lcChart.$lcXRaw.survey, raw: lcChart.$lcXRaw });
    }
    // One channel per (survey, band): a band's detections and its forced
    // photometry share a bucket, so a single weighted mean is subtracted and
    // the GLS fits the band once — matching what the server hands fastperiod.
    const byChannel = new Map();
    let nFlaggedSkipped = 0;
    for (const src of sources) {
      const groups = [{ bands: src.raw.bands || [], kind: "det" }];
      if (includeFp) groups.push({ bands: src.raw.fpBands || [], kind: "fp" });
      for (const group of groups) {
        for (const band of group.bands) {
          if (!band || !band.name) continue;
          if (!isBandVisible(lcChart, src.survey, band.name, "det")) continue;
          if (group.kind === "fp"
              && !isBandVisible(lcChart, src.survey, band.name, "fp")) continue;
          const key = src.survey + "|" + band.name;
          let bucket = byChannel.get(key);
          if (!bucket) {
            bucket = { mjd: [], val: [], err: [], name: band.name, survey: src.survey };
            byChannel.set(key, bucket);
          }
          for (const p of (band.points || [])) {
            if (p && p.flag_step) { nFlaggedSkipped += 1; continue; }
            if (!isUsablePoint(p)) continue;
            let value, error;
            if (mode === "sci_flux") {
              value = p.sci_flux; error = p.e_sci_flux;
            } else if (mode === "sci_mag") {
              // Convert sci_flux to AB mag; small-error linearization for σ_mag
              // matches the LC panel's mag-error convention.
              if (p.sci_flux == null || !(p.sci_flux > 0)) continue;
              if (p.e_sci_flux == null || !(p.e_sci_flux > 0)) continue;
              value = ABZP_NJY - 2.5 * Math.log10(p.sci_flux);
              error = p.e_sci_flux / p.sci_flux / LN10_OVER_2P5;
            } else {
              // diff_flux (default) — signed, see signedDiffFlux.
              value = signedDiffFlux(p); error = p.e_flux;
            }
            if (value == null || error == null || !(error > 0)) continue;
            bucket.mjd.push(p.mjd); bucket.val.push(value); bucket.err.push(error);
          }
        }
      }
    }
    const bands = [];
    bands.nFlaggedSkipped = nFlaggedSkipped;
    {
      for (const bucket of byChannel.values()) {
        const { mjd, val, err } = bucket;
        const band = { name: bucket.name };
        const src = { survey: bucket.survey };
        if (mjd.length === 0) continue;
        // Inverse-variance weighted mean for this channel. The fallback's
        // basis needs centred residuals; fastperiod fits its own per-band
        // constant instead, which is the one place the two engines
        // legitimately preprocess differently.
        let wSum = 0, wvSum = 0;
        for (let i = 0; i < val.length; i++) {
          const w = 1 / (err[i] * err[i]);
          wSum += w; wvSum += w * val[i];
        }
        const bandMean = wSum > 0 ? wvSum / wSum : 0;
        const resid = new Float64Array(val.length);
        for (let i = 0; i < val.length; i++) resid[i] = val[i] - bandMean;
        bands.push({
          mjd: Float64Array.from(mjd),
          resid,
          err: Float64Array.from(err),
          name: band.name || "",
          survey: src.survey,
          label: `${surveyLabel(src.survey)} ${band.name || ""}`.trim(),
        });
      }
    }
    return bands;
  }

  // " (+FP)" / " (+FP, 7 flagged skipped)" — appended to the band list so the
  // status line accounts for every point the user might expect to see. A
  // silent drop is how someone ends up puzzled that the count doesn't add up.
  function fpSuffix(panel, bandData) {
    if (!includeFp(panel)) return "";
    const n = (bandData && bandData.nFlaggedSkipped) || 0;
    return n ? ` (+FP, ${n} flagged skipped)` : " (+FP)";
  }

  // "LSST: g r · ZTF: g" — used in the status line so the user can see at a
  // glance which bands the just-finished compute actually consumed.
  function describeBands(bandData) {
    if (!bandData.length) return "";
    const order = new Map();
    for (const b of bandData) {
      if (!order.has(b.survey)) order.set(b.survey, []);
      order.get(b.survey).push(b.name);
    }
    const surveyOrder = ["lsst", "ztf", ...Array.from(order.keys()).filter((s) => s !== "lsst" && s !== "ztf")];
    const parts = [];
    for (const s of surveyOrder) {
      const names = order.get(s);
      if (!names || !names.length) continue;
      parts.push(`${surveyLabel(s) || "?"}: ${names.join(" ")}`);
    }
    return parts.join(" · ");
  }

  function setStatus(panel, msg, kind) {
    const el = panel.querySelector("[data-pg-status]");
    if (!el) return;
    el.textContent = msg || "";
    el.classList.remove("tw-text-text-muted", "tw-text-accent", "tw-text-red-400");
    el.classList.add(
      kind === "error" ? "tw-text-red-400"
      : kind === "busy" ? "tw-text-accent"
      : "tw-text-text-muted"
    );
  }

  // Find top-N peaks in the periodogram, with parabolic refinement and a
  // 5%-of-period-ratio min separation so harmonics of the same fundamental
  // don't crowd the list.
  function findTopPeaks(frequencies, power, n, df) {
    const indices = power.map((_, i) => i).sort((a, b) => power[b] - power[a]);
    const peaks = [];
    const minSep = 0.05;
    for (const idx of indices) {
      if (peaks.length >= n) break;
      let refined = frequencies[idx];
      if (df != null && idx > 0 && idx < frequencies.length - 1) {
        const a = power[idx - 1], b = power[idx], c = power[idx + 1];
        const denom = a - 2 * b + c;
        if (Math.abs(denom) >= 1e-12) {
          refined = frequencies[idx] + df * 0.5 * (a - c) / denom;
        }
      }
      const period = 1.0 / refined;
      let tooClose = false;
      for (const p of peaks) {
        const ratio = period / p.x;
        if (ratio > 1 - minSep && ratio < 1 + minSep) { tooClose = true; break; }
      }
      if (!tooClose) peaks.push({ x: period, y: power[idx] });
    }
    return peaks;
  }

  function isClickableDataset(chart, idx) {
    const ds = chart && chart.data && chart.data.datasets[idx];
    return !!(ds && ds.$pgClickable);
  }

  // Height for the alternative-period marker: read off the curve, like the
  // candidates, because alt_period's score is in different units again.
  function altHeight(bundle) {
    const match = (bundle.candidates || []).find(
      (c) => Math.abs(c.period - bundle.alt_period) / bundle.alt_period < 1e-6);
    if (match) return match.y;
    const pgm = bundle.periodogram || { period: [], power: [] };
    let best = 0.02, bestD = Infinity;
    for (let i = 0; i < pgm.period.length; i++) {
      const d = Math.abs(Math.log(pgm.period[i]) - Math.log(bundle.alt_period));
      if (d < bestD) { bestD = d; best = pgm.power[i]; }
    }
    return best;
  }

  // The fallback engine's renderer: synthesise the same bundle shape the
  // server sends, so there is exactly ONE drawing path and the two engines
  // cannot drift apart visually.
  function renderPeriodogramChart(canvas, frequencies, power, topPeaks) {
    // `frequencies`/`power` arrive as Float64Array. Calling `.map()` on a
    // typed array coerces non-numeric returns to NaN, which would silently
    // erase the whole line dataset — build the arrays with explicit loops.
    const period = new Array(frequencies.length);
    const pw = new Array(frequencies.length);
    for (let i = 0; i < frequencies.length; i++) {
      period[i] = 1.0 / frequencies[i];
      pw[i] = power[i];
    }
    renderBundle(canvas, {
      available: true,
      method: "Multi-harmonic GLS (in-browser)",
      periodogram: { period, power: pw },
      // The fallback has no eclipse channel and no ranked alternative: its
      // peaks ARE its candidates, which is exactly the limitation fastperiod
      // removes. Drawn the same way so the panel reads identically.
      dip_periodogram: null,
      alt_period: null,
      candidates: (topPeaks || []).map(peakToCandidate),
    });
  }

  function renderBundle(canvas, bundle) {
    const prior = charts.get(canvas);
    if (prior) prior.destroy();
    const pgm = (bundle && bundle.periodogram) || { period: [], power: [] };
    const data = new Array(pgm.period.length);
    for (let i = 0; i < pgm.period.length; i++) {
      data[i] = { x: pgm.period[i], y: pgm.power[i] };
    }
    const dipRaw = bundle && bundle.dip_periodogram;
    const dipData = dipRaw ? dipRaw.period.map(
      (x, i) => ({ x, y: dipRaw.power[i] })) : null;
    const candData = (bundle.candidates || []).map((c) => ({
      x: c.period, y: c.y, $cand: c,
    }));
    const altData = bundle.alt_period > 0
      ? [{ x: bundle.alt_period, y: altHeight(bundle) }] : [];
    // Draw a dashed vertical line at the currently-selected period so the
    // user can see what's pinned without hunting for the peak label. The
    // line is read from `chart.$selectedPeriod` (set by `selectPeriod`)
    // and erased when that's null.
    const verticalSelectedPlugin = {
      id: "pgVerticalSelected",
      afterDatasetsDraw(c) {
        const period = c.$selectedPeriod;
        if (!(period > 0)) return;
        const xScale = c.scales.x;
        const yScale = c.scales.y;
        const x = xScale.getPixelForValue(period);
        if (!isFinite(x) || x < xScale.left || x > xScale.right) return;
        const ctx = c.ctx;
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(x, yScale.top);
        ctx.lineTo(x, yScale.bottom);
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = "#f85149cc";
        ctx.setLineDash([4, 4]);
        ctx.stroke();
        ctx.restore();
      },
    };

    // Draw the feature-table Multiband_period (if any) as a second
    // labeled reference line, distinct color, so the user can compare
    // the GLS peak we found against what the ZTF pipeline reports. The
    // value is read once at chart-construction time from the LC Fold
    // button's `data-lc-period` (the canonical place we stash it).
    const verticalPipelinePlugin = {
      id: "pgVerticalPipeline",
      afterDatasetsDraw(c) {
        const period = c.$pipelinePeriod;
        if (!(period > 0)) return;
        const xScale = c.scales.x;
        const yScale = c.scales.y;
        const x = xScale.getPixelForValue(period);
        if (!isFinite(x) || x < xScale.left || x > xScale.right) return;
        const ctx = c.ctx;
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(x, yScale.top);
        ctx.lineTo(x, yScale.bottom);
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = "#d29922cc";
        ctx.setLineDash([2, 3]);
        ctx.stroke();
        // "Pipeline" label, rotated 90° so it sits beside the line.
        ctx.setLineDash([]);
        ctx.fillStyle = "#d29922";
        ctx.font = "10px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.translate(x + 3, yScale.top + 4);
        ctx.rotate(Math.PI / 2);
        ctx.textBaseline = "alphabetic";
        ctx.fillText("Pipeline", 0, 0);
        ctx.restore();
      },
    };

    const chart = new Chart(canvas.getContext("2d"), {
      type: "scatter",
      data: {
        datasets: [
          {
            label: bundle.method || "Periodogram",
            data,
            borderColor: "#1976d2",
            backgroundColor: "#1976d222",
            pointRadius: 0,
            pointHitRadius: 0,
            showLine: true,
            borderWidth: 1.5,
          },
          // The eclipse (dip-event) channel, when it ran. OMITTED rather than
          // added-and-hidden, so the colour key below can honestly say the
          // channel did not run instead of showing a legend for an empty
          // trace. Violet because blue, red and amber are already spoken for
          // by the curve, the selection and the pipeline line.
          ...(dipData ? [{
            label: "Eclipse channel",
            data: dipData,
            borderColor: "#a371f7",
            backgroundColor: "#a371f722",
            pointRadius: 0,
            pointHitRadius: 0,
            showLine: true,
            borderWidth: 1.2,
          }] : []),
          {
            // Ranked candidates. `pointHitRadius` is generous (24 px) so
            // clicking *near* one snaps to its exact period rather than the
            // slightly-off x under the cursor — important on a log axis where
            // small pixel offsets are big period offsets.
            //
            // These are the point of the panel: the chosen period is often
            // NOT the tallest peak, because candidates are ranked by exact
            // model fits rather than by height. Drawing them is how a user
            // sees why a shorter, taller peak lost.
            label: "Candidates",
            data: candData,
            borderColor: "#f85149",
            backgroundColor: "#f8514988",
            pointRadius: 5,
            pointHitRadius: 24,
            pointStyle: "crossRot",
            pointBorderWidth: 2,
            showLine: false,
            $pgClickable: true,
          },
          ...(altData.length ? [{
            label: "Alternative",
            data: altData,
            borderColor: "#58a6ff",
            backgroundColor: "#58a6ff88",
            pointRadius: 7,
            pointHitRadius: 24,
            pointStyle: "star",
            pointBorderWidth: 2,
            showLine: false,
            $pgClickable: true,
          }] : []),
        ],
      },
      plugins: [verticalSelectedPlugin, verticalPipelinePlugin],
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: "nearest", axis: "x", intersect: false },
        scales: {
          x: {
            type: "logarithmic",
            title: { display: true, text: "Period (days)", color: "#a6a6a6", font: { size: 10 } },
            ticks: { color: "#6e6e6e", font: { size: 9 } },
            grid: { color: "#2c2c2c" },
          },
          y: {
            min: 0, max: 1.1,
            title: {
              display: true,
              // Both engines normalise to [0, 1] — fastperiod reports a
              // fractional chi-squared reduction, the fallback a normalised
              // multi-harmonic score — so one axis serves both.
              text: bundle.method && bundle.method.indexOf("fastperiod") === 0
                ? "Δχ² fraction" : "MH-GLS score",
              color: "#a6a6a6", font: { size: 10 },
            },
            ticks: { color: "#6e6e6e", font: { size: 9 } },
            grid: { color: "#2c2c2c" },
          },
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            enabled: true, mode: "nearest", axis: "x", intersect: false,
            callbacks: {
              label: (ctx) => {
                const p = ctx.raw.x.toPrecision(8);
                return ctx.datasetIndex === 1
                  ? `Peak #${ctx.dataIndex + 1}: P = ${p} d`
                  : `P = ${p} d`;
              },
            },
          },
          zoom: {
            zoom: {
              wheel: { enabled: true, speed: 0.1 },
              pinch: { enabled: true },
              drag: { enabled: true, modifierKey: "shift" },
              mode: "xy",
            },
            pan: { enabled: true, mode: "xy", modifierKey: "ctrl" },
          },
        },
        onHover(evt, _active, c) {
          // Pointer cursor when hovering near a peak (within its enlarged
          // hit radius). Lets users see they can click to snap-select.
          const peakHits = c.getElementsAtEventForMode(
            evt, "point", { intersect: true }, false,
          ).filter((e) => isClickableDataset(c, e.datasetIndex));
          c.canvas.style.cursor = peakHits.length > 0 ? "pointer" : "crosshair";
        },
        onClick(evt) {
          // Prefer a marker under the cursor (intersect-true honours the
          // 24 px pointHitRadius). Candidates and the alternative are both
          // clickable; the bare curve still folds where you click, as a
          // manual override for anything the ranking didn't consider.
          const peakHits = chart.getElementsAtEventForMode(
            evt, "point", { intersect: true }, false,
          ).filter((e) => isClickableDataset(chart, e.datasetIndex));
          if (peakHits.length > 0) {
            const hit = peakHits[0];
            const peak = chart.data.datasets[hit.datasetIndex].data[hit.index];
            if (peak && peak.x > 0) {
              selectPeriod(canvas, peak.x);
              return;
            }
          }
          const xScale = chart.scales.x;
          const xPixel = evt.native.offsetX;
          const period = xScale.getValueForPixel(xPixel);
          if (period > 0) selectPeriod(canvas, period);
        },
      },
    });
    canvas.addEventListener("dblclick", () => chart.resetZoom && chart.resetZoom());
    // Look up the feature-table Multiband_period from the LC Fold button
    // so the verticalPipelinePlugin can draw it. The button is only
    // rendered when the server found a positive period (ZTF only).
    const panel = canvas.closest("[data-pg-panel]");
    const lcCanvasId = panel && panel.dataset.lcTarget;
    if (lcCanvasId) {
      const foldBtn = document.querySelector(
        `.lc-fold-toggle[data-target="${lcCanvasId}"]`,
      );
      const pipelineP = foldBtn ? parseFloat(foldBtn.dataset.lcPeriod) : NaN;
      if (isFinite(pipelineP) && pipelineP > 0) chart.$pipelinePeriod = pipelineP;
    }
    charts.set(canvas, chart);
  }

  // Pin the period: update the panel display, the manual-period input,
  // and fold the main LC chart at the selected period via the public
  // hook (lcSetFoldPeriod).
  function selectPeriod(canvas, period) {
    if (!(period > 0)) return;
    const panel = canvas.closest("[data-pg-panel]");
    if (!panel) return;
    panel.dataset.pgSelectedPeriod = String(period);
    const input = panel.querySelector("[data-pg-period]");
    if (input) input.value = period.toPrecision(15);
    // Where this period sits in the ranking, if anywhere. Resolved HERE, in
    // the one function every selection path funnels through, so a marker
    // click, the alt button and the stepper cannot disagree about which
    // candidate is current.
    const idx = candIndexFor(panel, period);
    if (idx >= 0) panel.dataset.pgCandIndex = String(idx);
    else delete panel.dataset.pgCandIndex;
    paintStepper(panel);
    const display = panel.querySelector("[data-pg-display]");
    if (display) {
      const cands = panel.$pgCands || [];
      const tag = idx >= 0
        ? ` \u00b7 #${idx + 1} ${describeCandidate(cands[idx])}`
        : (isAltPeriod(panel, period) ? " \u00b7 alt" : "");
      display.textContent = `P = ${period.toPrecision(10)} d${tag}`;
    }
    // Move the dashed vertical reference line.
    const chart = charts.get(canvas);
    if (chart) {
      chart.$selectedPeriod = period;
      chart.update("none");
    }
    const lcCanvasId = panel.dataset.lcTarget;
    if (lcCanvasId && window.lcSetFoldPeriod) window.lcSetFoldPeriod(lcCanvasId, period);
  }

  // Reusable scratch buffers for the multi-harmonic normal-equation solve,
  // allocated once and shared across every frequency and band so the hot loop
  // never allocates. phi[0] is the constant basis term and stays 1.
  function makeMhScratch(NH) {
    const DIM = 2 * NH + 1; // [c, a₁, b₁, a₂, b₂, …, a_NH, b_NH]
    const phi = new Float64Array(DIM);
    phi[0] = 1;
    return {
      DIM,
      M: new Float64Array(DIM * DIM),
      v: new Float64Array(DIM),
      yvec: new Float64Array(DIM),
      phi,
    };
  }

  // Joint multi-harmonic least-squares χ²-reduction at a single angular
  // frequency ω, summed across bands (Schwarzenberg-Czerny 1996). Pure: no
  // DOM, no time budget — extracted from compute()'s chunked loop so that loop
  // and the unit tests (inject a sinusoid, recover its period) share one
  // implementation. Each band entry needs {dt, w, resid} typed arrays; pass a
  // scratch object from makeMhScratch(NH). Solves the symmetric positive-
  // definite normal equations M·p = v by in-place Cholesky and returns ‖L⁻¹v‖²
  // (no need to back-solve for p).
  function mhPowerAtFreq(bandData, omega, NH, scratch) {
    const { DIM, M, v, yvec, phi } = scratch;
    let total = 0;
    for (const b of bandData) {
      const N = b.dt.length;
      const w = b.w, dt = b.dt, resid = b.resid;
      M.fill(0);
      v.fill(0);

      // Build M (upper triangle) and v.
      for (let i = 0; i < N; i++) {
        const t = dt[i];
        const c1 = Math.cos(omega * t);
        const s1 = Math.sin(omega * t);
        phi[1] = c1; phi[2] = s1;
        let cPrev = 1, sPrev = 0, cCur = c1, sCur = s1;
        for (let k = 2; k <= NH; k++) {
          const cNew = 2 * c1 * cCur - cPrev;
          const sNew = 2 * c1 * sCur - sPrev;
          cPrev = cCur; sPrev = sCur;
          cCur = cNew; sCur = sNew;
          phi[2 * k - 1] = cCur;
          phi[2 * k] = sCur;
        }

        const wi = w[i];
        const wri = wi * resid[i];
        for (let j = 0; j < DIM; j++) {
          const wpj = wi * phi[j];
          v[j] += wri * phi[j];
          for (let kk = j; kk < DIM; kk++) {
            M[j * DIM + kk] += wpj * phi[kk];
          }
        }
      }

      // Mirror to lower triangle, then in-place Cholesky.
      for (let j = 0; j < DIM; j++) {
        for (let kk = 0; kk < j; kk++) {
          M[j * DIM + kk] = M[kk * DIM + j];
        }
      }
      let valid = true;
      for (let j = 0; j < DIM; j++) {
        let s = M[j * DIM + j];
        for (let kk = 0; kk < j; kk++) {
          const lkk = M[j * DIM + kk];
          s -= lkk * lkk;
        }
        if (!(s > 1e-14)) { valid = false; break; }
        const Ljj = Math.sqrt(s);
        M[j * DIM + j] = Ljj;
        const inv = 1 / Ljj;
        for (let r = j + 1; r < DIM; r++) {
          let sum = M[r * DIM + j];
          for (let kk = 0; kk < j; kk++) {
            sum -= M[r * DIM + kk] * M[j * DIM + kk];
          }
          M[r * DIM + j] = sum * inv;
        }
      }
      if (!valid) continue;

      // Forward solve L·y = v ; χ² reduction = ‖y‖².
      let red = 0;
      for (let j = 0; j < DIM; j++) {
        let sum = v[j];
        for (let kk = 0; kk < j; kk++) sum -= M[j * DIM + kk] * yvec[kk];
        const yj = sum / M[j * DIM + j];
        yvec[j] = yj;
        red += yj * yj;
      }
      total += red;
    }
    return total;
  }

  // The in-browser multi-harmonic GLS. This was the only engine; it is now
  // the FALLBACK, run when the server could not import fastperiod (which has
  // no wheel off Linux x86-64) or when the server call failed. Everything
  // below the data gathering is unchanged, and tests-js/periodogram.test.js
  // still pins its numerics.
  async function computeLocal(panel) {
    if (panel.dataset.pgRunning === "1") return;
    const lcCanvasId = panel.dataset.lcTarget;
    const lcChart = window.lcGetChart && window.lcGetChart(lcCanvasId);
    if (!lcChart) {
      setStatus(panel, "Light curve not ready.", "error");
      return;
    }
    const mode = currentMode(panel);
    const bandData = getDetDataByBand(lcChart, mode, includeFp(panel));
    if (bandData.length === 0) {
      setStatus(
        panel,
        `No bands selected — toggle bands on in the Light curve legend.`,
        "error",
      );
      return;
    }
    const nPts = bandData.reduce((s, b) => s + b.mjd.length, 0);
    if (nPts < 5) {
      setStatus(
        panel,
        `Need ≥5 ${FLUX_LABELS[mode]} points across visible bands (have ${nPts}; bands: ${describeBands(bandData)}).`,
        "error",
      );
      return;
    }
    const minP = parseFloat(panel.querySelector("[data-pg-min]").value) || 0.1;
    const maxP = parseFloat(panel.querySelector("[data-pg-max]").value) || 100;
    const oversample = Math.max(
      1,
      parseInt(panel.querySelector("[data-pg-oversample]").value, 10) || 5,
    );

    // Global time baseline (Rayleigh resolution uses the full span across
    // all bands), and per-band weights / time offsets. We center times on
    // the global tMin so trig arguments stay small.
    let tMin = Infinity, tMax = -Infinity;
    for (const b of bandData) {
      for (let i = 0; i < b.mjd.length; i++) {
        const t = b.mjd[i];
        if (t < tMin) tMin = t;
        if (t > tMax) tMax = t;
      }
    }
    const T = tMax - tMin;
    if (!(T > 0)) {
      setStatus(panel, "Time baseline is zero — can't compute.", "error");
      return;
    }
    for (const b of bandData) {
      const N = b.mjd.length;
      b.dt = new Float64Array(N);
      b.w = new Float64Array(N);
      for (let i = 0; i < N; i++) {
        b.dt[i] = b.mjd[i] - tMin;
        b.w[i] = 1.0 / (b.err[i] * b.err[i]);
      }
    }

    const minFreq = 1 / maxP;
    const maxFreq = 1 / minP;
    const df = 1 / (oversample * T);
    const nFreq = Math.ceil((maxFreq - minFreq) / df);

    panel.dataset.pgRunning = "1";
    const nBands = bandData.length;
    const bandDesc = describeBands(bandData) + fpSuffix(panel, bandData);
    setStatus(
      panel,
      `Computing ${nFreq.toLocaleString()} freqs · ${bandDesc}…`,
      "busy",
    );

    // Yield once so the busy message paints before the heavy loop.
    await new Promise((r) => setTimeout(r, 0));

    const freqArr = new Float64Array(nFreq);
    const power = new Float64Array(nFreq);

    // Multi-band, multi-harmonic least-squares periodogram (Schwarzenberg-
    // Czerny 1996; the same family P4J's MHAOV uses on the production
    // pipeline). At each frequency ω = 2πf, fit per band:
    //   y_b(t) = c_b + Σ_{k=1..NH} [a_{k,b} cos(kωt) + b_{k,b} sin(kωt)]
    // by weighted least squares, then sum χ² reductions across bands.
    //
    // Why this beats the previous "MH-summed" heuristic (sum of single-
    // sinusoid GLS at f, 2f, …, 6f): the same observing window aliases
    // *each harmonic independently*, so an alias frequency carries
    // spurious power at all its own harmonics too — the sum can't tell
    // a true fundamental from a window alias. A joint multi-harmonic
    // FIT only accumulates power when harmonics are phase-coherent with
    // the same fundamental, which is exactly the discrimination needed
    // to break yearly window aliases (the failure mode for ZTF20acuwouz
    // and similar long-baseline ZTF objects).
    //
    // Numerics: solve dim×dim symmetric positive-definite normal
    // equations M·p = v by in-place Cholesky (M = L Lᵀ), then forward-
    // solve L·y = v. The χ² reduction is ‖y‖² (no need to back-solve
    // for p — vᵀ p = vᵀ M⁻¹ v = ‖L⁻¹v‖²). Per-point trig basis built by
    // Chebyshev recurrence (cos((k+1)x) = 2 cos(x) cos(kx) − cos((k−1)x))
    // so each point costs only one cos+sin and (NH−1)·4 muladds. Chunked
    // so the busy message repaints every ~50 ms.
    const NH = 4;
    const scratch = makeMhScratch(NH);

    const CHUNK_MS = 50;
    let fi = 0;
    while (fi < nFreq) {
      const chunkStart = performance.now();
      while (fi < nFreq && performance.now() - chunkStart < CHUNK_MS) {
        const freq = minFreq + fi * df;
        const omega = 2 * Math.PI * freq;
        const total = mhPowerAtFreq(bandData, omega, NH, scratch);
        freqArr[fi] = freq;
        power[fi] = total;
        fi++;
      }
      setStatus(panel, `Computing… ${Math.round((fi / nFreq) * 100)}%`, "busy");
      await new Promise((r) => setTimeout(r, 0));
    }

    // Normalize the joint multi-harmonic LS χ²-reduction to [0, 1] for
    // display. (No second-pass MH summation: the per-frequency power
    // already includes all NH harmonics, jointly fit.)
    let maxPow = -Infinity;
    for (let i = 0; i < power.length; i++) if (power[i] > maxPow) maxPow = power[i];
    const normMH = new Float64Array(nFreq);
    for (let i = 0; i < nFreq; i++) normMH[i] = maxPow > 0 ? power[i] / maxPow : 0;

    // Parabolic peak refinement on the MH-score curve.
    function refine(idx) {
      if (idx <= 0 || idx >= freqArr.length - 1) return freqArr[idx];
      const a = normMH[idx - 1], b = normMH[idx], c = normMH[idx + 1];
      const denom = a - 2 * b + c;
      if (Math.abs(denom) < 1e-12) return freqArr[idx];
      return freqArr[idx] + df * 0.5 * (a - c) / denom;
    }
    let bestIdx = 0;
    for (let i = 1; i < normMH.length; i++) if (normMH[i] > normMH[bestIdx]) bestIdx = i;
    const bestFreq = refine(bestIdx);
    const bestPeriod = 1 / bestFreq;
    const peaks = findTopPeaks(Array.from(freqArr), Array.from(normMH), 5, df);

    const canvas = panel.querySelector("canvas.periodogram-canvas");
    if (canvas) renderPeriodogramChart(canvas, freqArr, normMH, peaks);
    // The fallback has no ranked alternative and no eclipse channel; the key
    // and the hidden alt button say so rather than leaving stale server state
    // on screen after a mid-session fallback.
    paintAltButton(panel, null);
    paintKey(panel, {
      candidates: peaks, alt_period: null, dip_periodogram: null,
      thinned: false, periodogram: { period: [] },
    });
    setCandidates(panel, peaks.map(peakToCandidate));
    selectPeriod(canvas, bestPeriod);

    setStatus(
      panel,
      `Done · ${nFreq.toLocaleString()} freqs · ${nPts} pts (${FLUX_LABELS[mode]}) · ${bandDesc}`,
      null,
    );
    panel.dataset.pgRunning = "0";
  }

  // ------------------------------------------------------------------
  // Server engine (services/periodogram.py, fastperiod)
  // ------------------------------------------------------------------

  // Dispatch. `data-pg-server` is stamped by the template from the server's
  // own capability check, so when fastperiod is absent the client never makes
  // a call it knows will fail — the fallback costs no round trip.
  async function compute(panel) {
    // The server path has NO global in-flight latch. The panel auto-runs when
    // it opens, so a user who immediately ticks +FP and hits Compute would
    // otherwise have the click silently swallowed by a request that is still
    // out — and then watch the earlier result paint over their change. Each
    // call instead issues its own request under its own key; a response whose
    // key is no longer wanted is cached and not drawn (see pgSetResult), and
    // an identical request already in flight is deduped below.
    //
    // The in-browser sweep keeps the latch: it is a chunked loop over shared
    // panel state and genuinely is not reentrant.
    if (panel.dataset.pgServer === "1") return computeServer(panel);
    if (panel.dataset.pgRunning === "1") return;
    return computeLocal(panel);
  }

  // What the panel is currently asking for. The server rebuilds the same
  // string from the parameters it echoes back, and a response whose key no
  // longer matches is cached but not drawn.
  //
  // This matters more here than for an overlay: selectPeriod FOLDS the user's
  // main light curve, so a stale reply would re-fold at a period belonging to
  // inputs they have already changed — and every input (flux mode, +FP, the
  // LC legend) is changeable while a request is in flight.
  function pgDesiredKey(panel, lcChart) {
    const chans = visibleChannels(lcChart, includeFp(panel));
    return [
      currentMode(panel),
      readNum(panel, "[data-pg-min]", 0.025),
      readNum(panel, "[data-pg-max]", 1000),
      includeFp(panel) ? "fp:1" : "fp:0",
      channelsParam(chans),
    ].join("|");
  }

  // Rebuilt from the bundle's OWN echoed fields, never from a shared loading
  // flag — the same discipline the GP overlay uses for its fold/kernel echo.
  function pgBundleKey(bundle) {
    return [
      bundle.mode || "",
      Number(bundle.pmin),
      Number(bundle.pmax),
      bundle.include_fp ? "fp:1" : "fp:0",
      bundle.channels || "",
    ].join("|");
  }

  function readNum(panel, sel, dflt) {
    const el = panel.querySelector(sel);
    const v = el ? parseFloat(el.value) : NaN;
    return isFinite(v) && v > 0 ? v : dflt;
  }

  async function computeServer(panel) {
    const lcCanvasId = panel.dataset.lcTarget;
    const lcChart = window.lcGetChart && window.lcGetChart(lcCanvasId);
    if (!lcChart) {
      setStatus(panel, "Light curve not ready.", "error");
      return;
    }
    const chans = visibleChannels(lcChart, includeFp(panel));
    if (!chans.length) {
      setStatus(panel,
        "No bands selected — toggle bands on in the Light curve legend.",
        "error");
      return;
    }
    const want = pgDesiredKey(panel, lcChart);

    const cache = panel.$pgCache || (panel.$pgCache = {});
    if (cache[want]) {           // the user's back-and-forth, served locally
      panel.dataset.pgWantKey = want;
      applyBundle(panel, cache[want]);
      return;
    }

    const base = panel.dataset.pgUrl;
    if (!base) return fallbackOnce(panel, "No period-search endpoint.");
    const url = base
      + "&mode=" + encodeURIComponent(currentMode(panel))
      + "&pmin=" + encodeURIComponent(readNum(panel, "[data-pg-min]", 0.025))
      + "&pmax=" + encodeURIComponent(readNum(panel, "[data-pg-max]", 1000))
      + "&include_fp=" + (includeFp(panel) ? "true" : "false")
      + "&channels=" + encodeURIComponent(channelsParam(chans));

    const inflight = panel.$pgInflight || (panel.$pgInflight = new Set());
    if (inflight.has(want)) return;   // the same question is already out
    inflight.add(want);

    panel.dataset.pgRunning = "1";
    panel.dataset.pgWantKey = want;
    setStatus(panel,
      `Searching (${panel.dataset.pgEngine || "server"}) · `
      + describeChannels(chans) + fpSuffix(panel, null) + "…", "busy");

    const slot = document.getElementById("periodogram-result-slot-" + oidOf(panel));
    const done = () => {
      inflight.delete(want);
      if (!inflight.size) panel.dataset.pgRunning = "0";
    };
    try {
      await Promise.resolve(
        window.htmx.ajax("GET", url, slot || "#periodogram-result-slot-" + oidOf(panel))
      );
      done();
    } catch (e) {
      // A hard network failure never reaches pgSetResult, so the fallback has
      // to be triggered from here as well as from an available:false bundle.
      done();
      fallbackOnce(panel, "Period search request failed.");
    }
  }

  function oidOf(panel) {
    return (panel.dataset.lcTarget || "").replace(/^lc-canvas-/, "");
  }

  function describeChannels(chans) {
    const bySurvey = new Map();
    for (const c of chans) {
      if (!bySurvey.has(c.survey)) bySurvey.set(c.survey, []);
      bySurvey.get(c.survey).push(c.band);
    }
    const order = ["lsst", "ztf", ...[...bySurvey.keys()].filter(
      (s) => s !== "lsst" && s !== "ztf")];
    const parts = [];
    for (const s of order) {
      const bands = bySurvey.get(s);
      if (bands && bands.length) parts.push(`${surveyLabel(s)}: ${bands.join(" ")}`);
    }
    return parts.join(" · ");
  }

  // One-way latch: a server that is failing must not be able to ping-pong the
  // panel between engines on every click.
  function fallbackOnce(panel, why) {
    if (panel.dataset.pgFellBack === "1") return;
    panel.dataset.pgFellBack = "1";
    panel.dataset.pgServer = "0";
    revealFallbackControls(panel);
    const narrowed = narrowRangeForFallback(panel);
    setStatus(
      panel,
      `${why} Using the in-browser GLS`
      + (narrowed ? `, over ${narrowed} d.` : "."),
      "error",
    );
    return computeLocal(panel);
  }

  // fastperiod's envelope is [0.025, 1000] d, which the C core sweeps in ~40 ms
  // and the browser cannot. Dropping to the fallback with those numbers still
  // in the boxes would start a ~580k-frequency sweep the user never asked for,
  // so pull them back to the range this panel shipped with before the server
  // engine existed — and say so in the status line rather than silently
  // searching somewhere else than the inputs claim.
  const FALLBACK_PMIN = 0.1;
  const FALLBACK_PMAX = 100;

  function narrowRangeForFallback(panel) {
    const lo = panel.querySelector("[data-pg-min]");
    const hi = panel.querySelector("[data-pg-max]");
    if (!lo || !hi) return "";
    const curLo = parseFloat(lo.value);
    const curHi = parseFloat(hi.value);
    if (!(curLo < FALLBACK_PMIN) && !(curHi > FALLBACK_PMAX)) return "";
    if (curLo < FALLBACK_PMIN) lo.value = String(FALLBACK_PMIN);
    if (curHi > FALLBACK_PMAX) hi.value = String(FALLBACK_PMAX);
    return `${lo.value}–${hi.value}`;
  }

  // The oversample input is hidden in server mode because fastperiod chooses
  // its own grid — a live-looking control the engine ignores is a lie. When
  // we drop to the fallback, which does honour it, it has to come back.
  function revealFallbackControls(panel) {
    panel.querySelectorAll("[data-pg-fallback-only]").forEach((el) => {
      el.classList.remove("tw-hidden");
    });
    panel.querySelectorAll("[data-pg-server-only]").forEach((el) => {
      el.classList.add("tw-hidden");
    });
  }

  // Entry point for the server fragment.
  window.pgSetResult = function (canvasId, bundle) {
    const panel = document.querySelector(
      `[data-pg-panel][data-lc-target="${canvasId}"]`);
    if (!panel || !bundle || typeof bundle !== "object") return;
    panel.dataset.pgRunning = "0";

    if (!bundle.available) {
      if (bundle.retry_local === false) {
        // A user-fixable input problem: a local recompute of the same bad
        // inputs would fail identically, just more slowly.
        setStatus(panel, bundle.message || "Period search unavailable.", "error");
        return;
      }
      return fallbackOnce(panel, bundle.message || "Period search unavailable.");
    }

    const key = pgBundleKey(bundle);
    const cache = panel.$pgCache || (panel.$pgCache = {});
    cache[key] = bundle;
    // Cache always, draw only when it is still what the panel is waiting for.
    if (panel.dataset.pgWantKey && panel.dataset.pgWantKey !== key) return;
    applyBundle(panel, bundle);
  };

  function applyBundle(panel, bundle) {
    const canvas = panel.querySelector("canvas.periodogram-canvas");
    if (canvas) renderBundle(canvas, bundle);
    paintAltButton(panel, bundle.alt_period);
    paintKey(panel, bundle);
    // Stash the ranking BEFORE selecting, so selectPeriod can resolve the
    // chosen period to its rank and the stepper opens on "#1/n".
    setCandidates(panel, bundle.candidates);
    // The fold defaults to the RANKED period, never the curve's maximum.
    selectPeriod(canvas, bundle.period);
    const flagged = (bundle.channel_stats || [])
      .reduce((a, c) => a + (c.n_fp_flagged_skipped || 0), 0);
    const chans = (bundle.channel_stats || []).map(
      (c) => ({ survey: c.survey, band: c.band }));
    const fp = bundle.include_fp
      ? (flagged ? ` (+FP, ${flagged} flagged skipped)` : " (+FP)") : "";
    const drawn = (bundle.periodogram && bundle.periodogram.period || []).length;
    const scanned = bundle.n_scanned || drawn;
    const doubled = bundle.doubled ? " · eclipse prior doubled it" : "";
    setStatus(
      panel,
      `P = ${fmtPeriod(bundle.period)} d · ${bundle.n_points} pts `
      + `(${FLUX_LABELS[bundle.mode] || bundle.mode}) · ${describeChannels(chans)}${fp}`
      + ` · ${scanned.toLocaleString()} freqs scanned${doubled}`,
      null,
    );
  }

  function fmtPeriod(p) {
    return p == null ? "—" : Number(p).toPrecision(7);
  }

  // ------------------------------------------------------------------
  // Candidate navigation: the "\u2039 #k/n \u203a" stepper
  // ------------------------------------------------------------------
  //
  // `alt` used to be a ONE-WAY jump. Nothing walked back to the ranked best
  // period, so recovering it meant recomputing \u2014 a round trip on the server
  // engine and minutes on the fallback, to re-derive a number the panel was
  // still holding. The ranked candidate list already is the answer:
  // fastperiod returns it best-first, and the fallback's top peaks are
  // normalised into the same shape, so the stepper walks one list on both
  // engines.
  //
  // It steps in RANK order, not period order: "previous" means "better fit",
  // which is the question someone stepping through candidates is asking.
  // Period order is what the x axis is for.
  const CAND_EPS = 1e-9;

  // Normalise a fallback peak into the server's candidate shape \u2014 the same
  // normalisation renderPeriodogramChart does, hoisted so the stepper, the
  // markers and the colour key all read ONE list whichever engine ran.
  function peakToCandidate(pk, i) {
    return {
      rank: i, period: pk.x, y: pk.y, score: pk.y,
      model: "gls", K: 4, on_curve: true,
    };
  }

  function setCandidates(panel, cands) {
    panel.$pgCands = (cands || []).filter((c) => c && c.period > 0);
    paintStepper(panel);
  }

  // Index of `period` in the stashed list, or -1. Deliberately an EXACT
  // match (1e-9 relative): \u00d72 / \u00f72 and manual entry land *near* a candidate
  // often enough, and labelling such a value "#2" would misreport what is
  // folded \u2014 candidate #2's period is its own fitted value, not twice #1's.
  function candIndexFor(panel, period) {
    const cands = panel.$pgCands || [];
    for (let i = 0; i < cands.length; i++) {
      if (Math.abs(cands[i].period - period) <= CAND_EPS * period) return i;
    }
    return -1;
  }

  // Is this period the ranked alternative? It needs asking separately
  // because `alt_period` is NOT one of the candidate rows, and measurably so:
  // on ZTF17aaansag fastperiod reports alt_period = 1.4578180604818507, which
  // is 2 x candidates[0].period to the last bit, while the independently
  // FITTED 2P candidate is 1.4578181264316856 \u2014 4.5e-8 apart. Same physical
  // period, two different numbers, so neither may be labelled as the other.
  // (By contrast `period` and candidates[0].period agree to 6e-11 and do
  // match, which is why the panel opens on "#1".)
  function isAltPeriod(panel, period) {
    const alt = parseFloat(panel.dataset.pgAltPeriod);
    return alt > 0 && Math.abs(alt - period) <= CAND_EPS * period;
  }

  // "fourier K=2" / "box1" \u2014 the model fastperiod ranked a candidate by.
  function describeCandidate(c) {
    if (!c) return "";
    return `${c.model || "?"}${c.K > 0 ? ` K=${c.K}` : ""}`;
  }

  // Step the selection through the list. From OFF-LIST (after \u00d72, \u00f72 or a
  // manual period) EITHER direction returns to #1: the user has left the
  // ranking, and "take me back to the best" is the only unambiguous reading
  // left. Resuming at the last visited rank would make the first press look
  // broken, since that rank is exactly where they stepped away from.
  function stepCandidate(panel, delta) {
    const cands = panel.$pgCands || [];
    if (!cands.length) return;
    const cur = parseInt(panel.dataset.pgCandIndex, 10);
    const next = isFinite(cur)
      ? Math.min(cands.length - 1, Math.max(0, cur + delta))
      : 0;
    const canvas = panel.querySelector("canvas.periodogram-canvas");
    selectPeriod(canvas, cands[next].period);
  }

  function paintStepper(panel) {
    const group = panel.querySelector("[data-pg-step]");
    if (!group) return;
    const cands = panel.$pgCands || [];
    // One candidate is not a list to step through, and zero means the engine
    // produced none; either way the arrows would be dead controls.
    if (cands.length < 2) {
      group.classList.add("tw-hidden");
      return;
    }
    group.classList.remove("tw-hidden");
    const cur = parseInt(panel.dataset.pgCandIndex, 10);
    const on = isFinite(cur);
    const label = panel.querySelector("[data-pg-rank]");
    const atAlt = !on && isAltPeriod(panel, parseFloat(panel.dataset.pgSelectedPeriod));
    if (label) {
      label.textContent = on ? `#${cur + 1}/${cands.length}`
        : (atAlt ? `alt/${cands.length}` : `\u2014/${cands.length}`);
      label.title = on
        ? `Ranked candidate ${cur + 1} of ${cands.length} `
          + `(${describeCandidate(cands[cur])}, score `
          + `${Number(cands[cur].score).toPrecision(4)}). Best-ranked first; `
          + `step with the arrows.`
        : (atAlt
          // Saying "off the list" here would be true but useless: the user
          // knows they pressed alt. Naming the position is the information.
          ? `Folded at the ranked alternative, which fastperiod reports `
            + `separately from the ${cands.length} candidates (it is the `
            + `doubling of the chosen period, not the independently fitted `
            + `one, so the two differ in the 8th digit). Either arrow steps `
            + `into the list at #1.`
          : `The folded period is off the ranked list (\u00d72, \u00f72 or manual `
            + `entry). ${cands.length} candidates available \u2014 either arrow `
            + `returns to #1, the best-ranked.`);
    }
    const prev = panel.querySelector("[data-pg-prev]");
    const next = panel.querySelector("[data-pg-next]");
    if (prev) prev.disabled = on && cur <= 0;
    if (next) next.disabled = on && cur >= cands.length - 1;
  }

  function paintAltButton(panel, altPeriod) {
    const btn = panel.querySelector("[data-pg-alt]");
    if (!btn) return;
    if (altPeriod > 0) {
      panel.dataset.pgAltPeriod = String(altPeriod);
      btn.textContent = `alt ${Number(altPeriod).toPrecision(6)} d`;
      btn.classList.remove("tw-hidden");
      btn.title = "Fold at fastperiod's ranked alternative in the "
        + "P/2 - P - 2P family. Not a guess: it is a candidate the search "
        + "evaluated and placed second \u2014 and it is a position in the "
        + "same list the \u2039 / \u203a arrows walk, so this jump is not "
        + "one-way.";
    } else {
      delete panel.dataset.pgAltPeriod;
      btn.classList.add("tw-hidden");
    }
  }

  // Colour key under the canvas. Cheaper than a Chart.js legend in a panel
  // this short, and — unlike a legend — it can state an ABSENCE, which is the
  // point for the eclipse channel: "not run" is information.
  function paintKey(panel, bundle) {
    const el = panel.querySelector("[data-pg-key]");
    if (!el) return;
    const bits = ["— periodogram"];
    const n = (bundle.candidates || []).length;
    if (n) bits.push(`✕ candidates (${n})`);
    if (bundle.alt_period > 0) bits.push("★ alternative");
    bits.push(bundle.dip_periodogram ? "— eclipse channel"
                                     : "eclipse channel: not run");
    if (bundle.thinned) {
      bits.push(`curve thinned to ${
        (bundle.periodogram.period || []).length.toLocaleString()} pts`);
    }
    el.textContent = bits.join(" · ");
  }

  // First-open auto-run, SERVER ENGINE ONLY.
  //
  // Auto-running is justified by the search costing ~40 ms on the server. The
  // in-browser engine over the same period range is a ~580k-frequency sweep —
  // minutes, chunked at 50 ms a slice — so starting one unasked would freeze
  // the panel for every user on a platform fastperiod has no wheel for, and
  // block their Compute click behind the `pgRunning` latch while it ground
  // away at a range they never chose. There it waits for Compute, as it
  // always did.
  //
  // Deferred a frame so the slot is laid out and Chart.js measures a real
  // canvas, and skipped when the light curve hasn't landed yet — the user's
  // Compute click will work once it has.
  function autoCompute(slot) {
    const panel = slot.querySelector("[data-pg-panel]");
    if (!panel || panel.dataset.pgAutoRan === "1") return;
    if (panel.dataset.pgServer !== "1") return;
    const lcChart = window.lcGetChart && window.lcGetChart(panel.dataset.lcTarget);
    if (!lcChart) return;
    panel.dataset.pgAutoRan = "1";
    setTimeout(() => compute(panel), 0);
  }

  // Bind one panel's controls. Uses dataset attributes so the markup is
  // self-contained (the JS doesn't need to know element IDs per object).
  function bindPanel(panel) {
    if (panel.$pgBound) return;
    panel.$pgBound = true;

    const fluxToggle = panel.querySelector("[data-pg-flux-toggle]");
    if (fluxToggle) {
      // Initial label → match whatever mode the template wrote.
      const initial = FLUX_MODES.includes(panel.dataset.fluxType)
        ? panel.dataset.fluxType : DEFAULT_FLUX_MODE;
      panel.dataset.fluxType = initial;
      fluxToggle.textContent = FLUX_LABELS[initial];
      fluxToggle.addEventListener("click", () => {
        const idx = FLUX_MODES.indexOf(panel.dataset.fluxType);
        const next = FLUX_MODES[(idx + 1) % FLUX_MODES.length];
        panel.dataset.fluxType = next;
        fluxToggle.textContent = FLUX_LABELS[next];
      });
    }

    const computeBtn = panel.querySelector("[data-pg-compute]");
    if (computeBtn) computeBtn.addEventListener("click", () => compute(panel));

    const applyBtn = panel.querySelector("[data-pg-apply]");
    if (applyBtn) {
      applyBtn.addEventListener("click", () => {
        const v = parseFloat(panel.querySelector("[data-pg-period]").value);
        if (v > 0) {
          const canvas = panel.querySelector("canvas.periodogram-canvas");
          selectPeriod(canvas, v);
        }
      });
    }

    // +FP. Opt-in, so no existing result changes under anyone. Ticking it
    // invalidates nothing automatically — the result only moves on Compute —
    // but the panel's own cache is keyed on it, so flipping back and forth
    // after the first run of each is instant.
    const fpBox = panel.querySelector("[data-pg-fp]");
    if (fpBox) {
      panel.dataset.pgFp = fpBox.checked ? "1" : "0";
      fpBox.addEventListener("change", () => {
        panel.dataset.pgFp = fpBox.checked ? "1" : "0";
      });
    }

    // Fold at fastperiod's ranked alternative in the P/2-P-2P family. Kept
    // alongside the manual x2 / /2 below rather than replacing them: the
    // alternative is one the ranking actually considered, while x2 and /2 are
    // unconstrained moves to anywhere.
    const alt = panel.querySelector("[data-pg-alt]");
    if (alt) alt.addEventListener("click", () => {
      const v = parseFloat(panel.dataset.pgAltPeriod);
      if (v > 0) {
        const canvas = panel.querySelector("canvas.periodogram-canvas");
        selectPeriod(canvas, v);
      }
    });

    // Walk the ranking. The counterpart to `alt`: that button is a jump to
    // one particular candidate, these walk the whole list in both
    // directions, so no selection the panel can make is a dead end.
    const prevBtn = panel.querySelector("[data-pg-prev]");
    if (prevBtn) prevBtn.addEventListener(
      "click", () => stepCandidate(panel, -1));
    const nextBtn = panel.querySelector("[data-pg-next]");
    if (nextBtn) nextBtn.addEventListener(
      "click", () => stepCandidate(panel, +1));

    const dbl = panel.querySelector("[data-pg-double]");
    if (dbl) dbl.addEventListener("click", () => {
      const v = parseFloat(panel.dataset.pgSelectedPeriod);
      if (v > 0) {
        const canvas = panel.querySelector("canvas.periodogram-canvas");
        selectPeriod(canvas, v * 2);
      }
    });
    const half = panel.querySelector("[data-pg-half]");
    if (half) half.addEventListener("click", () => {
      const v = parseFloat(panel.dataset.pgSelectedPeriod);
      if (v > 0) {
        const canvas = panel.querySelector("canvas.periodogram-canvas");
        selectPeriod(canvas, v / 2);
      }
    });

    const unfold = panel.querySelector("[data-pg-unfold]");
    if (unfold) unfold.addEventListener("click", () => {
      const lcCanvasId = panel.dataset.lcTarget;
      if (lcCanvasId && window.lcSetFoldPeriod) window.lcSetFoldPeriod(lcCanvasId, null);
      delete panel.dataset.pgSelectedPeriod;
      // Nothing is folded, so nothing is the current candidate. The list
      // itself survives, so the arrows still walk back into it.
      delete panel.dataset.pgCandIndex;
      paintStepper(panel);
      const display = panel.querySelector("[data-pg-display]");
      if (display) display.textContent = "";
      // Erase the dashed vertical reference line.
      const canvas = panel.querySelector("canvas.periodogram-canvas");
      const chart = canvas && charts.get(canvas);
      if (chart) {
        chart.$selectedPeriod = null;
        chart.update("none");
      }
    });

    // Manual-period Enter shortcut so the user doesn't need to hit Apply.
    const periodInput = panel.querySelector("[data-pg-period]");
    if (periodInput) {
      periodInput.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          const v = parseFloat(periodInput.value);
          if (v > 0) {
            const canvas = panel.querySelector("canvas.periodogram-canvas");
            selectPeriod(canvas, v);
          }
        }
      });
    }
  }

  function initAll(root) {
    const scope = root || document;
    scope.querySelectorAll("[data-pg-panel]").forEach(bindPanel);
  }

  // Toggle the periodogram slot ↔ coord-residuals slot. Both share the
  // same grid cell; only one is visible at a time. Resize is dispatched
  // so the periodogram chart (if it exists) re-measures its container
  // after the display flip.
  window.togglePeriodogramPanel = function (lcCanvasId) {
    const cr = document.getElementById("coord-residuals-slot");
    const pg = document.getElementById("periodogram-slot");
    // Airmass shares the same cell — keep all three mutually exclusive
    // so opening periodogram never leaves airmass on screen behind it.
    const am = document.getElementById("airmass-slot");
    // Color evolution also shares the cell (shown while the GP overlay is
    // active). Keep all four mutually exclusive.
    const ce = document.getElementById("color-evolution-slot");
    if (!cr || !pg) return;
    const showPg = pg.classList.contains("tw-hidden");
    if (showPg) {
      cr.classList.add("tw-hidden");
      if (am) am.classList.add("tw-hidden");
      if (ce) ce.classList.add("tw-hidden");
      pg.classList.remove("tw-hidden");
      // Run once when the panel opens, so the period is simply there. The
      // search is ~40 ms server-side; the in-browser fallback is slower, but
      // it is the same work the user was about to ask for by hand. Only the
      // first open auto-runs — after that the result moves on Compute alone,
      // so nothing recomputes behind the user's back.
      autoCompute(pg);
    } else {
      pg.classList.add("tw-hidden");
      // Restore color evolution if GP is the active overlay, else the residuals.
      if (ce && window.lcGpActive && window.lcGpActive(lcCanvasId)) {
        ce.classList.remove("tw-hidden");
      } else {
        cr.classList.remove("tw-hidden");
      }
    }
    // Highlight the toolbar button while the panel is active.
    const btn = document.querySelector(`.lc-periodogram-btn[data-target="${lcCanvasId}"]`);
    if (btn) {
      btn.classList.toggle("tw-bg-accent", showPg);
      btn.classList.toggle("tw-text-bg-primary", showPg);
      btn.setAttribute("aria-pressed", showPg ? "true" : "false");
    }
    // Force a resize so Chart.js rebuilds the periodogram axes after the
    // display: none → block transition (it can't measure a hidden canvas).
    window.dispatchEvent(new Event("resize"));
    // Nudge the color-evolution panel so it rebuilds its chart if it was just
    // restored (it skips rendering while hidden).
    if (!showPg) document.dispatchEvent(new Event("lc:gpChanged"));
  };

  document.addEventListener("DOMContentLoaded", () => initAll(document));
  document.addEventListener("htmx:afterSwap", (evt) => initAll(evt.detail.target));

  // Test-only surface: the pure multi-harmonic LS core (and its scratch
  // factory) plus the peak finder, so the Vitest suite can inject a synthetic
  // sinusoid and confirm the period is recovered without a Chart.js panel.
  // Not used by any runtime code path.
  window.__pgTest = {
    // The fallback engine's numerics (unchanged).
    makeMhScratch, mhPowerAtFreq, findTopPeaks,
    // Input selection, shared by both engines.
    isBandVisible, isUsablePoint, signedDiffFlux, visibleChannels,
    channelsParam, getDetDataByBand, currentMode, includeFp,
    narrowRangeForFallback, FALLBACK_PMIN, FALLBACK_PMAX,
    // Candidate navigation. selectPeriod is the single funnel every
    // selection path goes through, so it is where the rank is resolved and
    // the only place a test can reach an OFF-list period.
    setCandidates, candIndexFor, stepCandidate, peakToCandidate,
    describeCandidate, selectPeriod, isAltPeriod,
  };
})();
