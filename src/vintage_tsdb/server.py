"""Local HTTP JSON API and zero-dependency Chrome SVG revision-comparison UI."""

from __future__ import annotations

import argparse
import base64
import binascii
from datetime import datetime
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse
import webbrowser

from .codec import (
    CodecError,
    decode_block_with_telemetry,
    parse_obs_date,
    parse_vintage_ts,
)
from .engine import (
    SUPPORTED_AGGREGATIONS,
    SUPPORTED_ROLLING_AGGREGATIONS,
    VintageTSDB,
)
from .fixtures_loader import seed_database

_HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>vintage-tsdb — Bitemporal Revision Explorer</title>
  <style>
    :root {
      --bg: #0f172a;
      --panel: #1e293b;
      --panel-alt: #162033;
      --border: #334155;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent-a: #94a3b8;
      --accent-b: #38bdf8;
      --pos: #22c55e;
      --neg: #f43f5e;
      --warn: #f59e0b;
      --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }
    header {
      padding: 16px 24px;
      border-bottom: 1px solid var(--border);
      background: var(--panel-alt);
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
    }
    header h1 {
      margin: 0;
      font-size: 18px;
      font-weight: 600;
      letter-spacing: -0.01em;
    }
    header .subtitle {
      font-size: 13px;
      color: var(--muted);
    }
    main {
      max-width: 1320px;
      margin: 0 auto;
      padding: 20px 24px 40px;
      display: grid;
      gap: 18px;
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px 18px;
    }
    .controls {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
      gap: 12px;
      align-items: end;
    }
    label {
      display: block;
      font-size: 12px;
      color: var(--muted);
      margin-bottom: 4px;
      font-weight: 500;
    }
    select, input, button {
      width: 100%;
      padding: 8px 10px;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 13px;
    }
    button {
      background: #0284c7;
      border-color: #0284c7;
      font-weight: 600;
      cursor: pointer;
    }
    button:hover { background: #0369a1; }
    .metrics-row {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 12px;
    }
    .metric {
      background: var(--panel-alt);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px 12px;
    }
    .metric .label { font-size: 11px; color: var(--muted); text-transform: uppercase; }
    .metric .val { font-size: 18px; font-weight: 600; font-family: var(--font-mono); margin-top: 2px; }
    .chart-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
      flex-wrap: wrap;
      gap: 8px;
    }
    .chart-header h2 { margin: 0; font-size: 15px; font-weight: 600; }
    .legend {
      display: flex;
      gap: 16px;
      font-size: 12px;
      color: var(--muted);
      align-items: center;
    }
    .swatch {
      display: inline-block;
      width: 14px;
      height: 3px;
      vertical-align: middle;
      margin-right: 6px;
    }
    .svg-wrap { position: relative; width: 100%; overflow-x: auto; }
    svg { width: 100%; height: auto; display: block; }
    .tooltip {
      position: absolute;
      pointer-events: none;
      background: rgba(15, 23, 42, 0.96);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 10px;
      font-size: 12px;
      font-family: var(--font-mono);
      display: none;
      z-index: 10;
      white-space: nowrap;
    }
    .split-grid {
      display: grid;
      grid-template-columns: 1.5fr 1fr;
      gap: 18px;
    }
    @media (max-width: 960px) {
      .split-grid { grid-template-columns: 1fr; }
    }
    .table-scroll { max-height: 360px; overflow-y: auto; }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
      font-family: var(--font-mono);
    }
    th, td {
      padding: 7px 9px;
      text-align: left;
      border-bottom: 1px solid var(--border);
    }
    th {
      position: sticky;
      top: 0;
      background: var(--panel);
      color: var(--muted);
      font-size: 11px;
      text-transform: uppercase;
    }
    tr.clickable { cursor: pointer; }
    tr.clickable:hover { background: rgba(56, 189, 248, 0.12); }
    tr.selected { background: rgba(56, 189, 248, 0.2); }
    .pos { color: var(--pos); }
    .neg { color: var(--neg); }
    .muted { color: var(--muted); }
    .status { font-size: 12px; color: var(--muted); margin-top: 6px; }
    .status.err { color: var(--neg); }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>vintage-tsdb Revision Comparison</h1>
      <div class="subtitle">Bitemporal AS OF snapshot overlay, revision delta bars, and observation revision triangle</div>
    </div>
    <div id="header-meta" class="subtitle">Loading series...</div>
  </header>

  <main>
    <section class="card">
      <div class="controls">
        <div>
          <label for="series-select">Series ID</label>
          <select id="series-select"></select>
        </div>
        <div>
          <label for="vintage-a">Vintage A (Baseline AS OF)</label>
          <select id="vintage-a"></select>
        </div>
        <div>
          <label for="vintage-b">Vintage B (Comparison AS OF)</label>
          <select id="vintage-b"></select>
        </div>
        <div>
          <label for="start-date">Start Date</label>
          <input id="start-date" type="date" />
        </div>
        <div>
          <label for="end-date">End Date</label>
          <input id="end-date" type="date" />
        </div>
        <div>
          <label for="agg-select">Range Aggregation</label>
          <select id="agg-select">
            <option value="mean" selected>mean</option>
            <option value="sum">sum</option>
            <option value="min">min</option>
            <option value="max">max</option>
            <option value="count">count</option>
            <option value="first">first</option>
            <option value="last">last</option>
          </select>
        </div>
        <div>
          <button id="refresh-btn" type="button">Compare Vintages</button>
        </div>
      </div>
      <div id="query-status" class="status"></div>
    </section>

    <section class="metrics-row">
      <div class="metric">
        <div class="label">Vintage A Aggregate</div>
        <div class="val" id="metric-agg-a">-</div>
      </div>
      <div class="metric">
        <div class="label">Vintage B Aggregate</div>
        <div class="val" id="metric-agg-b">-</div>
      </div>
      <div class="metric">
        <div class="label">Aggregate Revision (B - A)</div>
        <div class="val" id="metric-agg-diff">-</div>
      </div>
      <div class="metric">
        <div class="label">Revised Observations</div>
        <div class="val" id="metric-revised-count">-</div>
      </div>
    </section>

    <section class="card">
      <div class="chart-header">
        <h2>AS OF Overlay Chart (Vintage A vs Vintage B)</h2>
        <div class="legend">
          <span><span class="swatch" style="background: var(--accent-a); border-top: 2px dashed var(--accent-a);"></span>Vintage A</span>
          <span><span class="swatch" style="background: var(--accent-b);"></span>Vintage B</span>
        </div>
      </div>
      <div class="svg-wrap">
        <svg id="overlay-chart" viewBox="0 0 960 320" aria-label="Vintage comparison overlay chart"></svg>
        <div id="overlay-tooltip" class="tooltip"></div>
      </div>
    </section>

    <section class="card">
      <div class="chart-header">
        <h2>Revision Delta Bars (Vintage B - Vintage A)</h2>
        <div class="legend">
          <span><span class="swatch" style="background: var(--pos);"></span>Upward revision</span>
          <span><span class="swatch" style="background: var(--neg);"></span>Downward revision</span>
        </div>
      </div>
      <div class="svg-wrap">
        <svg id="delta-chart" viewBox="0 0 960 200" aria-label="Revision delta bar chart"></svg>
      </div>
    </section>

    <section class="split-grid">
      <div class="card">
        <div class="chart-header">
          <h2>Observation Comparison Table</h2>
          <span class="subtitle">Click any row to inspect full revision history</span>
        </div>
        <div class="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Obs Date</th>
                <th>Vintage A</th>
                <th>Vintage B</th>
                <th>Delta (B - A)</th>
              </tr>
            </thead>
            <tbody id="comparison-tbody"></tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="chart-header">
          <h2>Revision Triangle / History</h2>
          <span id="selected-obs-label" class="subtitle">Select an observation date</span>
        </div>
        <div class="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Release (Vintage TS)</th>
                <th>Value</th>
                <th>Step Delta</th>
              </tr>
            </thead>
            <tbody id="revisions-tbody"></tbody>
          </table>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="chart-header">
        <h2>Ingest Revision</h2>
        <span class="subtitle">Append an immutable revision via POST /api/ingest</span>
      </div>
      <form id="ingest-form" class="controls">
        <div>
          <label for="ingest-series">Series ID</label>
          <input id="ingest-series" type="text" required />
        </div>
        <div>
          <label for="ingest-obs-date">Obs Date</label>
          <input id="ingest-obs-date" type="date" required />
        </div>
        <div>
          <label for="ingest-vintage-ts">Vintage TS (ISO UTC)</label>
          <input id="ingest-vintage-ts" type="text" required />
        </div>
        <div>
          <label for="ingest-value">Value</label>
          <input id="ingest-value" type="number" step="any" required />
        </div>
        <div>
          <button type="submit">Append Revision</button>
        </div>
      </form>
      <div id="ingest-status" class="status"></div>
    </section>
  </main>

  <script>
    const state = {
      seriesMeta: [],
      vintagesBySeries: {},
      selectedObsDate: null,
    };

    const $ = (id) => document.getElementById(id);

    function fmtNum(v, digits = 3) {
      if (v === null || v === undefined || Number.isNaN(v)) return "-";
      return Number(v).toFixed(digits).replace(/\.?0+$/, (m) => (m.startsWith(".") ? "" : m));
    }

    function fmtSigned(v) {
      if (v === null || v === undefined || Number.isNaN(v)) return "-";
      const n = Number(v);
      const s = n.toFixed(3).replace(/\.?0+$/, "");
      return n > 0 ? "+" + s : s;
    }

    async function fetchJson(url, options) {
      const res = await fetch(url, options);
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.error || `HTTP ${res.status}`);
      }
      return data;
    }

    function populateSeriesDropdowns() {
      const select = $("series-select");
      const prev = select.value;
      select.innerHTML = "";
      for (const s of state.seriesMeta) {
        const opt = document.createElement("option");
        opt.value = s.series_id;
        opt.textContent = `${s.series_id} (${s.observation_count} obs, ${s.revision_count} rev)`;
        select.appendChild(opt);
      }
      if (prev && state.seriesMeta.some((s) => s.series_id === prev)) {
        select.value = prev;
      }
      updateSeriesControls();
    }

    function updateSeriesControls() {
      const sid = $("series-select").value;
      const meta = state.seriesMeta.find((s) => s.series_id === sid);
      if (!meta) return;

      $("start-date").value = meta.min_obs_date;
      $("end-date").value = meta.max_obs_date;
      $("ingest-series").value = sid;
      $("ingest-obs-date").value = meta.max_obs_date;
      $("ingest-vintage-ts").value = new Date().toISOString().slice(0, 19) + "+00:00";

      const vintages = state.vintagesBySeries[sid] || [];
      const selA = $("vintage-a");
      const selB = $("vintage-b");
      selA.innerHTML = "";
      selB.innerHTML = "";

      for (const vt of vintages) {
        const optA = document.createElement("option");
        optA.value = vt;
        optA.textContent = vt.replace("T", " ").replace("+00:00", "Z");
        selA.appendChild(optA);

        const optB = document.createElement("option");
        optB.value = vt;
        optB.textContent = vt.replace("T", " ").replace("+00:00", "Z");
        selB.appendChild(optB);
      }

      if (vintages.length > 0) {
        const idxA = Math.max(0, Math.floor(vintages.length * 0.45));
        selA.selectedIndex = idxA;
        selB.selectedIndex = vintages.length - 1;
      }
    }

    function createSvgEl(tag, attrs = {}) {
      const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [k, v] of Object.entries(attrs)) {
        el.setAttribute(k, String(v));
      }
      return el;
    }

    function renderOverlayChart(rows) {
      const svg = $("overlay-chart");
      svg.innerHTML = "";
      const W = 960, H = 320;
      const pad = { top: 20, right: 24, bottom: 44, left: 56 };
      const plotW = W - pad.left - pad.right;
      const plotH = H - pad.top - pad.bottom;

      const vals = [];
      for (const r of rows) {
        if (r.valA !== null) vals.push(r.valA);
        if (r.valB !== null) vals.push(r.valB);
      }
      if (!rows.length || !vals.length) {
        const t = createSvgEl("text", { x: W / 2, y: H / 2, fill: "#94a3b8", "text-anchor": "middle", "font-size": 14 });
        t.textContent = "No observations in selected range";
        svg.appendChild(t);
        return;
      }

      let minY = Math.min(...vals);
      let maxY = Math.max(...vals);
      if (minY === maxY) {
        minY -= 1;
        maxY += 1;
      } else {
        const span = maxY - minY;
        minY -= span * 0.1;
        maxY += span * 0.1;
      }

      const xFor = (i) => pad.left + (rows.length === 1 ? plotW / 2 : (i / (rows.length - 1)) * plotW);
      const yFor = (v) => pad.top + ((maxY - v) / (maxY - minY)) * plotH;

      for (let g = 0; g <= 4; g++) {
        const yVal = minY + ((maxY - minY) * g) / 4;
        const y = yFor(yVal);
        svg.appendChild(createSvgEl("line", {
          x1: pad.left, y1: y, x2: W - pad.right, y2: y,
          stroke: "#334155", "stroke-dasharray": "3 3", "stroke-width": 1
        }));
        const lbl = createSvgEl("text", {
          x: pad.left - 8, y: y + 4, fill: "#94a3b8", "text-anchor": "end", "font-size": 11
        });
        lbl.textContent = fmtNum(yVal, 2);
        svg.appendChild(lbl);
      }

      const step = Math.max(1, Math.ceil(rows.length / 8));
      rows.forEach((r, i) => {
        if (i % step === 0 || i === rows.length - 1) {
          const lbl = createSvgEl("text", {
            x: xFor(i), y: H - 14, fill: "#94a3b8", "text-anchor": "middle", "font-size": 11
          });
          lbl.textContent = r.obs_date.slice(0, 7);
          svg.appendChild(lbl);
        }
      });

      const buildPath = (key) => {
        let d = "";
        let started = false;
        rows.forEach((r, i) => {
          if (r[key] === null) {
            started = false;
            return;
          }
          d += `${started ? "L" : "M"}${xFor(i).toFixed(1)},${yFor(r[key]).toFixed(1)} `;
          started = true;
        });
        return d.trim();
      };

      const pathA = buildPath("valA");
      if (pathA) {
        svg.appendChild(createSvgEl("path", {
          d: pathA, fill: "none", stroke: "#94a3b8", "stroke-width": 2, "stroke-dasharray": "6 4"
        }));
      }
      const pathB = buildPath("valB");
      if (pathB) {
        svg.appendChild(createSvgEl("path", {
          d: pathB, fill: "none", stroke: "#38bdf8", "stroke-width": 2.5
        }));
      }

      const tooltip = $("overlay-tooltip");
      rows.forEach((r, i) => {
        const cx = xFor(i);
        if (r.valA !== null) {
          svg.appendChild(createSvgEl("circle", {
            cx, cy: yFor(r.valA), r: 3.5, fill: "#94a3b8"
          }));
        }
        if (r.valB !== null) {
          svg.appendChild(createSvgEl("circle", {
            cx, cy: yFor(r.valB), r: 4, fill: "#38bdf8"
          }));
        }
        const hit = createSvgEl("rect", {
          x: cx - 10, y: pad.top, width: 20, height: plotH, fill: "transparent", style: "cursor:pointer"
        });
        hit.addEventListener("mouseenter", (evt) => {
          const delta = r.valA !== null && r.valB !== null ? fmtSigned(r.valB - r.valA) : "-";
          tooltip.innerHTML =
            `<div><strong>${r.obs_date}</strong></div>` +
            `<div>Vintage A: ${fmtNum(r.valA)}</div>` +
            `<div>Vintage B: ${fmtNum(r.valB)}</div>` +
            `<div>Delta: ${delta}</div>`;
          tooltip.style.display = "block";
          tooltip.style.left = Math.min(evt.offsetX + 14, 720) + "px";
          tooltip.style.top = Math.max(evt.offsetY - 20, 8) + "px";
        });
        hit.addEventListener("mouseleave", () => {
          tooltip.style.display = "none";
        });
        hit.addEventListener("click", () => loadRevisions(r.obs_date));
        svg.appendChild(hit);
      });
    }

    function renderDeltaChart(rows) {
      const svg = $("delta-chart");
      svg.innerHTML = "";
      const W = 960, H = 200;
      const pad = { top: 18, right: 24, bottom: 36, left: 56 };
      const plotW = W - pad.left - pad.right;
      const plotH = H - pad.top - pad.bottom;

      const deltas = rows.map((r) => (r.valA !== null && r.valB !== null ? r.valB - r.valA : 0));
      if (!rows.length) return;

      const maxAbs = Math.max(0.1, ...deltas.map((d) => Math.abs(d)));
      const yZero = pad.top + plotH / 2;
      const yScale = (plotH / 2) / (maxAbs * 1.15);

      svg.appendChild(createSvgEl("line", {
        x1: pad.left, y1: yZero, x2: W - pad.right, y2: yZero, stroke: "#64748b", "stroke-width": 1
      }));

      [-maxAbs, 0, maxAbs].forEach((val) => {
        const y = yZero - val * yScale;
        const lbl = createSvgEl("text", {
          x: pad.left - 8, y: y + 4, fill: "#94a3b8", "text-anchor": "end", "font-size": 11
        });
        lbl.textContent = fmtSigned(val);
        svg.appendChild(lbl);
      });

      const slotW = plotW / rows.length;
      const barW = Math.max(4, Math.min(28, slotW * 0.65));

      rows.forEach((r, i) => {
        const delta = r.valA !== null && r.valB !== null ? r.valB - r.valA : 0;
        const x = pad.left + i * slotW + (slotW - barW) / 2;
        const h = Math.abs(delta) * yScale;
        const y = delta >= 0 ? yZero - h : yZero;
        const fill = delta > 1e-9 ? "#22c55e" : delta < -1e-9 ? "#f43f5e" : "#475569";

        const rect = createSvgEl("rect", {
          x, y, width: barW, height: Math.max(1.5, h), fill, rx: 2, style: "cursor:pointer"
        });
        rect.addEventListener("click", () => loadRevisions(r.obs_date));
        svg.appendChild(rect);
      });
    }

    function renderComparisonTable(rows) {
      const tbody = $("comparison-tbody");
      tbody.innerHTML = "";
      for (const r of rows) {
        const tr = document.createElement("tr");
        tr.className = "clickable" + (state.selectedObsDate === r.obs_date ? " selected" : "");
        const delta = r.valA !== null && r.valB !== null ? r.valB - r.valA : null;
        const deltaClass = delta === null ? "muted" : delta > 1e-9 ? "pos" : delta < -1e-9 ? "neg" : "muted";
        tr.innerHTML =
          `<td>${r.obs_date}</td>` +
          `<td>${fmtNum(r.valA)}</td>` +
          `<td>${fmtNum(r.valB)}</td>` +
          `<td class="${deltaClass}">${fmtSigned(delta)}</td>`;
        tr.addEventListener("click", () => loadRevisions(r.obs_date));
        tbody.appendChild(tr);
      }
    }

    async function loadRevisions(obsDate) {
      const sid = $("series-select").value;
      state.selectedObsDate = obsDate;
      $("selected-obs-label").textContent = `${sid} @ ${obsDate}`;
      document.querySelectorAll("#comparison-tbody tr").forEach((tr) => {
        tr.classList.toggle("selected", tr.firstChild.textContent === obsDate);
      });

      const data = await fetchJson(
        `/api/revisions?series_id=${encodeURIComponent(sid)}&obs_date=${encodeURIComponent(obsDate)}`
      );
      const tbody = $("revisions-tbody");
      tbody.innerHTML = "";
      let prev = null;
      for (const rev of data.revisions) {
        const step = prev === null ? null : rev.value - prev;
        prev = rev.value;
        const stepClass = step === null ? "muted" : step > 1e-9 ? "pos" : step < -1e-9 ? "neg" : "muted";
        const tr = document.createElement("tr");
        tr.innerHTML =
          `<td>${rev.vintage_ts.replace("T", " ").replace("+00:00", "Z")}</td>` +
          `<td>${fmtNum(rev.value)}</td>` +
          `<td class="${stepClass}">${step === null ? "initial" : fmtSigned(step)}</td>`;
        tbody.appendChild(tr);
      }
    }

    async function refreshComparison() {
      const sid = $("series-select").value;
      const vtA = $("vintage-a").value;
      const vtB = $("vintage-b").value;
      const start = $("start-date").value;
      const end = $("end-date").value;
      const agg = $("agg-select").value;
      if (!sid || !vtA || !vtB) return;

      $("query-status").className = "status";
      $("query-status").textContent = "Querying AS OF snapshots...";

      try {
        const qsBase = `series_id=${encodeURIComponent(sid)}&start_date=${encodeURIComponent(start)}&end_date=${encodeURIComponent(end)}`;
        const [snapA, snapB, aggA, aggB] = await Promise.all([
          fetchJson(`/api/as_of?${qsBase}&as_of_ts=${encodeURIComponent(vtA)}`),
          fetchJson(`/api/as_of?${qsBase}&as_of_ts=${encodeURIComponent(vtB)}`),
          fetchJson(`/api/aggregate?${qsBase}&as_of_ts=${encodeURIComponent(vtA)}&agg=${encodeURIComponent(agg)}`),
          fetchJson(`/api/aggregate?${qsBase}&as_of_ts=${encodeURIComponent(vtB)}&agg=${encodeURIComponent(agg)}`),
        ]);

        const mapA = new Map(snapA.points.map((p) => [p.obs_date, p]));
        const mapB = new Map(snapB.points.map((p) => [p.obs_date, p]));
        const dates = Array.from(new Set([...mapA.keys(), ...mapB.keys()])).sort();
        const rows = dates.map((d) => ({
          obs_date: d,
          valA: mapA.has(d) ? mapA.get(d).value : null,
          valB: mapB.has(d) ? mapB.get(d).value : null,
        }));

        $("metric-agg-a").textContent = fmtNum(aggA.value);
        $("metric-agg-b").textContent = fmtNum(aggB.value);
        const aggDiff = aggA.value !== null && aggB.value !== null ? aggB.value - aggA.value : null;
        $("metric-agg-diff").textContent = fmtSigned(aggDiff);
        const revisedCount = rows.filter((r) => r.valA !== null && r.valB !== null && Math.abs(r.valB - r.valA) > 1e-9).length;
        $("metric-revised-count").textContent = `${revisedCount} / ${rows.length}`;

        renderOverlayChart(rows);
        renderDeltaChart(rows);
        renderComparisonTable(rows);

        if (rows.length > 0) {
          const targetDate = state.selectedObsDate && dates.includes(state.selectedObsDate)
            ? state.selectedObsDate
            : rows[rows.length - 1].obs_date;
          await loadRevisions(targetDate);
        } else {
          $("revisions-tbody").innerHTML = "";
        }
        $("query-status").textContent = `Showing ${rows.length} observation dates for ${sid}.`;
      } catch (err) {
        $("query-status").className = "status err";
        $("query-status").textContent = err.message;
      }
    }

    async function loadSeriesMetadata(preserveSelection = false) {
      const prevSeries = $("series-select").value;
      const prevA = $("vintage-a").value;
      const prevB = $("vintage-b").value;
      const data = await fetchJson("/api/series");
      state.seriesMeta = data.series;
      state.vintagesBySeries = data.vintages_by_series || {};
      const totalRevs = state.seriesMeta.reduce((acc, s) => acc + s.revision_count, 0);
      $("header-meta").textContent = `${state.seriesMeta.length} series | ${totalRevs} total revisions`;
      populateSeriesDropdowns();
      if (preserveSelection && prevSeries) {
        $("series-select").value = prevSeries;
        updateSeriesControls();
        if (prevA) $("vintage-a").value = prevA;
      }
    }

    $("series-select").addEventListener("change", () => {
      state.selectedObsDate = null;
      updateSeriesControls();
      refreshComparison();
    });
    $("vintage-a").addEventListener("change", refreshComparison);
    $("vintage-b").addEventListener("change", refreshComparison);
    $("agg-select").addEventListener("change", refreshComparison);
    $("refresh-btn").addEventListener("click", refreshComparison);

    $("ingest-form").addEventListener("submit", async (evt) => {
      evt.preventDefault();
      $("ingest-status").className = "status";
      $("ingest-status").textContent = "Appending revision...";
      try {
        const payload = {
          series_id: $("ingest-series").value.trim(),
          obs_date: $("ingest-obs-date").value,
          vintage_ts: $("ingest-vintage-ts").value.trim(),
          value: Number($("ingest-value").value),
        };
        const res = await fetchJson("/api/ingest", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        $("ingest-status").textContent = `Ingested ${res.ingested} record(s).`;
        await loadSeriesMetadata(true);
        await refreshComparison();
      } catch (err) {
        $("ingest-status").className = "status err";
        $("ingest-status").textContent = err.message;
      }
    });

    (async () => {
      await loadSeriesMetadata(false);
      await refreshComparison();
    })();
  </script>
</body>
</html>
"""


class VintageHTTPHandler(BaseHTTPRequestHandler):
    """HTTP request handler for vintage-tsdb JSON API and UI."""

    def __init__(
        self,
        *args: Any,
        db: VintageTSDB,
        db_lock: threading.Lock,
        **kwargs: Any,
    ) -> None:
        self.db = db
        self.db_lock = db_lock
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        """Suppress noisy stderr request logging during tests and CLI runs."""
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _require_param(self, params: dict[str, list[str]], key: str) -> str:
        values = params.get(key)
        if not values or not values[0].strip():
            raise ValueError(f"Missing required query parameter: {key}")
        return values[0].strip()

    def _parse_bool_param(
        self,
        params: dict[str, list[str]],
        key: str,
        *,
        default: bool,
    ) -> bool:
        raw = params.get(key, [""])[0].strip().lower()
        if not raw:
            return default
        if raw in {"1", "true", "yes"}:
            return True
        if raw in {"0", "false", "no"}:
            return False
        raise ValueError(f"Invalid boolean parameter {key}={raw!r}")

    def _parse_optional_int_param(
        self,
        params: dict[str, list[str]],
        key: str,
    ) -> int | None:
        raw = params.get(key, [""])[0].strip()
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError as exc:
            raise ValueError(f"Invalid integer parameter {key}={raw!r}") from exc

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        try:
            if parsed.path == "/":
                self._send_html(_HTML_PAGE)
                return

            if parsed.path == "/api/series":
                with self.db_lock:
                    summaries = self.db.list_series()
                    vintages_by_series = {
                        s.series_id: [
                            vt.isoformat() for vt in self.db.list_vintages(s.series_id)
                        ]
                        for s in summaries
                    }
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "series": [s.to_dict() for s in summaries],
                        "vintages_by_series": vintages_by_series,
                    },
                )
                return

            if parsed.path == "/api/as_of":
                series_id = self._require_param(params, "series_id")
                as_of_raw = self._require_param(params, "as_of_ts")
                as_of_ts = parse_vintage_ts(as_of_raw)

                start_raw = params.get("start_date", [""])[0].strip()
                end_raw = params.get("end_date", [""])[0].strip()
                start_date = parse_obs_date(start_raw) if start_raw else None
                end_date = parse_obs_date(end_raw) if end_raw else None
                if start_date and end_date and start_date > end_date:
                    raise ValueError("start_date must be <= end_date")

                with self.db_lock:
                    rows = self.db.query_as_of(
                        series_id,
                        as_of_ts,
                        start_date=start_date,
                        end_date=end_date,
                    )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "series_id": series_id,
                        "as_of_ts": as_of_ts.isoformat(),
                        "points": [
                            {
                                "obs_date": obs_dt.isoformat(),
                                "value": value,
                                "vintage_ts": vt.isoformat(),
                            }
                            for obs_dt, value, vt in rows
                        ],
                    },
                )
                return

            if parsed.path == "/api/revisions":
                series_id = self._require_param(params, "series_id")
                obs_raw = self._require_param(params, "obs_date")
                obs_date = parse_obs_date(obs_raw)
                with self.db_lock:
                    history = self.db.query_revisions(series_id, obs_date)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "series_id": series_id,
                        "obs_date": obs_date.isoformat(),
                        "revisions": [
                            {"vintage_ts": vt.isoformat(), "value": value}
                            for vt, value in history
                        ],
                    },
                )
                return

            if parsed.path == "/api/triangle":
                series_id = self._require_param(params, "series_id")
                start_raw = params.get("start_date", [""])[0].strip()
                end_raw = params.get("end_date", [""])[0].strip()
                as_of_raw = params.get("as_of_ts", [""])[0].strip()

                start_date = parse_obs_date(start_raw) if start_raw else None
                end_date = parse_obs_date(end_raw) if end_raw else None
                if start_date and end_date and start_date > end_date:
                    raise ValueError("start_date must be <= end_date")
                as_of_ts = parse_vintage_ts(as_of_raw) if as_of_raw else None
                carry_forward = self._parse_bool_param(
                    params,
                    "carry_forward",
                    default=True,
                )

                with self.db_lock:
                    triangle = self.db.build_revision_triangle(
                        series_id,
                        start_date=start_date,
                        end_date=end_date,
                        as_of_ts=as_of_ts,
                        carry_forward=carry_forward,
                    )
                self._send_json(HTTPStatus.OK, triangle.to_dict())
                return

            if parsed.path == "/api/aggregate":
                series_id = self._require_param(params, "series_id")
                as_of_ts = parse_vintage_ts(self._require_param(params, "as_of_ts"))
                agg = params.get("agg", ["mean"])[0].strip() or "mean"
                window = self._parse_optional_int_param(params, "window")
                min_periods = self._parse_optional_int_param(params, "min_periods")

                is_rolling = (
                    window is not None
                    or min_periods is not None
                    or agg in {"yoy_pct", "qoq_ann"}
                )
                if is_rolling:
                    if agg not in SUPPORTED_ROLLING_AGGREGATIONS:
                        raise ValueError(
                            f"Unsupported rolling aggregation {agg!r}; expected one of "
                            f"{sorted(SUPPORTED_ROLLING_AGGREGATIONS)}"
                        )
                    start_raw = params.get("start_date", [""])[0].strip()
                    end_raw = params.get("end_date", [""])[0].strip()
                    start_date = parse_obs_date(start_raw) if start_raw else None
                    end_date = parse_obs_date(end_raw) if end_raw else None
                    if start_date and end_date and start_date > end_date:
                        raise ValueError("start_date must be <= end_date")

                    with self.db_lock:
                        points = self.db.rolling_aggregate(
                            series_id,
                            as_of_ts,
                            agg=agg,
                            window=window,
                            start_date=start_date,
                            end_date=end_date,
                            min_periods=min_periods,
                        )
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "series_id": series_id,
                            "as_of_ts": as_of_ts.isoformat(),
                            "start_date": start_date.isoformat() if start_date else None,
                            "end_date": end_date.isoformat() if end_date else None,
                            "agg": agg,
                            "window": window,
                            "points": [pt.to_dict() for pt in points],
                        },
                    )
                    return

                start_date = parse_obs_date(self._require_param(params, "start_date"))
                end_date = parse_obs_date(self._require_param(params, "end_date"))
                if start_date > end_date:
                    raise ValueError("start_date must be <= end_date")

                if agg not in SUPPORTED_AGGREGATIONS:
                    raise ValueError(
                        f"Unsupported aggregation {agg!r}; expected one of "
                        f"{sorted(SUPPORTED_AGGREGATIONS)}"
                    )

                with self.db_lock:
                    result = self.db.aggregate_range(
                        series_id,
                        as_of_ts,
                        start_date,
                        end_date,
                        agg=agg,
                    )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "series_id": series_id,
                        "as_of_ts": as_of_ts.isoformat(),
                        "start_date": start_date.isoformat(),
                        "end_date": end_date.isoformat(),
                        "agg": agg,
                        "value": result,
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/ingest":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})
            return

        try:
            length_hdr = self.headers.get("Content-Length")
            if length_hdr is None:
                raise ValueError("Missing Content-Length header")
            content_len = int(length_hdr)
            if content_len <= 0:
                raise ValueError("Request body must be non-empty JSON")
            raw_body = self.rfile.read(content_len)
            body = json.loads(raw_body.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("JSON body must be an object")

            block_telemetry_dict: dict[str, int | float] | None = None
            parsed_records: list[tuple[str, Any, datetime, float]] = []

            if "block_b64" in body:
                raw_b64 = body["block_b64"]
                if not isinstance(raw_b64, str) or not raw_b64.strip():
                    raise ValueError("'block_b64' must be a non-empty base64 string")
                try:
                    block_bytes = base64.b64decode(raw_b64.strip(), validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise ValueError(f"Invalid base64 in block_b64: {exc}") from exc
                decoded_records, block_telemetry = decode_block_with_telemetry(block_bytes)
                if not decoded_records:
                    raise ValueError("Decoded binary block contains no records")
                block_telemetry_dict = block_telemetry.to_dict()
                for rec in decoded_records:
                    parsed_records.append(
                        (rec.series_id, rec.obs_date, rec.vintage_ts, rec.value)
                    )
            else:
                if "records" in body:
                    raw_records = body["records"]
                    if not isinstance(raw_records, list) or not raw_records:
                        raise ValueError("'records' must be a non-empty list")
                else:
                    raw_records = [body]

                for item in raw_records:
                    if not isinstance(item, dict):
                        raise ValueError("Each record must be a JSON object")
                    series_id = item.get("series_id")
                    if not isinstance(series_id, str) or not series_id.strip():
                        raise ValueError("series_id must be a non-empty string")
                    if "obs_date" not in item or "vintage_ts" not in item or "value" not in item:
                        raise ValueError(
                            "Record must include series_id, obs_date, vintage_ts, and value"
                        )

                    obs_date = parse_obs_date(item["obs_date"])
                    vintage_ts = parse_vintage_ts(item["vintage_ts"])
                    raw_val = item["value"]
                    if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
                        raise ValueError("value must be a finite number")
                    val = float(raw_val)
                    if not math.isfinite(val):
                        raise ValueError("value must be finite")

                    parsed_records.append((series_id.strip(), obs_date, vintage_ts, val))

            with self.db_lock:
                entries = self.db.append_batch(parsed_records)

            response_payload: dict[str, Any] = {
                "ingested": len(entries),
                "records": [
                    {
                        "series_id": rec[0],
                        "obs_date": rec[1].isoformat(),
                        "vintage_ts": rec[2].isoformat(),
                        "value": rec[3],
                        "offset": entry.offset,
                    }
                    for rec, entry in zip(parsed_records, entries)
                ],
            }
            if block_telemetry_dict is not None:
                response_payload["block_telemetry"] = block_telemetry_dict

            self._send_json(HTTPStatus.CREATED, response_payload)
        except (ValueError, TypeError, json.JSONDecodeError, CodecError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def create_server(
    db: VintageTSDB,
    host: str = "127.0.0.1",
    port: int = 8082,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer bound to host:port backed by db."""
    db_lock = threading.Lock()
    handler_cls = partial(VintageHTTPHandler, db=db, db_lock=db_lock)
    return ThreadingHTTPServer((host, port), handler_cls)


def build_arg_parser() -> argparse.ArgumentParser:
    """Construct CLI argument parser for vintage_tsdb.server."""
    parser = argparse.ArgumentParser(
        prog="python3 -m vintage_tsdb.server",
        description="Run the vintage-tsdb HTTP API and Chrome SVG revision-comparison UI.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8082, help="Bind port (default: 8082)")
    parser.add_argument(
        "--db",
        default="vintage_tsdb.vts",
        help="Path to binary .vts log file (default: vintage_tsdb.vts)",
    )
    parser.add_argument(
        "--fixtures",
        default=None,
        help="Optional JSON fixtures path to load on startup",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the UI in a browser",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for launching the vintage-tsdb HTTP server."""
    args = build_arg_parser().parse_args(argv)
    db_path = Path(args.db)

    with VintageTSDB(db_path) as db:
        if args.fixtures is not None:
            seed_database(db, args.fixtures)
        elif not db.list_series():
            seed_database(db)

        server = create_server(db, host=args.host, port=args.port)
        actual_host, actual_port = server.server_address[:2]
        url = f"http://{actual_host}:{actual_port}/"
        print(f"vintage-tsdb server listening on {url} (db={db_path})")

        if not args.no_browser:
            threading.Timer(0.2, webbrowser.open, args=(url,)).start()

        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down vintage-tsdb server.")
        finally:
            server.shutdown()
            server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
