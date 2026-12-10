"""Local HTTP JSON API and zero-dependency Chrome SVG revision-comparison UI."""

from __future__ import annotations

import argparse
import base64
import binascii
from datetime import date, datetime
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
    HEADER_SIZE,
    CodecError,
    decode_block_with_telemetry,
    encode_block_with_telemetry,
    parse_obs_date,
    parse_vintage_ts,
    read_next_record,
    validate_header,
)
from .engine import (
    SUPPORTED_AGGREGATIONS,
    SUPPORTED_ROLLING_AGGREGATIONS,
    VintageTSDB,
)
from .fixtures_loader import seed_database
from .query import (
    execute_console_query,
    format_query_csv,
    format_triangle_csv,
)

_HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>vintage-tsdb — Real-Time Macro Revision Explorer</title>
  <style>
    :root {
      --bg: #080e1a;
      --bg-elev: #0f172a;
      --panel: #131d31;
      --panel-alt: #18253d;
      --border: #26354f;
      --border-strong: #384d70;
      --text: #f1f5f9;
      --text-soft: #cbd5e1;
      --muted: #94a3b8;
      --dim: #64748b;
      --init: #f59e0b;
      --latest: #a78bfa;
      --selected: #38bdf8;
      --pos: #22c55e;
      --neg: #f43f5e;
      --warn: #fbbf24;
      --font-sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: var(--font-sans);
      background: radial-gradient(circle at top right, #13203b 0%, var(--bg) 52%);
      color: var(--text);
      line-height: 1.45;
      min-height: 100vh;
    }
    header {
      padding: 14px 24px;
      border-bottom: 1px solid var(--border);
      background: rgba(15, 23, 42, 0.92);
      backdrop-filter: blur(8px);
      position: sticky;
      top: 0;
      z-index: 30;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }
    .brand h1 {
      margin: 0;
      font-size: 18px;
      font-weight: 700;
      letter-spacing: -0.02em;
      font-family: var(--font-mono);
    }
    .badge {
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      padding: 3px 8px;
      border-radius: 999px;
      background: rgba(56, 189, 248, 0.14);
      color: var(--selected);
      border: 1px solid rgba(56, 189, 248, 0.32);
    }
    .subtitle {
      font-size: 12.5px;
      color: var(--muted);
    }
    .header-right {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .live-pill {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 5px 11px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--bg-elev);
      font-size: 12px;
      font-family: var(--font-mono);
      color: var(--text-soft);
    }
    .pulse-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--pos);
      box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.22);
    }
    .series-pills {
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
    }
    .pill-btn {
      width: auto;
      padding: 5px 10px;
      font-size: 12px;
      font-family: var(--font-mono);
      font-weight: 600;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--bg-elev);
      color: var(--muted);
      cursor: pointer;
      transition: all 0.15s ease;
    }
    .pill-btn:hover {
      border-color: var(--selected);
      color: var(--text);
      background: var(--panel-alt);
    }
    .pill-btn.active {
      background: rgba(56, 189, 248, 0.16);
      border-color: var(--selected);
      color: var(--selected);
    }
    main {
      max-width: 1400px;
      margin: 0 auto;
      padding: 18px 22px 44px;
      display: grid;
      gap: 16px;
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px 18px;
      box-shadow: 0 8px 24px rgba(2, 6, 23, 0.35);
      min-width: 0;
    }
    .console-grid > *, .split-grid > * { min-width: 0; }
    .controls {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(165px, 1fr));
      gap: 12px;
      align-items: end;
    }
    label {
      display: block;
      font-size: 11px;
      color: var(--muted);
      margin-bottom: 4px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }
    select, input, button {
      width: 100%;
      padding: 8px 10px;
      border-radius: 7px;
      border: 1px solid var(--border);
      background: var(--bg-elev);
      color: var(--text);
      font-size: 13px;
      font-family: inherit;
    }
    select:focus, input:focus {
      outline: none;
      border-color: var(--selected);
    }
    button {
      background: #0284c7;
      border-color: #0284c7;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.15s ease, border-color 0.15s ease;
    }
    button:hover { background: #0369a1; border-color: #0369a1; }
    button.btn-ghost {
      background: var(--bg-elev);
      border-color: var(--border);
      color: var(--text-soft);
    }
    button.btn-ghost:hover {
      background: var(--panel-alt);
      border-color: var(--selected);
      color: var(--text);
    }
    button.btn-ghost.active {
      background: rgba(56, 189, 248, 0.18);
      border-color: var(--selected);
      color: var(--selected);
    }

    /* Interactive Vintage Date Scrubber */
    .scrubber-panel {
      margin-top: 14px;
      padding: 14px 16px;
      border-radius: 10px;
      background: linear-gradient(135deg, rgba(24, 37, 61, 0.92), rgba(15, 23, 42, 0.96));
      border: 1px solid var(--border-strong);
      display: grid;
      gap: 10px;
    }
    .scrubber-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
    }
    .scrubber-title-group {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .asof-pill {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 5px 12px;
      border-radius: 8px;
      background: rgba(56, 189, 248, 0.13);
      border: 1px solid rgba(56, 189, 248, 0.36);
      font-family: var(--font-mono);
      font-size: 13.5px;
      font-weight: 700;
      color: var(--selected);
    }
    .scrubber-meta {
      font-family: var(--font-mono);
      font-size: 12px;
      color: var(--muted);
    }
    .transport-bar {
      display: flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
    }
    .transport-bar button {
      width: auto;
      padding: 6px 11px;
      font-size: 12px;
      font-family: var(--font-mono);
    }
    .transport-bar select {
      width: auto;
      padding: 6px 8px;
      font-size: 12px;
      font-family: var(--font-mono);
    }
    input[type="range"].scrubber-range {
      -webkit-appearance: none;
      appearance: none;
      width: 100%;
      height: 8px;
      padding: 0;
      border: none;
      border-radius: 999px;
      background: linear-gradient(90deg, rgba(245, 158, 11, 0.45), rgba(56, 189, 248, 0.7), rgba(167, 139, 250, 0.7));
      cursor: pointer;
    }
    input[type="range"].scrubber-range::-webkit-slider-thumb {
      -webkit-appearance: none;
      appearance: none;
      width: 18px;
      height: 18px;
      border-radius: 50%;
      background: var(--selected);
      border: 2px solid #080e1a;
      box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.28);
      cursor: grab;
    }
    input[type="range"].scrubber-range::-moz-range-thumb {
      width: 18px;
      height: 18px;
      border-radius: 50%;
      background: var(--selected);
      border: 2px solid #080e1a;
      box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.28);
      cursor: grab;
    }
    .scrubber-ticks {
      display: flex;
      justify-content: space-between;
      font-family: var(--font-mono);
      font-size: 11px;
      color: var(--dim);
    }

    /* Telemetry & Metrics Grids */
    .telemetry-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(205px, 1fr));
      gap: 12px;
    }
    .metric {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
      display: grid;
      gap: 3px;
    }
    .metric.telemetry-card {
      background: linear-gradient(180deg, var(--panel-alt) 0%, var(--panel) 100%);
      border-color: var(--border-strong);
    }
    .metric .label {
      font-size: 10.5px;
      color: var(--muted);
      text-transform: uppercase;
      letter-spacing: 0.06em;
      font-weight: 600;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .metric .val {
      font-size: 20px;
      font-weight: 700;
      font-family: var(--font-mono);
      letter-spacing: -0.02em;
    }
    .metric .sub {
      font-size: 11.5px;
      font-family: var(--font-mono);
      color: var(--muted);
    }
    .crc-badge {
      padding: 2px 7px;
      border-radius: 999px;
      font-size: 10px;
      font-weight: 700;
      font-family: var(--font-mono);
    }
    .crc-ok {
      background: rgba(34, 197, 94, 0.16);
      color: var(--pos);
      border: 1px solid rgba(34, 197, 94, 0.35);
    }
    .crc-err {
      background: rgba(244, 63, 94, 0.16);
      color: var(--neg);
      border: 1px solid rgba(244, 63, 94, 0.35);
    }

    /* Charts */
    .chart-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
      flex-wrap: wrap;
      gap: 10px;
    }
    .chart-header h2 { margin: 0; font-size: 15px; font-weight: 600; }
    .legend {
      display: flex;
      gap: 8px;
      font-size: 12px;
      color: var(--muted);
      align-items: center;
      flex-wrap: wrap;
    }
    .legend-toggle {
      width: auto;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--bg-elev);
      color: var(--text-soft);
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
    }
    .legend-toggle.off {
      opacity: 0.45;
    }
    .swatch {
      display: inline-block;
      width: 14px;
      height: 3px;
      vertical-align: middle;
    }
    .swatch-dashed {
      border-top: 2px dashed var(--init);
      height: 0;
    }
    .readout-strip {
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      align-items: center;
      padding: 8px 12px;
      margin-bottom: 10px;
      border-radius: 8px;
      background: var(--bg-elev);
      border: 1px solid var(--border);
      font-family: var(--font-mono);
      font-size: 12px;
      color: var(--text-soft);
    }
    .readout-item strong { color: var(--text); }
    .svg-wrap { position: relative; width: 100%; overflow: hidden; }
    svg { width: 100%; height: auto; display: block; }
    .tooltip {
      position: absolute;
      pointer-events: none;
      background: rgba(8, 14, 26, 0.96);
      border: 1px solid var(--border-strong);
      border-radius: 8px;
      padding: 8px 11px;
      font-size: 12px;
      font-family: var(--font-mono);
      display: none;
      z-index: 20;
      white-space: nowrap;
      box-shadow: 0 10px 25px rgba(0, 0, 0, 0.45);
    }

    /* Revision Triangle Heatmap */
    .triangle-controls {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .triangle-controls select {
      width: auto;
      padding: 5px 10px;
      font-size: 12px;
    }
    .heat-legend {
      display: flex;
      align-items: center;
      gap: 10px;
      font-size: 11px;
      font-family: var(--font-mono);
      color: var(--muted);
      flex-wrap: wrap;
    }
    .heat-chip {
      display: inline-block;
      width: 12px;
      height: 12px;
      border-radius: 3px;
      vertical-align: middle;
      margin-right: 4px;
      border: 1px solid rgba(255, 255, 255, 0.14);
    }
    .triangle-scroll {
      max-height: 430px;
      overflow: auto;
      border: 1px solid var(--border);
      border-radius: 8px;
      background: var(--bg-elev);
    }
    table.tri-table {
      width: max-content;
      min-width: 100%;
      border-collapse: separate;
      border-spacing: 0;
      font-size: 11.5px;
      font-family: var(--font-mono);
    }
    table.tri-table th,
    table.tri-table td {
      padding: 6px 8px;
      text-align: right;
      border-bottom: 1px solid var(--border);
      border-right: 1px solid rgba(38, 53, 79, 0.6);
      white-space: nowrap;
    }
    table.tri-table thead th {
      position: sticky;
      top: 0;
      z-index: 4;
      background: var(--panel-alt);
      color: var(--muted);
      font-size: 10.5px;
      font-weight: 600;
      cursor: pointer;
    }
    table.tri-table thead th:hover {
      color: var(--selected);
    }
    table.tri-table .sticky-col-0 {
      position: sticky;
      left: 0;
      z-index: 5;
      text-align: left;
      background: var(--panel);
      font-weight: 600;
      border-right: 1px solid var(--border-strong);
    }
    table.tri-table thead th.sticky-col-0 {
      z-index: 6;
      background: var(--panel-alt);
    }
    table.tri-table tr.tri-row { cursor: pointer; }
    table.tri-table tr.tri-row:hover td.sticky-col-0 {
      background: rgba(56, 189, 248, 0.16);
      color: var(--selected);
    }
    table.tri-table tr.tri-row.selected td.sticky-col-0 {
      background: rgba(56, 189, 248, 0.24);
      color: #ffffff;
    }
    td.tri-empty { color: var(--dim); }
    td.tri-carried { color: var(--text-soft); }
    td.tri-release {
      font-weight: 700;
      color: #ffffff;
      box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.24);
    }
    th.tri-active-col {
      background: rgba(56, 189, 248, 0.22) !important;
      color: var(--selected) !important;
      border-bottom: 2px solid var(--selected) !important;
    }
    td.tri-active-col {
      box-shadow: inset 2px 0 0 rgba(56, 189, 248, 0.6), inset -2px 0 0 rgba(56, 189, 248, 0.6);
    }

    /* Comparison & History Tables */
    .split-grid {
      display: grid;
      grid-template-columns: 1.55fr 1fr;
      gap: 16px;
    }
    .table-scroll { max-height: 360px; overflow: auto; }
    table.std-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 12.5px;
      font-family: var(--font-mono);
    }
    table.std-table th, table.std-table td {
      padding: 7px 9px;
      text-align: left;
      border-bottom: 1px solid var(--border);
      white-space: nowrap;
    }
    table.std-table th {
      position: sticky;
      top: 0;
      background: var(--panel);
      color: var(--muted);
      font-size: 10.5px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }
    tr.clickable { cursor: pointer; }
    tr.clickable:hover { background: rgba(56, 189, 248, 0.12); }
    tr.selected { background: rgba(56, 189, 248, 0.2); }
    .pos { color: var(--pos); }
    .neg { color: var(--neg); }
    .init-color { color: var(--init); }
    .latest-color { color: var(--latest); }
    .sel-color { color: var(--selected); }
    .muted { color: var(--muted); }
    .status { font-size: 12px; color: var(--muted); margin-top: 8px; }
    .status.err { color: var(--neg); }

    /* Query Console & Integrity Panel */
    .console-bar {
      display: grid;
      grid-template-columns: 1fr auto auto;
      gap: 10px;
      align-items: center;
    }
    .console-bar input {
      font-family: var(--font-mono);
      font-size: 13px;
    }
    .console-bar button {
      width: auto;
      padding: 8px 14px;
      white-space: nowrap;
    }
    .console-presets {
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
      margin-top: 10px;
    }
    .console-chip {
      width: auto;
      padding: 4px 10px;
      font-size: 11.5px;
      font-family: var(--font-mono);
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--bg-elev);
      color: var(--text-soft);
      cursor: pointer;
    }
    .console-chip:hover {
      border-color: var(--selected);
      color: var(--selected);
      background: var(--panel-alt);
    }
    .console-grid {
      display: grid;
      grid-template-columns: 1.35fr 1fr;
      gap: 14px;
      margin-top: 12px;
      align-items: start;
    }
    .integrity-actions {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .integrity-actions button {
      width: auto;
      padding: 7px 14px;
    }
    .integrity-summary {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 10px;
      margin-bottom: 12px;
    }
    .export-btn {
      width: auto;
      padding: 5px 11px;
      font-size: 12px;
      font-family: var(--font-mono);
    }

    @media (max-width: 1024px) {
      .console-grid { grid-template-columns: 1fr; }
      .split-grid { grid-template-columns: 1fr; }
    }
    @media (max-width: 640px) {
      .console-bar { grid-template-columns: 1fr; }
      header { padding: 12px 14px; }
      main { padding: 12px 12px 32px; gap: 12px; }
      .card { padding: 12px 13px; }
      .controls { grid-template-columns: 1fr 1fr; }
      .telemetry-grid { grid-template-columns: 1fr 1fr; }
    }
    @media (max-width: 440px) {
      .controls { grid-template-columns: 1fr; }
      .telemetry-grid { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <h1>vintage-tsdb</h1>
      <span class="badge">Bitemporal Macro Explorer</span>
      <div class="series-pills" id="series-pills"></div>
    </div>
    <div class="header-right">
      <div class="live-pill">
        <span class="pulse-dot" id="header-dot"></span>
        <span id="header-meta">Loading series...</span>
      </div>
    </div>
  </header>

  <main>
    <section class="card">
      <div class="controls">
        <div>
          <label for="series-select">Series ID</label>
          <select id="series-select"></select>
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
          <label for="vintage-a">Baseline Vintage (A)</label>
          <select id="vintage-a"></select>
        </div>
        <div>
          <label for="vintage-b">Selected Vintage (AS OF)</label>
          <select id="vintage-b"></select>
        </div>
        <div>
          <label for="delta-mode">Delta Mode</label>
          <select id="delta-mode">
            <option value="initial" selected>Selected - Initial</option>
            <option value="baseline">Selected - Baseline A</option>
            <option value="latest">Latest - Selected</option>
          </select>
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
          <button id="refresh-btn" type="button">Refresh View</button>
        </div>
      </div>

      <div class="scrubber-panel" aria-label="Interactive Vintage Date Scrubber">
        <div class="scrubber-top">
          <div class="scrubber-title-group">
            <span class="asof-pill" id="scrubber-date-display">AS OF -</span>
            <span class="scrubber-meta" id="scrubber-index-display">Vintage 0 / 0</span>
          </div>
          <div class="transport-bar">
            <button type="button" class="btn-ghost" id="btn-first" title="First release">|&lt;&lt;</button>
            <button type="button" class="btn-ghost" id="btn-prev" title="Previous release">&lt; Step</button>
            <button type="button" id="btn-play" title="Play historical vintages">Play</button>
            <button type="button" class="btn-ghost" id="btn-next" title="Next release">Step &gt;</button>
            <button type="button" class="btn-ghost" id="btn-last" title="Latest release">&gt;&gt;|</button>
            <select id="play-speed" aria-label="Playback speed">
              <option value="650">1x</option>
              <option value="320" selected>2x</option>
              <option value="140">4x</option>
            </select>
          </div>
        </div>
        <input id="vintage-scrubber" class="scrubber-range" type="range" min="0" max="0" value="0" step="1" aria-label="Vintage date scrubber" />
        <div class="scrubber-ticks">
          <span id="scrubber-min-label">-</span>
          <span id="scrubber-mid-label">-</span>
          <span id="scrubber-max-label">-</span>
        </div>
      </div>

      <div id="query-status" class="status"></div>
    </section>

    <section class="telemetry-grid" aria-label="Storage and revision telemetry">
      <div class="metric telemetry-card">
        <div class="label">
          <span>CRC32 Block Status</span>
          <span class="crc-badge crc-ok" id="tel-crc-badge">-</span>
        </div>
        <div class="val" id="tel-crc-hex">-</div>
        <div class="sub" id="tel-crc-sub">Verifying binary log...</div>
      </div>
      <div class="metric telemetry-card">
        <div class="label">Compression Ratio (Delta+XOR)</div>
        <div class="val sel-color" id="tel-comp-ratio">-</div>
        <div class="sub" id="tel-comp-sub">-</div>
      </div>
      <div class="metric telemetry-card">
        <div class="label">Mean Abs Revision</div>
        <div class="val init-color" id="tel-mean-rev">-</div>
        <div class="sub" id="tel-mean-rev-sub">-</div>
      </div>
      <div class="metric telemetry-card">
        <div class="label">Max Abs Revision</div>
        <div class="val neg" id="tel-max-rev">-</div>
        <div class="sub" id="tel-max-rev-sub">-</div>
      </div>
    </section>

    <section class="telemetry-grid" aria-label="AS OF range aggregate metrics">
      <div class="metric">
        <div class="label">Baseline A Aggregate</div>
        <div class="val muted" id="metric-agg-a">-</div>
      </div>
      <div class="metric">
        <div class="label">Selected AS OF Aggregate</div>
        <div class="val sel-color" id="metric-agg-b">-</div>
      </div>
      <div class="metric">
        <div class="label">Aggregate Revision (AS OF - A)</div>
        <div class="val" id="metric-agg-diff">-</div>
      </div>
      <div class="metric">
        <div class="label">Revised vs Initial</div>
        <div class="val" id="metric-revised-count">-</div>
      </div>
    </section>

    <section class="card" id="query-console-card" aria-label="Bitemporal query console">
      <div class="chart-header">
        <div>
          <h2>Query Console</h2>
          <div class="subtitle">Run key=value bitemporal queries (series, asof, start, end, agg, window) and export results to CSV</div>
        </div>
      </div>
      <form id="console-form" class="console-bar">
        <input id="console-query-input" type="text" value="series=GDP asof=2023-06-30 agg=yoy_pct window=4" aria-label="Bitemporal query string" required />
        <button id="console-run-btn" type="submit">Run Query</button>
        <button id="btn-export-query-csv" type="button" class="btn-ghost">Export Query CSV</button>
      </form>
      <div class="console-presets" aria-label="Sample queries">
        <button type="button" class="console-chip" data-query="series=GDP asof=2023-06-30 agg=yoy_pct window=4">GDP YoY (window=4)</button>
        <button type="button" class="console-chip" data-query="series=CPI agg=mean window=3">CPI 3M Rolling Mean</button>
        <button type="button" class="console-chip" data-query="series=UNRATE start=2024-06-01">UNRATE Since 2024-06</button>
        <button type="button" class="console-chip" data-query="series=PAYROLLS agg=mean window=3">Payrolls 3M Mean</button>
        <button type="button" class="console-chip" data-query="series=POLICY_RATE">Policy Rate Latest</button>
      </div>
      <div id="console-status" class="status"></div>
      <div class="console-grid">
        <div class="svg-wrap">
          <svg id="console-chart" viewBox="0 0 960 240" aria-label="Query console chart"></svg>
        </div>
        <div class="table-scroll" style="max-height: 240px;">
          <table class="std-table" id="console-results-table">
            <thead>
              <tr>
                <th>Obs Date</th>
                <th>Raw</th>
                <th>Result</th>
                <th>Vintage TS</th>
              </tr>
            </thead>
            <tbody id="console-results-tbody"></tbody>
          </table>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="chart-header">
        <h2>Multi-Vintage Overlay (Initial Release vs Latest Revised vs Selected AS OF)</h2>
        <div class="legend">
          <button type="button" class="legend-toggle" id="toggle-initial">
            <span class="swatch swatch-dashed"></span>Initial Release
          </button>
          <button type="button" class="legend-toggle" id="toggle-latest">
            <span class="swatch" style="background: var(--latest);"></span>Latest Revised
          </button>
          <button type="button" class="legend-toggle" id="toggle-selected">
            <span class="swatch" style="background: var(--selected);"></span>Selected AS OF
          </button>
        </div>
      </div>
      <div class="readout-strip" id="crosshair-readout">
        <span class="muted">Hover chart for crosshairs and multi-vintage delta readout. Click any point to inspect full revision history.</span>
      </div>
      <div class="svg-wrap">
        <svg id="overlay-chart" viewBox="0 0 960 350" aria-label="Multi-vintage comparison overlay chart"></svg>
        <div id="overlay-tooltip" class="tooltip"></div>
      </div>
    </section>

    <section class="card">
      <div class="chart-header">
        <h2 id="delta-chart-title">Revision Delta Bars (Selected AS OF - Initial Release)</h2>
        <div class="legend">
          <span><span class="swatch" style="background: var(--pos);"></span>Upward revision</span>
          <span><span class="swatch" style="background: var(--neg);"></span>Downward revision</span>
        </div>
      </div>
      <div class="svg-wrap">
        <svg id="delta-chart" viewBox="0 0 960 200" aria-label="Revision delta bar chart"></svg>
        <div id="delta-tooltip" class="tooltip"></div>
      </div>
    </section>

    <section class="card">
      <div class="chart-header">
        <div>
          <h2>Revision Triangle Heatmap (obs_date rows x vintage_ts columns)</h2>
          <div class="subtitle">Click any column header to jump the scrubber to that vintage, or any row to inspect observation history</div>
        </div>
        <div class="triangle-controls">
          <div class="heat-legend">
            <span><span class="heat-chip" style="background: rgba(245,158,11,0.28);"></span>Initial</span>
            <span><span class="heat-chip" style="background: rgba(34,197,94,0.42);"></span>Upward</span>
            <span><span class="heat-chip" style="background: rgba(244,63,94,0.42);"></span>Downward</span>
            <span><span class="heat-chip" style="background: rgba(255,255,255,0.12); box-shadow: inset 0 0 0 1px rgba(255,255,255,0.5);"></span>Exact Print</span>
          </div>
          <select id="triangle-mode" aria-label="Revision triangle display mode">
            <option value="carry" selected>Carry-Forward Matrix</option>
            <option value="sparse">Exact Release Events</option>
          </select>
          <button id="btn-export-triangle-csv" type="button" class="btn-ghost export-btn">Export Triangle CSV</button>
        </div>
      </div>
      <div class="triangle-scroll" id="triangle-scroll">
        <table class="tri-table" id="triangle-table">
          <thead id="triangle-thead"></thead>
          <tbody id="triangle-tbody"></tbody>
        </table>
      </div>
    </section>

    <section class="split-grid">
      <div class="card">
        <div class="chart-header">
          <h2>Observation Comparison Table</h2>
          <span class="subtitle">Click any row to inspect step-by-step revisions</span>
        </div>
        <div class="table-scroll">
          <table class="std-table">
            <thead>
              <tr>
                <th>Obs Date</th>
                <th>Initial</th>
                <th>Baseline A</th>
                <th>Selected AS OF</th>
                <th>Latest</th>
                <th>Delta</th>
              </tr>
            </thead>
            <tbody id="comparison-tbody"></tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="chart-header">
          <h2>Observation Revision History</h2>
          <span id="selected-obs-label" class="subtitle">Select an observation date</span>
        </div>
        <div class="table-scroll">
          <table class="std-table">
            <thead>
              <tr>
                <th>Release (Vintage TS)</th>
                <th>Value</th>
                <th>Step Delta</th>
                <th>Vs Initial</th>
              </tr>
            </thead>
            <tbody id="revisions-tbody"></tbody>
          </table>
        </div>
      </div>
    </section>

    <section class="card" id="integrity-panel" aria-label="Block storage CRC32 integrity panel">
      <div class="chart-header">
        <div>
          <h2>Block Storage Integrity (CRC32)</h2>
          <div class="subtitle">Verify CRC32 checksums across all stored VTSBLK01 binary blocks</div>
        </div>
        <div class="integrity-actions">
          <span class="crc-badge crc-ok" id="verify-status-badge">PENDING</span>
          <button id="btn-verify-blocks" type="button">Verify blocks</button>
        </div>
      </div>
      <div class="integrity-summary">
        <div class="metric">
          <div class="label">Status</div>
          <div class="val" id="verify-status">-</div>
        </div>
        <div class="metric">
          <div class="label">Passed Blocks</div>
          <div class="val pos" id="verify-passed">-</div>
        </div>
        <div class="metric">
          <div class="label">Failed Blocks</div>
          <div class="val neg" id="verify-failed">-</div>
        </div>
        <div class="metric">
          <div class="label">Total Blocks</div>
          <div class="val sel-color" id="verify-total">-</div>
        </div>
      </div>
      <div class="table-scroll" style="max-height: 220px;">
        <table class="std-table" id="integrity-table">
          <thead>
            <tr>
              <th>Block #</th>
              <th>Series</th>
              <th>Records</th>
              <th>Bytes</th>
              <th>CRC32</th>
              <th>Ratio</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody id="integrity-tbody"></tbody>
        </table>
      </div>
      <div id="verify-message" class="status"></div>
    </section>

    <section class="card">
      <div class="chart-header">
        <h2>Ingest Revision</h2>
        <span class="subtitle">Append an immutable bitemporal record via POST /api/ingest</span>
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
      vintages: [],
      vintageMs: [],
      scrubberIndex: 0,
      selectedObsDate: null,
      triangle: null,
      telemetry: null,
      asOfCache: new Map(),
      aggCache: new Map(),
      playTimer: null,
      triangleMode: "carry",
      showInitial: true,
      showLatest: true,
      showSelected: true,
      refreshSeq: 0,
      syncTimer: null,
      latestServerRows: [],
    };

    const $ = (id) => document.getElementById(id);

    function escapeHtml(text) {
      return String(text)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }

    function fmtNum(v, digits = 3) {
      if (v === null || v === undefined || Number.isNaN(v)) return "-";
      return Number(v).toFixed(digits).replace(/\.?0+$/, (m) => (m.startsWith(".") ? "" : m));
    }

    function fmtSigned(v) {
      if (v === null || v === undefined || Number.isNaN(v)) return "-";
      const n = Number(v);
      const s = Math.abs(n) < 1e-12 ? "0" : n.toFixed(3).replace(/\.?0+$/, "");
      return n > 1e-12 ? "+" + s : s;
    }

    function fmtTsShort(vt) {
      if (!vt) return "-";
      return vt.replace("T", " ").replace("+00:00", "Z").slice(0, 16) + "Z";
    }

    function fmtTsCompact(vt) {
      if (!vt) return "-";
      return vt.slice(0, 10);
    }

    function fmtBytes(n) {
      if (n === null || n === undefined) return "-";
      if (n < 1024) return `${n} B`;
      if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
      return `${(n / (1024 * 1024)).toFixed(2)} MB`;
    }

    async function fetchJson(url, options) {
      const res = await fetch(url, options);
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.error || `HTTP ${res.status}`);
      }
      return data;
    }

    function stopPlayback() {
      if (state.playTimer !== null) {
        clearInterval(state.playTimer);
        state.playTimer = null;
      }
      $("btn-play").textContent = "Play";
      $("btn-play").classList.remove("active");
    }

    function renderSeriesPills() {
      const wrap = $("series-pills");
      wrap.innerHTML = "";
      const activeSid = $("series-select").value;
      for (const s of state.seriesMeta) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "pill-btn" + (s.series_id === activeSid ? " active" : "");
        btn.textContent = s.series_id;
        btn.addEventListener("click", () => {
          if ($("series-select").value !== s.series_id) {
            $("series-select").value = s.series_id;
            onSeriesChanged();
          }
        });
        wrap.appendChild(btn);
      }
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
      renderSeriesPills();
    }

    function updateSeriesControls(preserveVintages = false) {
      const sid = $("series-select").value;
      const meta = state.seriesMeta.find((s) => s.series_id === sid);
      if (!meta) return;

      const prevA = $("vintage-a").value;
      const prevScrubTs = state.vintages[state.scrubberIndex];

      if (!preserveVintages) {
        $("start-date").value = meta.min_obs_date;
        $("end-date").value = meta.max_obs_date;
      }
      $("ingest-series").value = sid;
      $("ingest-obs-date").value = meta.max_obs_date;
      $("ingest-vintage-ts").value = new Date().toISOString().slice(0, 19) + "+00:00";

      const vintages = state.vintagesBySeries[sid] || [];
      state.vintages = vintages;
      state.vintageMs = vintages.map((vt) => Date.parse(vt));

      const selA = $("vintage-a");
      const selB = $("vintage-b");
      selA.innerHTML = "";
      selB.innerHTML = "";

      for (const vt of vintages) {
        const label = vt.replace("T", " ").replace("+00:00", "Z");
        const optA = document.createElement("option");
        optA.value = vt;
        optA.textContent = label;
        selA.appendChild(optA);

        const optB = document.createElement("option");
        optB.value = vt;
        optB.textContent = label;
        selB.appendChild(optB);
      }

      const scrubber = $("vintage-scrubber");
      scrubber.min = 0;
      scrubber.max = Math.max(0, vintages.length - 1);

      if (vintages.length > 0) {
        if (preserveVintages && prevA && vintages.includes(prevA)) {
          selA.value = prevA;
        } else {
          selA.selectedIndex = Math.max(0, Math.floor((vintages.length - 1) * 0.25));
        }

        if (preserveVintages && prevScrubTs && vintages.includes(prevScrubTs)) {
          state.scrubberIndex = vintages.indexOf(prevScrubTs);
        } else {
          state.scrubberIndex = Math.max(0, Math.floor((vintages.length - 1) * 0.65));
        }
        scrubber.value = state.scrubberIndex;
        selB.selectedIndex = state.scrubberIndex;
        $("scrubber-min-label").textContent = fmtTsCompact(vintages[0]);
        $("scrubber-mid-label").textContent = fmtTsCompact(vintages[Math.floor((vintages.length - 1) / 2)]);
        $("scrubber-max-label").textContent = fmtTsCompact(vintages[vintages.length - 1]);
      } else {
        state.scrubberIndex = 0;
        scrubber.value = 0;
        $("scrubber-min-label").textContent = "-";
        $("scrubber-mid-label").textContent = "-";
        $("scrubber-max-label").textContent = "-";
      }
      updateScrubberHeader(0, 0);
    }

    function updateScrubberHeader(knownCount, totalCount) {
      const vt = state.vintages[state.scrubberIndex];
      $("scrubber-date-display").textContent = vt ? `AS OF ${fmtTsShort(vt)}` : "AS OF -";
      const totalV = state.vintages.length;
      const cov = totalCount > 0 ? ` • ${knownCount}/${totalCount} obs known` : "";
      $("scrubber-index-display").textContent = totalV > 0
        ? `Release ${state.scrubberIndex + 1} / ${totalV}${cov}`
        : "No vintages";
    }

    function createSvgEl(tag, attrs = {}) {
      const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [k, v] of Object.entries(attrs)) {
        el.setAttribute(k, String(v));
      }
      return el;
    }

    function computeSeriesRowsFromTriangle(asOfTs, baselineTs) {
      const tri = state.triangle;
      if (!tri || !tri.obs_dates || !tri.obs_dates.length) return [];
      const start = $("start-date").value;
      const end = $("end-date").value;
      const asOfMs = asOfTs ? Date.parse(asOfTs) : Infinity;
      const baseMs = baselineTs ? Date.parse(baselineTs) : Infinity;
      const triVtMs = tri.vintages.map((v) => Date.parse(v));

      const rows = [];
      for (let r = 0; r < tri.obs_dates.length; r++) {
        const obsDate = tri.obs_dates[r];
        if (start && obsDate < start) continue;
        if (end && obsDate > end) continue;
        const rowCells = tri.matrix[r];
        let initialVal = null;
        let latestVal = null;
        let selectedVal = null;
        let baselineVal = null;

        for (let c = 0; c < rowCells.length; c++) {
          const val = rowCells[c];
          if (val === null || val === undefined) continue;
          if (initialVal === null) initialVal = val;
          latestVal = val;
          if (triVtMs[c] <= asOfMs) selectedVal = val;
          if (triVtMs[c] <= baseMs) baselineVal = val;
        }
        rows.push({
          obs_date: obsDate,
          initialVal,
          baselineVal,
          selectedVal,
          latestVal,
        });
      }
      return rows;
    }

    function getDeltaValue(row) {
      const mode = $("delta-mode").value;
      if (mode === "baseline") {
        return row.selectedVal !== null && row.baselineVal !== null
          ? row.selectedVal - row.baselineVal
          : null;
      }
      if (mode === "latest") {
        return row.latestVal !== null && row.selectedVal !== null
          ? row.latestVal - row.selectedVal
          : null;
      }
      return row.selectedVal !== null && row.initialVal !== null
        ? row.selectedVal - row.initialVal
        : null;
    }

    function updateReadoutStrip(row) {
      const strip = $("crosshair-readout");
      if (!row) {
        strip.innerHTML = '<span class="muted">Hover chart for crosshairs and multi-vintage delta readout. Click any point to inspect full revision history.</span>';
        return;
      }
      const revInit = row.selectedVal !== null && row.initialVal !== null
        ? row.selectedVal - row.initialVal
        : null;
      const revLatest = row.latestVal !== null && row.selectedVal !== null
        ? row.latestVal - row.selectedVal
        : null;
      const initCls = revInit === null ? "muted" : revInit > 1e-9 ? "pos" : revInit < -1e-9 ? "neg" : "muted";
      const latCls = revLatest === null ? "muted" : revLatest > 1e-9 ? "pos" : revLatest < -1e-9 ? "neg" : "muted";

      strip.innerHTML =
        `<span class="readout-item">Obs: <strong>${escapeHtml(row.obs_date)}</strong></span>` +
        `<span class="readout-item init-color">Initial: <strong>${fmtNum(row.initialVal)}</strong></span>` +
        `<span class="readout-item sel-color">Selected: <strong>${row.selectedVal === null ? "Unreleased" : fmtNum(row.selectedVal)}</strong></span>` +
        `<span class="readout-item latest-color">Latest: <strong>${fmtNum(row.latestVal)}</strong></span>` +
        `<span class="readout-item ${initCls}">Selected-Init: <strong>${fmtSigned(revInit)}</strong></span>` +
        `<span class="readout-item ${latCls}">Latest-Selected: <strong>${fmtSigned(revLatest)}</strong></span>`;
    }

    function renderOverlayChart(rows) {
      const svg = $("overlay-chart");
      svg.innerHTML = "";
      const W = 960, H = 350;
      const pad = { top: 22, right: 28, bottom: 46, left: 60 };
      const plotW = W - pad.left - pad.right;
      const plotH = H - pad.top - pad.bottom;

      const vals = [];
      for (const r of rows) {
        if (state.showInitial && r.initialVal !== null) vals.push(r.initialVal);
        if (state.showLatest && r.latestVal !== null) vals.push(r.latestVal);
        if (state.showSelected && r.selectedVal !== null) vals.push(r.selectedVal);
      }
      if (!rows.length || !vals.length) {
        const t = createSvgEl("text", {
          x: W / 2, y: H / 2, fill: "#94a3b8", "text-anchor": "middle", "font-size": 14
        });
        t.textContent = "No observations released in selected range / AS OF date";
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
        minY -= span * 0.12;
        maxY += span * 0.12;
      }

      const xFor = (i) => pad.left + (rows.length === 1 ? plotW / 2 : (i / (rows.length - 1)) * plotW);
      const yFor = (v) => pad.top + ((maxY - v) / (maxY - minY)) * plotH;

      for (let g = 0; g <= 4; g++) {
        const yVal = minY + ((maxY - minY) * g) / 4;
        const y = yFor(yVal);
        svg.appendChild(createSvgEl("line", {
          x1: pad.left, y1: y, x2: W - pad.right, y2: y,
          stroke: "#26354f", "stroke-dasharray": "3 3", "stroke-width": 1
        }));
        const lbl = createSvgEl("text", {
          x: pad.left - 10, y: y + 4, fill: "#94a3b8", "text-anchor": "end", "font-size": 11,
          "font-family": "ui-monospace, monospace"
        });
        lbl.textContent = fmtNum(yVal, 2);
        svg.appendChild(lbl);
      }

      if (minY < 0 && maxY > 0) {
        const y0 = yFor(0);
        svg.appendChild(createSvgEl("line", {
          x1: pad.left, y1: y0, x2: W - pad.right, y2: y0,
          stroke: "#475569", "stroke-width": 1.2
        }));
      }

      const step = Math.max(1, Math.ceil(rows.length / 8));
      rows.forEach((r, i) => {
        if (i % step === 0 || i === rows.length - 1) {
          const lbl = createSvgEl("text", {
            x: xFor(i), y: H - 14, fill: "#94a3b8", "text-anchor": "middle", "font-size": 11,
            "font-family": "ui-monospace, monospace"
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

      if (state.showInitial) {
        const pInit = buildPath("initialVal");
        if (pInit) {
          svg.appendChild(createSvgEl("path", {
            d: pInit, fill: "none", stroke: "#f59e0b", "stroke-width": 2, "stroke-dasharray": "6 4"
          }));
        }
        rows.forEach((r, i) => {
          if (r.initialVal !== null) {
            svg.appendChild(createSvgEl("circle", {
              cx: xFor(i), cy: yFor(r.initialVal), r: 2.8, fill: "#f59e0b", opacity: 0.9
            }));
          }
        });
      }

      if (state.showLatest) {
        const pLat = buildPath("latestVal");
        if (pLat) {
          svg.appendChild(createSvgEl("path", {
            d: pLat, fill: "none", stroke: "#a78bfa", "stroke-width": 2, opacity: 0.88
          }));
        }
        rows.forEach((r, i) => {
          if (r.latestVal !== null) {
            svg.appendChild(createSvgEl("circle", {
              cx: xFor(i), cy: yFor(r.latestVal), r: 2.8, fill: "#a78bfa", opacity: 0.88
            }));
          }
        });
      }

      if (state.showSelected) {
        const pSel = buildPath("selectedVal");
        if (pSel) {
          svg.appendChild(createSvgEl("path", {
            d: pSel, fill: "none", stroke: "#38bdf8", "stroke-width": 2.75
          }));
        }
        rows.forEach((r, i) => {
          if (r.selectedVal !== null) {
            const isRevised = r.initialVal !== null && Math.abs(r.selectedVal - r.initialVal) > 1e-9;
            svg.appendChild(createSvgEl("circle", {
              cx: xFor(i),
              cy: yFor(r.selectedVal),
              r: isRevised ? 4.4 : 3.6,
              fill: "#38bdf8",
              stroke: isRevised ? "#080e1a" : "#0f172a",
              "stroke-width": 1.4
            }));
          }
        });
      }

      const crosshairG = createSvgEl("g", { style: "display:none; pointer-events:none" });
      const vLine = createSvgEl("line", {
        x1: 0, y1: pad.top, x2: 0, y2: H - pad.bottom,
        stroke: "#94a3b8", "stroke-width": 1, "stroke-dasharray": "4 3"
      });
      const hLine = createSvgEl("line", {
        x1: pad.left, y1: 0, x2: W - pad.right, y2: 0,
        stroke: "#38bdf8", "stroke-width": 1, "stroke-dasharray": "4 3", opacity: 0.55
      });
      const snapInit = createSvgEl("circle", { r: 6, fill: "none", stroke: "#f59e0b", "stroke-width": 2 });
      const snapLat = createSvgEl("circle", { r: 6, fill: "none", stroke: "#a78bfa", "stroke-width": 2 });
      const snapSel = createSvgEl("circle", { r: 6.5, fill: "none", stroke: "#38bdf8", "stroke-width": 2.5 });
      crosshairG.appendChild(vLine);
      crosshairG.appendChild(hLine);
      crosshairG.appendChild(snapInit);
      crosshairG.appendChild(snapLat);
      crosshairG.appendChild(snapSel);
      svg.appendChild(crosshairG);

      const tooltip = $("overlay-tooltip");
      const hitRect = createSvgEl("rect", {
        x: pad.left, y: pad.top, width: plotW, height: plotH,
        fill: "transparent", style: "cursor:crosshair"
      });

      const nearestIdx = (evt) => {
        const rect = svg.getBoundingClientRect();
        const svgX = ((evt.clientX - rect.left) / Math.max(1, rect.width)) * W;
        let best = 0;
        let bestDist = Infinity;
        for (let i = 0; i < rows.length; i++) {
          const d = Math.abs(xFor(i) - svgX);
          if (d < bestDist) {
            bestDist = d;
            best = i;
          }
        }
        return best;
      };

      hitRect.addEventListener("mousemove", (evt) => {
        const i = nearestIdx(evt);
        const r = rows[i];
        const cx = xFor(i);

        crosshairG.style.display = "block";
        vLine.setAttribute("x1", cx);
        vLine.setAttribute("x2", cx);

        const anchorVal = state.showSelected && r.selectedVal !== null
          ? r.selectedVal
          : r.latestVal !== null ? r.latestVal : r.initialVal;
        if (anchorVal !== null) {
          const cy = yFor(anchorVal);
          hLine.style.display = "block";
          hLine.setAttribute("y1", cy);
          hLine.setAttribute("y2", cy);
        } else {
          hLine.style.display = "none";
        }

        const setSnap = (el, val, visible) => {
          if (visible && val !== null) {
            el.style.display = "block";
            el.setAttribute("cx", cx);
            el.setAttribute("cy", yFor(val));
          } else {
            el.style.display = "none";
          }
        };
        setSnap(snapInit, r.initialVal, state.showInitial);
        setSnap(snapLat, r.latestVal, state.showLatest);
        setSnap(snapSel, r.selectedVal, state.showSelected);

        updateReadoutStrip(r);

        const revInit = r.selectedVal !== null && r.initialVal !== null ? fmtSigned(r.selectedVal - r.initialVal) : "-";
        const revLat = r.latestVal !== null && r.selectedVal !== null ? fmtSigned(r.latestVal - r.selectedVal) : "-";
        tooltip.innerHTML =
          `<div><strong>${escapeHtml(r.obs_date)}</strong></div>` +
          `<div class="init-color">Initial: ${fmtNum(r.initialVal)}</div>` +
          `<div class="sel-color">Selected: ${r.selectedVal === null ? "Unreleased" : fmtNum(r.selectedVal)}</div>` +
          `<div class="latest-color">Latest: ${fmtNum(r.latestVal)}</div>` +
          `<div>Rev vs Init: ${revInit}</div>` +
          `<div>Latest - Sel: ${revLat}</div>`;
        tooltip.style.display = "block";

        const wrapRect = svg.parentElement.getBoundingClientRect();
        const relX = evt.clientX - wrapRect.left;
        const relY = evt.clientY - wrapRect.top;
        const tipW = tooltip.offsetWidth || 195;
        const left = relX + 16 + tipW > wrapRect.width ? Math.max(8, relX - tipW - 14) : relX + 16;
        const top = Math.max(8, Math.min(relY - 18, wrapRect.height - 110));
        tooltip.style.left = `${left}px`;
        tooltip.style.top = `${top}px`;
      });

      hitRect.addEventListener("mouseleave", () => {
        crosshairG.style.display = "none";
        tooltip.style.display = "none";
        updateReadoutStrip(null);
      });

      hitRect.addEventListener("click", (evt) => {
        const i = nearestIdx(evt);
        loadRevisions(rows[i].obs_date);
      });

      svg.appendChild(hitRect);
    }

    function renderDeltaChart(rows) {
      const svg = $("delta-chart");
      svg.innerHTML = "";
      const mode = $("delta-mode").value;
      const titles = {
        initial: "Revision Delta Bars (Selected AS OF - Initial Release)",
        baseline: "Revision Delta Bars (Selected AS OF - Baseline Vintage A)",
        latest: "Remaining Revision Delta Bars (Latest Revised - Selected AS OF)",
      };
      $("delta-chart-title").textContent = titles[mode] || titles.initial;

      const W = 960, H = 200;
      const pad = { top: 18, right: 28, bottom: 36, left: 60 };
      const plotW = W - pad.left - pad.right;
      const plotH = H - pad.top - pad.bottom;

      if (!rows.length) return;
      const deltas = rows.map((r) => getDeltaValue(r));
      const numericDeltas = deltas.filter((d) => d !== null);
      const maxAbs = Math.max(0.05, ...numericDeltas.map((d) => Math.abs(d)));
      const yZero = pad.top + plotH / 2;
      const yScale = (plotH / 2) / (maxAbs * 1.18);

      [-maxAbs, 0, maxAbs].forEach((val) => {
        const y = yZero - val * yScale;
        svg.appendChild(createSvgEl("line", {
          x1: pad.left, y1: y, x2: W - pad.right, y2: y,
          stroke: val === 0 ? "#64748b" : "#26354f",
          "stroke-dasharray": val === 0 ? "" : "3 3",
          "stroke-width": 1
        }));
        const lbl = createSvgEl("text", {
          x: pad.left - 10, y: y + 4, fill: "#94a3b8", "text-anchor": "end", "font-size": 11,
          "font-family": "ui-monospace, monospace"
        });
        lbl.textContent = fmtSigned(val);
        svg.appendChild(lbl);
      });

      const slotW = plotW / rows.length;
      const barW = Math.max(4, Math.min(28, slotW * 0.64));
      const tooltip = $("delta-tooltip");

      rows.forEach((r, i) => {
        const delta = deltas[i];
        const x = pad.left + i * slotW + (slotW - barW) / 2;
        if (delta === null) {
          const rect = createSvgEl("rect", {
            x, y: yZero - 2, width: barW, height: 4, fill: "#334155", opacity: 0.4, rx: 1
          });
          svg.appendChild(rect);
          return;
        }
        const h = Math.abs(delta) * yScale;
        const y = delta >= 0 ? yZero - h : yZero;
        const fill = delta > 1e-9 ? "#22c55e" : delta < -1e-9 ? "#f43f5e" : "#475569";

        const rect = createSvgEl("rect", {
          x, y, width: barW, height: Math.max(2, h), fill, rx: 2, style: "cursor:pointer"
        });
        rect.addEventListener("mouseenter", (evt) => {
          tooltip.innerHTML =
            `<div><strong>${escapeHtml(r.obs_date)}</strong></div>` +
            `<div>Delta: <span class="${delta > 1e-9 ? "pos" : delta < -1e-9 ? "neg" : "muted"}">${fmtSigned(delta)}</span></div>`;
          tooltip.style.display = "block";
          const wrapRect = svg.parentElement.getBoundingClientRect();
          const relX = evt.clientX - wrapRect.left;
          const relY = evt.clientY - wrapRect.top;
          const tipW = tooltip.offsetWidth || 150;
          tooltip.style.left = `${relX + 14 + tipW > wrapRect.width ? Math.max(8, relX - tipW - 12) : relX + 14}px`;
          tooltip.style.top = `${Math.max(8, relY - 14)}px`;
        });
        rect.addEventListener("mouseleave", () => {
          tooltip.style.display = "none";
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
        const delta = getDeltaValue(r);
        const deltaClass = delta === null ? "muted" : delta > 1e-9 ? "pos" : delta < -1e-9 ? "neg" : "muted";
        tr.innerHTML =
          `<td>${escapeHtml(r.obs_date)}</td>` +
          `<td class="init-color">${fmtNum(r.initialVal)}</td>` +
          `<td class="muted">${fmtNum(r.baselineVal)}</td>` +
          `<td class="sel-color">${r.selectedVal === null ? "-" : fmtNum(r.selectedVal)}</td>` +
          `<td class="latest-color">${fmtNum(r.latestVal)}</td>` +
          `<td class="${deltaClass}">${fmtSigned(delta)}</td>`;
        tr.addEventListener("click", () => loadRevisions(r.obs_date));
        tbody.appendChild(tr);
      }
    }

    function renderTriangleHeatmap() {
      const thead = $("triangle-thead");
      const tbody = $("triangle-tbody");
      thead.innerHTML = "";
      tbody.innerHTML = "";

      const tri = state.triangle;
      if (!tri || !tri.obs_dates.length || !tri.vintages.length) {
        tbody.innerHTML = '<tr><td class="muted" style="text-align:left;padding:12px;">No revision triangle data available.</td></tr>';
        return;
      }

      const activeVt = state.vintages[state.scrubberIndex];
      const mode = state.triangleMode;
      const start = $("start-date").value;
      const end = $("end-date").value;

      // Compute global max abs delta from initial for color scaling
      let maxAbsDelta = 0.05;
      const rowMeta = tri.obs_dates.map((obsDate, rIdx) => {
        const cells = tri.matrix[rIdx];
        let firstCol = -1;
        let initialVal = null;
        let latestVal = null;
        for (let c = 0; c < cells.length; c++) {
          const v = cells[c];
          if (v !== null && v !== undefined) {
            if (firstCol === -1) {
              firstCol = c;
              initialVal = v;
            }
            latestVal = v;
            const d = Math.abs(v - initialVal);
            if (d > maxAbsDelta) maxAbsDelta = d;
          }
        }
        return { obsDate, rIdx, firstCol, initialVal, latestVal };
      }).filter((m) => (!start || m.obsDate >= start) && (!end || m.obsDate <= end));

      const trHead = document.createElement("tr");
      const thObs = document.createElement("th");
      thObs.className = "sticky-col-0";
      thObs.textContent = "Obs Date";
      trHead.appendChild(thObs);

      const thInit = document.createElement("th");
      thInit.textContent = "Init";
      trHead.appendChild(thInit);

      const thLat = document.createElement("th");
      thLat.textContent = "Latest";
      trHead.appendChild(thLat);

      tri.vintages.forEach((vt, cIdx) => {
        const th = document.createElement("th");
        th.dataset.colIdx = String(cIdx);
        th.dataset.vt = vt;
        th.textContent = fmtTsCompact(vt);
        th.title = `Jump scrubber to ${fmtTsShort(vt)}`;
        if (vt === activeVt) th.classList.add("tri-active-col");
        th.addEventListener("click", () => {
          const sIdx = state.vintages.indexOf(vt);
          if (sIdx !== -1) {
            stopPlayback();
            setScrubberIndex(sIdx, true);
          }
        });
        trHead.appendChild(th);
      });
      thead.appendChild(trHead);

      for (const meta of rowMeta) {
        const tr = document.createElement("tr");
        tr.className = "tri-row" + (state.selectedObsDate === meta.obsDate ? " selected" : "");
        tr.dataset.obsDate = meta.obsDate;

        const tdObs = document.createElement("td");
        tdObs.className = "sticky-col-0";
        tdObs.textContent = meta.obsDate;
        tr.appendChild(tdObs);

        const tdInit = document.createElement("td");
        tdInit.className = "init-color";
        tdInit.textContent = fmtNum(meta.initialVal, 2);
        tr.appendChild(tdInit);

        const tdLat = document.createElement("td");
        tdLat.className = "latest-color";
        tdLat.textContent = fmtNum(meta.latestVal, 2);
        tr.appendChild(tdLat);

        const rawRow = tri.matrix[meta.rIdx];
        let carriedVal = null;

        for (let c = 0; c < tri.vintages.length; c++) {
          const exactVal = rawRow[c];
          if (exactVal !== null && exactVal !== undefined) {
            carriedVal = exactVal;
          }
          const displayVal = mode === "carry" ? carriedVal : exactVal;
          const td = document.createElement("td");
          td.dataset.colIdx = String(c);
          td.dataset.vt = tri.vintages[c];
          if (tri.vintages[c] === activeVt) td.classList.add("tri-active-col");

          if (displayVal === null || displayVal === undefined) {
            td.classList.add("tri-empty");
            td.textContent = "-";
          } else {
            const isExact = exactVal !== null && exactVal !== undefined;
            const isInitCell = c === meta.firstCol && isExact;
            const delta = meta.initialVal !== null ? displayVal - meta.initialVal : 0;
            td.textContent = fmtNum(displayVal, 2);

            if (isInitCell) {
              td.style.background = "rgba(245, 158, 11, 0.22)";
              td.style.color = "#fcd34d";
              td.classList.add("tri-release");
            } else {
              if (delta > 1e-9) {
                const alpha = Math.min(0.55, 0.10 + (Math.abs(delta) / maxAbsDelta) * 0.45);
                td.style.background = `rgba(34, 197, 94, ${alpha.toFixed(3)})`;
              } else if (delta < -1e-9) {
                const alpha = Math.min(0.55, 0.10 + (Math.abs(delta) / maxAbsDelta) * 0.45);
                td.style.background = `rgba(244, 63, 94, ${alpha.toFixed(3)})`;
              } else {
                td.style.background = "rgba(148, 163, 184, 0.05)";
              }
              td.classList.add(isExact ? "tri-release" : "tri-carried");
            }
            td.title = `${meta.obsDate} @ ${fmtTsShort(tri.vintages[c])}\nValue: ${fmtNum(displayVal)}\nDelta vs Initial: ${fmtSigned(delta)}\n${isExact ? "Release event" : "Carried forward"}`;
          }
          tr.appendChild(td);
        }

        tr.addEventListener("click", () => loadRevisions(meta.obsDate));
        tbody.appendChild(tr);
      }
    }

    function updateTriangleActiveColumnHighlight() {
      const activeVt = state.vintages[state.scrubberIndex];
      const table = $("triangle-table");
      table.querySelectorAll("[data-vt]").forEach((el) => {
        el.classList.toggle("tri-active-col", Boolean(activeVt) && el.dataset.vt === activeVt);
      });
    }

    function renderTelemetryCards(tel) {
      if (!tel) return;
      const blk = tel.block_telemetry || {};
      const stats = tel.revision_stats || {};
      const crcOk = tel.log_crc_status === "VERIFIED" && blk.crc_verified !== false;

      const badge = $("tel-crc-badge");
      badge.textContent = tel.log_crc_status || "UNKNOWN";
      badge.className = "crc-badge " + (crcOk ? "crc-ok" : "crc-err");

      $("tel-crc-hex").textContent = blk.crc32_hex || "-";
      $("tel-crc-sub").textContent = `${tel.log_frames_verified || 0} log frames • ${fmtBytes(tel.log_file_bytes)}`;

      $("tel-comp-ratio").textContent = blk.compression_ratio ? `${Number(blk.compression_ratio).toFixed(2)}x` : "-";
      $("tel-comp-sub").textContent = `${fmtBytes(blk.raw_bytes)} -> ${fmtBytes(blk.compressed_bytes)} (${fmtNum(blk.bytes_per_record, 1)} B/rec)`;

      $("tel-mean-rev").textContent = fmtNum(stats.mean_abs_revision, 3);
      $("tel-mean-rev-sub").textContent = `Final mean: ${fmtNum(stats.mean_abs_final_revision, 3)} • Lag ${fmtNum(stats.mean_initial_release_lag_days, 1)}d`;

      $("tel-max-rev").textContent = fmtNum(stats.max_abs_revision, 3);
      $("tel-max-rev-sub").textContent = `Revised obs: ${stats.revised_observation_count || 0} / ${stats.observation_count || 0} (${stats.revision_count || 0} revs)`;

      const dot = $("header-dot");
      dot.style.background = crcOk ? "var(--pos)" : "var(--neg)";
    }

    async function loadRevisions(obsDate) {
      const sid = $("series-select").value;
      if (!sid || !obsDate) return;
      state.selectedObsDate = obsDate;
      $("selected-obs-label").textContent = `${sid} @ ${obsDate}`;

      document.querySelectorAll("#comparison-tbody tr").forEach((tr) => {
        tr.classList.toggle("selected", tr.firstChild && tr.firstChild.textContent === obsDate);
      });
      document.querySelectorAll("#triangle-tbody tr").forEach((tr) => {
        tr.classList.toggle("selected", tr.dataset.obsDate === obsDate);
      });

      try {
        const data = await fetchJson(
          `/api/revisions?series_id=${encodeURIComponent(sid)}&obs_date=${encodeURIComponent(obsDate)}`
        );
        const tbody = $("revisions-tbody");
        tbody.innerHTML = "";
        let prev = null;
        let initial = null;
        for (const rev of data.revisions) {
          if (initial === null) initial = rev.value;
          const step = prev === null ? null : rev.value - prev;
          const cum = rev.value - initial;
          prev = rev.value;
          const stepClass = step === null ? "muted" : step > 1e-9 ? "pos" : step < -1e-9 ? "neg" : "muted";
          const cumClass = step === null ? "muted" : cum > 1e-9 ? "pos" : cum < -1e-9 ? "neg" : "muted";
          const tr = document.createElement("tr");
          tr.innerHTML =
            `<td>${escapeHtml(rev.vintage_ts.replace("T", " ").replace("+00:00", "Z"))}</td>` +
            `<td>${fmtNum(rev.value)}</td>` +
            `<td class="${stepClass}">${step === null ? "initial" : fmtSigned(step)}</td>` +
            `<td class="${cumClass}">${step === null ? "-" : fmtSigned(cum)}</td>`;
          tbody.appendChild(tr);
        }
      } catch (err) {
        $("query-status").className = "status err";
        $("query-status").textContent = err.message;
      }
    }

    async function fetchAsOfCached(sid, start, end, asOfTs) {
      const key = `${sid}|${start}|${end}|${asOfTs}`;
      if (state.asOfCache.has(key)) return state.asOfCache.get(key);
      const qs = `series_id=${encodeURIComponent(sid)}&start_date=${encodeURIComponent(start)}&end_date=${encodeURIComponent(end)}&as_of_ts=${encodeURIComponent(asOfTs)}`;
      const res = await fetchJson(`/api/as_of?${qs}`);
      state.asOfCache.set(key, res);
      return res;
    }

    async function fetchAggCached(sid, start, end, asOfTs, agg) {
      const key = `${sid}|${start}|${end}|${asOfTs}|${agg}`;
      if (state.aggCache.has(key)) return state.aggCache.get(key);
      const qs = `series_id=${encodeURIComponent(sid)}&start_date=${encodeURIComponent(start)}&end_date=${encodeURIComponent(end)}&as_of_ts=${encodeURIComponent(asOfTs)}&agg=${encodeURIComponent(agg)}`;
      const res = await fetchJson(`/api/aggregate?${qs}`);
      state.aggCache.set(key, res);
      return res;
    }

    function applyLiveClientScrub() {
      const vtA = $("vintage-a").value;
      const vtSel = state.vintages[state.scrubberIndex];
      const rows = computeSeriesRowsFromTriangle(vtSel, vtA);
      const knownCount = rows.filter((r) => r.selectedVal !== null).length;
      const revisedVsInit = rows.filter((r) => r.selectedVal !== null && r.initialVal !== null && Math.abs(r.selectedVal - r.initialVal) > 1e-9).length;

      updateScrubberHeader(knownCount, rows.length);
      $("metric-revised-count").textContent = `${revisedVsInit} / ${knownCount}`;

      renderOverlayChart(rows);
      renderDeltaChart(rows);
      renderComparisonTable(rows);
      updateTriangleActiveColumnHighlight();
      return rows;
    }

    async function syncServerMetrics() {
      const sid = $("series-select").value;
      const vtA = $("vintage-a").value;
      const vtSel = state.vintages[state.scrubberIndex];
      const start = $("start-date").value;
      const end = $("end-date").value;
      const agg = $("agg-select").value;
      if (!sid || !vtA || !vtSel) return;

      const seq = ++state.refreshSeq;
      try {
        const [snapA, snapSel, aggA, aggSel] = await Promise.all([
          fetchAsOfCached(sid, start, end, vtA),
          fetchAsOfCached(sid, start, end, vtSel),
          fetchAggCached(sid, start, end, vtA, agg),
          fetchAggCached(sid, start, end, vtSel, agg),
        ]);
        if (seq !== state.refreshSeq) return;

        $("metric-agg-a").textContent = fmtNum(aggA.value);
        $("metric-agg-b").textContent = fmtNum(aggSel.value);
        const aggDiff = aggA.value !== null && aggSel.value !== null ? aggSel.value - aggA.value : null;
        const diffEl = $("metric-agg-diff");
        diffEl.textContent = fmtSigned(aggDiff);
        diffEl.className = "val " + (aggDiff === null ? "muted" : aggDiff > 1e-9 ? "pos" : aggDiff < -1e-9 ? "neg" : "muted");

        // Reconcile exact AS OF points from /api/as_of in case triangle wasn't loaded yet
        if (!state.triangle) {
          const mapA = new Map(snapA.points.map((p) => [p.obs_date, p.value]));
          const mapSel = new Map(snapSel.points.map((p) => [p.obs_date, p.value]));
          const dates = Array.from(new Set([...mapA.keys(), ...mapSel.keys()])).sort();
          const rows = dates.map((d) => ({
            obs_date: d,
            initialVal: null,
            baselineVal: mapA.has(d) ? mapA.get(d) : null,
            selectedVal: mapSel.has(d) ? mapSel.get(d) : null,
            latestVal: null,
          }));
          renderOverlayChart(rows);
          renderDeltaChart(rows);
          renderComparisonTable(rows);
        }
        $("query-status").className = "status";
        $("query-status").textContent = `Showing ${sid} AS OF ${fmtTsShort(vtSel)} (${snapSel.points.length} observations released).`;
      } catch (err) {
        if (seq === state.refreshSeq) {
          $("query-status").className = "status err";
          $("query-status").textContent = err.message;
        }
      }
    }

    function setScrubberIndex(idx, immediateSync = false) {
      if (!state.vintages.length) return;
      const clamped = Math.max(0, Math.min(state.vintages.length - 1, idx));
      state.scrubberIndex = clamped;
      $("vintage-scrubber").value = clamped;
      $("vintage-b").selectedIndex = clamped;

      applyLiveClientScrub();

      if (state.syncTimer !== null) {
        clearTimeout(state.syncTimer);
        state.syncTimer = null;
      }
      if (immediateSync) {
        syncServerMetrics();
      } else {
        state.syncTimer = setTimeout(() => {
          state.syncTimer = null;
          syncServerMetrics();
        }, 45);
      }
    }

    async function refreshSeriesData() {
      const sid = $("series-select").value;
      const start = $("start-date").value;
      const end = $("end-date").value;
      if (!sid) return;

      $("query-status").className = "status";
      $("query-status").textContent = `Loading bitemporal matrix & telemetry for ${sid}...`;

      try {
        const qsTel = `series_id=${encodeURIComponent(sid)}` +
          (start ? `&start_date=${encodeURIComponent(start)}` : "") +
          (end ? `&end_date=${encodeURIComponent(end)}` : "");

        const [tri, tel] = await Promise.all([
          fetchJson(`/api/triangle?series_id=${encodeURIComponent(sid)}&carry_forward=false`),
          fetchJson(`/api/telemetry?${qsTel}`),
        ]);
        state.triangle = tri;
        state.telemetry = tel;

        renderTelemetryCards(tel);
        const rows = applyLiveClientScrub();
        renderTriangleHeatmap();
        await syncServerMetrics();

        if (rows.length > 0) {
          const validDates = rows.map((r) => r.obs_date);
          const targetDate = state.selectedObsDate && validDates.includes(state.selectedObsDate)
            ? state.selectedObsDate
            : validDates[validDates.length - 1];
          await loadRevisions(targetDate);
        } else {
          $("revisions-tbody").innerHTML = "";
          $("selected-obs-label").textContent = "No observations in range";
        }
      } catch (err) {
        $("query-status").className = "status err";
        $("query-status").textContent = err.message;
      }
    }

    async function loadSeriesMetadata(preserveSelection = false) {
      const prevSeries = $("series-select").value;
      const data = await fetchJson("/api/series");
      state.seriesMeta = data.series;
      state.vintagesBySeries = data.vintages_by_series || {};
      const totalRevs = state.seriesMeta.reduce((acc, s) => acc + s.revision_count, 0);
      $("header-meta").textContent = `${state.seriesMeta.length} series | ${totalRevs} revisions`;

      populateSeriesDropdowns();
      if (preserveSelection && prevSeries && state.seriesMeta.some((s) => s.series_id === prevSeries)) {
        $("series-select").value = prevSeries;
        updateSeriesControls(true);
        renderSeriesPills();
      }
    }

    function onSeriesChanged() {
      stopPlayback();
      state.selectedObsDate = null;
      state.triangle = null;
      updateSeriesControls(false);
      renderSeriesPills();
      refreshSeriesData();
    }

    $("series-select").addEventListener("change", onSeriesChanged);
    $("start-date").addEventListener("change", () => refreshSeriesData());
    $("end-date").addEventListener("change", () => refreshSeriesData());
    $("vintage-a").addEventListener("change", () => {
      applyLiveClientScrub();
      syncServerMetrics();
    });
    $("vintage-b").addEventListener("change", () => {
      stopPlayback();
      setScrubberIndex($("vintage-b").selectedIndex, true);
    });
    $("delta-mode").addEventListener("change", () => {
      applyLiveClientScrub();
    });
    $("agg-select").addEventListener("change", () => syncServerMetrics());
    $("refresh-btn").addEventListener("click", () => {
      state.asOfCache.clear();
      state.aggCache.clear();
      refreshSeriesData();
    });

    $("vintage-scrubber").addEventListener("input", (evt) => {
      stopPlayback();
      setScrubberIndex(Number(evt.target.value), false);
    });
    $("vintage-scrubber").addEventListener("change", (evt) => {
      setScrubberIndex(Number(evt.target.value), true);
    });

    $("btn-first").addEventListener("click", () => {
      stopPlayback();
      setScrubberIndex(0, true);
    });
    $("btn-prev").addEventListener("click", () => {
      stopPlayback();
      setScrubberIndex(state.scrubberIndex - 1, true);
    });
    $("btn-next").addEventListener("click", () => {
      stopPlayback();
      setScrubberIndex(state.scrubberIndex + 1, true);
    });
    $("btn-last").addEventListener("click", () => {
      stopPlayback();
      setScrubberIndex(state.vintages.length - 1, true);
    });

    function startPlayback() {
      if (!state.vintages.length) return;
      if (state.scrubberIndex >= state.vintages.length - 1) {
        setScrubberIndex(0, true);
      }
      const speed = Number($("play-speed").value) || 320;
      $("btn-play").textContent = "Pause";
      $("btn-play").classList.add("active");
      state.playTimer = setInterval(() => {
        if (state.scrubberIndex >= state.vintages.length - 1) {
          stopPlayback();
          return;
        }
        setScrubberIndex(state.scrubberIndex + 1, true);
      }, speed);
    }

    $("btn-play").addEventListener("click", () => {
      if (state.playTimer !== null) {
        stopPlayback();
      } else {
        startPlayback();
      }
    });

    $("play-speed").addEventListener("change", () => {
      if (state.playTimer !== null) {
        stopPlayback();
        startPlayback();
      }
    });

    $("triangle-mode").addEventListener("change", (evt) => {
      state.triangleMode = evt.target.value;
      renderTriangleHeatmap();
    });

    $("toggle-initial").addEventListener("click", () => {
      state.showInitial = !state.showInitial;
      $("toggle-initial").classList.toggle("off", !state.showInitial);
      applyLiveClientScrub();
    });
    $("toggle-latest").addEventListener("click", () => {
      state.showLatest = !state.showLatest;
      $("toggle-latest").classList.toggle("off", !state.showLatest);
      applyLiveClientScrub();
    });
    $("toggle-selected").addEventListener("click", () => {
      state.showSelected = !state.showSelected;
      $("toggle-selected").classList.toggle("off", !state.showSelected);
      applyLiveClientScrub();
    });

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
        state.asOfCache.clear();
        state.aggCache.clear();
        $("ingest-status").textContent = `Ingested ${res.ingested} record(s).`;
        await loadSeriesMetadata(true);
        await refreshSeriesData();
      } catch (err) {
        $("ingest-status").className = "status err";
        $("ingest-status").textContent = err.message;
      }
    });

    function triggerDownload(url) {
      const link = document.createElement("a");
      link.href = url;
      link.download = "";
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
    }

    function renderConsoleChart(data) {
      const svg = $("console-chart");
      svg.innerHTML = "";
      const W = 960, H = 240;
      const pad = { top: 20, right: 24, bottom: 40, left: 58 };
      const plotW = W - pad.left - pad.right;
      const plotH = H - pad.top - pad.bottom;

      const pts = data.points || [];
      const primaryVals = pts.map((p) => p.value).filter((v) => v !== null && v !== undefined);
      if (!pts.length || !primaryVals.length) {
        const msg = createSvgEl("text", { x: W / 2, y: H / 2, "text-anchor": "middle", fill: "#94a3b8", "font-size": 13 });
        msg.textContent = pts.length ? "No non-null aggregated points in range." : "No matching observations for this query.";
        svg.appendChild(msg);
        return;
      }

      let minY = Math.min(...primaryVals);
      let maxY = Math.max(...primaryVals);
      if (Math.abs(maxY - minY) < 1e-9) { minY -= 1; maxY += 1; }
      const margin = (maxY - minY) * 0.14;
      minY -= margin;
      maxY += margin;

      const xPos = (idx) => pts.length === 1 ? pad.left + plotW / 2 : pad.left + (idx / (pts.length - 1)) * plotW;
      const yPos = (val) => pad.top + ((maxY - val) / (maxY - minY)) * plotH;

      for (let i = 0; i <= 4; i++) {
        const v = minY + ((maxY - minY) * i) / 4;
        const y = yPos(v);
        svg.appendChild(createSvgEl("line", { x1: pad.left, y1: y, x2: W - pad.right, y2: y, stroke: "#26354f", "stroke-width": 1 }));
        const lbl = createSvgEl("text", { x: pad.left - 8, y: y + 4, "text-anchor": "end", fill: "#94a3b8", "font-size": 11 });
        lbl.textContent = fmtNum(v, 2);
        svg.appendChild(lbl);
      }

      if (minY < 0 && maxY > 0) {
        const y0 = yPos(0);
        svg.appendChild(createSvgEl("line", { x1: pad.left, y1: y0, x2: W - pad.right, y2: y0, stroke: "#475569", "stroke-width": 1.2, "stroke-dasharray": "4 4" }));
      }

      const pathParts = [];
      let drawing = false;
      pts.forEach((p, idx) => {
        if (p.value === null || p.value === undefined) {
          drawing = false;
          return;
        }
        pathParts.push(`${drawing ? "L" : "M"}${xPos(idx).toFixed(1)},${yPos(p.value).toFixed(1)}`);
        drawing = true;
      });
      if (pathParts.length) {
        svg.appendChild(createSvgEl("path", { d: pathParts.join(" "), fill: "none", stroke: "#38bdf8", "stroke-width": 2.4 }));
      }

      pts.forEach((p, idx) => {
        if (p.value === null || p.value === undefined) return;
        svg.appendChild(createSvgEl("circle", { cx: xPos(idx), cy: yPos(p.value), r: 3.5, fill: "#38bdf8", stroke: "#080e1a", "stroke-width": 1.2 }));
      });

      const step = Math.max(1, Math.ceil(pts.length / 8));
      pts.forEach((p, idx) => {
        if (idx % step !== 0 && idx !== pts.length - 1) return;
        const lbl = createSvgEl("text", { x: xPos(idx), y: H - 14, "text-anchor": "middle", fill: "#94a3b8", "font-size": 10.5 });
        lbl.textContent = p.obs_date.slice(0, 7);
        svg.appendChild(lbl);
      });
    }

    function renderConsoleTable(data) {
      const tbody = $("console-results-tbody");
      tbody.innerHTML = "";
      const pts = data.points || [];
      if (!pts.length) {
        const tr = document.createElement("tr");
        tr.innerHTML = '<td colspan="4" class="muted">No matching rows</td>';
        tbody.appendChild(tr);
        return;
      }
      for (const p of pts) {
        const tr = document.createElement("tr");
        tr.innerHTML =
          `<td>${escapeHtml(p.obs_date)}</td>` +
          `<td>${fmtNum(p.raw_value)}</td>` +
          `<td class="sel-color">${fmtNum(p.value)}</td>` +
          `<td class="muted">${escapeHtml(fmtTsShort(p.vintage_ts))}</td>`;
        tbody.appendChild(tr);
      }
    }

    async function runConsoleQuery() {
      const q = $("console-query-input").value.trim();
      if (!q) return;
      $("console-status").className = "status";
      $("console-status").textContent = "Executing query...";
      try {
        const data = await fetchJson(`/api/query?q=${encodeURIComponent(q)}`);
        renderConsoleChart(data);
        renderConsoleTable(data);
        let summary = `${data.series_id} AS OF ${fmtTsShort(data.as_of_ts)} | ${data.point_count} row(s)`;
        if (data.agg) {
          summary += ` | agg=${data.agg}` + (data.window ? ` window=${data.window}` : "");
        }
        if (data.scalar_aggregate !== null && data.scalar_aggregate !== undefined) {
          summary += ` | ${data.agg}=${fmtNum(data.scalar_aggregate)}`;
        }
        $("console-status").textContent = summary;
      } catch (err) {
        $("console-status").className = "status err";
        $("console-status").textContent = err.message;
        $("console-chart").innerHTML = "";
        $("console-results-tbody").innerHTML = "";
      }
    }

    async function runVerifyBlocks() {
      $("verify-message").className = "status";
      $("verify-message").textContent = "Running CRC32 check over stored blocks...";
      try {
        const rep = await fetchJson("/api/verify");
        const ok = rep.failed_blocks === 0;
        $("verify-status").textContent = rep.status;
        $("verify-status").className = "val " + (ok ? "pos" : "neg");
        $("verify-passed").textContent = String(rep.passed_blocks);
        $("verify-failed").textContent = String(rep.failed_blocks);
        $("verify-total").textContent = String(rep.total_blocks);

        const badge = $("verify-status-badge");
        badge.textContent = rep.status;
        badge.className = "crc-badge " + (ok ? "crc-ok" : "crc-err");

        const tbody = $("integrity-tbody");
        tbody.innerHTML = "";
        for (const blk of rep.blocks || []) {
          const isPass = blk.status === "PASS";
          const tr = document.createElement("tr");
          tr.innerHTML =
            `<td>#${blk.block_index}</td>` +
            `<td>${escapeHtml((blk.series_ids || []).join(", ") || "-")}</td>` +
            `<td>${blk.record_count}</td>` +
            `<td>${fmtBytes(blk.size_bytes)}</td>` +
            `<td>${escapeHtml(blk.crc32_hex || "-")}</td>` +
            `<td>${blk.compression_ratio ? blk.compression_ratio.toFixed(2) + "x" : "-"}</td>` +
            `<td><span class="crc-badge ${isPass ? "crc-ok" : "crc-err"}">${escapeHtml(blk.status)}</span>` +
            (blk.error ? ` <span class="neg">${escapeHtml(blk.error)}</span>` : "") +
            `</td>`;
          tbody.appendChild(tr);
        }
        $("verify-message").className = ok ? "status" : "status err";
        $("verify-message").textContent =
          `Verified ${rep.total_blocks} block(s) (${fmtBytes(rep.total_bytes)}, ${rep.total_records} records): ` +
          `${rep.passed_blocks} passed, ${rep.failed_blocks} failed.`;
      } catch (err) {
        $("verify-message").className = "status err";
        $("verify-message").textContent = err.message;
      }
    }

    $("console-form").addEventListener("submit", (evt) => {
      evt.preventDefault();
      runConsoleQuery();
    });

    document.querySelectorAll(".console-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        $("console-query-input").value = chip.getAttribute("data-query") || "";
        runConsoleQuery();
      });
    });

    $("btn-export-query-csv").addEventListener("click", () => {
      const q = $("console-query-input").value.trim();
      if (!q) return;
      triggerDownload(`/api/export/query.csv?q=${encodeURIComponent(q)}`);
    });

    $("btn-export-triangle-csv").addEventListener("click", () => {
      const sid = $("series-select").value;
      if (!sid) return;
      const start = $("start-date").value;
      const end = $("end-date").value;
      const carry = state.triangleMode === "carry" ? "true" : "false";
      let url = `/api/export/triangle.csv?series_id=${encodeURIComponent(sid)}&carry_forward=${carry}`;
      if (start) url += `&start_date=${encodeURIComponent(start)}`;
      if (end) url += `&end_date=${encodeURIComponent(end)}`;
      triggerDownload(url);
    });

    $("btn-verify-blocks").addEventListener("click", () => {
      runVerifyBlocks();
    });

    (async () => {
      await loadSeriesMetadata(false);
      await refreshSeriesData();
      await runConsoleQuery();
      await runVerifyBlocks();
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

    def _send_csv(self, csv_text: str, filename: str) -> None:
        body = csv_text.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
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

    def _collect_telemetry(
        self,
        series_id: str | None,
        start_date: date | None,
        end_date: date | None,
    ) -> dict[str, Any]:
        """Verify binary log CRC32 integrity and compute block compression and revision stats."""
        records: list[tuple[str, date, datetime, float]] = []
        revision_stats: dict[str, Any] | None = None

        with self.db_lock:
            log_path = self.db.path
            log_file_bytes = log_path.stat().st_size if log_path.exists() else 0
            log_frames_verified = 0
            log_crc_status = "UNAVAILABLE"
            log_crc_error: str | None = None

            if log_path.exists() and log_file_bytes >= HEADER_SIZE:
                try:
                    with log_path.open("rb") as log_stream:
                        validate_header(log_stream.read(HEADER_SIZE))
                        while read_next_record(log_stream) is not None:
                            log_frames_verified += 1
                    log_crc_status = "VERIFIED"
                except CodecError as exc:
                    log_crc_status = "CORRUPTED"
                    log_crc_error = str(exc)

            if series_id is not None:
                triangle = self.db.build_revision_triangle(
                    series_id,
                    start_date=start_date,
                    end_date=end_date,
                    carry_forward=False,
                )
                revision_stats = triangle.release_lag_stats.to_dict()
                for c_idx, vt in enumerate(triangle.vintages):
                    for r_idx, obs_dt in enumerate(triangle.obs_dates):
                        val = triangle.matrix[r_idx][c_idx]
                        if val is not None:
                            records.append((series_id, obs_dt, vt, val))
            else:
                for summary in self.db.list_series():
                    tri = self.db.build_revision_triangle(
                        summary.series_id,
                        start_date=start_date,
                        end_date=end_date,
                        carry_forward=False,
                    )
                    for c_idx, vt in enumerate(tri.vintages):
                        for r_idx, obs_dt in enumerate(tri.obs_dates):
                            val = tri.matrix[r_idx][c_idx]
                            if val is not None:
                                records.append((summary.series_id, obs_dt, vt, val))
                records.sort(key=lambda item: (item[2], item[0], item[1]))

        block_bytes, _ = encode_block_with_telemetry(records)
        _, decoded_telemetry = decode_block_with_telemetry(block_bytes)
        block_dict: dict[str, Any] = dict(decoded_telemetry.to_dict())
        block_dict["crc32_hex"] = f"0x{decoded_telemetry.crc32:08X}"
        block_dict["crc_verified"] = True

        payload: dict[str, Any] = {
            "series_id": series_id,
            "log_file_bytes": log_file_bytes,
            "log_frames_verified": log_frames_verified,
            "log_crc_status": log_crc_status,
            "block_telemetry": block_dict,
            "revision_stats": revision_stats,
        }
        if log_crc_error is not None:
            payload["log_crc_error"] = log_crc_error
        return payload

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

            if parsed.path == "/api/telemetry":
                series_raw = params.get("series_id", [""])[0].strip()
                series_id = series_raw or None
                start_raw = params.get("start_date", [""])[0].strip()
                end_raw = params.get("end_date", [""])[0].strip()
                start_date = parse_obs_date(start_raw) if start_raw else None
                end_date = parse_obs_date(end_raw) if end_raw else None
                if start_date and end_date and start_date > end_date:
                    raise ValueError("start_date must be <= end_date")

                telemetry_payload = self._collect_telemetry(
                    series_id,
                    start_date,
                    end_date,
                )
                self._send_json(HTTPStatus.OK, telemetry_payload)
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

            if parsed.path == "/api/query":
                query_str = self._require_param(params, "q")
                with self.db_lock:
                    payload = execute_console_query(self.db, query_str)
                self._send_json(HTTPStatus.OK, payload)
                return

            if parsed.path == "/api/export/query.csv":
                query_str = self._require_param(params, "q")
                with self.db_lock:
                    payload = execute_console_query(self.db, query_str)
                csv_text = format_query_csv(payload)
                safe_sid = payload["series_id"].replace("/", "_")
                self._send_csv(csv_text, f"{safe_sid}_query.csv")
                return

            if parsed.path == "/api/export/triangle.csv":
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
                csv_text = format_triangle_csv(triangle)
                safe_sid = series_id.replace("/", "_")
                self._send_csv(csv_text, f"{safe_sid}_triangle.csv")
                return

            if parsed.path == "/api/verify":
                with self.db_lock:
                    report = self.db.verify_blocks()
                self._send_json(HTTPStatus.OK, report.to_dict())
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {parsed.path}"})
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/verify":
            try:
                with self.db_lock:
                    report = self.db.verify_blocks()
                self._send_json(HTTPStatus.OK, report.to_dict())
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return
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
