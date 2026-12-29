(function () {
  "use strict";

  const COLORS = {
    throughput: "#2E6FBE",
    bba: "#D96F2B",
    fixed: "#7F8D9B",
    qlearning: "#1C9A76",
  };
  const FALLBACK = ["#7B5EA7", "#B5791E", "#2E6FBE", "#1C9A76", "#D96F2B"];
  const QUALITY_STYLES = [
    { level: 0, label: "240p · 400k", bg: "#BFE3DF", fg: "#12373c" },
    { level: 1, label: "360p · 800k", bg: "#7FC8C1", fg: "#0d2d33" },
    { level: 2, label: "480p · 1.2M", bg: "#3FA09A", fg: "#ffffff" },
    { level: 3, label: "720p · 2.5M", bg: "#2B7A9B", fg: "#ffffff" },
    { level: 4, label: "1080p · 5.0M", bg: "#2E5A9E", fg: "#ffffff" },
    { level: 5, label: "1080p · 8.0M", bg: "#413B8F", fg: "#ffffff" },
  ];
  const QUALITY_BY_LEVEL = new Map(QUALITY_STYLES.map((q) => [q.level, q]));
  const DEFAULT_QUALITY = { bg: "#9AA7B0", fg: "#ffffff" };
  const MULTI_SLIDER_MIN = 0.1;
  const MULTI_SLIDER_MAX = 40;
  const SINGLE_SLIDER_MIN = 0;
  const SINGLE_SLIDER_MAX = 12;
  const BITRATE_TICKS = [400, 800, 1200, 2500, 5000, 8000];
  const BITRATE_LABELS = ["240p 400k", "360p 800k", "480p 1.2M", "720p 2.5M", "1080p 5M", "1080p 8M"];
  const SEGMENT_S = 5.0;

  const state = {
    last: null,
    singleMode: null,
    sliderMin: MULTI_SLIDER_MIN,
    sliderMax: MULTI_SLIDER_MAX,
    colors: {},
    sliderHeld: false,
    suppressSliderUntil: 0,
    pendingTimer: null,
    errorTimer: null,
  };

  const $ = (id) => document.getElementById(id);
  const rateSlider = $("rate");
  const configuredEl = $("configured");
  const measuredEl = $("measured");
  const sliderValueEl = $("sliderValue");
  const elapsedEl = $("elapsed");
  const connEl = $("conn");
  const errorEl = $("error");
  const clientsEl = $("clients");
  const bitrateLegendEl = $("bitrateLegend");
  const qualityLegendEl = $("qualityLegend");
  const downloadRowsEl = $("downloadRows");
  const sliderScaleEl = $("sliderScale");
  const presetsEl = $("presets");

  function escapeHtml(value) {
    return String(value)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function colorFor(label, abr) {
    const text = (label + " " + (abr || "")).toLowerCase();
    if (text.includes("throughput")) return COLORS.throughput;
    if (text.includes("bba") || text.includes("buffer")) return COLORS.bba;
    if (text.includes("fixed")) return COLORS.fixed;
    if (text.includes("qlearning") || text.includes("q-learning")) return COLORS.qlearning;
    if (!state.colors[label]) {
      state.colors[label] = FALLBACK[Object.keys(state.colors).length % FALLBACK.length];
    }
    return state.colors[label];
  }

  function showError(message) {
    errorEl.textContent = message;
    errorEl.classList.remove("hidden");
    clearTimeout(state.errorTimer);
    state.errorTimer = setTimeout(() => errorEl.classList.add("hidden"), 5000);
  }

  function setConnection(kind, text) {
    connEl.className = "pill " + kind;
    connEl.textContent = text;
  }

  function setupCanvas(canvas) {
    const rect = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(240, Math.floor(rect.width));
    const h = Math.max(160, Math.floor(rect.height));
    const targetW = Math.floor(w * dpr);
    const targetH = Math.floor(h * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { ctx, w, h };
  }

  function drawPlaceholder(canvas, text) {
    const { ctx, w, h } = setupCanvas(canvas);
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = "#7c8a95";
    ctx.font = '13px "Segoe UI", system-ui, sans-serif';
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, w / 2, h / 2);
  }

  function drawAxes(ctx, box, xMax, yTicks, yToPixel, xToPixel, xLabelEvery) {
    const { l, t, w, h } = box;
    ctx.save();
    ctx.strokeStyle = "#d0dae1";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#6a7884";
    ctx.font = '11px "Segoe UI", system-ui, sans-serif';

    // Horizontal grid + y labels.
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (const tick of yTicks) {
      const y = yToPixel(tick);
      ctx.beginPath();
      ctx.moveTo(l, y);
      ctx.lineTo(l + w, y);
      ctx.stroke();
      ctx.fillText(tick.label, l - 7, y);
    }

    // Vertical grid + x labels.
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    const step = Math.max(5, xLabelEvery || 10);
    for (let v = 0; v <= xMax + 1e-6; v += step) {
      const x = xToPixel(v);
      if (x > l + w + 0.5) break;
      ctx.beginPath();
      ctx.moveTo(x, t);
      ctx.lineTo(x, t + h);
      ctx.stroke();
      ctx.fillText(String(Math.round(v)), x, t + h + 5);
    }

    // Axes lines.
    ctx.strokeStyle = "#9aa7b0";
    ctx.beginPath();
    ctx.moveTo(l, t);
    ctx.lineTo(l, t + h);
    ctx.lineTo(l + w, t + h);
    ctx.stroke();

    // Axis captions.
    ctx.fillStyle = "#6a7884";
    ctx.textAlign = "right";
    ctx.textBaseline = "top";
    ctx.fillText("time since server start (s)", l + w, t + h + 20);
    ctx.restore();
  }

  function drawBandwidthChart(data) {
    const canvas = $("bwChart");
    if (!data) {
      drawPlaceholder(canvas, "waiting for live state…");
      return;
    }
    const { ctx, w, h } = setupCanvas(canvas);
    const elapsed = Number(data.elapsed_s) || 0;
    const xMax = Math.max(30, Math.ceil((elapsed + 5) / 15) * 15);
    const history = (data.rate_history || []).map((p) => ({ t: Number(p.t), mbps: Number(p.mbps) }));
    const measured = (data.measured_series || []).map((p) => ({ t: Number(p.t), mbps: Number(p.mbps) }));
    let maxRate = 30;
    for (const p of history) maxRate = Math.max(maxRate, p.mbps);
    for (const p of measured) maxRate = Math.max(maxRate, p.mbps);
    for (const p of history) maxRate = Math.max(maxRate, p.mbps);
    const yMax = Math.max(35, Math.ceil((maxRate * 1.18) / 10) * 10);

    const box = { l: 48, t: 14, w: w - 62, h: h - 48 };
    const xToPixel = (t) => box.l + (Math.max(0, Math.min(xMax, t)) / xMax) * box.w;
    const yToPixel = (v) => box.t + box.h - (Math.max(0, v) / yMax) * box.h;
    const yTicks = [];
    for (let v = 0; v <= yMax + 1e-6; v += 10) {
      yTicks.push({ value: v, label: String(v) });
    }
    drawAxes(ctx, box, xMax, yTicks, yToPixel, xToPixel, Math.max(10, Math.round(xMax / 6 / 5) * 5));

    // Configured step line + light fill.
    if (history.length) {
      const points = history.slice().sort((a, b) => a.t - b.t);
      const stepPath = (close) => {
        ctx.beginPath();
        let first = true;
        for (let i = 0; i < points.length; i++) {
          const p = points[i];
          const startT = Math.max(0, p.t);
          const endT = i + 1 < points.length ? points[i + 1].t : Math.max(elapsed, startT);
          if (endT < startT) continue;
          const x1 = xToPixel(startT);
          const x2 = xToPixel(endT);
          const y = yToPixel(p.mbps);
          if (first) {
            ctx.moveTo(x1, y);
            first = false;
          } else {
            ctx.lineTo(x1, y);
          }
          ctx.lineTo(x2, y);
        }
        if (close) {
          ctx.lineTo(xToPixel(Math.max(elapsed, points[0].t)), box.t + box.h);
          ctx.lineTo(xToPixel(Math.max(0, points[0].t)), box.t + box.h);
          ctx.closePath();
        }
      };
      stepPath(true);
      ctx.fillStyle = "rgba(14, 124, 118, 0.09)";
      ctx.fill();
      stepPath(false);
      ctx.strokeStyle = "#0E7C76";
      ctx.lineWidth = 2.4;
      ctx.lineJoin = "round";
      ctx.stroke();
    }

    // Measured aggregate throughput.
    if (measured.length) {
      ctx.beginPath();
      let started = false;
      for (const p of measured) {
        if (p.t > elapsed + 1.5) continue;
        const x = xToPixel(p.t);
        const y = yToPixel(p.mbps);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      }
      if (started) {
        ctx.strokeStyle = "#D96F2B";
        ctx.lineWidth = 2;
        ctx.lineJoin = "round";
        ctx.stroke();
        for (const p of measured) {
          if (p.t > elapsed + 1.5) continue;
          ctx.beginPath();
          ctx.arc(xToPixel(p.t), yToPixel(p.mbps), 2.7, 0, Math.PI * 2);
          ctx.fillStyle = "#D96F2B";
          ctx.fill();
        }
      }
    }

    // Current time marker.
    const nowX = xToPixel(elapsed);
    ctx.save();
    ctx.strokeStyle = "rgba(16, 42, 58, 0.38)";
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(nowX, box.t);
    ctx.lineTo(nowX, box.t + box.h);
    ctx.stroke();
    ctx.restore();

    // Current configured annotation.
    if (history.length) {
      const current = history[history.length - 1].mbps;
      ctx.fillStyle = "#0E7C76";
      ctx.font = '700 12px "Segoe UI", system-ui, sans-serif';
      ctx.textAlign = "left";
      ctx.textBaseline = "bottom";
      const label = `${current.toFixed(1)} Mbit/s`;
      const lx = Math.min(box.l + box.w - ctx.measureText(label).width - 6, Math.max(box.l + 6, nowX + 8));
      ctx.fillText(label, lx, yToPixel(current) - 6);
    }
  }

  function drawBitrateChart(data) {
    const canvas = $("bitrateChart");
    if (!data) {
      drawPlaceholder(canvas, "waiting for clients…");
      return;
    }
    const { ctx, w, h } = setupCanvas(canvas);
    const elapsed = Number(data.elapsed_s) || 0;
    const xMax = Math.max(30, Math.ceil((elapsed + 5) / 15) * 15);
    const box = { l: 84, t: 14, w: w - 98, h: h - 48 };
    const yMax = 8500;
    const xToPixel = (t) => box.l + (Math.max(0, Math.min(xMax, t)) / xMax) * box.w;
    const yToPixel = (v) => box.t + box.h - (Math.max(0, v) / yMax) * box.h;
    // Draw y labels manually to support the compact labels without newlines.
    const axisTicks = BITRATE_TICKS.map((v, i) => ({
      value: v,
      label: BITRATE_LABELS[i].replace(" ", "\n"),
    }));
    ctx.save();
    ctx.strokeStyle = "#d0dae1";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#6a7884";
    ctx.font = '10.5px "Segoe UI", system-ui, sans-serif';
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (const tick of axisTicks) {
      const y = yToPixel(tick.value);
      ctx.beginPath();
      ctx.moveTo(box.l, y);
      ctx.lineTo(box.l + box.w, y);
      ctx.stroke();
      const lines = tick.label.split("\n");
      ctx.fillText(lines[0], box.l - 8, y - 6);
      ctx.fillStyle = "#8a98a3";
      ctx.font = '9.5px "Segoe UI", system-ui, sans-serif';
      ctx.fillText(lines[1], box.l - 8, y + 6);
      ctx.fillStyle = "#6a7884";
      ctx.font = '10.5px "Segoe UI", system-ui, sans-serif';
    }
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    const step = Math.max(10, Math.round(xMax / 6 / 5) * 5);
    for (let v = 0; v <= xMax + 1e-6; v += step) {
      const x = xToPixel(v);
      if (x > box.l + box.w + 0.5) break;
      ctx.beginPath();
      ctx.moveTo(x, box.t);
      ctx.lineTo(x, box.t + box.h);
      ctx.stroke();
      ctx.fillText(String(Math.round(v)), x, box.t + box.h + 5);
    }
    ctx.strokeStyle = "#9aa7b0";
    ctx.beginPath();
    ctx.moveTo(box.l, box.t);
    ctx.lineTo(box.l, box.t + box.h);
    ctx.lineTo(box.l + box.w, box.t + box.h);
    ctx.stroke();
    ctx.fillStyle = "#6a7884";
    ctx.textAlign = "right";
    ctx.fillText("time since server start (s)", box.l + box.w, box.t + box.h + 20);
    ctx.restore();

    const order = data.client_order && data.client_order.length
      ? data.client_order
      : Object.keys(data.clients || {});
    let hasHistory = false;
    for (const label of order) {
      const c = (data.clients || {})[label];
      if (!c) continue;
      const color = colorFor(label, c.abr);
      const history = (c.history || []).map((p) => ({ t: Number(p[0]), mbps: Number(p[1]) }));
      if (!history.length) continue;
      hasHistory = true;
      history.sort((a, b) => a.t - b.t);
      ctx.beginPath();
      for (let i = 0; i < history.length; i++) {
        const p = history[i];
        const startT = Math.max(0, p.t);
        const endT = i + 1 < history.length ? history[i + 1].t : Math.max(elapsed, startT);
        const y = yToPixel(p.mbps);
        if (i === 0) {
          ctx.moveTo(xToPixel(startT), y);
        } else {
          ctx.lineTo(xToPixel(startT), y);
        }
        ctx.lineTo(xToPixel(endT), y);
      }
      ctx.strokeStyle = color;
      ctx.lineWidth = 2.1;
      ctx.lineJoin = "round";
      ctx.stroke();
      // One dot per segment request = the ABR decision made at that time.
      ctx.fillStyle = color;
      for (const p of history) {
        ctx.beginPath();
        ctx.arc(xToPixel(p.t), yToPixel(p.mbps), 2.4, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    if (!hasHistory) {
      ctx.fillStyle = "#8a98a3";
      ctx.font = '13px "Segoe UI", system-ui, sans-serif';
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("waiting for segment decisions…", box.l + box.w / 2, box.t + box.h / 2);
    }
  }

  function renderClients(data) {
    const order = data.client_order && data.client_order.length
      ? data.client_order
      : Object.keys(data.clients || {});
    const legendParts = [];
    let html = "";
    for (const label of order) {
      const c = (data.clients || {})[label];
      if (!c) continue;
      const color = colorFor(label, c.abr);
      const stalled = Boolean(c.stalled) || c.playing === "STALL";
      const shownRes = stalled ? "STALL" : (c.playing && c.playing !== "—" ? c.playing : "—");
      const code = stalled ? "" : (c.level !== null && c.level !== undefined ? `L${c.level}` : "");
      const kbps = Number(c.bitrate_kbps) > 0 ? `${(Number(c.bitrate_kbps) / 1000).toFixed(2)} Mbit/s` : "—";
      const buffer = Number.isFinite(Number(c.buffer_s)) ? `${Number(c.buffer_s).toFixed(1)} s` : "—";
      const status = enabledStatus(c.status, stalled);
      html += `
        <article class="client-card${stalled ? " stalled" : ""}" style="border-top-color:${color}">
          <div class="c-name">
            <span>${escapeHtml(label)}</span>
            <span class="badge ${stalled ? "badge-stall" : (status === "running" ? "badge-ok" : "badge-muted")}">${escapeHtml(stalled ? "STALL" : (status === "running" ? "running" : status))}</span>
          </div>
          <div class="c-abr" title="${escapeHtml(c.abr || "")}">${escapeHtml(c.abr || "—")}</div>
          <div class="c-playing">
            <span class="c-res">${escapeHtml(shownRes)}</span>
            <span class="c-kbps">${escapeHtml(code ? code + " · " : "")}${escapeHtml(kbps)}</span>
          </div>
          <div class="c-meta">
            <span title="Estimated live buffer: last logged buffer_after_s minus playing time since then">buffer (live) <b>${escapeHtml(buffer)}</b></span>
            <span>stalls <b>${escapeHtml(String(c.stall_count ?? 0))}</b></span>
          </div>
        </article>`;
      legendParts.push(`<span><i class="line" style="background:${color}"></i>${escapeHtml(label)}</span>`);
    }
    clientsEl.innerHTML = html || `<div class="panel" style="padding:16px;color:#6a7884">waiting for clients…</div>`;
    if (legendParts.length) {
      legendParts.push(`<span><i class="dot"></i>dot = one segment decision</span>`);
    }
    bitrateLegendEl.innerHTML = legendParts.join("");
  }

  function renderQualityLegend() {
    qualityLegendEl.innerHTML =
      QUALITY_STYLES.map(
        (q) =>
          `<span><i class="swatch" style="background:${q.bg}"></i>${escapeHtml(q.label)}</span>`
      ).join("") +
      `<span><i class="swatch swatch-playing"></i>playing now</span>` +
      `<span><i class="swatch swatch-pending"></i>next / downloading</span>`;
  }

  function formatRate(kbps) {
    if (!Number.isFinite(kbps) || kbps <= 0) return "—";
    if (kbps >= 1000) return `${(kbps / 1000).toFixed(kbps % 1000 === 0 ? 0 : 1)} Mbit/s`;
    return `${Math.round(kbps)} kbps`;
  }

  function hexToRgba(hex, alpha) {
    const h = String(hex).replace("#", "");
    if (h.length !== 6) return hex;
    const n = parseInt(h, 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
  }

  function renderDownloads(data) {
    const order = data.client_order && data.client_order.length
      ? data.client_order
      : Object.keys(data.clients || {});
    let html = "";
    for (const label of order) {
      const c = (data.clients || {})[label];
      if (!c) continue;
      const segments = (c.downloaded || []).slice().sort((a, b) => Number(a.seq) - Number(b.seq));
      const playingSeq =
        c.playing_seq !== null && c.playing_seq !== undefined ? Number(c.playing_seq) : null;
      const chips = segments.map((seg, idx) => {
        const level = Number(seg.level);
        const quality = QUALITY_BY_LEVEL.get(level) || DEFAULT_QUALITY;
        const kbps = Number(seg.bitrate_kbps) || 0;
        const isPlaying = playingSeq !== null && Number(seg.seq) === playingSeq;
        const tip =
          (isPlaying ? "▶ playing now · " : "") +
          `seq ${seg.seq} · ${seg.resolution || "?"} · ${formatRate(kbps)}`;
        const classes =
          (idx === segments.length - 1 ? " latest" : "") + (isPlaying ? " playing" : "");
        return (
          `<span class="seg-chip${classes}" ` +
          `style="background:${quality.bg};color:${quality.fg}" ` +
          `title="${escapeHtml(tip)}">${escapeHtml(String(seg.seq))}</span>`
        );
      }).join("");
      let pending = "";
      if (c.next_seq !== null && c.next_seq !== undefined) {
        const hasLevel = c.next_level !== null && c.next_level !== undefined;
        const quality = hasLevel
          ? QUALITY_BY_LEVEL.get(Number(c.next_level)) || DEFAULT_QUALITY
          : null;
        const kbps = Number(c.next_bitrate_kbps) || 0;
        let tip = `seq ${c.next_seq} · downloading / next`;
        let style = "";
        let knownClass = "";
        if (quality) {
          const res = c.next_resolution || "?";
          tip = `seq ${c.next_seq} · ${res} · ${formatRate(kbps)} · downloading…`;
          style =
            `border:2px dashed ${quality.bg};` +
            `color:${quality.fg};` +
            `background:${hexToRgba(quality.bg, 0.24)};`;
          knownClass = " known";
        } else {
          tip += " (quality appears when complete)";
        }
        pending =
          `<span class="seg-chip pending${knownClass}" style="${style}" ` +
          `title="${escapeHtml(tip)}">${escapeHtml(String(c.next_seq))}</span>`;
      }
      html +=
        `<div class="download-row">` +
        `<div class="download-label" title="${escapeHtml(label)}">${escapeHtml(label)}</div>` +
        `<div class="seg-strip">${chips || (pending ? "" : '<span class="seg-empty">no completed segments yet…</span>')}${pending}</div>` +
        `</div>`;
    }
    downloadRowsEl.innerHTML =
      html || `<div class="seg-empty" style="padding:4px 0">waiting for clients…</div>`;
  }

  function enabledStatus(status, stalled) {
    if (stalled) return "stalled";
    if (status === "running") return "running";
    if (status === "completed") return "completed";
    if (status === "failed") return "failed";
    if (status === "waiting") return "waiting";
    return status || "waiting";
  }

  function renderSliderControls(isSingle) {
    state.sliderMin = isSingle ? SINGLE_SLIDER_MIN : MULTI_SLIDER_MIN;
    state.sliderMax = isSingle ? SINGLE_SLIDER_MAX : MULTI_SLIDER_MAX;
    rateSlider.min = String(state.sliderMin);
    rateSlider.max = String(state.sliderMax);
    const scale = isSingle ? ["0", "3", "6", "9", "12"] : ["0.1", "10", "20", "30", "40"];
    sliderScaleEl.innerHTML = scale.map((v) => `<span>${v}</span>`).join("");
    const rates = isSingle ? [12, 8, 4, 2, 1, 0.5, 0] : [30, 8, 4, 2, 1, 0.5, 0.1];
    presetsEl.innerHTML = rates
      .map(
        (r, i) =>
          `<button type="button" data-rate="${r}">${i === 0 ? `${r} Mbps` : r}</button>`
      )
      .join("");
    const value = Number(rateSlider.value);
    if (value > state.sliderMax) rateSlider.value = String(state.sliderMax);
    if (value < state.sliderMin) rateSlider.value = String(state.sliderMin);
  }

  function applyMode(single) {
    const isSingle = Boolean(single);
    if (state.singleMode === isSingle) return;
    state.singleMode = isSingle;
    document.body.classList.toggle("single", isSingle);
    renderSliderControls(isSingle);
    if (isSingle) {
      document.title = "StreamWise Single";
      $("eyebrow").textContent = "CS3953 · StreamWise · single-video demo";
      $("pageTitle").innerHTML =
        "Single video <span>adaptive bitrate under bandwidth changes</span>";
      $("rateLabel").textContent = "configured link rate";
      $("rateLabel").title = "Single-video link rate (0–12 Mbit/s)";
      $("sliderLabel").textContent = "drag to shape the link";
      $("measuredLabel").textContent = "measured throughput";
      $("measuredLabel").title = "Measured throughput of the stream";
      $("clientsHeading").textContent = "Playback";
      $("clientsHint").textContent = "one ABR policy · drag the slider to change bandwidth";
      $("bwTitle").textContent = "Bandwidth";
      $("bwSubtitle").textContent = "configured setpoint vs. measured throughput";
    } else {
      document.title = "StreamWise Live";
      $("eyebrow").textContent = "CS3953 · StreamWise · live demo";
      $("pageTitle").innerHTML =
        "Shared bottleneck link <span>interactive bandwidth control</span>";
      $("rateLabel").textContent = "configured shared link rate";
      $("rateLabel").title = "Total shared bottleneck rate for all 4 clients";
      $("sliderLabel").textContent = "drag to shape the shared link";
      $("measuredLabel").textContent = "measured aggregate throughput";
      $("measuredLabel").title = "All 4 clients combined";
      $("clientsHeading").textContent = "Clients";
      $("clientsHint").textContent = "playback status · same shared link";
      $("bwTitle").textContent = "Shared link bandwidth";
      $("bwSubtitle").textContent = "configured setpoint vs. measured aggregate throughput";
    }
  }

  function render(data) {
    state.last = data;
    applyMode(data.single);
    const configured = Number(data.configured_mbps || 0);
    const measured = Number(data.measured_mbps || 0);
    configuredEl.textContent = configured.toFixed(1);
    measuredEl.textContent = measured.toFixed(1);
    elapsedEl.textContent = `t = ${Number(data.elapsed_s || 0).toFixed(1)} s`;

    // Update slider value unless the user is dragging it.
    if (!state.sliderHeld && Date.now() > state.suppressSliderUntil) {
      const clamped = Math.min(state.sliderMax, Math.max(state.sliderMin, configured));
      if (Math.abs(Number(rateSlider.value) - clamped) > 0.05) {
        rateSlider.value = String(clamped);
      }
    }
    sliderValueEl.textContent = `${Number(rateSlider.value).toFixed(1)} Mbit/s`;

    setConnection("pill-live", "live");
    renderClients(data);
    renderDownloads(data);
    drawBandwidthChart(data);
    drawBitrateChart(data);
  }

  async function poll() {
    try {
      const response = await fetch("/api/v1/state", { cache: "no-store" });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`);
      render(data);
    } catch (err) {
      setConnection("pill-off", "offline");
      if (state.last) {
        // Keep the last rendered frame but show the outage.
        showError(`live state unavailable: ${err.message}`);
      } else {
        clientsEl.innerHTML = `<div class="panel" style="padding:16px;color:#6a7884">waiting for live server…</div>`;
        downloadRowsEl.innerHTML =
          `<div class="seg-empty" style="padding:4px 0">waiting for live server…</div>`;
        drawPlaceholder($("bwChart"), "waiting for live state…");
        drawPlaceholder($("bitrateChart"), "waiting for clients…");
      }
    }
  }

  async function sendRate(value, quiet) {
    const rate = Number(value);
    if (!Number.isFinite(rate)) return;
    state.suppressSliderUntil = Date.now() + 900;
    try {
      const response = await fetch("/api/v1/rate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mbps: rate }),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`);
      if (!quiet) errorEl.classList.add("hidden");
      // State response is rate-only; refresh full dashboard state next.
      poll();
    } catch (err) {
      showError(`could not change bandwidth: ${err.message}`);
    }
  }

  rateSlider.addEventListener("pointerdown", () => {
    state.sliderHeld = true;
  });
  window.addEventListener("pointerup", () => {
    state.sliderHeld = false;
  });
  rateSlider.addEventListener("input", () => {
    const value = Number(rateSlider.value);
    sliderValueEl.textContent = `${value.toFixed(1)} Mbit/s`;
    configuredEl.textContent = value.toFixed(1);
    state.suppressSliderUntil = Date.now() + 900;
    clearTimeout(state.pendingTimer);
    state.pendingTimer = setTimeout(() => sendRate(value, true), 140);
  });
  rateSlider.addEventListener("change", () => {
    clearTimeout(state.pendingTimer);
    sendRate(rateSlider.value, true);
  });

  presetsEl.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-rate]");
    if (!button) return;
    const value = button.dataset.rate;
    rateSlider.value = value;
    sliderValueEl.textContent = `${Number(value).toFixed(1)} Mbit/s`;
    configuredEl.textContent = Number(value).toFixed(1);
    state.suppressSliderUntil = Date.now() + 900;
    sendRate(value, true);
  });

  window.addEventListener("resize", () => {
    if (state.last) {
      drawBandwidthChart(state.last);
      drawBitrateChart(state.last);
    }
  });

  renderQualityLegend();
  poll();
  setInterval(poll, 500);
})();
