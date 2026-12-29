/* 小西灣天氣預報站 — 純原生 JS 渲染與互動 SVG 圖表 */
(function () {
  "use strict";

  const DATA_URLS = [
    "./data/dashboard_data.json",
    "../data/dashboard_data.json",
  ];

  // 每 5 分鐘（300 秒）自動重新抓取最新 dashboard_data.json
  const AUTO_REFRESH_MS = 5 * 60 * 1000;
  const STALE_THRESHOLD_MIN = 30;

  let globalData = null;
  let activeChartMode = "forecast48";
  let showEcmwfLines = false;
  let autoRefreshEnabled = true;
  let nextRefreshAt = Date.now() + AUTO_REFRESH_MS;
  let isFetching = false;

  const $ = (id) => document.getElementById(id);

  function fmtNum(val, digits = 1, fallback = "--") {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return fallback;
    return Number(val).toFixed(digits);
  }

  function fmtTimeShort(iso) {
    if (!iso) return "--";
    // 2026-12-15T23:41:00+08:00 -> 12/15 23:41
    return `${iso.slice(5, 7)}/${iso.slice(8, 10)} ${iso.slice(11, 16)}`;
  }

  function formatRelativeTime(iso) {
    if (!iso) return { text: "", minutes: null };
    const ts = Date.parse(iso);
    if (Number.isNaN(ts)) return { text: "", minutes: null };
    const diffMs = Date.now() - ts;
    const mins = Math.max(0, Math.floor(diffMs / 60000));
    if (mins < 1) return { text: "剛剛更新", minutes: 0 };
    if (mins < 60) return { text: `${mins} 分鐘前更新`, minutes: mins };
    const hours = Math.floor(mins / 60);
    const remMins = mins % 60;
    if (hours < 24) {
      return {
        text: remMins > 0 ? `約 ${hours} 小時 ${remMins} 分前更新` : `約 ${hours} 小時前更新`,
        minutes: mins,
      };
    }
    const days = Math.floor(hours / 24);
    return { text: `超過 ${days} 天前更新`, minutes: mins };
  }

  function fmtCountdown(ms) {
    const totalSec = Math.max(0, Math.ceil(ms / 1000));
    const m = Math.floor(totalSec / 60);
    const s = totalSec % 60;
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function loadDashboardData() {
    if (window.__SIU_SAI_WAN_DATA__) {
      return window.__SIU_SAI_WAN_DATA__;
    }
    let lastErr = null;
    for (const url of DATA_URLS) {
      try {
        const res = await fetch(`${url}?t=${Date.now()}`, { cache: "no-store" });
        if (res.ok) return await res.json();
        lastErr = new Error(`HTTP ${res.status} (${url})`);
      } catch (err) {
        lastErr = err;
      }
    }
    throw lastErr || new Error("找不到 dashboard_data.json");
  }

  function renderWindCompass(deg, dirLabel) {
    const hasDeg = deg !== null && deg !== undefined && !Number.isNaN(Number(deg));
    const angle = hasDeg ? Number(deg) : 0;
    return `
      <svg viewBox="0 0 64 64" width="48" height="48" role="img" aria-label="風向 ${escapeHtml(dirLabel || '無風')}">
        <circle cx="32" cy="32" r="29" fill="#FFFFFF" stroke="#CBE1F3" stroke-width="2" />
        <circle cx="32" cy="32" r="22" fill="none" stroke="#EAF3FB" stroke-width="1" stroke-dasharray="2 3" />
        <text x="32" y="11" text-anchor="middle" font-size="8.5" font-weight="700" fill="#0268B3">N</text>
        <text x="55" y="35" text-anchor="middle" font-size="7.5" fill="#6B849E">E</text>
        <text x="32" y="59" text-anchor="middle" font-size="7.5" fill="#6B849E">S</text>
        <text x="9" y="35" text-anchor="middle" font-size="7.5" fill="#6B849E">W</text>
        ${
          hasDeg
            ? `<g transform="rotate(${angle} 32 32)">
                 <polygon points="32,14 36.5,33 32,29 27.5,33" fill="#0268B3" />
                 <polygon points="32,50 35,34 32,37 29,34" fill="#93C5FD" />
               </g>`
            : `<circle cx="32" cy="32" r="4" fill="#94A3B8" />`
        }
        <circle cx="32" cy="32" r="2.8" fill="#0F2942" />
      </svg>
    `;
  }

  function updateFreshnessBadge() {
    const chip = $("obs-updated-chip");
    if (!chip || !globalData) return;
    const obsAt = globalData.current && globalData.current.observed_at;
    const rel = formatRelativeTime(obsAt);
    const relPart = rel.text ? `（${rel.text}）` : "";
    chip.textContent = `最新實測：${fmtTimeShort(obsAt)} HKT${relPart}`;
    if (rel.minutes !== null && rel.minutes >= STALE_THRESHOLD_MIN) {
      chip.classList.add("is-stale");
    } else {
      chip.classList.remove("is-stale");
    }
  }

  function renderHeaderAndWarnings(data) {
    const st = data.station || {};
    const hko = data.hko || {};

    $("station-subtitle").textContent = `${st.name || "香港東區・小西灣"}（海拔 ${st.elevation_m ?? 32}m）`;
    updateFreshnessBadge();

    const strip = $("warning-strip");
    const warnings = (hko.warnings || []).filter(Boolean);
    if (warnings.length > 0) {
      strip.classList.add("has-warning");
      strip.innerHTML = `<span aria-hidden="true">⚠️</span><span>天文台生效警告：${escapeHtml(warnings.join("；"))}</span>`;
    } else {
      strip.classList.remove("has-warning");
      strip.innerHTML = `<span aria-hidden="true">✅</span><span>香港天文台現時沒有生效天氣警告・已累積 <strong>${(st.observations_1min_count || 0).toLocaleString()}</strong> 筆小西灣 1 分鐘實測數據</span>`;
    }
  }

  function renderHeroAndNowcast(data) {
    const cur = data.current || {};
    const nc = data.nowcast || {};
    const zam = nc.zambretti || {};
    const risk = nc.rain_risk || {};
    const trend = zam.trend || {};

    $("cur-temp").textContent = fmtNum(cur.temp_out, 1);
    $("cur-zambretti").textContent = `${zam.summary || "天氣平穩"}（Zambretti 氣壓級別 ${zam.z_score ?? "--"}/26）`;
    $("cur-hi").textContent = `${fmtNum(cur.today_high_temp, 1)}°C${cur.today_high_temp_time ? ` (${cur.today_high_temp_time})` : ""}`;
    $("cur-lo").textContent = `${fmtNum(cur.today_low_temp, 1)}°C${cur.today_low_temp_time ? ` (${cur.today_low_temp_time})` : ""}`;
    $("cur-feels").textContent = `${fmtNum(cur.heat_index ?? cur.wind_chill, 1)}°C`;

    $("cur-hum").textContent = `${cur.humidity_out ?? "--"}%`;
    $("cur-moisture").textContent = cur.moisture_label || "--";
    $("cur-dew").textContent = `${fmtNum(cur.dew_point, 1)}°C`;
    $("cur-dew-spread").textContent = `露點差 ${fmtNum(cur.dew_point_spread, 1)}°C`;
    $("cur-bar").textContent = `${fmtNum(cur.barometer_msl ?? cur.barometer_raw, 1)} hPa`;
    const dp = cur.barometer_delta_3h;
    $("cur-bar-trend").textContent = `${trend.arrow || "→"} ${trend.label || "平穩"}（${dp === null || dp === undefined ? "--" : `${dp >= 0 ? "+" : ""}${dp.toFixed(1)}`} / 3h）`;
    $("cur-rain").textContent = `${fmtNum(cur.rain_today, 1)} mm`;
    $("cur-rain-rate").textContent = `雨率 ${fmtNum(cur.rain_rate, 1)} mm/hr`;

    // 降雨風險
    const score = Number(risk.score || 0);
    const level = risk.level || "low";
    const badge = $("rain-risk-badge");
    badge.className = `risk-badge ${level}`;
    badge.textContent = risk.level_label || "低";

    $("rain-risk-score").textContent = `${score} / 100`;
    const fill = $("rain-risk-fill");
    fill.style.width = `${Math.max(4, Math.min(100, score))}%`;
    fill.style.background =
      level === "high"
        ? "linear-gradient(90deg, #f97316, #dc2626)"
        : level === "medium"
        ? "linear-gradient(90deg, #f59e0b, #d97706)"
        : "linear-gradient(90deg, #38bdf8, #059669)";
    $("rain-risk-bar-wrap").setAttribute("aria-valuenow", String(score));

    const intTag = $("rain-intensity-tag");
    const intDesc = $("rain-intensity-desc");
    if (intTag && intDesc) {
      const iLevel = risk.intensity_level || "none";
      intTag.className = `intensity-tag ${iLevel}`;
      const rangePart = risk.intensity_range ? ` (${risk.intensity_range})` : "";
      intTag.textContent = `預計雨勢：${risk.intensity_label || "大致無雨"}${rangePart}`;
      intDesc.textContent = risk.intensity_desc || "";
    }

    $("rain-risk-reasons").textContent = `判讀依據：${(risk.reasons || []).join("；")}`;

    $("tips-list").innerHTML = (risk.tips || [])
      .map((t) => `<li>${escapeHtml(t)}</li>`)
      .join("");

    // 風向羅盤與日照
    $("wind-compass").innerHTML = renderWindCompass(cur.wind_dir_deg, cur.wind_dir_zh);
    $("cur-wind").textContent = `${cur.wind_dir_zh || "無風"} ${fmtNum(cur.wind_speed, 1)} km/h`;
    $("cur-gust").textContent = `陣風 ${fmtNum(cur.wind_gust, 1)} km/h · 10分均風 ${fmtNum(cur.wind_speed_10m ?? cur.wind_speed, 1)}`;

    $("cur-uv-solar").textContent = `UV ${fmtNum(cur.uv_index, 1)} · ${cur.solar_rad ?? 0} W/m²`;
    $("cur-uv-max").textContent = `今日最高 UV ${fmtNum(cur.today_high_uv, 1)} · ${cur.today_high_solar ?? 0} W/m²`;
  }

  // 互動式主 SVG 圖表（支援未來 48h / 過去 24h / 濕度與氣壓）
  function renderMainChart(mode) {
    activeChartMode = mode;
    const host = $("main-chart-svg");
    const tooltip = $("main-chart-tooltip");
    tooltip.classList.add("hidden");

    const W = 920;
    const H = 275;
    const pad = { top: 22, right: 52, bottom: 38, left: 48 };
    const cw = W - pad.left - pad.right;
    const ch = H - pad.top - pad.bottom;

    let points = [];
    let primaryKey = "";
    let secondaryKey = "";
    let barKey = "";
    let rightMax = 100;
    let rightUnit = "%";
    let leftUnit = "°C";

    const ecmwfBtn = $("btn-toggle-ecmwf");
    const confBadge = $("ensemble-confidence-badge");
    const ens = globalData.ensemble || {};
    const hasEnsembleModels = Array.isArray(ens.active_models) && ens.active_models.length > 1;
    const forecastPoints = globalData.forecast_48h || [];
    const hasEcmwfSeries = forecastPoints.some(
      (p) => p.ecmwf_ifs_cal != null || p.ecmwf_aifs_cal != null
    );

    if (ecmwfBtn) {
      const showBtn = mode === "forecast48" && hasEcmwfSeries;
      ecmwfBtn.classList.toggle("hidden", !showBtn);
      ecmwfBtn.classList.toggle("active", showBtn && showEcmwfLines);
      ecmwfBtn.setAttribute("aria-pressed", showBtn && showEcmwfLines ? "true" : "false");
    }
    if (confBadge) {
      const showConf = mode === "forecast48" && Boolean(ens.confidence_label);
      confBadge.classList.toggle("hidden", !showConf);
    }

    if (mode === "forecast48") {
      const mCount = Array.isArray(ens.active_models) ? ens.active_models.length : 0;
      $("main-chart-title").textContent = "未來 48 小時・小西灣微氣候修正預報";
      $("main-chart-sub").textContent = hasEnsembleModels
        ? `藍色實線為小西灣 ${mCount} 大模式微氣候集成氣溫（含海陸斜率校正與即時錨定），灰色虛線為原始網格模型`
        : "藍色實線為小西灣微氣候修正氣溫，灰色虛線為 Open-Meteo 原始網格模型，柱狀為降雨機率";
      const ecmwfLegend =
        showEcmwfLines && hasEcmwfSeries
          ? `
            <span class="legend-item"><span class="legend-swatch ecmwf-ifs"></span>ECMWF IFS (°C)</span>
            <span class="legend-item"><span class="legend-swatch ecmwf-aifs"></span>ECMWF AIFS (°C)</span>
            <span class="legend-item"><span class="legend-swatch icon-model"></span>ICON 德國 (°C)</span>
          `
          : "";
      $("main-chart-legend").innerHTML = `
        <span class="legend-item"><span class="legend-swatch" style="background:#0268B3"></span>${hasEnsembleModels ? "小西灣多模式集成修正氣溫" : "小西灣微氣候修正氣溫"} (°C)</span>
        <span class="legend-item"><span class="legend-swatch dashed"></span>Open-Meteo 原始模型 (°C)</span>
        ${ecmwfLegend}
        <span class="legend-item"><span class="legend-swatch bar" style="background:rgba(14,165,233,0.35)"></span>降雨機率 (%)</span>
      `;
      points = forecastPoints;
      primaryKey = "corrected_temp";
      secondaryKey = "model_temp";
      barKey = "precip_prob";
      rightMax = 100;
      rightUnit = "%";
    } else if (mode === "history24") {
      $("main-chart-title").textContent = "過去 24 小時・小西灣實測 vs. 全球模型";
      $("main-chart-sub").textContent = "實測與原始模型的真實差異，直觀呈現小西灣夜間偏暖、午後受海風調節的特徵";
      $("main-chart-legend").innerHTML = `
        <span class="legend-item"><span class="legend-swatch" style="background:#0268B3"></span>小西灣實測氣溫 (°C)</span>
        <span class="legend-item"><span class="legend-swatch dashed"></span>Open-Meteo 原始模型 (°C)</span>
        <span class="legend-item"><span class="legend-swatch bar" style="background:rgba(8,145,178,0.4)"></span>實測小時雨量 (mm)</span>
      `;
      points = globalData.history_24h || [];
      primaryKey = "actual_temp";
      secondaryKey = "model_temp";
      barKey = "actual_rain";
      const maxRain = Math.max(5, ...points.map((p) => Number(p.actual_rain || 0)));
      rightMax = Math.ceil(maxRain * 1.25);
      rightUnit = "mm";
    } else {
      $("main-chart-title").textContent = "過去 24 小時・相對濕度與大氣壓力走勢";
      $("main-chart-sub").textContent = "觀察濕度與氣壓同步變化，掌握槽線或潮濕氣流接近訊號";
      $("main-chart-legend").innerHTML = `
        <span class="legend-item"><span class="legend-swatch" style="background:#0891B2"></span>相對濕度 (%)</span>
        <span class="legend-item"><span class="legend-swatch" style="background:#D97706"></span>測站氣壓 (hPa，右軸)</span>
      `;
      points = globalData.history_24h || [];
      primaryKey = "actual_hum";
      secondaryKey = "actual_barometer";
      leftUnit = "%";
      rightUnit = "hPa";
    }

    if (!points.length) {
      host.innerHTML = `<p style="padding:28px;text-align:center;color:#6B849E">暫無圖表資料</p>`;
      return;
    }

    const xOf = (i) => pad.left + (points.length === 1 ? cw / 2 : (i / (points.length - 1)) * cw);

    // 計算 Y 軸範圍
    let yMin, yMax, y2Min = 0, y2Max = rightMax;
    const drawEcmwf = mode === "forecast48" && showEcmwfLines && hasEcmwfSeries;
    if (mode === "humbar24") {
      const humVals = points.map((p) => p.actual_hum).filter((v) => v != null);
      const barVals = points.map((p) => p.actual_barometer).filter((v) => v != null);
      yMin = Math.max(0, Math.floor((Math.min(...humVals) - 5) / 5) * 5);
      yMax = Math.min(100, Math.ceil((Math.max(...humVals) + 5) / 5) * 5);
      if (yMax <= yMin) { yMin = 0; yMax = 100; }
      y2Min = Math.floor(Math.min(...barVals) - 1);
      y2Max = Math.ceil(Math.max(...barVals) + 1);
      if (y2Max <= y2Min) { y2Min -= 2; y2Max += 2; }
    } else {
      const allT = [];
      points.forEach((p) => {
        if (p[primaryKey] != null) allT.push(Number(p[primaryKey]));
        if (p[secondaryKey] != null) allT.push(Number(p[secondaryKey]));
        if (drawEcmwf) {
          if (p.ecmwf_ifs_cal != null) allT.push(Number(p.ecmwf_ifs_cal));
          if (p.ecmwf_aifs_cal != null) allT.push(Number(p.ecmwf_aifs_cal));
          if (p.icon_cal != null) allT.push(Number(p.icon_cal));
        }
      });
      yMin = Math.floor(Math.min(...allT) - 1.5);
      yMax = Math.ceil(Math.max(...allT) + 1.5);
      if (yMax <= yMin) { yMin -= 2; yMax += 2; }
    }

    const yOf = (v) => pad.top + ((yMax - v) / (yMax - yMin)) * ch;
    const y2Of = (v) => pad.top + ((y2Max - v) / (y2Max - y2Min)) * ch;

    const linePath = (key, mapper) => {
      let d = "";
      points.forEach((p, i) => {
        const val = p[key];
        if (val == null) return;
        d += `${d ? "L" : "M"}${xOf(i).toFixed(1)},${mapper(Number(val)).toFixed(1)} `;
      });
      return d.trim();
    };

    const primaryD = linePath(primaryKey, yOf);
    const secondaryD =
      mode === "humbar24" ? linePath(secondaryKey, y2Of) : linePath(secondaryKey, yOf);
    const ecmwfIfsD = drawEcmwf ? linePath("ecmwf_ifs_cal", yOf) : "";
    const ecmwfAifsD = drawEcmwf ? linePath("ecmwf_aifs_cal", yOf) : "";
    const iconModelD = drawEcmwf ? linePath("icon_cal", yOf) : "";

    // 面積填充（主線下方柔藍漸層）
    const areaD = primaryD
      ? `${primaryD} L${xOf(points.length - 1).toFixed(1)},${(pad.top + ch).toFixed(1)} L${xOf(0).toFixed(1)},${(pad.top + ch).toFixed(1)} Z`
      : "";

    // 格線與標籤
    const yTicks = 4;
    let gridSvg = "";
    for (let t = 0; t <= yTicks; t++) {
      const frac = t / yTicks;
      const y = pad.top + frac * ch;
      const lv = yMax - frac * (yMax - yMin);
      const rv = y2Max - frac * (y2Max - y2Min);
      gridSvg += `<line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="#E5EFF7" stroke-width="1" />`;
      gridSvg += `<text x="${pad.left - 8}" y="${y + 4}" text-anchor="end" font-size="11.5" fill="#6B849E">${lv.toFixed(leftUnit === "%" ? 0 : 1)}${leftUnit}</text>`;
      gridSvg += `<text x="${W - pad.right + 8}" y="${y + 4}" text-anchor="start" font-size="11" fill="#94A3B8">${rv.toFixed(rightUnit === "hPa" ? 1 : 0)}${rightUnit}</text>`;
    }

    // X 軸標籤（每 6 小時或適當間隔顯示）
    const step = points.length > 30 ? 6 : 4;
    let xLabelsSvg = "";
    points.forEach((p, i) => {
      if (i % step === 0 || i === points.length - 1) {
        const lbl = (p.hour_label || "").slice(6) || p.hour_label || "";
        const datePart = i === 0 || lbl === "00:00" ? (p.hour_label || "").slice(0, 5) : "";
        xLabelsSvg += `<text x="${xOf(i)}" y="${H - 18}" text-anchor="middle" font-size="11.5" fill="#6B849E">${escapeHtml(lbl)}</text>`;
        if (datePart) {
          xLabelsSvg += `<text x="${xOf(i)}" y="${H - 4}" text-anchor="middle" font-size="10.5" fill="#94A3B8">${escapeHtml(datePart)}</text>`;
        }
      }
    });

    // 降雨柱狀圖
    let barsSvg = "";
    if (barKey) {
      const barW = Math.max(4, Math.min(14, cw / points.length - 3));
      points.forEach((p, i) => {
        const val = Number(p[barKey] || 0);
        if (val <= 0) return;
        const yTop = y2Of(Math.min(val, y2Max));
        const bh = Math.max(2, pad.top + ch - yTop);
        barsSvg += `<rect x="${(xOf(i) - barW / 2).toFixed(1)}" y="${yTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="${mode === "forecast48" ? "rgba(14,165,233,0.28)" : "rgba(8,145,178,0.34)"}" />`;
      });
    }

    // 互動懸停感應條
    const hitW = cw / Math.max(1, points.length - 1);
    const hitsSvg = points
      .map((_, i) => {
        const hx = Math.max(pad.left, xOf(i) - hitW / 2);
        return `<rect class="chart-hit" data-idx="${i}" x="${hx.toFixed(1)}" y="${pad.top}" width="${hitW.toFixed(1)}" height="${ch}" fill="transparent" style="cursor:crosshair" />`;
      })
      .join("");

    const primaryColor = mode === "humbar24" ? "#0891B2" : "#0268B3";
    const gradId = `areaGrad_${mode}`;

    host.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
        <defs>
          <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${primaryColor}" stop-opacity="0.20" />
            <stop offset="100%" stop-color="${primaryColor}" stop-opacity="0.01" />
          </linearGradient>
        </defs>
        ${gridSvg}
        ${barsSvg}
        ${areaD ? `<path d="${areaD}" fill="url(#${gradId})" />` : ""}
        ${
          secondaryD
            ? mode === "humbar24"
              ? `<path d="${secondaryD}" fill="none" stroke="#D97706" stroke-width="2.2" stroke-linecap="round" />`
              : `<path d="${secondaryD}" fill="none" stroke="#94A3B8" stroke-width="2" stroke-dasharray="5 4" stroke-linecap="round" />`
            : ""
        }
        ${ecmwfIfsD ? `<path d="${ecmwfIfsD}" fill="none" stroke="#EA580C" stroke-width="1.8" stroke-dasharray="5 3" stroke-linecap="round" opacity="0.90" />` : ""}
        ${ecmwfAifsD ? `<path d="${ecmwfAifsD}" fill="none" stroke="#059669" stroke-width="1.9" stroke-dasharray="2.5 3" stroke-linecap="round" opacity="0.90" />` : ""}
        ${iconModelD ? `<path d="${iconModelD}" fill="none" stroke="#D97706" stroke-width="1.8" stroke-dasharray="6 2 2 2" stroke-linecap="round" opacity="0.90" />` : ""}
        ${primaryD ? `<path d="${primaryD}" fill="none" stroke="${primaryColor}" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round" />` : ""}
        <line id="main-hover-line" x1="0" y1="${pad.top}" x2="0" y2="${pad.top + ch}" stroke="#0268B3" stroke-width="1.2" stroke-dasharray="3 3" visibility="hidden" />
        <circle id="main-hover-dot" cx="0" cy="0" r="4.8" fill="#FFFFFF" stroke="${primaryColor}" stroke-width="2.6" visibility="hidden" />
        ${xLabelsSvg}
        ${hitsSvg}
      </svg>
    `;

    const hoverLine = host.querySelector("#main-hover-line");
    const hoverDot = host.querySelector("#main-hover-dot");

    function showTip(idx, evt) {
      const p = points[idx];
      if (!p) return;
      const cx = xOf(idx);
      const pv = p[primaryKey];
      hoverLine.setAttribute("x1", cx);
      hoverLine.setAttribute("x2", cx);
      hoverLine.setAttribute("visibility", "visible");
      if (pv != null) {
        hoverDot.setAttribute("cx", cx);
        hoverDot.setAttribute("cy", yOf(Number(pv)));
        hoverDot.setAttribute("visibility", "visible");
      }

      if (mode === "forecast48") {
        const adj = p.temp_adjustment != null ? `${p.temp_adjustment >= 0 ? "+" : ""}${Number(p.temp_adjustment).toFixed(1)}°C` : "--";
        const modelLines = [];
        if (p.icon_cal != null || p.gfs_cal != null) {
          const parts = [];
          if (p.icon_cal != null) parts.push(`<span style="color:#FDE68A">ICON <b>${fmtNum(p.icon_cal, 1)}°</b></span>`);
          if (p.gfs_cal != null) parts.push(`<span style="color:#7DD3FC">GFS <b>${fmtNum(p.gfs_cal, 1)}°</b></span>`);
          if (p.jma_cal != null) parts.push(`<span style="color:#E2E8F0">JMA <b>${fmtNum(p.jma_cal, 1)}°</b></span>`);
          modelLines.push(`<div>${parts.join(" · ")}</div>`);
        }
        if (p.ecmwf_ifs_cal != null || p.ecmwf_aifs_cal != null) {
          const parts = [];
          if (p.ecmwf_ifs_cal != null) parts.push(`<span style="color:#FDBA74">IFS <b>${fmtNum(p.ecmwf_ifs_cal, 1)}°</b></span>`);
          if (p.ecmwf_aifs_cal != null) parts.push(`<span style="color:#6EE7B7">AIFS <b>${fmtNum(p.ecmwf_aifs_cal, 1)}°</b></span>`);
          modelLines.push(`<div>ECMWF：${parts.join(" · ")}</div>`);
        }
        if (p.ensemble_std_c != null) {
          modelLines.push(
            `<div style="color:#CBD5E1">模式分歧：±${fmtNum(p.ensemble_std_c, 2)}°C（全距 ${fmtNum(p.ensemble_spread_c, 1)}°C）</div>`
          );
        } else if (p.ensemble_spread_c != null) {
          modelLines.push(`<div style="color:#CBD5E1">多模式分歧：${fmtNum(p.ensemble_spread_c, 1)}°C</div>`);
        }
        const rainTxt =
          p.rain_consensus_label
            ? `${escapeHtml(p.rain_consensus_label)}${p.rain_consensus_mm > 0 ? ` · ${fmtNum(p.rain_consensus_mm, 1)} mm/h` : ""}`
            : `降雨機率 ${fmtNum(p.precip_prob, 0)}%`;
        const windRef =
          p.model_wind_speed != null && p.wind_speed != null && Number(p.model_wind_speed) >= Number(p.wind_speed) + 4
            ? ` <span style="opacity:0.75">(海面參考 ${fmtNum(p.model_wind_speed, 0)})</span>`
            : "";
        tooltip.innerHTML = `
          <strong>${escapeHtml(p.hour_label)} (+${p.lead_hours}h) ${escapeHtml(p.weather_icon || "")} ${escapeHtml(p.weather_label || "")}</strong>
          <div>小西灣修正：<b>${fmtNum(p.corrected_temp, 1)}°C</b>（${adj}）</div>
          <div>Open-Meteo 原值：${fmtNum(p.model_temp, 1)}°C</div>
          ${modelLines.join("")}
          <div>修正濕度：${p.corrected_hum ?? "--"}% · 降雨機率：${fmtNum(p.precip_prob, 0)}%</div>
          <div style="color:#BAE6FD">降雨共識：${rainTxt}</div>
          <div>小西灣風勢：${escapeHtml(p.wind_dir || "--")} <b>${fmtNum(p.wind_speed, 1)} km/h</b>${p.wind_level ? ` (${escapeHtml(p.wind_level)})` : ""}${windRef}</div>
        `;
      } else if (mode === "history24") {
        const diff = p.actual_temp != null && p.model_temp != null ? p.actual_temp - p.model_temp : null;
        tooltip.innerHTML = `
          <strong>${escapeHtml(p.hour_label)} 實測對比</strong>
          <div>小西灣實測：<b>${fmtNum(p.actual_temp, 1)}°C</b></div>
          <div>Open-Meteo 模型：${fmtNum(p.model_temp, 1)}°C（差 ${diff != null ? `${diff >= 0 ? "+" : ""}${diff.toFixed(1)}°C` : "--"}）</div>
          <div>濕度：${fmtNum(p.actual_hum, 0)}% · 時雨量：${fmtNum(p.actual_rain, 1)} mm</div>
        `;
      } else {
        tooltip.innerHTML = `
          <strong>${escapeHtml(p.hour_label)} 濕度與氣壓</strong>
          <div>相對濕度：<b>${fmtNum(p.actual_hum, 0)}%</b></div>
          <div>測站氣壓：<b>${fmtNum(p.actual_barometer, 1)} hPa</b></div>
          <div>風速：${fmtNum(p.actual_wind_speed, 1)} km/h · 日照：${fmtNum(p.actual_solar_rad, 0)} W/m²</div>
        `;
      }

      tooltip.classList.remove("hidden");
      const rect = host.getBoundingClientRect();
      const relX = evt.clientX - rect.left;
      const tipW = tooltip.offsetWidth || 210;
      const left = relX + 16 + tipW > rect.width ? Math.max(8, relX - tipW - 14) : relX + 14;
      tooltip.style.left = `${left}px`;
      tooltip.style.top = "12px";
    }

    host.querySelectorAll(".chart-hit").forEach((el) => {
      el.addEventListener("mouseenter", (e) => showTip(Number(el.dataset.idx), e));
      el.addEventListener("mousemove", (e) => showTip(Number(el.dataset.idx), e));
    });
    host.addEventListener("mouseleave", () => {
      hoverLine.setAttribute("visibility", "hidden");
      hoverDot.setAttribute("visibility", "hidden");
      tooltip.classList.add("hidden");
    });
  }

  function renderHourlyStrip(data) {
    const items = (data.forecast_48h || []).slice(0, 24);
    $("hourly-strip").innerHTML = items
      .map((f) => {
        const adj = f.temp_adjustment != null ? `${f.temp_adjustment >= 0 ? "+" : ""}${Number(f.temp_adjustment).toFixed(1)}°` : "";
        return `
          <div class="hour-pill">
            <span class="hp-time tabular">${escapeHtml((f.hour_label || "").slice(6))}</span>
            <span class="hp-icon" aria-hidden="true">${escapeHtml(f.weather_icon || "☁️")}</span>
            <span class="hp-temp tabular">${fmtNum(f.corrected_temp, 1)}°</span>
            ${adj ? `<span class="hp-adj tabular">${escapeHtml(adj)}</span>` : ""}
            <span class="hp-rain tabular">💧 ${fmtNum(f.precip_prob, 0)}%</span>
          </div>
        `;
      })
      .join("");
  }

  // 24 小時小西灣微氣候偏差 SVG 柱狀圖
  function renderDiurnalProfile(data) {
    const mp = data.microclimate_profile || {};
    const curve = mp.hourly_curve || [];
    const hlPart = mp.half_life_days ? ` · ${mp.half_life_days}日自動換季` : "";
    $("bias-sample-tag").textContent = `${mp.sample_hours || 0} 小時樣本${hlPart}`;

    if (curve.length) {
      const maxPt = curve.reduce((a, b) => (b.temp_bias_c > a.temp_bias_c ? b : a));
      const minPt = curve.reduce((a, b) => (b.temp_bias_c < a.temp_bias_c ? b : a));
      const windParts = (mp.wind_regimes || [])
        .filter((w) => w.samples >= 12)
        .map((w) => `${escapeHtml(w.label)} <strong>${w.temp_adj_c >= 0 ? "+" : ""}${Number(w.temp_adj_c).toFixed(2)}°C</strong>`)
        .join("、");
      const windSentence = windParts ? `<br>分風向微調（自動貝葉斯收縮）：${windParts}。` : "";
      const extras = [];
      if (mp.daytime_cloud_delta_c != null && Math.abs(Number(mp.daytime_cloud_delta_c)) >= 0.05) {
        const cd = Number(mp.daytime_cloud_delta_c);
        extras.push(`日間雲量微調 <strong>${cd >= 0 ? "+" : ""}${cd.toFixed(2)}°C</strong>`);
      }
      const wc = mp.wind_calibration || {};
      if (wc.raw_mae_kmh != null && wc.cal_mae_kmh != null && wc.improvement_pct != null) {
        extras.push(
          `小西灣風速校正 MAE <strong>${Number(wc.raw_mae_kmh).toFixed(1)} → ${Number(wc.cal_mae_kmh).toFixed(1)} km/h</strong>（誤差降 ${Number(wc.improvement_pct).toFixed(0)}%）`
        );
      }
      const extraSentence = extras.length ? `<br>${extras.join(" · ")}。` : "";
      $("microclimate-insight").innerHTML =
        `小西灣沿海高密度市區特徵明顯：清晨 <strong>${maxPt.label}</strong> 實測平均比全球模型暖 <strong>+${maxPt.temp_bias_c.toFixed(1)}°C</strong>；午後 <strong>${minPt.label}</strong> 受海風調節相對偏涼 <strong>${minPt.temp_bias_c.toFixed(1)}°C</strong>，整體濕度平均高出 <strong>+${fmtNum(mp.global_hum_bias_pct, 1)}%</strong>。${windSentence}${extraSentence}`;
    }

    const host = $("diurnal-chart-svg");
    const tooltip = $("diurnal-chart-tooltip");
    const W = 520;
    const H = 205;
    const pad = { top: 18, right: 16, bottom: 30, left: 42 };
    const cw = W - pad.left - pad.right;
    const ch = H - pad.top - pad.bottom;

    const vals = curve.map((c) => Number(c.temp_bias_c || 0));
    const maxAbs = Math.max(1.5, ...vals.map((v) => Math.abs(v)));
    const yMin = -Math.ceil(maxAbs * 2) / 2;
    const yMax = Math.ceil(maxAbs * 2) / 2;
    const yOf = (v) => pad.top + ((yMax - v) / (yMax - yMin)) * ch;
    const zeroY = yOf(0);
    const colW = cw / 24;

    let gridSvg = "";
    [yMax, 0, yMin].forEach((v) => {
      const y = yOf(v);
      gridSvg += `<line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="${v === 0 ? "#94A3B8" : "#E5EFF7"}" stroke-width="${v === 0 ? 1.3 : 1}" />`;
      gridSvg += `<text x="${pad.left - 6}" y="${y + 4}" text-anchor="end" font-size="11" fill="#6B849E">${v > 0 ? "+" : ""}${v.toFixed(1)}°</text>`;
    });

    let barsSvg = "";
    let labelsSvg = "";
    curve.forEach((c, i) => {
      const v = Number(c.temp_bias_c || 0);
      const bx = pad.left + i * colW + 2;
      const bw = Math.max(6, colW - 4);
      const yVal = yOf(v);
      const yTop = Math.min(yVal, zeroY);
      const bh = Math.max(2, Math.abs(yVal - zeroY));
      const fill = v >= 0 ? "#F59E0B" : "#0EA5E9";
      barsSvg += `<rect class="diurnal-bar" data-idx="${i}" x="${bx.toFixed(1)}" y="${yTop.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="${fill}" opacity="0.88" style="cursor:pointer" />`;
      if (i % 4 === 0) {
        labelsSvg += `<text x="${(bx + bw / 2).toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="11" fill="#6B849E">${c.label.slice(0, 2)}h</text>`;
      }
    });

    host.innerHTML = `<svg viewBox="0 0 ${W} ${H}">${gridSvg}${barsSvg}${labelsSvg}</svg>`;

    host.querySelectorAll(".diurnal-bar").forEach((el) => {
      el.addEventListener("mouseenter", (e) => {
        const c = curve[Number(el.dataset.idx)];
        tooltip.innerHTML = `
          <strong>${escapeHtml(c.label)} HKT 微氣候偏差</strong>
          <div>氣溫修正：<b>${c.temp_bias_c >= 0 ? "+" : ""}${c.temp_bias_c.toFixed(2)}°C</b></div>
          <div>濕度修正：${c.hum_bias_pct >= 0 ? "+" : ""}${c.hum_bias_pct.toFixed(1)}%</div>
        `;
        tooltip.classList.remove("hidden");
        const rect = host.getBoundingClientRect();
        const relX = e.clientX - rect.left;
        tooltip.style.left = `${Math.min(Math.max(8, relX - 75), rect.width - 175)}px`;
        tooltip.style.top = "8px";
      });
    });
    host.addEventListener("mouseleave", () => tooltip.classList.add("hidden"));
  }

  // 多模式集成信心指標與動態權重
  function renderEnsembleMeta(data) {
    const ens = data.ensemble || {};
    const models = Array.isArray(ens.active_models) ? ens.active_models : [];
    const confBadge = $("ensemble-confidence-badge");
    const weightsBox = $("ensemble-weights-box");

    if (confBadge) {
      if (ens.confidence_label) {
        const lvl = ens.confidence_level || "medium";
        const hideForTab = activeChartMode !== "forecast48";
        confBadge.className = `confidence-pill ${lvl}${hideForTab ? " hidden" : ""}`;
        confBadge.textContent = `預報信心：${ens.confidence_label}`;
        confBadge.title = ens.confidence_desc || "依多模式校正後分歧度評估";
      } else {
        confBadge.classList.add("hidden");
      }
    }

    if (weightsBox) {
      if (models.length >= 2) {
        const dotColors = {
          best_match: "#0268B3",
          ecmwf_ifs: "#EA580C",
          ecmwf_aifs: "#059669",
          icon: "#D97706",
          gfs: "#0891B2",
          jma: "#64748B",
        };
        const spreadTxt =
          ens.avg_std_24h_c != null
            ? `24h 加權標準差 ±${Number(ens.avg_std_24h_c).toFixed(2)}°C`
            : ens.avg_spread_24h_c != null
            ? `24h 平均分歧 ${Number(ens.avg_spread_24h_c).toFixed(2)}°C`
            : "";
        weightsBox.innerHTML = `
          <div class="ew-head">
            <strong>${models.length} 大模式動態權重（Linear MOS ＋ 反誤差加權）</strong>
            <span class="tabular">${escapeHtml(spreadTxt)}</span>
          </div>
          <div class="ew-chips">
            ${models
              .map((m) => {
                const dot = dotColors[m.id] || "#64748B";
                const slopeTxt = m.temp_slope != null ? ` · 斜率 ${Number(m.temp_slope).toFixed(2)}` : "";
                return `
                  <div class="weight-chip">
                    <div class="wc-top">
                      <span class="wc-name"><span class="wc-dot" style="background:${dot}"></span>${escapeHtml(m.short_label || m.label)}</span>
                      <span class="wc-pct tabular">${fmtNum(m.weight_pct, 1)}%</span>
                    </div>
                    <span class="wc-mae tabular">MAE ${fmtNum(m.cal_temp_mae_c, 2)}°C${escapeHtml(slopeTxt)}</span>
                  </div>
                `;
              })
              .join("")}
          </div>
          ${ens.confidence_desc ? `<p class="ew-note">${escapeHtml(ens.confidence_desc)}</p>` : ""}
        `;
        weightsBox.classList.remove("hidden");
      } else {
        weightsBox.classList.add("hidden");
      }
    }
  }

  // 嚴格因果回測卡片
  function renderBacktest(data) {
    renderEnsembleMeta(data);
    const bt = data.backtest || {};
    const horizons = bt.horizons || [];
    if (!bt.evaluated || !horizons.length) {
      $("backtest-bars").innerHTML = `<p class="card-sub">資料累積中，累積滿 48 小時後自動啟用回測。</p>`;
      return;
    }

    const best = horizons[0];
    $("best-improve-pill").textContent = `+${best.lead_hours}h 誤差降低 ${best.temp_mae_improvement_pct}%`;

    const maxMae = Math.max(1.6, ...horizons.map((h) => h.temp_raw_mae_c));
    $("backtest-bars").innerHTML = horizons
      .map((h) => {
        const rawPct = Math.min(100, (h.temp_raw_mae_c / maxMae) * 100);
        const corPct = Math.min(100, (h.temp_corrected_mae_c / maxMae) * 100);
        return `
          <div class="bt-item">
            <div class="bt-row-head">
              <span class="bt-lead tabular">未來 +${h.lead_hours} 小時 <span style="font-weight:400;color:#6B849E">(n=${h.samples})</span></span>
              <span class="bt-nums tabular">
                濕度 MAE ${h.hum_raw_mae_pct}% → <b>${h.hum_corrected_mae_pct}%</b>
                <span class="bt-improve">氣溫 -${h.temp_mae_improvement_pct}%</span>
              </span>
            </div>
            <div class="bt-bars">
              <div class="bt-bar-line">
                <span>原模型 MAE</span>
                <div class="bt-track"><div class="bt-fill-raw" style="width:${rawPct.toFixed(1)}%"></div></div>
                <span class="tabular" style="text-align:right">${h.temp_raw_mae_c.toFixed(2)}°C</span>
              </div>
              <div class="bt-bar-line">
                <span style="color:#0268B3;font-weight:600">小西灣修正</span>
                <div class="bt-track"><div class="bt-fill-cor" style="width:${corPct.toFixed(1)}%"></div></div>
                <span class="tabular" style="text-align:right;color:#0268B3;font-weight:700">${h.temp_corrected_mae_c.toFixed(2)}°C</span>
              </div>
            </div>
          </div>
        `;
      })
      .join("");

    $("backtest-footnote").textContent = `${bt.method || ""}・目前配對總時數：${bt.total_paired_hours} 小時。隨四季資料累積，修正準確度將持續提升。`;
  }

  // 鄰近分區氣溫對比 + 天文台本港預報 + 九天預報
  function renderRegionalAndHko(data) {
    const reg = data.regional_comparison || {};
    const cur = data.current || {};
    const hko = data.hko || {};

    $("sea-temp-tag").textContent = `北角海水 ${reg.north_point_sea_temp_c ?? "--"}°C`;

    const stations = [
      { place: "小西灣（本站）", temp: cur.temp_out, isLocal: true, diff: 0 },
      ...(reg.temperatures || []).map((r) => ({
        place: r.place,
        temp: r.temp,
        isLocal: false,
        diff: r.siusaiwan_diff,
      })),
    ].filter((s) => s.temp != null);

    const temps = stations.map((s) => Number(s.temp));
    const minT = Math.min(...temps) - 2;
    const maxT = Math.max(...temps) + 1;

    $("regional-bars").innerHTML = stations
      .map((s) => {
        const pct = Math.max(12, ((Number(s.temp) - minT) / Math.max(1, maxT - minT)) * 100);
        const diffTxt = s.isLocal
          ? "基準"
          : s.diff === 0
          ? "相同"
          : `本站 ${s.diff > 0 ? "+" : ""}${Number(s.diff).toFixed(1)}°`;
        return `
          <div class="reg-row ${s.isLocal ? "is-local" : ""}">
            <span>${escapeHtml(s.place)}</span>
            <div class="reg-track"><div class="reg-fill" style="width:${pct.toFixed(1)}%"></div></div>
            <strong class="tabular" style="text-align:right">${fmtNum(s.temp, 1)}°C</strong>
            <span class="reg-diff tabular">${escapeHtml(diffTxt)}</span>
          </div>
        `;
      })
      .join("");

    // 本港地區天氣預報
    const flw = hko.local_forecast;
    if (flw) {
      $("hko-flw-time").textContent = `更新：${fmtTimeShort(flw.update_time)}`;
      $("hko-flw-desc").textContent = `${flw.period ? `${flw.period}：` : ""}${flw.desc || ""}`;
      $("hko-flw-outlook").textContent = flw.outlook ? `展望：${flw.outlook}` : "";
    }

    // 九天預報
    const days = hko.nine_day_forecast || [];
    if (!days.length) {
      $("nine-day-list").innerHTML = `<p class="card-sub">暫無九天預報資料</p>`;
      return;
    }

    const spanMin = Math.min(...days.map((d) => Number(d.temp_min ?? 15)));
    const spanMax = Math.max(...days.map((d) => Number(d.temp_max ?? 25)));
    const span = Math.max(1, spanMax - spanMin);

    $("nine-day-list").innerHTML = days
      .map((d) => {
        const leftPct = ((Number(d.temp_min) - spanMin) / span) * 100;
        const widthPct = Math.max(10, ((Number(d.temp_max) - Number(d.temp_min)) / span) * 100);
        const isHighPsr = d.psr && (d.psr.includes("高") || d.psr === "中");
        return `
          <div class="day-row">
            <div class="day-date">
              <strong class="tabular">${escapeHtml((d.date || "").slice(5).replace("-", "/"))}</strong>
              <span>${escapeHtml(d.week || "")}</span>
            </div>
            <div class="day-weather">
              ${escapeHtml(d.weather || "")}
              <div style="font-size:0.74rem;color:#6B849E;margin-top:2px">濕度 ${d.rh_min ?? "--"}–${d.rh_max ?? "--"}%</div>
            </div>
            <div class="day-range tabular">
              <span style="color:#47627D">${d.temp_min ?? "--"}°</span>
              <div class="day-range-track">
                <div class="day-range-bar" style="left:${leftPct.toFixed(1)}%;width:${widthPct.toFixed(1)}%"></div>
              </div>
              <strong style="color:#0F2942">${d.temp_max ?? "--"}°</strong>
            </div>
            <div class="day-psr">
              <span class="psr-pill ${isHighPsr ? "high" : ""}">雨率${escapeHtml(d.psr || "低")}</span>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderDailySummary(data) {
    const host = $("daily-summary-strip");
    if (!host) return;
    const ds = data.daily_summary;
    if (!ds) {
      host.classList.add("hidden");
      return;
    }
    const items = [ds.clothing, ds.humidity, ds.rain_wind].filter(Boolean);
    if (!items.length) {
      host.classList.add("hidden");
      return;
    }
    host.innerHTML = items
      .map(
        (item) => `
          <article class="summary-card">
            <div class="summary-card-head">
              <span class="summary-card-title">${escapeHtml(item.title || "")}</span>
              <span class="summary-pill ${escapeHtml(item.tone || "neutral")} tabular">${escapeHtml(item.badge || "--")}</span>
            </div>
            <p class="summary-card-desc">${escapeHtml(item.desc || "")}</p>
          </article>
        `
      )
      .join("");
    host.classList.remove("hidden");
  }

  function renderMonthlyRecords(data) {
    const sec = $("monthly-records-section");
    const grid = $("monthly-records-grid");
    if (!sec || !grid) return;
    const mr = data.monthly_records;
    if (!mr || !mr.obs_count) {
      sec.classList.add("hidden");
      return;
    }
    $("monthly-records-title").textContent = `小西灣本月實測紀錄（${mr.month_label || mr.month}）`;
    $("monthly-obs-tag").textContent = `${Number(mr.obs_count).toLocaleString("en-US")} 筆 1 分鐘實測`;

    const tiles = [
      {
        label: "本月最低溫",
        val: `${fmtNum(mr.min_temp_c, 1)}°C`,
        cls: "cool",
        sub: mr.min_temp_at ? `錄得於 ${mr.min_temp_at}` : "—",
      },
      {
        label: "本月最高溫",
        val: `${fmtNum(mr.max_temp_c, 1)}°C`,
        cls: "warm",
        sub: mr.max_temp_at ? `錄得於 ${mr.max_temp_at}` : "—",
      },
      {
        label: "本月平均氣溫",
        val: `${fmtNum(mr.avg_temp_c, 1)}°C`,
        cls: "",
        sub: "全月連續實測平均",
      },
      {
        label: "本月平均濕度",
        val: `${mr.avg_hum_pct ?? "--"}%`,
        cls: "",
        sub: "小西灣海旁相對濕度",
      },
      {
        label: "本月最大陣風",
        val: `${fmtNum(mr.max_gust_kmh, 1)} km/h`,
        cls: "",
        sub: mr.max_gust_at ? `${mr.max_gust_dir || ""} · ${mr.max_gust_at}` : "—",
      },
      {
        label: "本月累積雨量",
        val: `${fmtNum(mr.total_rain_mm, 1)} mm`,
        cls: "cool",
        sub: `有雨日數 ${mr.rainy_days ?? 0} 日`,
      },
    ];

    grid.innerHTML = tiles
      .map(
        (t) => `
          <div class="monthly-tile">
            <span class="mt-label">${escapeHtml(t.label)}</span>
            <strong class="mt-val ${t.cls} tabular">${escapeHtml(t.val)}</strong>
            <span class="mt-sub tabular">${escapeHtml(t.sub)}</span>
          </div>
        `
      )
      .join("");
    sec.classList.remove("hidden");
  }

  function renderAll(data) {
    globalData = data;
    $("error-banner").classList.add("hidden");
    renderHeaderAndWarnings(data);
    renderHeroAndNowcast(data);
    renderDailySummary(data);
    renderMainChart(activeChartMode);
    renderHourlyStrip(data);
    renderDiurnalProfile(data);
    renderBacktest(data);
    renderRegionalAndHko(data);
    renderMonthlyRecords(data);
    $("footer-meta").textContent = `引擎計算時間：${fmtTimeShort(data.generated_at)} HKT · 以上微氣候預估僅供學習與生活參考，惡劣天氣請以香港天文台公佈為準。`;
  }

  function updateAutoRefreshChip() {
    const chip = $("auto-refresh-chip");
    if (!chip) return;
    if (window.__SIU_SAI_WAN_DATA__) {
      chip.textContent = "離線快照模式";
      chip.classList.add("is-paused");
      return;
    }
    if (!autoRefreshEnabled) {
      chip.textContent = "自動更新已暫停（點擊恢復）";
      chip.classList.add("is-paused");
      return;
    }
    chip.classList.remove("is-paused");
    if (isFetching) {
      chip.textContent = "正在更新最新數據…";
      return;
    }
    const remain = Math.max(0, nextRefreshAt - Date.now());
    chip.textContent = `每 5 分鐘自動更新 · ${fmtCountdown(remain)}`;
  }

  function setReloadLoading(loading) {
    const btn = $("btn-reload");
    if (!btn) return;
    btn.disabled = loading;
    btn.innerHTML = loading
      ? `<span aria-hidden="true">↻</span> 更新中…`
      : `<span aria-hidden="true">↻</span> 立即更新`;
  }

  async function refreshData({ silent = false } = {}) {
    if (isFetching) return;
    isFetching = true;
    if (!silent) setReloadLoading(true);
    updateAutoRefreshChip();

    try {
      const data = await loadDashboardData();
      renderAll(data);
    } catch (err) {
      // 若背景自動刷新暫時失敗且畫面已有資料，保留現有畫面不清空
      if (!globalData || !silent) {
        const banner = $("error-banner");
        banner.classList.remove("hidden");
        banner.textContent = `無法載入預報資料（${err.message}）。請確認已執行 python3 -m engine.forecast 並透過靜態網頁伺服器開啟本頁。`;
      }
    } finally {
      isFetching = false;
      nextRefreshAt = Date.now() + AUTO_REFRESH_MS;
      if (!silent) setReloadLoading(false);
      updateFreshnessBadge();
      updateAutoRefreshChip();
    }
  }

  // 每秒更新「幾分鐘前更新」與下次自動刷新倒數；倒數歸零時自動抓取最新 JSON
  function startLiveTimers() {
    window.setInterval(() => {
      updateFreshnessBadge();
      if (
        autoRefreshEnabled &&
        !window.__SIU_SAI_WAN_DATA__ &&
        !document.hidden &&
        !isFetching &&
        Date.now() >= nextRefreshAt
      ) {
        refreshData({ silent: true });
      }
      updateAutoRefreshChip();
    }, 1000);

    // 切回瀏覽器分頁時，若距離上次刷新已滿 5 分鐘立即補抓
    document.addEventListener("visibilitychange", () => {
      if (
        !document.hidden &&
        autoRefreshEnabled &&
        !window.__SIU_SAI_WAN_DATA__ &&
        Date.now() >= nextRefreshAt
      ) {
        refreshData({ silent: true });
      }
    });
  }

  // 綁定分頁、ECMWF 參考線切換、自動更新開關與手動立即更新按鈕
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => {
        b.classList.remove("active");
        b.setAttribute("aria-selected", "false");
      });
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      if (globalData) renderMainChart(btn.dataset.chartMode);
    });
  });

  const ecmwfToggleBtn = $("btn-toggle-ecmwf");
  if (ecmwfToggleBtn) {
    ecmwfToggleBtn.addEventListener("click", () => {
      showEcmwfLines = !showEcmwfLines;
      if (globalData) renderMainChart(activeChartMode);
    });
  }

  const autoChip = $("auto-refresh-chip");
  if (autoChip) {
    autoChip.addEventListener("click", () => {
      if (window.__SIU_SAI_WAN_DATA__) return;
      autoRefreshEnabled = !autoRefreshEnabled;
      if (autoRefreshEnabled) {
        nextRefreshAt = Date.now() + AUTO_REFRESH_MS;
      }
      updateAutoRefreshChip();
    });
  }

  const reloadBtn = $("btn-reload");
  if (reloadBtn) {
    reloadBtn.addEventListener("click", () => {
      if (window.__SIU_SAI_WAN_DATA__) {
        renderAll(window.__SIU_SAI_WAN_DATA__);
      } else {
        refreshData({ silent: false });
      }
    });
  }

  if ("serviceWorker" in navigator && !window.__SIU_SAI_WAN_DATA__) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    });
  }

  refreshData({ silent: false });
  startLiveTimers();
})();
