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
  let activePageTab = "weather";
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

  // ============================================================================
  // 夜空與光害環境分頁（香港政府開放數據 × 本校氣象站）
  // ============================================================================
  function renderLightTimelineChart(lp) {
    const host = $("lp-timeline-svg");
    const tooltip = $("lp-timeline-tooltip");
    if (!host || !tooltip) return;
    tooltip.classList.add("hidden");

    const points = (lp && lp.timeline_24h) || [];
    if (!points.length) {
      host.innerHTML = `<p class="card-sub" style="padding:18px 0">暫無未來 24 小時夜空預測資料</p>`;
      return;
    }

    const W = 920;
    const H = 265;
    const pad = { top: 24, right: 44, bottom: 38, left: 44 };
    const cw = W - pad.left - pad.right;
    const ch = H - pad.top - pad.bottom;

    const xAt = (i) => pad.left + (points.length === 1 ? cw / 2 : (i / (points.length - 1)) * cw);
    const yAt = (v) => pad.top + (1 - Math.max(0, Math.min(100, Number(v || 0))) / 100) * ch;
    const stepW = points.length > 1 ? cw / (points.length - 1) : cw;

    // 夜間陰影區段
    let nightBands = "";
    let charterLine = "";
    points.forEach((p, i) => {
      const cx = xAt(i);
      if (p.is_night) {
        const bx = Math.max(pad.left, cx - stepW / 2);
        const bw = Math.min(pad.left + cw, cx + stepW / 2) - bx;
        nightBands += `<rect x="${bx.toFixed(1)}" y="${pad.top}" width="${bw.toFixed(1)}" height="${ch}" fill="rgba(49, 46, 129, 0.085)" />`;
      }
      if (p.hour_label === "23:00") {
        charterLine += `
          <line x1="${cx.toFixed(1)}" y1="${pad.top}" x2="${cx.toFixed(1)}" y2="${pad.top + ch}" stroke="#4f46e5" stroke-width="1.4" stroke-dasharray="4 3" />
          <text x="${cx.toFixed(1)}" y="${pad.top - 7}" text-anchor="middle" font-size="10.5" font-weight="700" fill="#4338ca">23:00 約章熄燈</text>
        `;
      }
    });

    // 水平格線（0, 25, 50, 75, 100）
    let gridLines = "";
    [0, 25, 50, 75, 100].forEach((val) => {
      const y = yAt(val);
      gridLines += `
        <line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="#e6eef6" stroke-width="1" />
        <text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#6b849e">${val}</text>
      `;
    });

    // 雲量背景柱
    const barW = Math.max(8, Math.min(20, stepW * 0.45));
    let cloudBars = "";
    points.forEach((p, i) => {
      const cc = Number(p.cloud_cover ?? 0);
      const bh = (cc / 100) * ch;
      const x = xAt(i) - barW / 2;
      const y = pad.top + ch - bh;
      cloudBars += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="rgba(148,163,184,0.32)" />`;
    });

    // 散射指數線 & 觀星評分線
    const scatPts = points.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.scattering_index).toFixed(1)}`).join(" ");
    const starPts = points.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.stargazing_score).toFixed(1)}`).join(" ");

    let dots = "";
    let xLabels = "";
    points.forEach((p, i) => {
      const x = xAt(i);
      dots += `<circle cx="${x.toFixed(1)}" cy="${yAt(p.scattering_index).toFixed(1)}" r="3.2" fill="#7c3aed" stroke="#ffffff" stroke-width="1.2" />`;
      dots += `<circle cx="${x.toFixed(1)}" cy="${yAt(p.stargazing_score).toFixed(1)}" r="3.2" fill="#059669" stroke="#ffffff" stroke-width="1.2" />`;
      if (i % 3 === 0 || i === points.length - 1) {
        xLabels += `<text x="${x.toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="10.5" fill="${p.is_night ? "#3730a3" : "#6b849e"}" font-weight="${p.is_night ? "700" : "400"}">${escapeHtml(p.hour_label)}</text>`;
      }
    });

    // 互動感應條
    let hitRects = "";
    points.forEach((p, i) => {
      const bx = Math.max(pad.left, xAt(i) - stepW / 2);
      const bw = Math.min(pad.left + cw, xAt(i) + stepW / 2) - bx;
      hitRects += `<rect class="lp-hit" data-idx="${i}" x="${bx.toFixed(1)}" y="${pad.top}" width="${bw.toFixed(1)}" height="${ch}" fill="transparent" style="cursor:crosshair" />`;
    });

    host.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="未來 24 小時小西灣光害散射指數與觀星評分">
        ${nightBands}
        ${gridLines}
        ${cloudBars}
        ${charterLine}
        <polyline fill="none" stroke="#7c3aed" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round" points="${scatPts}" />
        <polyline fill="none" stroke="#059669" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" points="${starPts}" />
        ${dots}
        <line id="lp-hover-line" x1="0" y1="${pad.top}" x2="0" y2="${pad.top + ch}" stroke="#4f46e5" stroke-width="1.2" stroke-dasharray="3 3" visibility="hidden" />
        ${xLabels}
        ${hitRects}
      </svg>
    `;

    const hoverLine = host.querySelector("#lp-hover-line");
    host.querySelectorAll(".lp-hit").forEach((rect) => {
      rect.addEventListener("mouseenter", () => {
        const idx = Number(rect.dataset.idx);
        const p = points[idx];
        if (!p) return;
        const cx = xAt(idx);
        if (hoverLine) {
          hoverLine.setAttribute("x1", cx.toFixed(1));
          hoverLine.setAttribute("x2", cx.toFixed(1));
          hoverLine.setAttribute("visibility", "visible");
        }
        const tag = p.is_post_charter
          ? "深夜（約章熄燈後）"
          : p.is_night
          ? "夜間時段"
          : "日間參考";
        tooltip.innerHTML = `
          <strong>${escapeHtml(p.day_hour_label)} HKT · ${tag}</strong>
          <div>光害散射指數：<b>${p.scattering_index}</b> / 100</div>
          <div>觀星清澈評分：<b>${p.stargazing_score}</b> / 100</div>
          <div>雲量 ${p.cloud_cover ?? "--"}% · 濕度 ${p.humidity ?? "--"}%</div>
          <div>PM2.5 ${fmtNum(p.pm2_5, 1)} μg/m³ · AOD ${fmtNum(p.aod, 2)}</div>
          <div>推算天頂光度：~${fmtNum(p.estimated_nsb_mag, 2)} mag/arcsec²</div>
        `;
        tooltip.classList.remove("hidden");
        const pctX = (cx / W) * 100;
        tooltip.style.top = "30px";
        if (pctX > 62) {
          tooltip.style.left = "auto";
          tooltip.style.right = `${Math.max(8, 100 - pctX + 2)}%`;
        } else {
          tooltip.style.right = "auto";
          tooltip.style.left = `${Math.max(2, pctX + 2)}%`;
        }
      });
    });

    host.addEventListener("mouseleave", () => {
      tooltip.classList.add("hidden");
      if (hoverLine) hoverLine.setAttribute("visibility", "hidden");
    });
  }

  function lampCellColor(count, maxCell) {
    if (!count || count <= 0) return "transparent";
    // 對數色階凸顯高密度市區與郊區對比
    const norm = Math.log1p(count) / Math.log1p(Math.max(10, maxCell));
    if (norm < 0.22) return "rgba(99, 102, 241, 0.38)";
    if (norm < 0.42) return "rgba(139, 92, 246, 0.62)";
    if (norm < 0.62) return "rgba(217, 119, 6, 0.78)";
    if (norm < 0.80) return "rgba(245, 158, 11, 0.90)";
    return "rgba(254, 240, 138, 0.98)";
  }

  function renderLamppostHeatmap(inv) {
    const host = $("lp-heatmap-svg");
    const tooltip = $("lp-heatmap-tooltip");
    if (!host || !tooltip) return;
    tooltip.classList.add("hidden");

    const grid = inv && inv.grid;
    if (!grid || !Array.isArray(grid.cells) || !grid.cells.length) {
      host.innerHTML = `<p class="card-sub" style="padding:20px;color:#cbd5e1">尚未載入路政署街燈網格資料</p>`;
      return;
    }

    const cols = grid.cols;
    const rows = grid.rows;
    const cellSize = 10;
    const W = cols * cellSize;
    const H = rows * cellSize;

    let rects = "";
    grid.cells.forEach(([c, r, v]) => {
      const fill = lampCellColor(v, grid.max_cell);
      rects += `<rect class="lp-cell" data-c="${c}" data-r="${r}" data-v="${v}" x="${c * cellSize}" y="${r * cellSize}" width="${cellSize - 0.6}" height="${cellSize - 0.6}" rx="1.6" fill="${fill}" />`;
    });

    // 標示參考地標文字（依經緯度轉換，加外框描邊確保亮色區域清晰可讀）
    const toXY = (lat, lon) => [
      ((lon - grid.lon_min) / (grid.lon_max - grid.lon_min)) * W,
      ((grid.lat_max - lat) / (grid.lat_max - grid.lat_min)) * H,
    ];

    const landmarks = [
      { name: "油尖旺", lat: 22.315, lon: 114.170 },
      { name: "沙田", lat: 22.385, lon: 114.195 },
      { name: "元朗", lat: 22.445, lon: 114.030 },
      { name: "屯門", lat: 22.392, lon: 113.972 },
      { name: "西貢", lat: 22.382, lon: 114.275 },
      { name: "大嶼山", lat: 22.265, lon: 113.945 },
    ];

    let labelsSvg = "";
    landmarks.forEach((lm) => {
      const [lx, ly] = toXY(lm.lat, lm.lon);
      labelsSvg += `<text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="middle" font-size="10" font-weight="700" fill="#f8fafc" stroke="#0b1326" stroke-width="3.2" stroke-linejoin="round" paint-order="stroke" pointer-events="none">${lm.name}</text>`;
    });

    const sx = (grid.station_col / cols) * W;
    const sy = (grid.station_row / rows) * H;

    host.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="全港路政署公共街燈密度空間熱力圖">
        <defs>
          <radialGradient id="ssw-glow">
            <stop offset="0%" stop-color="#38bdf8" stop-opacity="0.95" />
            <stop offset="60%" stop-color="#38bdf8" stop-opacity="0.28" />
            <stop offset="100%" stop-color="#38bdf8" stop-opacity="0" />
          </radialGradient>
        </defs>
        <rect x="0" y="0" width="${W}" height="${H}" fill="#0b1326" />
        ${rects}
        ${labelsSvg}
        <circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="15" fill="url(#ssw-glow)" pointer-events="none" />
        <circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="4.2" fill="#38bdf8" stroke="#ffffff" stroke-width="1.6" pointer-events="none" />
        <rect x="${(sx - 68).toFixed(1)}" y="${(sy + 8).toFixed(1)}" width="114" height="18" rx="9" fill="rgba(15,23,42,0.92)" stroke="rgba(56,189,248,0.75)" stroke-width="1" pointer-events="none" />
        <text x="${(sx - 11).toFixed(1)}" y="${(sy + 20).toFixed(1)}" text-anchor="middle" font-size="9.5" font-weight="700" fill="#7dd3fc" pointer-events="none">★ 本校・小西灣</text>
        <g transform="translate(${W - 154}, ${H - 26})" pointer-events="none">
          <rect x="0" y="0" width="144" height="18" rx="9" fill="rgba(11,19,38,0.92)" stroke="rgba(148,163,184,0.28)" stroke-width="0.9" />
          <text x="9" y="12" font-size="8.5" fill="#cbd5e1">密度：低</text>
          <rect x="47" y="5" width="12" height="8" rx="2" fill="rgba(99,102,241,0.55)" />
          <rect x="62" y="5" width="12" height="8" rx="2" fill="rgba(139,92,246,0.75)" />
          <rect x="77" y="5" width="12" height="8" rx="2" fill="rgba(217,119,6,0.85)" />
          <rect x="92" y="5" width="12" height="8" rx="2" fill="rgba(245,158,11,0.95)" />
          <rect x="107" y="5" width="12" height="8" rx="2" fill="rgba(254,240,138,1)" />
          <text x="124" y="12" font-size="8.5" fill="#fef08a">高</text>
        </g>
      </svg>
    `;

    host.querySelectorAll(".lp-cell").forEach((el) => {
      el.addEventListener("mouseenter", () => {
        const c = Number(el.dataset.c);
        const r = Number(el.dataset.r);
        const v = Number(el.dataset.v);
        const lat = grid.lat_max - ((r + 0.5) / rows) * (grid.lat_max - grid.lat_min);
        const lon = grid.lon_min + ((c + 0.5) / cols) * (grid.lon_max - grid.lon_min);
        tooltip.innerHTML = `
          <strong>約 1 km² 網格公共街燈</strong>
          <div>街燈數量：<b>${v.toLocaleString("en-US")}</b> 支</div>
          <div>網格中心：${lat.toFixed(3)}°N, ${lon.toFixed(3)}°E</div>
        `;
        tooltip.classList.remove("hidden");
        const pctX = ((c + 0.5) / cols) * 100;
        tooltip.style.top = "10px";
        if (pctX > 55) {
          tooltip.style.left = "10px";
          tooltip.style.right = "auto";
        } else {
          tooltip.style.right = "10px";
          tooltip.style.left = "auto";
        }
      });
    });

    host.addEventListener("mouseleave", () => {
      tooltip.classList.add("hidden");
    });
  }

  function renderLightPollution(data) {
    const lp = data && data.light_pollution;
    const navBadge = $("nav-lp-badge");
    if (!lp) {
      if (navBadge) navBadge.classList.add("hidden");
      return;
    }

    const cur = data.current || {};
    const assess = lp.current_assessment || {};
    const bd = assess.breakdown || {};
    const astro = lp.astronomy || {};
    const moon = astro.moon_phase || {};
    const vis = lp.visibility || {};
    const aq = lp.air_quality || {};
    const inv = lp.lamppost_inventory;
    const slp = lp.smart_lamppost_inventory;

    // 導覽分頁小徽章
    if (navBadge && assess.scattering_index !== undefined) {
      navBadge.textContent = `散射 ${assess.scattering_index}`;
      navBadge.classList.remove("hidden");
    }

    // 1. 左上夜空主卡
    $("lp-sky-phase").textContent = `夜空光學環境 · ${astro.sky_phase || "小西灣"}`;
    $("lp-scattering-index").textContent = assess.scattering_index ?? "--";
    $("lp-scattering-summary").textContent = `光害散射放大指數：${assess.scattering_label || "--"}（數值越低代表夜空越清澈）`;
    $("lp-stargazing-score").textContent = `${assess.stargazing_score ?? "--"} / 100`;
    $("lp-est-nsb").textContent = `~${fmtNum(assess.estimated_nsb_mag, 2)} mag/arcsec²`;
    $("lp-moon-phase").textContent = `${moon.icon || "🌙"} ${moon.label || "--"} (${fmtNum(moon.illumination_pct, 0)}%)`;

    const heroBortle = $("lp-hero-bortle");
    const heroCtx = $("lp-hero-context");
    if (heroBortle) heroBortle.textContent = assess.bortle_reference || "小西灣夜空光學模型";
    if (heroCtx) {
      const nb1k = inv && inv.siusaiwan_nearby ? inv.siusaiwan_nearby.within_1km : null;
      const bw = lp.best_window_tonight;
      const parts = [];
      if (nb1k != null) parts.push(`本校 1 km 內公共街燈 ${nb1k.toLocaleString("en-US")} 支`);
      if (bw) parts.push(`今夜最佳觀星時段 ${bw.label}（評分 ${bw.stargazing_score}/100）`);
      heroCtx.textContent = parts.length ? parts.join(" · ") : "整合本校氣象站實測與香港政府開放數據";
    }

    $("lp-swh-vis").textContent = vis.sai_wan_ho_km != null ? `${fmtNum(vis.sai_wan_ho_km, 0)} km` : "-- km";
    $("lp-vis-time").textContent = vis.updated_at ? `西灣河站 ${fmtTimeShort(vis.updated_at)}` : "天文台 10 分鐘實測";

    $("lp-eastern-aqhi").textContent =
      aq.eastern_aqhi != null ? `AQHI ${aq.eastern_aqhi}（${aq.eastern_risk_zh || "--"}）` : "--";
    $("lp-pm25-sub").textContent = `PM2.5 ${fmtNum(aq.siusaiwan_pm2_5, 1)} μg/m³`;

    $("lp-local-hum").textContent = `${cur.humidity_out ?? "--"}%`;
    $("lp-local-dew").textContent = `露點差 ${fmtNum(cur.dew_point_spread, 1)}°C · ${cur.moisture_label || "--"}`;

    const cloudPct = bd.cloud_reflection ? bd.cloud_reflection.value_pct : null;
    $("lp-cloud-aod").textContent = cloudPct != null ? `${fmtNum(cloudPct, 0)}%` : "--%";
    $("lp-aod-sub").textContent = `氣溶膠 AOD ${fmtNum(aq.siusaiwan_aod, 2)}`;

    // 2. 右上散射因子拆解與天文時間表
    const starBadge = $("lp-stargazing-badge");
    if (starBadge) {
      const sl = assess.stargazing_level || "moderate";
      starBadge.className = `risk-badge ${sl === "good" ? "low" : sl === "poor" ? "high" : "medium"}`;
      starBadge.textContent = assess.stargazing_label || "--";
    }

    const factors = [
      {
        name: "雲層反射放大（市區人造光雲底回散）",
        score: bd.cloud_reflection ? bd.cloud_reflection.score : 0,
        max: 40,
        detail: cloudPct != null ? `雲量 ${fmtNum(cloudPct, 0)}%` : "--",
        color: "linear-gradient(90deg, #6366f1, #8b5cf6)",
      },
      {
        name: "本校相對濕度與米氏散射（LHYMSS 實測）",
        score: bd.humidity_mie ? bd.humidity_mie.score : 0,
        max: 25,
        detail: `濕度 ${cur.humidity_out ?? "--"}%`,
        color: "linear-gradient(90deg, #0ea5e9, #3b82f6)",
      },
      {
        name: "大氣懸浮粒子與能見度（HKO + EPD + AOD）",
        score: bd.aerosol_visibility ? bd.aerosol_visibility.score : 0,
        max: 25,
        detail: `能見度 ${fmtNum(vis.sai_wan_ho_km, 0)} km · AOD ${fmtNum(aq.siusaiwan_aod, 2)}`,
        color: "linear-gradient(90deg, #f59e0b, #ea580c)",
      },
      {
        name: "降雨與霧氣遮蔽干擾",
        score: bd.rain_fog ? bd.rain_fog.score : 0,
        max: 10,
        detail: cur.rain_past_1h > 0 ? `近 1h 雨量 ${fmtNum(cur.rain_past_1h, 1)} mm` : "無明顯降雨",
        color: "linear-gradient(90deg, #14b8a6, #059669)",
      },
    ];

    $("lp-factor-list").innerHTML = factors
      .map((f) => {
        const pct = Math.max(3, Math.min(100, (Number(f.score || 0) / f.max) * 100));
        return `
          <div class="lp-factor-row">
            <div class="lp-factor-head">
              <span>${escapeHtml(f.name)}</span>
              <strong class="tabular">${fmtNum(f.score, 1)} / ${f.max}（${escapeHtml(f.detail)}）</strong>
            </div>
            <div class="lp-factor-track">
              <div class="lp-factor-fill" style="width:${pct.toFixed(1)}%;background:${f.color}"></div>
            </div>
          </div>
        `;
      })
      .join("");

    $("lp-sunset").textContent = astro.sunset || "--:--";
    $("lp-twilight-end").textContent = astro.astro_twilight_end || "--:--";
    $("lp-moon-times").textContent = `${astro.moonrise || "—"} / ${astro.moonset || "—"}`;
    $("lp-sunrise").textContent = astro.tomorrow_sunrise || astro.sunrise || "--:--";

    $("lp-insights-list").innerHTML = (lp.insights || [])
      .map((t) => `<li>${escapeHtml(t)}</li>`)
      .join("");

    // 3. 未來 24 小時走勢圖與逐小時預覽條
    const bestPill = $("lp-best-window-pill");
    const bw = lp.best_window_tonight;
    if (bestPill) {
      if (bw) {
        bestPill.textContent = `今夜最佳時段：${bw.label}（觀星 ${bw.stargazing_score}/100）`;
        bestPill.classList.remove("hidden");
      } else {
        bestPill.classList.add("hidden");
      }
    }
    $("lp-bortle-tag").textContent = assess.bortle_reference || "--";
    renderLightTimelineChart(lp);

    const nightStrip = $("lp-night-strip");
    const timeline = lp.timeline_24h || [];
    const bestTime = bw ? bw.time : null;
    nightStrip.innerHTML = timeline
      .map((p) => {
        const isBest = p.time === bestTime;
        const icon = p.is_night ? (p.cloud_cover > 65 ? "☁️" : "🌌") : "☀️";
        return `
          <div class="hour-pill ${p.is_night ? "is-night-slot" : ""} ${isBest ? "is-best-slot" : ""}">
            <span class="hp-time tabular">${escapeHtml(p.hour_label)}</span>
            <span class="hp-icon" aria-hidden="true">${icon}</span>
            <span class="hp-temp tabular" title="光害散射指數">${p.scattering_index}</span>
            <span class="hp-adj tabular">${isBest ? "最佳" : `觀星 ${p.stargazing_score}`}</span>
            <span class="hp-rain tabular">雲 ${p.cloud_cover ?? "--"}%</span>
          </div>
        `;
      })
      .join("");

    // 4. 路政署街燈熱力圖 + 小西灣半徑統計 + 18 區排行
    if (inv) {
      $("lp-total-lamps-tag").textContent = `全港 ${(inv.total_lampposts || 0).toLocaleString("en-US")} 支街燈`;
      renderLamppostHeatmap(inv);

      const nb = inv.siusaiwan_nearby || {};
      const topStreets = (nb.top_streets_1km || [])
        .slice(0, 3)
        .map((s) => `${s.street}（${s.count}）`)
        .join("、");

      $("lp-nearby-grid").innerHTML = `
        <div class="lp-nearby-tile">
          <span class="lnt-label">本校半徑 500m 內</span>
          <strong class="lnt-val tabular">${(nb.within_500m || 0).toLocaleString("en-US")} 支</strong>
          <span class="lnt-sub tabular">密度 ${fmtNum(nb.density_500m_per_km2, 0)} 支/km²</span>
        </div>
        <div class="lp-nearby-tile">
          <span class="lnt-label">本校半徑 1 km 內</span>
          <strong class="lnt-val tabular">${(nb.within_1km || 0).toLocaleString("en-US")} 支</strong>
          <span class="lnt-sub tabular">密度 ${fmtNum(nb.density_1km_per_km2, 0)} 支/km²</span>
        </div>
        <div class="lp-nearby-tile">
          <span class="lnt-label">本校半徑 2 km 內</span>
          <strong class="lnt-val tabular">${(nb.within_2km || 0).toLocaleString("en-US")} 支</strong>
          <span class="lnt-sub tabular">密度 ${fmtNum(nb.density_2km_per_km2, 0)} 支/km²</span>
        </div>
      `;

      const smartNote = slp
        ? `另據數字政策辦公室開放數據，全港共有 ${slp.total_smart_lampposts} 支多功能智慧燈柱（其中 ${slp.with_meteo_sensors} 支配備氣象感應器），最近本校位於 ${slp.nearest_location || "港島東"}（距約 ${fmtNum(slp.nearest_to_siusaiwan_km, 1)} km）。`
        : "";
      $("lp-smart-lamppost-note").textContent =
        (topStreets ? `本校 1 公里內路燈最多路段：${topStreets}。` : "") + smartNote;

      // 18 區排行
      const districts = inv.districts || [];
      const maxDensity = Math.max(...districts.map((d) => d.density_per_km2 || 0), 1);
      const eastIdx = districts.findIndex((d) => d.district === "東區");
      $("lp-eastern-rank-tag").textContent = eastIdx >= 0 ? `東區排第 ${eastIdx + 1} / ${districts.length}` : "全港 18 區";

      $("lp-district-list").innerHTML = districts
        .map((d, idx) => {
          const pct = Math.max(4, (d.density_per_km2 / maxDensity) * 100);
          const isEast = d.district === "東區";
          return `
            <div class="lp-dist-row ${isEast ? "is-eastern" : ""}">
              <span class="lp-dist-rank tabular">${idx + 1}</span>
              <span>${escapeHtml(d.district)}${isEast ? " ★" : ""}</span>
              <div class="lp-dist-track">
                <div class="lp-dist-fill" style="width:${pct.toFixed(1)}%"></div>
              </div>
              <span class="lp-dist-density tabular">${fmtNum(d.density_per_km2, 0)} /km²</span>
              <span class="lp-dist-count tabular">${d.count.toLocaleString("en-US")} 支</span>
            </div>
          `;
        })
        .join("");
    }

    // 5. HKO 10 分鐘平均能見度
    $("lp-vis-updated-tag").textContent = vis.updated_at ? `更新：${fmtTimeShort(vis.updated_at)}` : "--";
    const visStations = vis.stations || [];
    const maxVis = Math.max(...visStations.map((s) => s.visibility_km || 0), 25);
    $("lp-vis-bars").innerHTML = visStations.length
      ? visStations
          .map((s) => {
            const pct = Math.max(6, Math.min(100, ((s.visibility_km || 0) / maxVis) * 100));
            return `
              <div class="reg-row ${s.is_nearest ? "is-local" : ""}">
                <span>${escapeHtml(s.station)}${s.is_nearest ? "（最近）" : ""}</span>
                <div class="reg-track"><div class="reg-fill" style="width:${pct.toFixed(1)}%"></div></div>
                <span class="tabular">${fmtNum(s.visibility_km, 0)} km</span>
                <span class="reg-diff">${s.visibility_km >= 15 ? "清澈" : s.visibility_km >= 10 ? "一般" : "偏低"}</span>
              </div>
            `;
          })
          .join("")
      : `<p class="card-sub">暫無天文台能見度數據</p>`;

    // 6. 環保署 18 區 AQHI
    $("lp-aqhi-updated-tag").textContent = aq.aqhi_updated_at ? `更新：${fmtTimeShort(aq.aqhi_updated_at)}` : "--";
    const aqhiStations = aq.stations || [];
    $("lp-aqhi-grid").innerHTML = aqhiStations.length
      ? aqhiStations
          .map((s) => {
            const riskCls =
              s.aqhi >= 7 ? "high" : s.aqhi >= 4 ? "moderate" : "low";
            const typeLabel = s.station_type === "roadside" ? "路邊監測站" : "一般監測站";
            return `
              <div class="aqhi-tile ${s.is_local ? "is-local" : ""}">
                <div>
                  <span class="aqhi-name">${escapeHtml(s.station_zh)}${s.is_local ? " ★" : ""}</span>
                  <span class="aqhi-type">${typeLabel}</span>
                </div>
                <span class="aqhi-pill ${riskCls} tabular">${escapeHtml(s.aqhi_text)} · ${escapeHtml(s.health_risk_zh)}</span>
              </div>
            `;
          })
          .join("")
      : `<p class="card-sub">暫無環保署 AQHI 數據</p>`;

    // 7. 持續大數據預估與因果回測驗證區（EPD 24h PM2.5 + 天文台夜景光度 + 草溫/漫射）
    renderOpticalBacktestSection(lp.backtest_verification);
  }

  function renderOpticalBacktestSection(bv) {
    if (!bv) return;
    const pm = bv.pm25_verification || {};
    const cams = bv.sky_cameras || {};
    const prox = bv.optical_proxies || {};
    const readiness = bv.readiness || [];

    // A. PM2.5 因果回測 KPI 與互動對照圖
    const impPill = $("lp-pm25-improve-pill");
    if (impPill) {
      if (pm.improvement_pct != null) {
        const sign = pm.improvement_pct >= 0 ? "+" : "";
        impPill.textContent = `因果校正改善 ${sign}${pm.improvement_pct}%`;
      } else {
        impPill.textContent = `已對齊 ${pm.paired_hours || 0} 小時`;
      }
    }

    const kpiRow = $("lp-pm25-kpi-row");
    if (kpiRow) {
      kpiRow.innerHTML = `
        <div class="pm25-kpi">
          <span>東區最新實測 PM2.5</span>
          <strong class="tabular">${fmtNum(pm.latest_epd_pm2_5, 1)} μg/m³</strong>
        </div>
        <div class="pm25-kpi">
          <span>原始模型 MAE</span>
          <strong class="tabular">${pm.raw_mae_ugm3 != null ? `${fmtNum(pm.raw_mae_ugm3, 1)} μg/m³` : "--"}</strong>
        </div>
        <div class="pm25-kpi">
          <span>因果校正後 MAE</span>
          <strong class="tabular" style="color:var(--emerald)">${pm.calibrated_mae_ugm3 != null ? `${fmtNum(pm.calibrated_mae_ugm3, 1)} μg/m³` : "--"}</strong>
        </div>
      `;
    }

    const host = $("lp-pm25-chart-svg");
    const tooltip = $("lp-pm25-tooltip");
    const series = pm.series_24h || [];
    if (host && tooltip) {
      tooltip.classList.add("hidden");
      if (!series.length) {
        host.innerHTML = `<p class="card-sub" style="padding:16px 0">正在累積環保署東區實測與模型對照樣本…</p>`;
      } else {
        const W = 540;
        const H = 205;
        const pad = { top: 18, right: 16, bottom: 30, left: 38 };
        const cw = W - pad.left - pad.right;
        const ch = H - pad.top - pad.bottom;

        const allVals = series.flatMap((s) => [s.epd_pm2_5, s.model_pm2_5, s.calibrated_pm2_5]).filter((v) => v != null);
        const yMax = Math.max(25, Math.ceil((Math.max(...allVals, 20) + 4) / 10) * 10);
        const xAt = (i) => pad.left + (series.length === 1 ? cw / 2 : (i / (series.length - 1)) * cw);
        const yAt = (v) => pad.top + (1 - Math.max(0, Math.min(yMax, Number(v || 0))) / yMax) * ch;
        const stepW = series.length > 1 ? cw / (series.length - 1) : cw;

        let grid = "";
        for (let k = 0; k <= 4; k++) {
          const val = (yMax * k) / 4;
          const y = yAt(val);
          grid += `
            <line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="#e6eef6" stroke-width="1" />
            <text x="${pad.left - 6}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" font-size="9.5" fill="#6b849e">${Math.round(val)}</text>
          `;
        }

        const epdPts = series.map((s, i) => `${xAt(i).toFixed(1)},${yAt(s.epd_pm2_5).toFixed(1)}`).join(" ");
        const modPts = series.map((s, i) => `${xAt(i).toFixed(1)},${yAt(s.model_pm2_5).toFixed(1)}`).join(" ");
        const calPts = series.map((s, i) => `${xAt(i).toFixed(1)},${yAt(s.calibrated_pm2_5).toFixed(1)}`).join(" ");

        let xLabels = "";
        let hitRects = "";
        series.forEach((s, i) => {
          const x = xAt(i);
          if (i % 4 === 0 || i === series.length - 1) {
            xLabels += `<text x="${x.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="9.5" fill="#6b849e">${escapeHtml(s.hour_label)}</text>`;
          }
          const bx = Math.max(pad.left, x - stepW / 2);
          const bw = Math.min(pad.left + cw, x + stepW / 2) - bx;
          hitRects += `<rect class="pm25-hit" data-idx="${i}" x="${bx.toFixed(1)}" y="${pad.top}" width="${bw.toFixed(1)}" height="${ch}" fill="transparent" style="cursor:crosshair" />`;
        });

        host.innerHTML = `
          <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="環保署東區實測與模型 PM2.5 對照曲線">
            ${grid}
            <polyline fill="none" stroke="#94a3b8" stroke-width="1.8" stroke-dasharray="4 3" points="${modPts}" />
            <polyline fill="none" stroke="#059669" stroke-width="2" points="${calPts}" />
            <polyline fill="none" stroke="#0268b3" stroke-width="2.4" points="${epdPts}" />
            <line id="pm25-hover-line" x1="0" y1="${pad.top}" x2="0" y2="${pad.top + ch}" stroke="#0268b3" stroke-width="1.1" stroke-dasharray="3 3" visibility="hidden" />
            ${xLabels}
            ${hitRects}
          </svg>
        `;

        const hLine = host.querySelector("#pm25-hover-line");
        host.querySelectorAll(".pm25-hit").forEach((rect) => {
          rect.addEventListener("mouseenter", () => {
            const idx = Number(rect.dataset.idx);
            const s = series[idx];
            if (!s) return;
            const cx = xAt(idx);
            if (hLine) {
              hLine.setAttribute("x1", cx.toFixed(1));
              hLine.setAttribute("x2", cx.toFixed(1));
              hLine.setAttribute("visibility", "visible");
            }
            tooltip.innerHTML = `
              <strong>${escapeHtml(s.day_hour_label)} HKT</strong>
              <div>環保署東區實測：<b>${fmtNum(s.epd_pm2_5, 1)}</b> μg/m³</div>
              <div>Open-Meteo 原始：${fmtNum(s.model_pm2_5, 1)} μg/m³</div>
              <div>因果去偏校正：<b>${fmtNum(s.calibrated_pm2_5, 1)}</b> μg/m³</div>
              <div>本校實測濕度：${s.actual_hum ?? "--"}%</div>
            `;
            tooltip.classList.remove("hidden");
            const pctX = (cx / W) * 100;
            tooltip.style.top = "10px";
            if (pctX > 55) {
              tooltip.style.left = "8px";
              tooltip.style.right = "auto";
            } else {
              tooltip.style.right = "8px";
              tooltip.style.left = "auto";
            }
          });
        });
        host.addEventListener("mouseleave", () => {
          tooltip.classList.add("hidden");
          if (hLine) hLine.setAttribute("visibility", "hidden");
        });
      }
    }

    const fn = $("lp-pm25-footnote");
    if (fn) {
      const biasTxt =
        pm.mean_model_bias_ugm3 != null
          ? `Open-Meteo 平均偏差 ${pm.mean_model_bias_ugm3 >= 0 ? "+" : ""}${pm.mean_model_bias_ugm3} μg/m³；`
          : "";
      fn.textContent = `${biasTxt}東區最新同步錄得 PM10 ${fmtNum(pm.latest_epd_pm10, 1)}、NO₂ ${fmtNum(pm.latest_epd_no2, 1)}、O₃ ${fmtNum(pm.latest_epd_o3, 1)} μg/m³（嚴格僅用過去窗口校準，零未來洩漏）。`;
    }

    // B. 天文台 4 站天空攝影光度（只存數值、不存圖片）
    const camTag = $("lp-cam-count-tag");
    if (camTag) {
      camTag.textContent = `已存 ${cams.total_frames || 0} 幀（夜景 ${cams.night_frames || 0}）`;
    }

    const camGrid = $("lp-cam-grid");
    if (camGrid) {
      const list = cams.cameras || [];
      camGrid.innerHTML = list.length
        ? list
            .map(
              (c) => `
              <div class="cam-tile ${c.is_night ? "is-night-cam" : ""}">
                <div class="cam-head">
                  <span class="cam-name">${escapeHtml(c.camera_zh)}（${escapeHtml(c.camera_code)}）</span>
                  <span class="cam-mode ${c.is_night ? "night" : ""}">${c.is_night ? "夜景" : "日間"}</span>
                </div>
                <div class="cam-metrics tabular">
                  <span>天空亮度 <strong>${fmtNum(c.sky_luma_median, 1)}</strong> /255</span>
                  <span>R/B <strong>${fmtNum(c.rb_ratio, 2)}</strong></span>
                </div>
                <span class="cam-time tabular">更新 ${fmtTimeShort(c.recorded_at)} · 紋理 σ=${fmtNum(c.sky_std, 1)}</span>
              </div>
            `
            )
            .join("")
        : `<p class="card-sub">等待首次天文台天氣照片天空光度擷取…</p>`;
    }

    // C. 草溫輻射冷卻雲量代理 & 太陽漫射比例
    const proxyRow = $("lp-optical-proxy-row");
    if (proxyRow) {
      const coolVal =
        prox.radiative_cooling_delta_c != null
          ? `ΔT = ${fmtNum(prox.radiative_cooling_delta_c, 1)}°C（草溫 ${fmtNum(prox.grass_temp_c, 1)}°C）`
          : "夜間 17:00–08:00 啟用";
      const diffVal =
        prox.diffuse_fraction_pct != null
          ? `漫射比例 ${prox.diffuse_fraction_pct}%`
          : "日間自動量度";
      proxyRow.innerHTML = `
        <div class="proxy-tile">
          <span class="pt-lbl">夜間草溫雲量代理（京士柏 T氣 − T草）</span>
          <strong class="tabular">${escapeHtml(coolVal)}</strong>
          <span class="pt-desc">${escapeHtml(prox.radiative_cooling_label || "")}</span>
        </div>
        <div class="proxy-tile">
          <span class="pt-lbl">大氣太陽漫射比例（京士柏 漫射÷總輻射）</span>
          <strong class="tabular">${escapeHtml(diffVal)}</strong>
          <span class="pt-desc">${escapeHtml(prox.diffuse_label || "")}</span>
        </div>
      `;
    }

    // D. 23:00 約章效應與 4 項回測庫累積條
    const chTag = $("lp-charter-effect-tag");
    const ch = cams.charter_23_effect || {};
    if (chTag) {
      chTag.textContent = ch.evaluated
        ? `23:00 約章後實測亮度變化：${ch.drop_pct >= 0 ? "-" : "+"}${Math.abs(ch.drop_pct)}%（${ch.pre_23_luma} → ${ch.post_23_luma}）`
        : "23:00 約章跌幅：今晚入夜起自動統計";
    }

    const rList = $("lp-readiness-list");
    if (rList) {
      rList.innerHTML = readiness
        .map((r) => {
          const pct = Math.max(4, Math.min(100, (Number(r.samples || 0) / Math.max(1, r.target)) * 100));
          return `
            <div class="readiness-item">
              <div class="ri-top">
                <span>${escapeHtml(r.label)}</span>
                <strong class="tabular">${r.samples} / ${r.target} ${escapeHtml(r.unit)}（${escapeHtml(r.status)}）</strong>
              </div>
              <div class="ri-track"><div class="ri-fill" style="width:${pct.toFixed(1)}%"></div></div>
            </div>
          `;
        })
        .join("");
    }
  }

  function setActivePageTab(tabKey, { updateHash = true } = {}) {
    const normalized = tabKey === "light-pollution" || tabKey === "night-sky" ? "light-pollution" : "weather";
    activePageTab = normalized;

    document.querySelectorAll(".page-tab-btn").forEach((btn) => {
      const isMatch = btn.dataset.pageTab === normalized;
      btn.classList.toggle("active", isMatch);
      btn.setAttribute("aria-selected", isMatch ? "true" : "false");
    });

    const weatherPanel = $("panel-weather");
    const lpPanel = $("panel-light-pollution");
    if (weatherPanel) weatherPanel.classList.toggle("hidden", normalized !== "weather");
    if (lpPanel) lpPanel.classList.toggle("hidden", normalized !== "light-pollution");

    if (updateHash && window.history && window.history.replaceState) {
      const targetHash = normalized === "light-pollution" ? "#night-sky" : "#weather";
      if (window.location.hash !== targetHash) {
        window.history.replaceState(null, "", targetHash);
      }
    }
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
    renderLightPollution(data);
    $("footer-meta").textContent = `引擎計算時間：${fmtTimeShort(data.generated_at)} HKT · 以上微氣候與夜空光學評估僅供學習與生活參考，惡劣天氣請以香港天文台公佈為準。`;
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

  // 綁定頂部主分頁切換（天氣實況與預報 / 夜空與光害環境）
  document.querySelectorAll(".page-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      setActivePageTab(btn.dataset.pageTab);
    });
  });

  if (window.location.hash === "#night-sky" || window.location.hash === "#light-pollution") {
    setActivePageTab("light-pollution", { updateHash: false });
  }

  // 綁定圖表分頁、ECMWF 參考線切換、自動更新開關與手動立即更新按鈕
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
