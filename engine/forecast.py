#!/usr/bin/env python3
"""小西灣輕量版混合天氣預估引擎（Siu Sai Wan Hybrid Forecast Engine）

設計理念（零外部依賴，純 Python 標準庫）：
1. 讀取 data/weather.db 內的小西灣實測、香港天文台與 Open-Meteo 數據。
2. 模組 A：Zambretti 氣壓趨勢演算法（未來 1–6 小時短臨預報）。
3. 模組 B：露點起霧、太陽輻射驟降偵測、綜合降雨風險與白話出行建議。
4. 模組 C：小西灣微氣候動態修正（24 小時日變化偏差 + 短期實測殘差指數衰減銜接）。
5. 模組 D：嚴格因果滾動回測（Walk-Forward Backtest），只用過去資料預測未來並計算誤差。
6. 輸出單一乾淨檔案 data/dashboard_data.json，供靜態網站直接讀取顯示。

用法：
  python3 -m engine.forecast
  python3 -m engine.forecast --db data/weather.db --out data/dashboard_data.json
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .light_pollution import build_light_pollution_panel

HKT = timezone(timedelta(hours=8))

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "weather.db"
DEFAULT_OUT_PATH = Path(__file__).resolve().parent.parent / "data" / "dashboard_data.json"

# WMO 天氣代碼中文對照表（Open-Meteo 使用標準 WMO 代碼）
WMO_LABELS: dict[int, tuple[str, str]] = {
    0: ("天晴", "☀️"),
    1: ("大致天晴", "🌤️"),
    2: ("部分時間有陽光", "⛅"),
    3: ("大致多雲", "☁️"),
    45: ("有霧", "🌫️"),
    48: ("濃霧", "🌫️"),
    51: ("微雨", "🌦️"),
    53: ("毛毛雨", "🌦️"),
    55: ("密毛毛雨", "🌧️"),
    61: ("微雨", "🌦️"),
    63: ("驟雨", "🌧️"),
    65: ("大雨", "⛈️"),
    80: ("局部驟雨", "🌦️"),
    81: ("間中有驟雨", "🌧️"),
    82: ("狂風驟雨", "⛈️"),
    95: ("雷暴", "⛈️"),
    96: ("強雷暴", "⛈️"),
    99: ("猛烈雷暴", "⛈️"),
}

# Zambretti 26 級經典單站氣壓天氣描述（繁體中文）
ZAMBRETTI_TEXT: dict[int, str] = {
    1: "天氣穩定晴朗",
    2: "大致天晴，天色良好",
    3: "天色轉好，漸轉天晴",
    4: "大致天晴，稍後或有微變",
    5: "大致天晴，或有零星驟雨",
    6: "大致良好，稍後轉陰",
    7: "大致良好，短暫或有微雨",
    8: "良好，稍後轉為有雨",
    9: "初時有驟雨，隨後轉好",
    10: "天氣不穩，間中轉晴",
    11: "大致天晴，有陣雨機會",
    12: "天色不定，驟雨後漸晴",
    13: "初時陰雨，稍後轉好",
    14: "多雲有驟雨，間中見陽光",
    15: "天氣反覆，或有陣雨",
    16: "天色轉陰，間中有雨",
    17: "多雲有雨，偶有短暫陽光",
    18: "天氣不穩，漸轉有雨",
    19: "密雲，有幾陣驟雨",
    20: "多雲有雨，天氣不穩",
    21: "間中有雨，天色陰沉",
    22: "有驟雨，雨勢時大時小",
    23: "有頻密驟雨，天氣惡劣",
    24: "密雲大雨，風勢較大",
    25: "天氣惡劣，有狂風驟雨",
    26: "風雨交加，慎防惡劣天氣",
}

WIND_DIR_ZH: dict[str, str] = {
    "N": "北風",
    "NNE": "北偏東北風",
    "NE": "東北風",
    "ENE": "東偏東北風",
    "E": "東風",
    "ESE": "東偏東南風",
    "SE": "東南風",
    "SSE": "南偏東南風",
    "S": "南風",
    "SSW": "南偏西南風",
    "SW": "西南風",
    "WSW": "西偏西南風",
    "W": "西風",
    "WNW": "西偏西北風",
    "NW": "西北風",
    "NNW": "北偏西北風",
}


def _round_or_none(val: float | None, digits: int = 1) -> float | None:
    return round(val, digits) if val is not None else None


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def wmo_info(code: int | None) -> tuple[str, str]:
    if code is None:
        return ("未知", "🌡️")
    return WMO_LABELS.get(int(code), ("多雲", "☁️"))


def deg_to_compass(deg: float | None) -> str | None:
    if deg is None:
        return None
    dirs = [
        "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
        "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
    ]
    idx = int(((deg % 360.0) + 11.25) // 22.5) % 16
    return dirs[idx]


# =============================================================================
# 模組 A：Zambretti 氣壓趨勢短臨預報（1–6 小時）
# =============================================================================
def classify_pressure_trend(delta_3h: float | None) -> dict[str, Any]:
    """依過去 3 小時氣壓變化（hPa）判斷升降趨勢。"""
    if delta_3h is None:
        return {"code": "steady", "label": "資料不足", "arrow": "→", "delta_3h": None}
    if delta_3h >= 1.6:
        return {"code": "rising_fast", "label": "快速上升", "arrow": "↑↑", "delta_3h": round(delta_3h, 2)}
    if delta_3h >= 0.6:
        return {"code": "rising", "label": "緩慢上升", "arrow": "↗", "delta_3h": round(delta_3h, 2)}
    if delta_3h <= -1.6:
        return {"code": "falling_fast", "label": "快速下降", "arrow": "↓↓", "delta_3h": round(delta_3h, 2)}
    if delta_3h <= -0.6:
        return {"code": "falling", "label": "緩慢下降", "arrow": "↘", "delta_3h": round(delta_3h, 2)}
    return {"code": "steady", "label": "平穩", "arrow": "→", "delta_3h": round(delta_3h, 2)}


def zambretti_forecast(
    pressure_msl: float | None,
    delta_3h: float | None,
    month: int,
    wind_dir: str | None = None,
) -> dict[str, Any]:
    """經典 Zambretti 單站氣壓演算法（北半球香港適用）。

    輸入已校正海平面偏移後的氣壓（hPa）與 3 小時變化率，輸出 1–26 級指數與繁中描述。
    """
    if pressure_msl is None:
        return {"z_score": None, "summary": "氣壓資料暫缺", "trend": classify_pressure_trend(None)}

    trend = classify_pressure_trend(delta_3h)
    p = _clamp(pressure_msl, 950.0, 1050.0)
    is_summer = month in (4, 5, 6, 7, 8, 9)

    # 1. 依升降趨勢套用 Negretti & Zambra 經典線性經驗式
    #    - 下降分支原始輸出 1..9   (P 約 985–1050 hPa)
    #    - 平穩分支原始輸出 10..19 (P 約 960–1033 hPa) → 減 9 轉為 1..10
    #    - 上升分支原始輸出 20..32 (P 約 947–1030 hPa) → 減 19 轉為 1..13
    if trend["code"] in ("falling", "falling_fast"):
        z = 127.0 - 0.12 * p
        if is_summer:
            z -= 1.0  # 北半球夏季氣壓基準較低，微調
        z_index = int(round(_clamp(z, 1, 9)))
        falling_map = {1: 1, 2: 2, 3: 4, 4: 8, 5: 15, 6: 18, 7: 21, 8: 22, 9: 24}
        code = falling_map[z_index]
    elif trend["code"] in ("rising", "rising_fast"):
        z = (185.0 - 0.16 * p) - 19.0
        if not is_summer:
            z += 1.0  # 北半球冬季高壓基準較高
        z_index = int(round(_clamp(z, 1, 13)))
        rising_map = {
            1: 1, 2: 2, 3: 3, 4: 6, 5: 7, 6: 9, 7: 10,
            8: 12, 9: 13, 10: 17, 11: 20, 12: 23, 13: 25,
        }
        code = rising_map[z_index]
    else:
        z = (144.0 - 0.13 * p) - 9.0
        z_index = int(round(_clamp(z, 1, 10)))
        steady_map = {
            1: 1, 2: 2, 3: 5, 4: 11, 5: 14, 6: 16, 7: 19, 8: 22, 9: 24, 10: 26,
        }
        code = steady_map[z_index]

    # 2. 香港風向微調：偏南／偏東南海洋氣流較易帶來雲雨；偏北乾燥氣流較穩定
    if wind_dir in ("S", "SSE", "SSW", "SW"):
        code = int(_clamp(code + 1, 1, 26))
    elif wind_dir in ("N", "NNW", "NW"):
        code = int(_clamp(code - 1, 1, 26))

    return {
        "z_score": code,
        "pressure_msl_calibrated": round(pressure_msl, 1),
        "summary": ZAMBRETTI_TEXT[code],
        "trend": trend,
    }


# =============================================================================
# 模組 B：露點、太陽輻射驟降偵測、綜合降雨風險與出行建議
# =============================================================================
def detect_solar_drop(conn: sqlite3.Connection, latest_ts: str) -> dict[str, Any]:
    """日間（07:00–17:30）偵測最近 15 分鐘太陽輻射是否較前 60 分鐘大幅驟降。"""
    dt = datetime.fromisoformat(latest_ts)
    hour_float = dt.hour + dt.minute / 60.0
    if hour_float < 7.0 or hour_float > 17.5:
        return {
            "active": False,
            "is_daytime": False,
            "label": "夜間無日照偵測",
            "recent_15m_avg": 0.0,
            "past_60m_peak": 0.0,
        }

    t_15m = (dt - timedelta(minutes=15)).isoformat()
    t_60m = (dt - timedelta(minutes=60)).isoformat()
    row_15 = conn.execute(
        "SELECT AVG(solar_rad) FROM observations_1min WHERE observed_at > ? AND observed_at <= ?",
        (t_15m, latest_ts),
    ).fetchone()
    row_60 = conn.execute(
        "SELECT MAX(solar_rad) FROM observations_1min WHERE observed_at > ? AND observed_at <= ?",
        (t_60m, t_15m),
    ).fetchone()

    recent_avg = float(row_15[0]) if row_15 and row_15[0] is not None else 0.0
    prev_peak = float(row_60[0]) if row_60 and row_60[0] is not None else 0.0

    # 若過去 1 小時有明顯陽光（>= 250 W/m²）而最近 15 分鐘驟降超過 55%，視為厚雲移近
    dropped = prev_peak >= 250.0 and recent_avg <= prev_peak * 0.45
    return {
        "active": dropped,
        "is_daytime": True,
        "label": "偵測到厚雲快速移近（日照驟降）" if dropped else "日照變化正常",
        "recent_15m_avg": round(recent_avg, 1),
        "past_60m_peak": round(prev_peak, 1),
    }


def compute_rain_risk_and_advice(
    *,
    current: dict[str, Any],
    zambretti: dict[str, Any],
    solar_drop: dict[str, Any],
    next_3h_forecasts: list[dict[str, Any]],
    eastern_hko_rain_1h: float | None,
    rain_past_1h: float,
) -> dict[str, Any]:
    """整合小西灣實測 + 東區鄰近雨量 + 氣壓 + 輻射 + Open-Meteo，輸出適合小西灣居民的降雨風險、預計雨勢級別與生活建議。

    特別校準：
    - Davis 雨量計翻斗最小刻度為 0.2 mm（幾滴毛毛雨或高濕露水即可觸發），不再視為大雨過度加分。
    - 明確區分「小西灣本站實測」與「東區鄰近雨帶」，並輸出 5 級一秒就懂的預計雨勢。
    """
    score = 0
    reasons: list[str] = []

    rain_rate = float(current.get("rain_rate") or 0.0)
    if rain_rate >= 15.0:
        score += 65
        reasons.append(f"小西灣正下大雨（{rain_rate:.1f} mm/hr）")
    elif rain_rate >= 5.0:
        score += 50
        reasons.append(f"小西灣正下中雨（{rain_rate:.1f} mm/hr）")
    elif rain_rate >= 1.0:
        score += 35
        reasons.append(f"小西灣正下小雨（{rain_rate:.1f} mm/hr）")
    elif rain_rate > 0:
        score += 15
        reasons.append(f"小西灣正飄微雨（{rain_rate:.1f} mm/hr）")
    elif rain_past_1h >= 5.0:
        score += 35
        reasons.append(f"過去 1 小時小西灣錄得 {rain_past_1h:.1f} mm 中雨")
    elif rain_past_1h >= 1.0:
        score += 22
        reasons.append(f"過去 1 小時小西灣錄得 {rain_past_1h:.1f} mm 小雨")
    elif rain_past_1h >= 0.2:
        # 0.2 mm 為雨量計單格最小刻度，常見於微雨或高濕露水，只輕微加分並明確註明
        score += 8
        reasons.append(f"過去 1 小時小西灣僅錄得 {rain_past_1h:.1f} mm 微量雨滴（或高濕露水）")

    eastern_rain = float(eastern_hko_rain_1h) if eastern_hko_rain_1h is not None else 0.0
    if eastern_rain >= 15.0:
        score += 35
        reasons.append(f"鄰近東區過去 1 小時錄得 {eastern_rain:.1f} mm 大雨，留意強雨帶迫近")
    elif eastern_rain >= 5.0:
        score += 25
        reasons.append(f"鄰近東區過去 1 小時錄得 {eastern_rain:.1f} mm 中雨，留意雨帶掃過")
    elif eastern_rain >= 1.0:
        score += 15
        reasons.append(f"鄰近東區過去 1 小時錄得 {eastern_rain:.1f} mm 小雨")
    elif eastern_rain > 0:
        score += 6
        reasons.append(f"鄰近東區過去 1 小時有微量雨（{eastern_rain:.1f} mm）")

    delta_p = zambretti["trend"].get("delta_3h")
    if delta_p is not None and delta_p <= -1.8:
        score += 18
        reasons.append(f"過去 3 小時氣壓急跌 {abs(delta_p):.1f} hPa")
    elif delta_p is not None and delta_p <= -1.0:
        score += 10
        reasons.append(f"氣壓正在下降（{delta_p:+.1f} hPa/3h）")

    if solar_drop.get("active"):
        score += 12
        reasons.append("日間太陽輻射急降，厚雲移近")

    imm_3h = next_3h_forecasts[:3]
    max_om_prob = max(
        (
            f.get("rain_consensus_prob")
            if f.get("rain_consensus_prob") is not None
            else (f.get("precip_prob") or 0)
            for f in imm_3h
        ),
        default=0,
    )
    max_om_rain = max(
        (
            f.get("rain_consensus_mm")
            if f.get("rain_consensus_mm") is not None
            else (f.get("rain") or 0.0)
            for f in imm_3h
        ),
        default=0.0,
    )
    peak_agree = max((f.get("rain_models_agree") or 0 for f in imm_3h), default=0)
    peak_total = max((f.get("rain_models_total") or 0 for f in imm_3h), default=0)
    agree_txt = f"（{peak_agree}/{peak_total} 模式同意）" if peak_total >= 2 else ""

    if max_om_rain >= 5.0:
        score += 32
        reasons.append(f"多模式預報未來 3 小時料有中雨（{max_om_rain:.1f} mm/hr{agree_txt}，機率 {int(max_om_prob)}%）")
    elif max_om_rain >= 1.0 or (max_om_prob >= 65 and (peak_total < 2 or peak_agree >= 2)):
        score += 24
        reasons.append(f"多模式預報未來 3 小時有陣雨機會{agree_txt}（機率約 {int(max_om_prob)}%）")
    elif max_om_rain >= 0.3 or max_om_prob >= 35:
        score += 14
        reasons.append(f"未來 3 小時有零星陣雨機會{agree_txt}（約 {int(max_om_prob)}%）")
    elif max_om_prob >= 15:
        score += 6
        reasons.append(f"未來 3 小時降雨機率偏低{agree_txt}（約 {int(max_om_prob)}%）")

    hum = current.get("humidity_out") or 0
    if hum >= 92:
        score += 5
        reasons.append(f"相對濕度偏高（{hum}%）")

    score = int(_clamp(score, 0, 100))

    # 計算「預計雨勢級別」（以本地實測、6 模式共識雨量與東區 0.7 倍權重取最強合理訊號）
    effective_rain_mm = max(rain_rate, rain_past_1h, max_om_rain, eastern_rain * 0.7)
    if effective_rain_mm >= 15.0:
        intensity_level = "heavy"
        intensity_label = "大雨／暴雨風險"
        intensity_range = "≥ 15 mm/hr"
        intensity_desc = "雨勢頗大、地面易積水濕鞋，請留意天文台暴雨警告及交通情況"
    elif effective_rain_mm >= 5.0:
        intensity_level = "moderate"
        intensity_label = "中雨／明顯陣雨"
        intensity_range = "5–15 mm/hr"
        intensity_desc = "在街上行走很快會淋濕，出門請帶穩陣雨傘"
    elif effective_rain_mm >= 1.0 or score >= 50:
        intensity_level = "light"
        intensity_label = "小雨／一兩陣雨"
        intensity_range = "1–5 mm/hr"
        intensity_desc = "走路會淋濕頭肩，建議帶備摺傘"
    elif effective_rain_mm >= 0.2 or score >= 25:
        intensity_level = "drizzle"
        intensity_label = "微雨／毛毛雨"
        intensity_range = "< 1 mm/hr"
        intensity_desc = "僅有微濕感或零星雨滴，短途未必需要撐傘，路面及空氣較潮濕"
    else:
        intensity_level = "none"
        intensity_label = "大致無雨"
        intensity_range = "0 mm/hr"
        intensity_desc = "暫無明顯降雨訊號，適合戶外活動"

    if score >= 60:
        level = "high"
        level_label = f"高 · {intensity_label}"
    elif score >= 30:
        level = "medium"
        level_label = f"中 · {intensity_label}"
    else:
        level = "low"
        level_label = f"低 · {intensity_label}" if intensity_level != "none" else "低（暫無需帶傘）"

    # 整理貼近小西灣街坊日常的出行與生活建議
    tips: list[str] = []
    if intensity_level == "heavy":
        tips.append("⛈️ 預計有大雨或暴雨級陣雨，外出請用穩陣長傘、防滑鞋，並留意返工放學交通及積水。")
    elif intensity_level == "moderate":
        tips.append("☔ 附近已有中雨或明顯陣雨，外出會淋濕身，請務必帶備穩陣雨傘。")
    elif intensity_level == "light":
        tips.append("🌂 未來 1–3 小時料有一兩陣小雨，出門建議帶摺傘。")
    elif intensity_level == "drizzle":
        tips.append("🌦️ 僅有微雨或毛毛雨機會（< 1 mm/hr），短途出門未必需要撐傘，但路面微濕。")
    else:
        tips.append("🌤️ 未來數小時六大模式降雨風險偏低，適合散步或戶外活動。")

    # 小西灣海旁風大斜雨提醒
    wind_spd = float(current.get("wind_speed") or 0.0)
    wind_gust = float(current.get("wind_gust") or 0.0)
    if intensity_level in ("light", "moderate", "heavy") and (wind_spd >= 15.0 or wind_gust >= 22.0):
        tips.append(f"💨 小西灣海旁現時風勢較大（陣風 {wind_gust:.0f} km/hr），落雨易有斜雨打濕褲腳，建議用穩陣雨傘。")
    elif wind_spd >= 22.0 or wind_gust >= 30.0:
        tips.append(f"💨 小西灣現時風勢較強（陣風 {wind_gust:.0f} km/hr），海濱一帶留意強陣風。")

    # 潮濕／反潮／乾爽生活提示（不提及晾衫）
    dew_spread = current.get("dew_point_spread")
    if hum >= 88 or (dew_spread is not None and dew_spread <= 1.5):
        tips.append(f"💧 現時相當潮濕（濕度 {hum}%，貼近露點），屋內牆身與地面易有反潮感，建議關窗開抽濕機。")
    elif hum >= 78 or intensity_level != "none":
        tips.append(f"💧 空氣偏潮濕（濕度 {hum}%），室內宜保持通風或適時抽濕防潮。")
    elif hum <= 55:
        tips.append(f"✨ 空氣乾爽舒適（濕度 {hum}%），留意多補水及滋潤皮膚。")

    temp = current.get("temp_out")
    if temp is not None:
        if temp <= 15.0:
            tips.append("🧥 天氣寒冷，海旁風勢感覺更涼，請穿著保暖外套。")
        elif temp <= 19.5:
            tips.append("🧥 氣溫清涼，小西灣海風吹拂體感偏涼，建議帶備長袖外套。")
        elif temp >= 31.0:
            tips.append("🥵 天氣酷熱，戶外活動請多補充水份並注意防暑。")

    # 預告未來 6 小時明顯降溫
    if temp is not None and next_3h_forecasts:
        min_next = min((f["corrected_temp"] for f in next_3h_forecasts if f["corrected_temp"] is not None), default=temp)
        if temp - min_next >= 2.5:
            tips.append(f"📉 稍後氣溫將逐步回落至約 {min_next:.1f}°C，夜歸請備外套。")

    uv = float(current.get("uv_index") or 0.0)
    if uv >= 6.0:
        tips.append(f"🕶️ 紫外線指數偏高（{uv:.1f}），外出請做好防曬。")

    return {
        "score": score,
        "level": level,
        "level_label": level_label,
        "intensity_level": intensity_level,
        "intensity_label": intensity_label,
        "intensity_range": intensity_range,
        "intensity_desc": intensity_desc,
        "reasons": reasons or ["氣壓平穩且暫無明顯降雨訊號"],
        "tips": tips,
    }


# =============================================================================
# 模組 C：小西灣自動換季微氣候學習（14 天指數時間衰減 ＋ 分風向貝葉斯收縮）
# =============================================================================
RECENCY_HALF_LIFE_DAYS = 14.0
WIND_SHRINKAGE_PRIOR_N = 24.0
# Linear MOS 斜率貝葉斯收縮強度：溫差樣本小時數或變異數偏小時自動退回斜率 1.0 防過擬合
SLOPE_PRIOR_VAR_SUM = 600.0
# 日間雲量（09:00–17:00）貝葉斯收縮強度：單位為 (cloud_cover / 100)^2 總和
CLOUD_PRIOR_VAR_SUM = 6.0

WIND_SECTOR_LABELS: dict[str, str] = {
    "east_coastal": "偏東／東南海洋海風",
    "south_marine": "偏南／西南暖濕氣流",
    "north_continental": "偏北／西北大陸季候風",
    "unknown": "微風／不定風向",
}


def classify_wind_sector(deg: float | None) -> str:
    """依小西灣面向東面海峽、北靠柏架山／維港的地形，將風向分為 3 大微氣候風區。"""
    if deg is None:
        return "unknown"
    d = float(deg) % 360.0
    if 45.0 <= d < 157.5:
        return "east_coastal"       # NE–SE：正面迎東面海峽與南中國海海風
    if 157.5 <= d < 247.5:
        return "south_marine"       # SSE–WSW：偏南暖濕海洋氣流（春夏常見）
    return "north_continental"      # W–NNE：偏北內陸冷氣流（受山勢與市區海港阻隔保溫）


# 支援的六大 NWP 模式清單（均由 Open-Meteo 單一 API 請求同步取得）
NWP_MODELS: list[dict[str, str]] = [
    {
        "id": "best_match",
        "label": "Open-Meteo 整合",
        "short_label": "Open-Meteo",
        "view_temp": "model_temp",
        "view_hum": "model_hum",
        "view_rain": "model_rain",
        "fc_temp": "temp_2m",
        "fc_hum": "humidity_2m",
        "fc_rain": "rain",
    },
    {
        "id": "ecmwf_ifs",
        "label": "ECMWF IFS (物理)",
        "short_label": "ECMWF IFS",
        "view_temp": "ecmwf_ifs_temp",
        "view_hum": "ecmwf_ifs_hum",
        "view_rain": "ecmwf_ifs_rain",
        "fc_temp": "ecmwf_ifs_temp",
        "fc_hum": "ecmwf_ifs_hum",
        "fc_rain": "ecmwf_ifs_rain",
    },
    {
        "id": "ecmwf_aifs",
        "label": "ECMWF AIFS (AI)",
        "short_label": "ECMWF AIFS",
        "view_temp": "ecmwf_aifs_temp",
        "view_hum": "ecmwf_aifs_hum",
        "view_rain": "ecmwf_aifs_rain",
        "fc_temp": "ecmwf_aifs_temp",
        "fc_hum": "ecmwf_aifs_hum",
        "fc_rain": "ecmwf_aifs_rain",
    },
    {
        "id": "icon",
        "label": "ICON (德國 DWD)",
        "short_label": "ICON",
        "view_temp": "icon_temp",
        "view_hum": "icon_hum",
        "view_rain": "icon_rain",
        "fc_temp": "icon_temp",
        "fc_hum": "icon_hum",
        "fc_rain": "icon_rain",
    },
    {
        "id": "gfs",
        "label": "GFS (美國 NOAA)",
        "short_label": "GFS",
        "view_temp": "gfs_temp",
        "view_hum": "gfs_hum",
        "view_rain": "gfs_rain",
        "fc_temp": "gfs_temp",
        "fc_hum": "gfs_hum",
        "fc_rain": "gfs_rain",
    },
    {
        "id": "jma",
        "label": "JMA (日本氣象廳)",
        "short_label": "JMA",
        "view_temp": "jma_temp",
        "view_hum": "jma_hum",
        "view_rain": "jma_rain",
        "fc_temp": "jma_temp",
        "fc_hum": "jma_hum",
        "fc_rain": "jma_rain",
    },
]


def fit_diurnal_bias(
    paired_rows: list[dict[str, Any]],
    *,
    temp_key: str = "model_temp",
    hum_key: str = "model_hum",
    ref_dt: datetime | None = None,
    half_life_days: float = RECENCY_HALF_LIFE_DAYS,
    wind_prior_n: float = WIND_SHRINKAGE_PRIOR_N,
    slope_prior_var_sum: float = SLOPE_PRIOR_VAR_SUM,
    cloud_prior_var_sum: float = CLOUD_PRIOR_VAR_SUM,
) -> dict[str, Any]:
    """從歷史對齊小時數據學習單一 NWP 模式在小西灣的微氣候校正參數。

    核心自動進化機制：
    1. 指數時間衰減（預設半衰期 14 天）：近期實測權重高於數月前，四季自動適應。
    2. 3 點循環平滑（0.25, 0.50, 0.25）：學習 24 小時日變化微氣候偏差。
    3. 正則化氣溫斜率回歸（Linear MOS，Empirical-Bayes Ridge 收縮向斜率 1.0）。
    4. 日間雲量微調（09:00–17:00 HKT）：區分晴天海風降溫與陰天市區保溫效應。
    5. 分風向貝葉斯收縮（Empirical Bayes）：依 3 大風向動態微調殘差。
    """
    valid_t = [
        r for r in paired_rows
        if r.get(temp_key) is not None and r.get("actual_temp") is not None
    ]
    if ref_dt is None:
        ref_dt = (
            datetime.fromisoformat(valid_t[-1]["hour_ts"])
            if valid_t
            else datetime.now(HKT)
        )

    decay_k = math.log(2.0) / half_life_days if half_life_days > 0 else 0.0
    cutoff_dt = ref_dt - timedelta(days=90)

    wt_h: dict[int, float] = defaultdict(float)
    w_t_h: dict[int, float] = defaultdict(float)
    wh_h: dict[int, float] = defaultdict(float)
    w_h_h: dict[int, float] = defaultdict(float)

    wt_all = w_t_all = 0.0
    w_mt_all = 0.0
    wh_all = w_h_all = 0.0
    wp_all = w_p_all = 0.0

    weighted_records: list[tuple[dict[str, Any], int, float]] = []
    for r in valid_t:
        rdt = datetime.fromisoformat(r["hour_ts"])
        if rdt < cutoff_dt:
            continue
        age_days = max(0.0, (ref_dt - rdt).total_seconds() / 86400.0)
        w = math.exp(-decay_k * age_days) if decay_k > 0 else 1.0
        hh = rdt.hour
        mt = float(r[temp_key])
        tb = float(r["actual_temp"]) - mt

        wt_h[hh] += w * tb
        w_t_h[hh] += w
        wt_all += w * tb
        w_mt_all += w * mt
        w_t_all += w

        if r.get(hum_key) is not None and r.get("actual_hum") is not None:
            hb = float(r["actual_hum"]) - float(r[hum_key])
            wh_h[hh] += w * hb
            w_h_h[hh] += w
            wh_all += w * hb
            w_h_all += w

        if r.get("model_pressure") is not None and r.get("actual_barometer") is not None:
            pb = float(r["actual_barometer"]) - float(r["model_pressure"])
            wp_all += w * pb
            w_p_all += w

        weighted_records.append((r, hh, w))

    global_t = wt_all / w_t_all if w_t_all > 0 else 0.0
    mean_model_t = w_mt_all / w_t_all if w_t_all > 0 else 20.0
    global_h = wh_all / w_h_all if w_h_all > 0 else 0.0
    global_p = wp_all / w_p_all if w_p_all > 0 else 0.0

    raw_t = {
        h: (wt_h[h] / w_t_h[h] if w_t_h[h] > 0 else global_t)
        for h in range(24)
    }
    raw_h = {
        h: (wh_h[h] / w_h_h[h] if w_h_h[h] > 0 else global_h)
        for h in range(24)
    }

    smooth_t = {
        h: round(0.25 * raw_t[(h - 1) % 24] + 0.50 * raw_t[h] + 0.25 * raw_t[(h + 1) % 24], 3)
        for h in range(24)
    }
    smooth_h = {
        h: round(0.25 * raw_h[(h - 1) % 24] + 0.50 * raw_h[h] + 0.25 * raw_h[(h + 1) % 24], 2)
        for h in range(24)
    }

    # 第二趟：扣除日變化曲線後，以正則化 Ridge 回歸學習海陸溫差斜率 delta_slope
    resid_mean_num = 0.0
    for r, hh, w in weighted_records:
        resid_mean_num += w * ((float(r["actual_temp"]) - float(r[temp_key])) - smooth_t[hh])
    mean_resid = (resid_mean_num / w_t_all) if w_t_all > 0 else 0.0

    cov_x_r = 0.0
    var_x = 0.0
    for r, hh, w in weighted_records:
        dx = float(r[temp_key]) - mean_model_t
        dr = ((float(r["actual_temp"]) - float(r[temp_key])) - smooth_t[hh]) - mean_resid
        cov_x_r += w * dx * dr
        var_x += w * dx * dx

    raw_delta_slope = cov_x_r / (var_x + slope_prior_var_sum) if var_x > 0 else 0.0
    delta_slope = round(_clamp(raw_delta_slope, -0.35, 0.15), 4)
    temp_slope = round(1.0 + delta_slope, 4)

    # 第二趟 B：日間雲量微調（09:00–17:00 HKT，晴天海風 vs 陰天保溫）
    dc_w = dc_sum = dr_sum = 0.0
    day_cloud_pts: list[tuple[float, float, float]] = []
    for r, hh, w in weighted_records:
        if 9 <= hh <= 17 and r.get("cloud_cover") is not None:
            cf = float(r["cloud_cover"]) / 100.0
            mt = float(r[temp_key])
            r_after_slope = (float(r["actual_temp"]) - mt) - smooth_t[hh] - delta_slope * (mt - mean_model_t)
            dc_w += w
            dc_sum += w * cf
            dr_sum += w * r_after_slope
            day_cloud_pts.append((cf, r_after_slope, w))

    mean_day_cloud = (dc_sum / dc_w) if dc_w > 0 else 0.5
    mean_day_r = (dr_sum / dc_w) if dc_w > 0 else 0.0
    cov_c_r = var_c = 0.0
    for cf, rr, w in day_cloud_pts:
        dcf = cf - mean_day_cloud
        cov_c_r += w * dcf * (rr - mean_day_r)
        var_c += w * dcf * dcf
    raw_cloud_delta = cov_c_r / (var_c + cloud_prior_var_sum) if var_c > 0 else 0.0
    cloud_delta = round(_clamp(raw_cloud_delta, -2.0, 2.0), 3)

    # 第三趟：扣除日變化、氣溫斜率與日間雲量後，按 3 大風向計算貝葉斯收縮殘差
    sec_t_sum: dict[str, float] = defaultdict(float)
    sec_t_w: dict[str, float] = defaultdict(float)
    sec_h_sum: dict[str, float] = defaultdict(float)
    sec_h_w: dict[str, float] = defaultdict(float)
    sec_cnt: dict[str, int] = defaultdict(int)

    for r, hh, w in weighted_records:
        sec = classify_wind_sector(r.get("model_wind_dir"))
        sec_cnt[sec] += 1
        mt = float(r[temp_key])
        slope_adj = delta_slope * (mt - mean_model_t)
        cloud_adj = (
            cloud_delta * (float(r["cloud_cover"]) / 100.0 - mean_day_cloud)
            if (9 <= hh <= 17 and r.get("cloud_cover") is not None)
            else 0.0
        )
        t_resid = (float(r["actual_temp"]) - mt) - smooth_t[hh] - slope_adj - cloud_adj
        sec_t_sum[sec] += w * t_resid
        sec_t_w[sec] += w
        if r.get(hum_key) is not None and r.get("actual_hum") is not None:
            h_resid = (float(r["actual_hum"]) - float(r[hum_key])) - smooth_h[hh]
            sec_h_sum[sec] += w * h_resid
            sec_h_w[sec] += w

    wind_temp_adj: dict[str, float] = {}
    wind_hum_adj: dict[str, float] = {}
    wind_summary: list[dict[str, Any]] = []
    for sec in ("east_coastal", "north_continental", "south_marine", "unknown"):
        tw = sec_t_w.get(sec, 0.0)
        hw = sec_h_w.get(sec, 0.0)
        t_adj = sec_t_sum.get(sec, 0.0) / (tw + wind_prior_n) if tw > 0 else 0.0
        h_adj = sec_h_sum.get(sec, 0.0) / (hw + wind_prior_n) if hw > 0 else 0.0
        wind_temp_adj[sec] = round(t_adj, 3)
        wind_hum_adj[sec] = round(h_adj, 2)
        if sec != "unknown":
            wind_summary.append(
                {
                    "sector": sec,
                    "label": WIND_SECTOR_LABELS[sec],
                    "samples": sec_cnt.get(sec, 0),
                    "effective_weight": round(tw, 1),
                    "temp_adj_c": round(t_adj, 2),
                    "hum_adj_pct": round(h_adj, 1),
                }
            )

    # 第四趟：計算該模式經完整 Linear MOS（日變化＋斜率＋雲量＋分風向）校正後的近期加權殘差 MAE
    cal_abs_t = cal_w_t = 0.0
    cal_abs_h = cal_w_h = 0.0
    for r, hh, w in weighted_records:
        sec = classify_wind_sector(r.get("model_wind_dir"))
        mt = float(r[temp_key])
        cloud_adj = (
            cloud_delta * (float(r["cloud_cover"]) / 100.0 - mean_day_cloud)
            if (9 <= hh <= 17 and r.get("cloud_cover") is not None)
            else 0.0
        )
        pred_base_t = (
            mt
            + smooth_t[hh]
            + delta_slope * (mt - mean_model_t)
            + cloud_adj
            + wind_temp_adj.get(sec, 0.0)
        )
        cal_abs_t += w * abs(float(r["actual_temp"]) - pred_base_t)
        cal_w_t += w
        if r.get(hum_key) is not None and r.get("actual_hum") is not None:
            pred_base_h = float(r[hum_key]) + smooth_h[hh] + wind_hum_adj.get(sec, 0.0)
            cal_abs_h += w * abs(float(r["actual_hum"]) - pred_base_h)
            cal_w_h += w

    return {
        "sample_hours": len(valid_t),
        "window_hours_used": len(weighted_records),
        "half_life_days": half_life_days,
        "global_temp_bias": round(global_t, 3),
        "global_hum_bias": round(global_h, 2),
        "global_pressure_bias": round(global_p, 3),
        "mean_model_temp": round(mean_model_t, 3),
        "delta_slope": delta_slope,
        "temp_slope": temp_slope,
        "mean_day_cloud": round(mean_day_cloud, 3),
        "cloud_delta": cloud_delta,
        "cal_temp_mae": round(cal_abs_t / cal_w_t, 3) if cal_w_t > 0 else 2.0,
        "cal_hum_mae": round(cal_abs_h / cal_w_h, 2) if cal_w_h > 0 else 10.0,
        "hourly_temp_bias": smooth_t,
        "hourly_hum_bias": smooth_h,
        "wind_temp_adj": wind_temp_adj,
        "wind_hum_adj": wind_hum_adj,
        "wind_regimes": wind_summary,
    }


def fit_ensemble_profiles(
    paired_rows: list[dict[str, Any]],
    *,
    ref_dt: datetime | None = None,
    min_model_hours: int = 24,
) -> dict[str, Any]:
    """獨立擬合每個 NWP 模式在小西灣的 Linear MOS 曲線，並依近期實測誤差自動分配反方差動態權重。"""
    profiles: dict[str, dict[str, Any]] = {}
    raw_weights_t: dict[str, float] = {}
    raw_weights_h: dict[str, float] = {}

    for spec in NWP_MODELS:
        mid = spec["id"]
        prof = fit_diurnal_bias(
            paired_rows,
            temp_key=spec["view_temp"],
            hum_key=spec["view_hum"],
            ref_dt=ref_dt,
        )
        profiles[mid] = prof
        if prof["window_hours_used"] >= min_model_hours:
            # 反誤差平方權重（加平滑常數 0.12 防止單一模式過早壟斷）
            raw_weights_t[mid] = 1.0 / (prof["cal_temp_mae"] ** 2 + 0.12)
            raw_weights_h[mid] = 1.0 / (max(prof["cal_hum_mae"], 1.0) ** 2 + 4.0)

    if not raw_weights_t:
        raw_weights_t = {"best_match": 1.0}
        raw_weights_h = {"best_match": 1.0}

    sum_wt = sum(raw_weights_t.values())
    sum_wh = sum(raw_weights_h.values())
    weights_t = {k: v / sum_wt for k, v in raw_weights_t.items()}
    weights_h = {k: v / sum_wh for k, v in raw_weights_h.items()}

    model_cards: list[dict[str, Any]] = []
    for spec in NWP_MODELS:
        mid = spec["id"]
        if mid in weights_t:
            p = profiles[mid]
            model_cards.append(
                {
                    "id": mid,
                    "label": spec["label"],
                    "short_label": spec["short_label"],
                    "weight_pct": round(weights_t[mid] * 100.0, 1),
                    "cal_temp_mae_c": round(p["cal_temp_mae"], 2),
                    "raw_temp_bias_c": round(p["global_temp_bias"], 2),
                    "temp_slope": round(p["temp_slope"], 2),
                    "cloud_delta_c": round(p["cloud_delta"], 2),
                    "samples": p["window_hours_used"],
                }
            )
    model_cards.sort(key=lambda x: x["weight_pct"], reverse=True)

    return {
        "profiles": profiles,
        "weights_t": weights_t,
        "weights_h": weights_h,
        "active_models": model_cards,
    }


def compute_ensemble_base(
    *,
    row: dict[str, Any],
    target_hour: int,
    wind_dir_deg: float | None,
    ensemble: dict[str, Any],
    use_forecast_keys: bool = False,
    per_model_t_resid: dict[str, float] | None = None,
    per_model_h_resid: dict[str, float] | None = None,
    decay: float = 0.0,
) -> tuple[float | None, float | None, dict[str, float], dict[str, float], float | None, float | None]:
    """計算單一目標小時的多模式微氣候校正預報、各模式獨立錨定值、加權標準差與全距。

    Returns:
        (ens_temp, ens_hum, per_model_t, per_model_h, weighted_std_c, range_c)
    """
    sec = classify_wind_sector(wind_dir_deg)
    cloud_val = row.get("cloud_cover")
    t_num = t_den = 0.0
    h_num = h_den = 0.0
    per_model_t: dict[str, float] = {}
    per_model_h: dict[str, float] = {}
    t_weights_used: dict[str, float] = {}

    fallback_t_res = (
        sum(per_model_t_resid.values()) / len(per_model_t_resid)
        if per_model_t_resid
        else 0.0
    )
    fallback_h_res = (
        sum(per_model_h_resid.values()) / len(per_model_h_resid)
        if per_model_h_resid
        else 0.0
    )

    for spec in NWP_MODELS:
        mid = spec["id"]
        if mid not in ensemble["weights_t"]:
            continue
        prof = ensemble["profiles"][mid]
        tk = spec["fc_temp"] if use_forecast_keys else spec["view_temp"]
        hk = spec["fc_hum"] if use_forecast_keys else spec["view_hum"]

        t_val = row.get(tk)
        if t_val is not None:
            mt = float(t_val)
            slope_adj = prof["delta_slope"] * (mt - prof["mean_model_temp"])
            cloud_adj = (
                prof.get("cloud_delta", 0.0) * (float(cloud_val) / 100.0 - prof.get("mean_day_cloud", 0.5))
                if (9 <= target_hour <= 17 and cloud_val is not None)
                else 0.0
            )
            cal_t = (
                mt
                + prof["hourly_temp_bias"][target_hour]
                + slope_adj
                + cloud_adj
                + prof["wind_temp_adj"].get(sec, 0.0)
            )
            if per_model_t_resid is not None and decay > 0.0:
                cal_t += per_model_t_resid.get(mid, fallback_t_res) * decay
            per_model_t[mid] = round(cal_t, 2)
            wt = ensemble["weights_t"][mid]
            t_weights_used[mid] = wt
            t_num += wt * cal_t
            t_den += wt

        h_val = row.get(hk)
        if h_val is not None:
            cal_h = float(h_val) + prof["hourly_hum_bias"][target_hour] + prof["wind_hum_adj"].get(sec, 0.0)
            if per_model_h_resid is not None and decay > 0.0:
                cal_h += per_model_h_resid.get(mid, fallback_h_res) * decay
            per_model_h[mid] = round(cal_h, 2)
            wh = ensemble["weights_h"][mid]
            h_num += wh * cal_h
            h_den += wh

    ens_t = (t_num / t_den) if t_den > 0 else None
    ens_h = (h_num / h_den) if h_den > 0 else None

    if len(per_model_t) >= 2 and ens_t is not None and t_den > 0:
        w_var = sum(
            t_weights_used[mid] * ((val - ens_t) ** 2)
            for mid, val in per_model_t.items()
        ) / t_den
        weighted_std_c = round(math.sqrt(max(0.0, w_var)), 2)
        range_c = round(max(per_model_t.values()) - min(per_model_t.values()), 2)
    else:
        weighted_std_c = None
        range_c = None

    return ens_t, ens_h, per_model_t, per_model_h, weighted_std_c, range_c


def compute_rain_consensus(
    row: dict[str, Any],
    ensemble: dict[str, Any],
) -> dict[str, Any]:
    """整合六大 NWP 模式的逐小時降雨預測，輸出共識降雨量、同意模式數與校正後降雨機率。"""
    r_num = r_den = 0.0
    total = 0
    agree = 0
    vals: list[float] = []

    for spec in NWP_MODELS:
        mid = spec["id"]
        rk = spec["fc_rain"]
        rv = row.get(rk)
        if rv is None:
            continue
        rf = max(0.0, float(rv))
        vals.append(rf)
        total += 1
        if rf >= 0.1:
            agree += 1
        wt = ensemble["weights_t"].get(mid, 1.0 / len(NWP_MODELS))
        r_num += wt * rf
        r_den += wt

    raw_prob = float(row.get("precip_prob") or 0.0)
    if total == 0:
        return {
            "rain_models_total": 0,
            "rain_models_agree": 0,
            "rain_consensus_mm": _round_or_none(row.get("rain"), 2),
            "rain_consensus_prob": int(round(_clamp(raw_prob, 0.0, 100.0))),
            "rain_consensus_label": "單模式參考",
        }

    # 加權平均與中位數混合，避免單一極端對流脈衝過度拉高雨量
    vals_sorted = sorted(vals)
    median_mm = vals_sorted[len(vals_sorted) // 2]
    w_mean_mm = (r_num / r_den) if r_den > 0 else median_mm
    consensus_mm = round(0.65 * w_mean_mm + 0.35 * median_mm, 2)

    agree_pct = (agree / total) * 100.0
    if total >= 3:
        blended_prob = 0.55 * raw_prob + 0.45 * agree_pct
        if agree == 0 and max(vals) < 0.05:
            blended_prob = min(blended_prob, max(15.0, raw_prob * 0.65))
        elif agree >= total - 1 and consensus_mm >= 0.3:
            blended_prob = max(blended_prob, 70.0)
    else:
        blended_prob = raw_prob
    consensus_prob = int(round(_clamp(blended_prob, 0.0, 100.0)))

    if agree == 0:
        label = f"{total}/{total} 模式一致無雨"
    elif agree == total:
        label = f"{total}/{total} 模式一致有雨"
    else:
        label = f"{agree}/{total} 模式預計有雨"

    return {
        "rain_models_total": total,
        "rain_models_agree": agree,
        "rain_consensus_mm": consensus_mm,
        "rain_consensus_prob": consensus_prob,
        "rain_consensus_label": label,
    }


def wind_level_zh(speed_kmh: float | None) -> str:
    """以香港市民熟悉的分級描述地面風勢（km/h）。"""
    if speed_kmh is None:
        return "—"
    v = float(speed_kmh)
    if v < 6.0:
        return "微風"
    if v < 14.0:
        return "和緩"
    if v < 25.0:
        return "清勁"
    if v < 40.0:
        return "強風"
    return "烈風"


def fit_wind_calibration(
    paired_rows: list[dict[str, Any]],
    *,
    half_life_days: float = RECENCY_HALF_LIFE_DAYS,
    prior_n: float = 24.0,
) -> dict[str, Any]:
    """用小西灣實測風速對比 Open-Meteo 10m 風速，學習分風向地面屏蔽／海風修正係數。"""
    valid = [
        r for r in paired_rows
        if r.get("actual_wind_speed") is not None
        and r.get("model_wind_speed") is not None
        and float(r["model_wind_speed"]) > 0.5
    ]
    if not valid:
        return {
            "samples": 0,
            "global_ratio": 1.0,
            "sector_ratios": {},
            "raw_mae_kmh": None,
            "cal_mae_kmh": None,
            "improvement_pct": None,
        }

    ref_dt = datetime.fromisoformat(valid[-1]["hour_ts"])
    decay_k = math.log(2.0) / half_life_days if half_life_days > 0 else 0.0
    cutoff_dt = ref_dt - timedelta(days=90)

    a_all = m_all = 0.0
    sec_a: dict[str, float] = defaultdict(float)
    sec_m: dict[str, float] = defaultdict(float)
    sec_w: dict[str, float] = defaultdict(float)
    recs: list[tuple[dict[str, Any], float, str]] = []

    for r in valid:
        rdt = datetime.fromisoformat(r["hour_ts"])
        if rdt < cutoff_dt:
            continue
        age_days = max(0.0, (ref_dt - rdt).total_seconds() / 86400.0)
        w = math.exp(-decay_k * age_days) if decay_k > 0 else 1.0
        aw = float(r["actual_wind_speed"])
        mw = float(r["model_wind_speed"])
        sec = classify_wind_sector(r.get("model_wind_dir"))
        a_all += w * aw
        m_all += w * mw
        sec_a[sec] += w * aw
        sec_m[sec] += w * mw
        sec_w[sec] += w
        recs.append((r, w, sec))

    global_ratio = _clamp(a_all / m_all, 0.12, 1.05) if m_all > 0 else 1.0
    mean_mw = (m_all / sum(w for _, w, _ in recs)) if recs else 10.0

    sector_ratios: dict[str, float] = {}
    for sec in ("east_coastal", "north_continental", "south_marine", "unknown"):
        sw = sec_w.get(sec, 0.0)
        if sw > 0 and sec_m[sec] > 0:
            # 貝葉斯收縮向 global_ratio
            prior_m = prior_n * mean_mw
            r_sec = (sec_a[sec] + prior_m * global_ratio) / (sec_m[sec] + prior_m)
            sector_ratios[sec] = round(_clamp(r_sec, 0.12, 1.05), 3)
        else:
            sector_ratios[sec] = round(global_ratio, 3)

    raw_err = cal_err = w_sum = 0.0
    for r, w, sec in recs:
        aw = float(r["actual_wind_speed"])
        mw = float(r["model_wind_speed"])
        pred_w = mw * sector_ratios.get(sec, global_ratio)
        raw_err += w * abs(aw - mw)
        cal_err += w * abs(aw - pred_w)
        w_sum += w

    raw_mae = raw_err / w_sum if w_sum > 0 else 0.0
    cal_mae = cal_err / w_sum if w_sum > 0 else 0.0
    imp = ((raw_mae - cal_mae) / raw_mae * 100.0) if raw_mae > 0 else 0.0

    return {
        "samples": len(recs),
        "global_ratio": round(global_ratio, 3),
        "sector_ratios": sector_ratios,
        "raw_mae_kmh": round(raw_mae, 2),
        "cal_mae_kmh": round(cal_mae, 2),
        "improvement_pct": round(imp, 1),
    }


def predict_wind_speed(
    model_wind_speed: float | None,
    wind_dir_deg: float | None,
    wind_cal: dict[str, Any],
) -> float | None:
    if model_wind_speed is None:
        return None
    sec = classify_wind_sector(wind_dir_deg)
    ratio = wind_cal.get("sector_ratios", {}).get(sec, wind_cal.get("global_ratio", 1.0))
    return round(max(0.0, float(model_wind_speed) * float(ratio)), 1)


def build_daily_summary(
    *,
    current: dict[str, Any],
    forecast_24h: list[dict[str, Any]],
) -> dict[str, Any]:
    """產出街坊一秒看懂的未來 24 小時生活摘要（穿衣溫差、潮濕防潮、降雨風勢；不提晾衫）。"""
    temps = [f["corrected_temp"] for f in forecast_24h if f.get("corrected_temp") is not None]
    if current.get("temp_out") is not None:
        temps.append(float(current["temp_out"]))
    t_min = round(min(temps), 1) if temps else None
    t_max = round(max(temps), 1) if temps else None
    t_span = round(t_max - t_min, 1) if (t_min is not None and t_max is not None) else None

    # 1. 穿衣與溫差
    if t_min is None or t_max is None:
        cloth_badge, cloth_tone, cloth_desc = "參考實況", "neutral", "正在更新未來 24 小時氣溫走勢。"
    elif t_min <= 13.5:
        cloth_badge = f"偏凍 {t_min:.0f}–{t_max:.0f}°C · 保暖外套"
        cloth_tone = "cool"
        cloth_desc = f"未來 24 小時最低約 {t_min:.1f}°C、最高 {t_max:.1f}°C，早晚相當清涼寒冷，請穿保暖外套。"
    elif t_span is not None and t_span >= 5.5:
        cloth_badge = f"溫差 {t_span:.1f}°C · 洋蔥式穿衣"
        cloth_tone = "amber"
        cloth_desc = f"日夜溫差較大（{t_min:.1f}°C → {t_max:.1f}°C），早晚偏涼日間回暖，建議易穿脫外套。"
    elif t_max >= 30.0:
        cloth_badge = f"炎熱 {t_min:.0f}–{t_max:.0f}°C · 輕便透氣"
        cloth_tone = "warm"
        cloth_desc = f"日間炎熱（最高約 {t_max:.1f}°C），建議淺色透氣衣物並多補充水份。"
    elif t_min <= 18.5:
        cloth_badge = f"清涼 {t_min:.0f}–{t_max:.0f}°C · 薄長袖外套"
        cloth_tone = "cool"
        cloth_desc = f"氣溫介乎 {t_min:.1f}°C 至 {t_max:.1f}°C，小西灣海旁早晚帶微涼，出門帶件薄外套最穩陣。"
    else:
        cloth_badge = f"舒適 {t_min:.0f}–{t_max:.0f}°C · 輕便裝束"
        cloth_tone = "good"
        cloth_desc = f"未來 24 小時氣溫溫和穩定（{t_min:.1f}°C 至 {t_max:.1f}°C），體感舒適。"

    # 2. 潮濕與防潮（重點回應潮濕體感，絕不提晾衫）
    hums = [f["corrected_hum"] for f in forecast_24h if f.get("corrected_hum") is not None]
    if current.get("humidity_out") is not None:
        hums.append(int(current["humidity_out"]))
    h_min = min(hums) if hums else None
    h_max = max(hums) if hums else None
    h_avg = int(round(sum(hums) / len(hums))) if hums else None
    dew_spread = current.get("dew_point_spread")

    if h_avg is None:
        hum_badge, hum_tone, hum_desc = "濕度更新中", "neutral", "正讀取未來 24 小時濕度預測。"
    elif h_avg >= 86 or (h_max is not None and h_max >= 93) or (dew_spread is not None and dew_spread <= 1.5):
        hum_badge = f"極潮濕 {h_min}–{h_max}% · 防反潮"
        hum_tone = "high"
        hum_desc = f"未來 24 小時平均濕度約 {h_avg}%（高見 {h_max}%），屋內易有黏膩或牆身反潮，建議關窗開抽濕機。"
    elif h_avg >= 76 or (h_max is not None and h_max >= 85):
        hum_badge = f"偏潮濕 {h_min}–{h_max}% · 宜抽濕"
        hum_tone = "amber"
        hum_desc = f"濕度介乎 {h_min}% 至 {h_max}%，空氣略帶潮意，室內建議適時抽濕或保持空氣流通。"
    elif h_avg <= 58:
        hum_badge = f"乾爽 {h_min}–{h_max}% · 舒適"
        hum_tone = "good"
        hum_desc = f"未來 24 小時平均濕度僅 {h_avg}%，天氣乾爽清朗，無反潮困擾，注意保濕補水。"
    else:
        hum_badge = f"適中 {h_min}–{h_max}% · 舒適"
        hum_tone = "good"
        hum_desc = f"濕度大致維持在 {h_min}% 至 {h_max}%（平均 {h_avg}%），體感舒適不悶濕。"

    # 3. 降雨共識與海旁風勢
    peak_rain_f = max(
        forecast_24h,
        key=lambda f: (f.get("rain_models_agree") or 0, f.get("rain_consensus_mm") or 0.0),
        default=None,
    )
    peak_agree = (peak_rain_f.get("rain_models_agree") or 0) if peak_rain_f else 0
    peak_total = (peak_rain_f.get("rain_models_total") or 0) if peak_rain_f else 0
    peak_mm = (peak_rain_f.get("rain_consensus_mm") or 0.0) if peak_rain_f else 0.0
    rainy_hours = [
        f for f in forecast_24h
        if (f.get("rain_models_agree") or 0) >= max(2, (f.get("rain_models_total") or 0) // 2)
        or (f.get("rain_consensus_mm") or 0.0) >= 0.3
    ]

    cal_winds = [f["wind_speed"] for f in forecast_24h if f.get("wind_speed") is not None]
    raw_winds = [f["model_wind_speed"] for f in forecast_24h if f.get("model_wind_speed") is not None]
    max_cal_w = max(cal_winds) if cal_winds else None
    max_raw_w = max(raw_winds) if raw_winds else None
    w_lvl = wind_level_zh(max_cal_w)
    offshore_note = (
        f"（海濱開揚處陣風參考 {max_raw_w:.0f} km/h）"
        if (max_raw_w is not None and max_cal_w is not None and max_raw_w >= max_cal_w + 8)
        else ""
    )

    if rainy_hours and (peak_mm >= 1.0 or peak_agree >= max(3, peak_total - 2)):
        first_t = rainy_hours[0]["hour_label"][6:]
        rw_badge = f"{peak_agree}/{peak_total} 模式料有雨 · {w_lvl}"
        rw_tone = "high" if peak_mm >= 3.0 else "amber"
        rw_desc = f"約 {first_t} 起較有機會落雨（共識最高 {peak_mm:.1f} mm/h），外出宜帶傘；市區風速約 {max_cal_w or 0:.0f} km/h{offshore_note}。"
    elif peak_agree >= 1 and peak_mm >= 0.1:
        rw_badge = f"局部微雨 ({peak_agree}/{peak_total}) · {w_lvl}"
        rw_tone = "amber"
        rw_desc = f"僅 {peak_agree}/{peak_total} 個模式見零星微雨（{peak_mm:.1f} mm/h），大多時間無雨；小西灣風勢{w_lvl}{offshore_note}。"
    else:
        rw_badge = f"{peak_total or 6} 模式一致無雨 · {w_lvl}"
        rw_tone = "good"
        rw_desc = f"未來 24 小時各模式一致料無明顯降雨；小西灣地面風速最高約 {max_cal_w or 0:.0f} km/h（{w_lvl}）{offshore_note}。"

    return {
        "clothing": {"title": "穿衣與溫差", "badge": cloth_badge, "tone": cloth_tone, "desc": cloth_desc},
        "humidity": {"title": "潮濕與防潮", "badge": hum_badge, "tone": hum_tone, "desc": hum_desc},
        "rain_wind": {"title": "降雨共識與風勢", "badge": rw_badge, "tone": rw_tone, "desc": rw_desc},
    }


def build_monthly_records(conn: sqlite3.Connection, latest_dt: datetime) -> dict[str, Any]:
    """統計本月小西灣測站實測極值與累積數據（自動兼顧 1 分鐘細表與封存小時表）。"""
    ym = latest_dt.strftime("%Y-%m")
    month_label = f"{latest_dt.year} 年 {latest_dt.month} 月"
    like_pat = f"{ym}%"

    def _fmt_ts(ts: str | None) -> str | None:
        if not ts or len(ts) < 16:
            return ts
        return f"{ts[5:7]}/{ts[8:10]} {ts[11:16]}"

    stats = conn.execute(
        """
        SELECT
            COUNT(*) AS obs_count,
            MIN(temp_out) AS min_temp,
            MAX(temp_out) AS max_temp,
            ROUND(AVG(temp_out), 1) AS avg_temp,
            ROUND(AVG(humidity_out), 0) AS avg_hum,
            MAX(wind_gust) AS max_gust,
            ROUND(COALESCE(SUM(rain), 0), 1) AS total_rain,
            COUNT(DISTINCT CASE WHEN rain >= 0.2 THEN substr(observed_at, 1, 10) END) AS rainy_days
        FROM observations_1min
        WHERE observed_at LIKE ?
        """,
        (like_pat,),
    ).fetchone()

    min_row = conn.execute(
        "SELECT temp_out, observed_at FROM observations_1min WHERE observed_at LIKE ? AND temp_out IS NOT NULL ORDER BY temp_out ASC, observed_at ASC LIMIT 1",
        (like_pat,),
    ).fetchone()
    max_row = conn.execute(
        "SELECT temp_out, observed_at FROM observations_1min WHERE observed_at LIKE ? AND temp_out IS NOT NULL ORDER BY temp_out DESC, observed_at ASC LIMIT 1",
        (like_pat,),
    ).fetchone()
    gust_row = conn.execute(
        "SELECT wind_gust, wind_gust_dir, observed_at FROM observations_1min WHERE observed_at LIKE ? AND wind_gust IS NOT NULL ORDER BY wind_gust DESC, observed_at ASC LIMIT 1",
        (like_pat,),
    ).fetchone()

    return {
        "month": ym,
        "month_label": month_label,
        "obs_count": int(stats["obs_count"] or 0),
        "min_temp_c": _round_or_none(min_row["temp_out"], 1) if min_row else None,
        "min_temp_at": _fmt_ts(min_row["observed_at"]) if min_row else None,
        "max_temp_c": _round_or_none(max_row["temp_out"], 1) if max_row else None,
        "max_temp_at": _fmt_ts(max_row["observed_at"]) if max_row else None,
        "avg_temp_c": _round_or_none(stats["avg_temp"], 1),
        "avg_hum_pct": int(stats["avg_hum"]) if stats["avg_hum"] is not None else None,
        "max_gust_kmh": _round_or_none(gust_row["wind_gust"], 1) if gust_row else None,
        "max_gust_dir": WIND_DIR_ZH.get(gust_row["wind_gust_dir"] or "", gust_row["wind_gust_dir"] or "") if gust_row else "",
        "max_gust_at": _fmt_ts(gust_row["observed_at"]) if gust_row else None,
        "total_rain_mm": _round_or_none(stats["total_rain"], 1) or 0.0,
        "rainy_days": int(stats["rainy_days"] or 0),
    }


def predict_corrected_temp(
    *,
    model_temp: float,
    target_hour: int,
    lead_hours: float,
    profile: dict[str, Any],
    current_residual: float,
    wind_dir_deg: float | None = None,
    decay_tau_hours: float = 3.5,
) -> float:
    """單模式混合修正公式（保留供向後相容與單獨測試）。"""
    diurnal = profile["hourly_temp_bias"][target_hour]
    wind_adj = profile.get("wind_temp_adj", {}).get(classify_wind_sector(wind_dir_deg), 0.0)
    persistence = current_residual * math.exp(-max(lead_hours, 0.0) / decay_tau_hours)
    return round(model_temp + diurnal + wind_adj + persistence, 1)


def predict_corrected_hum(
    *,
    model_hum: float | None,
    target_hour: int,
    lead_hours: float,
    profile: dict[str, Any],
    current_hum_residual: float,
    wind_dir_deg: float | None = None,
    decay_tau_hours: float = 3.5,
) -> int | None:
    if model_hum is None:
        return None
    diurnal = profile["hourly_hum_bias"][target_hour]
    wind_adj = profile.get("wind_hum_adj", {}).get(classify_wind_sector(wind_dir_deg), 0.0)
    persistence = current_hum_residual * math.exp(-max(lead_hours, 0.0) / decay_tau_hours)
    return int(round(_clamp(model_hum + diurnal + wind_adj + persistence, 10.0, 100.0)))


# =============================================================================
# 模組 D：嚴格因果滾動回測（Walk-Forward Backtest — 驗證多模式動態集成）
# =============================================================================
def run_walk_forward_backtest(
    paired_rows: list[dict[str, Any]],
    min_train_hours: int = 48,
    max_eval_hours: int = 720,
    horizons: tuple[int, ...] = (1, 3, 6, 12, 24),
    decay_tau_hours: float = 3.5,
) -> dict[str, Any]:
    """嚴格因果回測：在每個評估時刻 t，只用 <= t 的歷史資料獨立擬合 Open-Meteo、ECMWF IFS 與 AIFS
    的微氣候偏差及動態權重，再預測 t + h 小時的氣溫與濕度。
    """
    valid = [
        r for r in paired_rows
        if r["actual_temp"] is not None and r["model_temp"] is not None
    ]
    n = len(valid)
    if n <= min_train_hours + 1:
        return {"evaluated": False, "reason": "歷史配對小時數不足（需至少 48 小時）"}

    by_ts = {r["hour_ts"]: r for r in valid}
    start_idx = max(min_train_hours, n - max_eval_hours)

    cached_states: dict[int, tuple[datetime, dict[str, Any], dict[str, float], dict[str, float]]] = {}
    for idx in range(start_idx, n):
        now_row = valid[idx]
        now_dt = datetime.fromisoformat(now_row["hour_ts"])
        history_slice = valid[: idx + 1]
        ens = fit_ensemble_profiles(history_slice, ref_dt=now_dt)
        _, _, now_per_t, now_per_h, _, _ = compute_ensemble_base(
            row=now_row,
            target_hour=now_dt.hour,
            wind_dir_deg=now_row.get("model_wind_dir"),
            ensemble=ens,
            use_forecast_keys=False,
        )
        cur_t_res_map = {
            mid: float(now_row["actual_temp"]) - val
            for mid, val in now_per_t.items()
        }
        cur_h_res_map = (
            {
                mid: float(now_row["actual_hum"]) - val
                for mid, val in now_per_h.items()
            }
            if now_row["actual_hum"] is not None
            else {}
        )
        cached_states[idx] = (now_dt, ens, cur_t_res_map, cur_h_res_map)

    results_by_h: dict[int, dict[str, Any]] = {}
    for h in horizons:
        raw_t_errs: list[float] = []
        cor_t_errs: list[float] = []
        raw_h_errs: list[float] = []
        cor_h_errs: list[float] = []
        decay_factor = math.exp(-float(h) / decay_tau_hours)

        for idx in range(start_idx, n):
            now_dt, ens, cur_t_res_map, cur_h_res_map = cached_states[idx]
            target_dt = now_dt + timedelta(hours=h)
            target_row = by_ts.get(target_dt.isoformat())
            if target_row is None:
                continue

            ens_t, ens_h, _, _, _, _ = compute_ensemble_base(
                row=target_row,
                target_hour=target_dt.hour,
                wind_dir_deg=target_row.get("model_wind_dir"),
                ensemble=ens,
                use_forecast_keys=False,
                per_model_t_resid=cur_t_res_map,
                per_model_h_resid=cur_h_res_map,
                decay=decay_factor,
            )
            if ens_t is None:
                continue

            pred_t = round(ens_t, 1)
            raw_t_errs.append(target_row["actual_temp"] - target_row["model_temp"])
            cor_t_errs.append(target_row["actual_temp"] - pred_t)

            if (
                cur_h_res_map
                and ens_h is not None
                and target_row["actual_hum"] is not None
                and target_row["model_hum"] is not None
            ):
                pred_h = int(round(_clamp(ens_h, 10.0, 100.0)))
                raw_h_errs.append(target_row["actual_hum"] - target_row["model_hum"])
                cor_h_errs.append(target_row["actual_hum"] - pred_h)

        if not raw_t_errs:
            continue

        raw_mae = sum(abs(e) for e in raw_t_errs) / len(raw_t_errs)
        cor_mae = sum(abs(e) for e in cor_t_errs) / len(cor_t_errs)
        raw_rmse = math.sqrt(sum(e * e for e in raw_t_errs) / len(raw_t_errs))
        cor_rmse = math.sqrt(sum(e * e for e in cor_t_errs) / len(cor_t_errs))
        improve_pct = ((raw_mae - cor_mae) / raw_mae * 100.0) if raw_mae > 0 else 0.0

        hum_raw_mae = sum(abs(e) for e in raw_h_errs) / len(raw_h_errs) if raw_h_errs else None
        hum_cor_mae = sum(abs(e) for e in cor_h_errs) / len(cor_h_errs) if cor_h_errs else None

        results_by_h[h] = {
            "lead_hours": h,
            "samples": len(raw_t_errs),
            "temp_raw_mae_c": round(raw_mae, 2),
            "temp_corrected_mae_c": round(cor_mae, 2),
            "temp_raw_rmse_c": round(raw_rmse, 2),
            "temp_corrected_rmse_c": round(cor_rmse, 2),
            "temp_mae_improvement_pct": round(improve_pct, 1),
            "hum_raw_mae_pct": round(hum_raw_mae, 1) if hum_raw_mae is not None else None,
            "hum_corrected_mae_pct": round(hum_cor_mae, 1) if hum_cor_mae is not None else None,
        }

    return {
        "evaluated": True,
        "method": "嚴格因果滾動回測（六大模式動態權重＋Linear MOS 海陸溫差斜率＋日間雲量校正＋各模式獨立即時錨定）",
        "min_train_hours": min_train_hours,
        "total_paired_hours": n,
        "horizons": list(results_by_h.values()),
    }


# =============================================================================
# 主流程：組裝 dashboard_data.json
# =============================================================================
def build_dashboard_data(conn: sqlite3.Connection) -> dict[str, Any]:
    """讀取 SQLite 並產出給前端網站使用的完整 JSON 結構。"""
    generated_at = datetime.now(HKT).replace(microsecond=0).isoformat()

    # 1. 最新 1 分鐘實測與最新 5 分鐘摘要
    latest_obs_row = conn.execute(
        "SELECT * FROM observations_1min ORDER BY observed_at DESC LIMIT 1"
    ).fetchone()
    if latest_obs_row is None:
        raise RuntimeError("observations_1min 無資料，請先執行 collector.main --mode backfill")
    latest_obs = dict(latest_obs_row)
    latest_dt = datetime.fromisoformat(latest_obs["observed_at"])

    live_snap_row = conn.execute(
        "SELECT * FROM live_snapshots ORDER BY observed_at DESC LIMIT 1"
    ).fetchone()
    live_snap = dict(live_snap_row) if live_snap_row else {}

    # 2. 計算過去 3 小時氣壓變化、過去 1 小時雨量、今日累積雨量
    ts_3h_ago = (latest_dt - timedelta(hours=3)).isoformat()
    ts_3h_win_start = (latest_dt - timedelta(hours=3, minutes=15)).isoformat()
    row_3h = conn.execute(
        """
        SELECT barometer, observed_at FROM observations_1min
        WHERE observed_at BETWEEN ? AND ? AND barometer IS NOT NULL
        ORDER BY ABS(strftime('%s', observed_at) - strftime('%s', ?)) ASC
        LIMIT 1
        """,
        (ts_3h_win_start, ts_3h_ago, ts_3h_ago),
    ).fetchone()
    delta_3h = (
        latest_obs["barometer"] - row_3h["barometer"]
        if row_3h and latest_obs["barometer"] is not None
        else None
    )

    ts_1h_ago = (latest_dt - timedelta(hours=1)).isoformat()
    rain_1h_row = conn.execute(
        "SELECT COALESCE(SUM(rain), 0) FROM observations_1min WHERE observed_at > ? AND observed_at <= ?",
        (ts_1h_ago, latest_obs["observed_at"]),
    ).fetchone()
    rain_past_1h = round(float(rain_1h_row[0]), 2) if rain_1h_row else 0.0

    today_prefix = latest_obs["observed_at"][:10]
    today_stats = dict(
        conn.execute(
            """
            SELECT
                MIN(temp_out) AS temp_low,
                MAX(temp_out) AS temp_hi,
                MIN(humidity_out) AS hum_low,
                MAX(humidity_out) AS hum_hi,
                MAX(uv_index) AS uv_hi,
                MAX(solar_rad) AS solar_hi,
                ROUND(COALESCE(SUM(rain), 0), 2) AS rain_today
            FROM observations_1min
            WHERE observed_at LIKE ?
            """,
            (f"{today_prefix}%",),
        ).fetchone()
    )

    # 3. 讀取歷史配對小時數據 → 擬合六大模式 Linear MOS 動態權重集成、風速校正 & 跑嚴格因果回測
    paired_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM v_hourly_model_vs_actual ORDER BY hour_ts ASC"
        ).fetchall()
    ]
    ensemble = fit_ensemble_profiles(paired_rows)
    profile = ensemble["profiles"]["best_match"]
    wind_cal = fit_wind_calibration(paired_rows)
    backtest = run_walk_forward_backtest(paired_rows)

    # 4. 校正海平面氣壓並跑 Zambretti 短臨預報
    cal_pressure = (
        latest_obs["barometer"] - profile["global_pressure_bias"]
        if latest_obs["barometer"] is not None
        else None
    )
    zambretti = zambretti_forecast(
        pressure_msl=cal_pressure,
        delta_3h=delta_3h,
        month=latest_dt.month,
        wind_dir=latest_obs.get("wind_dir"),
    )

    # 5. 太陽輻射驟降偵測
    solar_drop = detect_solar_drop(conn, latest_obs["observed_at"])

    # 6. 產出未來 48 小時六大模式微氣候集成預報（各模式獨立即時錨定＋6 模式降雨共識＋風速校正）
    latest_om_issue_row = conn.execute(
        "SELECT MAX(issued_hour) FROM open_meteo_forecasts"
    ).fetchone()
    latest_om_issue = latest_om_issue_row[0] if latest_om_issue_row else None

    cur_hour_dt = latest_dt.replace(minute=0, second=0, microsecond=0)
    cur_hour_iso = cur_hour_dt.isoformat()

    # 計算「每個模式各自在此刻實測的即時殘差」，消除冷鋒初段起跑線差異造成的假性分歧
    cur_t_residual = 0.0
    cur_t_res_by_model: dict[str, float] = {}
    cur_h_res_by_model: dict[str, float] = {}
    if latest_om_issue:
        om_now_row = conn.execute(
            """
            SELECT temp_2m, humidity_2m, wind_dir_10m, cloud_cover,
                   ecmwf_ifs_temp, ecmwf_ifs_hum,
                   ecmwf_aifs_temp, ecmwf_aifs_hum,
                   jma_temp, jma_hum,
                   gfs_temp, gfs_hum,
                   icon_temp, icon_hum
            FROM open_meteo_forecasts
            WHERE issued_hour = ? AND target_time = ?
            """,
            (latest_om_issue, cur_hour_iso),
        ).fetchone()
        if om_now_row:
            now_ens_t, _, now_per_t, now_per_h, _, _ = compute_ensemble_base(
                row=dict(om_now_row),
                target_hour=cur_hour_dt.hour,
                wind_dir_deg=om_now_row["wind_dir_10m"],
                ensemble=ensemble,
                use_forecast_keys=True,
            )
            if now_ens_t is not None and latest_obs["temp_out"] is not None:
                cur_t_residual = float(latest_obs["temp_out"]) - now_ens_t
            if latest_obs["temp_out"] is not None:
                cur_t_res_by_model = {
                    mid: float(latest_obs["temp_out"]) - val
                    for mid, val in now_per_t.items()
                }
            if latest_obs["humidity_out"] is not None:
                cur_h_res_by_model = {
                    mid: float(latest_obs["humidity_out"]) - val
                    for mid, val in now_per_h.items()
                }

    forecast_48h: list[dict[str, Any]] = []
    if latest_om_issue:
        future_rows = conn.execute(
            """
            SELECT * FROM open_meteo_forecasts
            WHERE issued_hour = ? AND target_time > ?
            ORDER BY target_time ASC
            LIMIT 48
            """,
            (latest_om_issue, cur_hour_iso),
        ).fetchall()
        for r_row in future_rows:
            r = dict(r_row)
            t_dt = datetime.fromisoformat(r["target_time"])
            lead_h = max(1.0, (t_dt - cur_hour_dt).total_seconds() / 3600.0)
            decay = math.exp(-lead_h / 3.5)

            ens_t, ens_h, per_model_t, _, w_std_c, range_c = compute_ensemble_base(
                row=r,
                target_hour=t_dt.hour,
                wind_dir_deg=r.get("wind_dir_10m"),
                ensemble=ensemble,
                use_forecast_keys=True,
                per_model_t_resid=cur_t_res_by_model,
                per_model_h_resid=cur_h_res_by_model,
                decay=decay,
            )
            cor_temp = round(ens_t, 1) if ens_t is not None else None
            cor_hum = (
                int(round(_clamp(ens_h, 10.0, 100.0)))
                if ens_h is not None
                else None
            )

            rain_cons = compute_rain_consensus(r, ensemble)
            cal_wind = predict_wind_speed(r.get("wind_speed_10m"), r.get("wind_dir_10m"), wind_cal)
            w_label, w_icon = wmo_info(r["weather_code"])
            w_dir = deg_to_compass(r["wind_dir_10m"])
            forecast_48h.append(
                {
                    "time": r["target_time"],
                    "hour_label": t_dt.strftime("%m/%d %H:%M"),
                    "lead_hours": int(round(lead_h)),
                    "model_temp": _round_or_none(r["temp_2m"], 1),
                    "corrected_temp": cor_temp,
                    "ecmwf_ifs_temp": _round_or_none(r.get("ecmwf_ifs_temp"), 1),
                    "ecmwf_ifs_cal": _round_or_none(per_model_t.get("ecmwf_ifs"), 1),
                    "ecmwf_aifs_temp": _round_or_none(r.get("ecmwf_aifs_temp"), 1),
                    "ecmwf_aifs_cal": _round_or_none(per_model_t.get("ecmwf_aifs"), 1),
                    "icon_temp": _round_or_none(r.get("icon_temp"), 1),
                    "icon_cal": _round_or_none(per_model_t.get("icon"), 1),
                    "gfs_temp": _round_or_none(r.get("gfs_temp"), 1),
                    "gfs_cal": _round_or_none(per_model_t.get("gfs"), 1),
                    "jma_temp": _round_or_none(r.get("jma_temp"), 1),
                    "jma_cal": _round_or_none(per_model_t.get("jma"), 1),
                    "ensemble_std_c": w_std_c,
                    "ensemble_spread_c": range_c,
                    "temp_adjustment": _round_or_none(
                        cor_temp - r["temp_2m"] if (cor_temp is not None and r["temp_2m"] is not None) else None,
                        2,
                    ),
                    "model_hum": _round_or_none(r["humidity_2m"], 0),
                    "corrected_hum": cor_hum,
                    "raw_precip_prob": _round_or_none(r["precip_prob"], 0),
                    "precip_prob": rain_cons["rain_consensus_prob"],
                    "rain": rain_cons["rain_consensus_mm"],
                    "rain_consensus_mm": rain_cons["rain_consensus_mm"],
                    "rain_consensus_prob": rain_cons["rain_consensus_prob"],
                    "rain_models_agree": rain_cons["rain_models_agree"],
                    "rain_models_total": rain_cons["rain_models_total"],
                    "rain_consensus_label": rain_cons["rain_consensus_label"],
                    "wind_speed": cal_wind,
                    "model_wind_speed": _round_or_none(r["wind_speed_10m"], 1),
                    "wind_level": wind_level_zh(cal_wind),
                    "wind_dir": w_dir,
                    "cloud_cover": _round_or_none(r["cloud_cover"], 0),
                    "pressure_msl": _round_or_none(r["pressure_msl"], 1),
                    "weather_code": r["weather_code"],
                    "weather_label": w_label,
                    "weather_icon": w_icon,
                }
            )

    # 計算未來 24 小時多模式共識與預報信心指標（改用加權標準差 Weighted Std，避免單一離群模式誤報）
    stds_24h = [
        f["ensemble_std_c"] for f in forecast_48h[:24] if f.get("ensemble_std_c") is not None
    ]
    spreads_24h = [
        f["ensemble_spread_c"] for f in forecast_48h[:24] if f.get("ensemble_spread_c") is not None
    ]
    avg_std_24h = round(sum(stds_24h) / len(stds_24h), 2) if stds_24h else None
    max_std_24h = round(max(stds_24h), 2) if stds_24h else None
    avg_spread_24h = round(sum(spreads_24h) / len(spreads_24h), 2) if spreads_24h else None
    max_spread_24h = round(max(spreads_24h), 2) if spreads_24h else None
    n_models = len(ensemble["active_models"])

    if avg_std_24h is None:
        conf_level, conf_label, conf_desc = "medium", "單模式運行", "正累積多模式配對樣本"
    elif avg_std_24h < 0.55:
        conf_level = "high"
        conf_label = f"高 · {n_models} 大模式高度一致"
        conf_desc = f"未來 24 小時加權標準差僅 ±{avg_std_24h:.2f}°C（平均全距 {avg_spread_24h:.1f}°C），預報相當穩定"
    elif avg_std_24h < 0.90:
        conf_level = "medium"
        conf_label = "中 · 各模式略有分歧"
        conf_desc = f"未來 24 小時加權標準差 ±{avg_std_24h:.2f}°C（最大 ±{max_std_24h:.2f}°C），轉折時段留意更新"
    else:
        conf_level = "low"
        conf_label = "低 · 模式分歧較大"
        conf_desc = f"未來 24 小時加權標準差達 ±{avg_std_24h:.2f}°C（最大 ±{max_std_24h:.2f}°C），冷鋒或天氣轉折存在變數"

    ensemble_summary = {
        "active_models": ensemble["active_models"],
        "avg_std_24h_c": avg_std_24h,
        "max_std_24h_c": max_std_24h,
        "avg_spread_24h_c": avg_spread_24h,
        "max_spread_24h_c": max_spread_24h,
        "confidence_level": conf_level,
        "confidence_label": conf_label,
        "confidence_desc": conf_desc,
    }

    # 7. 讀取香港天文台分區對比、警告、本港預報與九天預報
    nearby_places = ["筲箕灣", "將軍澳", "香港天文台", "跑馬地", "赤柱"]
    regional_temps: list[dict[str, Any]] = []
    for place in nearby_places:
        row = conn.execute(
            """
            SELECT recorded_at, value FROM hko_regional_obs
            WHERE metric = 'temperature' AND place = ?
            ORDER BY recorded_at DESC LIMIT 1
            """,
            (place,),
        ).fetchone()
        if row:
            diff = (
                round(latest_obs["temp_out"] - row["value"], 1)
                if latest_obs["temp_out"] is not None
                else None
            )
            regional_temps.append(
                {
                    "place": place,
                    "temp": row["value"],
                    "recorded_at": row["recorded_at"],
                    "siusaiwan_diff": diff,
                }
            )

    eastern_rain_row = conn.execute(
        """
        SELECT recorded_at, value FROM hko_regional_obs
        WHERE metric = 'rainfall_1h' AND place = '東區'
        ORDER BY recorded_at DESC LIMIT 1
        """
    ).fetchone()
    eastern_hko_rain_1h = float(eastern_rain_row["value"]) if eastern_rain_row else None

    hko_status_row = conn.execute(
        "SELECT * FROM hko_current_status ORDER BY update_time DESC LIMIT 1"
    ).fetchone()
    hko_flw_row = conn.execute(
        "SELECT * FROM hko_local_forecasts ORDER BY update_time DESC LIMIT 1"
    ).fetchone()
    latest_fnd_ts_row = conn.execute(
        "SELECT MAX(update_time) FROM hko_nine_day_forecasts"
    ).fetchone()
    hko_fnd_rows: list[dict[str, Any]] = []
    sea_temp_np: float | None = None
    if latest_fnd_ts_row and latest_fnd_ts_row[0]:
        for r in conn.execute(
            """
            SELECT * FROM hko_nine_day_forecasts
            WHERE update_time = ?
            ORDER BY forecast_date ASC
            """,
            (latest_fnd_ts_row[0],),
        ).fetchall():
            d = dict(r)
            if sea_temp_np is None and d.get("sea_temp_north_point") is not None:
                sea_temp_np = d["sea_temp_north_point"]
            hko_fnd_rows.append(
                {
                    "date": d["forecast_date"],
                    "week": d["week"],
                    "temp_min": d["temp_min"],
                    "temp_max": d["temp_max"],
                    "rh_min": d["rh_min"],
                    "rh_max": d["rh_max"],
                    "psr": d["psr"],
                    "icon": d["forecast_icon"],
                    "wind": d["forecast_wind"],
                    "weather": d["forecast_weather"],
                }
            )

    # 8. 整理當前觀測物件
    dew_spread = (
        round(latest_obs["temp_out"] - latest_obs["dew_point"], 1)
        if latest_obs["temp_out"] is not None and latest_obs["dew_point"] is not None
        else None
    )
    if dew_spread is None:
        moisture_label = "—"
    elif dew_spread <= 1.5:
        moisture_label = "極潮濕／易起霧"
    elif dew_spread <= 3.0:
        moisture_label = "偏潮濕"
    elif dew_spread <= 6.0:
        moisture_label = "適中"
    else:
        moisture_label = "乾爽"

    wind_dir_code = latest_obs.get("wind_dir")
    current_obj = {
        "observed_at": latest_obs["observed_at"],
        "temp_out": latest_obs["temp_out"],
        "heat_index": latest_obs["heat_index"],
        "wind_chill": latest_obs["wind_chill"],
        "humidity_out": latest_obs["humidity_out"],
        "dew_point": latest_obs["dew_point"],
        "dew_point_spread": dew_spread,
        "moisture_label": moisture_label,
        "barometer_raw": latest_obs["barometer"],
        "barometer_msl": _round_or_none(cal_pressure, 1),
        "barometer_delta_3h": _round_or_none(delta_3h, 2),
        "wind_dir": wind_dir_code,
        "wind_dir_zh": WIND_DIR_ZH.get(wind_dir_code or "", "無風"),
        "wind_dir_deg": latest_obs.get("wind_dir_deg"),
        "wind_speed": latest_obs["wind_speed"],
        "wind_gust": latest_obs["wind_gust"],
        "wind_speed_10m": live_snap.get("wind_speed_10m"),
        "rain_rate": latest_obs["rain_rate"],
        "rain_past_1h": rain_past_1h,
        "rain_today": live_snap.get("rain_daily") if live_snap.get("rain_daily") is not None else today_stats["rain_today"],
        "solar_rad": latest_obs["solar_rad"],
        "uv_index": latest_obs["uv_index"],
        "today_high_temp": live_snap.get("temp_daily_hi") or today_stats["temp_hi"],
        "today_high_temp_time": live_snap.get("temp_daily_hi_time"),
        "today_low_temp": live_snap.get("temp_daily_low") or today_stats["temp_low"],
        "today_low_temp_time": live_snap.get("temp_daily_low_time"),
        "today_high_uv": live_snap.get("uv_daily_hi") or today_stats["uv_hi"],
        "today_high_solar": live_snap.get("solar_rad_daily_hi") or today_stats["solar_hi"],
    }

    # 9. 計算綜合降雨風險與出行建議
    nowcast_risk = compute_rain_risk_and_advice(
        current=current_obj,
        zambretti=zambretti,
        solar_drop=solar_drop,
        next_3h_forecasts=forecast_48h[:6],
        eastern_hko_rain_1h=eastern_hko_rain_1h,
        rain_past_1h=rain_past_1h,
    )

    # 10. 過去 24 小時逐小時實測曲線（供前端畫歷史走勢 + 對比）
    history_24h = [
        {
            "time": r["hour_ts"],
            "hour_label": datetime.fromisoformat(r["hour_ts"]).strftime("%m/%d %H:%M"),
            "actual_temp": r["actual_temp"],
            "model_temp": r["model_temp"],
            "actual_hum": r["actual_hum"],
            "actual_barometer": r["actual_barometer"],
            "actual_rain": r["actual_rain"],
            "actual_wind_speed": r["actual_wind_speed"],
            "actual_solar_rad": r["actual_solar_rad"],
        }
        for r in paired_rows[-24:]
    ]

    # 11. 統計資料庫筆數、未來 24 小時生活摘要、本月小西灣極值紀錄與夜空光害分析
    obs_count = conn.execute("SELECT COUNT(*) FROM observations_1min").fetchone()[0]
    daily_summary = build_daily_summary(
        current=current_obj,
        forecast_24h=forecast_48h[:24],
    )
    monthly_records = build_monthly_records(conn, latest_dt)

    light_pollution: dict[str, Any] | None = None
    try:
        light_pollution = build_light_pollution_panel(
            conn,
            latest_dt=latest_dt,
            current=current_obj,
            forecast_48h=forecast_48h,
        )
    except sqlite3.OperationalError:
        light_pollution = None

    return {
        "generated_at": generated_at,
        "station": {
            "name": "香港東區・小西灣（嶺南衡怡紀念中學氣象站）",
            "short_name": "小西灣",
            "latitude": 22.2644,
            "longitude": 114.2498,
            "elevation_m": 32,
            "observations_1min_count": obs_count,
            "paired_hours_count": profile["sample_hours"],
        },
        "current": current_obj,
        "daily_summary": daily_summary,
        "monthly_records": monthly_records,
        "nowcast": {
            "zambretti": zambretti,
            "solar_drop": solar_drop,
            "rain_risk": nowcast_risk,
        },
        "regional_comparison": {
            "temperatures": regional_temps,
            "eastern_district_rain_1h_mm": eastern_hko_rain_1h,
            "north_point_sea_temp_c": sea_temp_np,
        },
        "hko": {
            "status_updated_at": hko_status_row["update_time"] if hko_status_row else None,
            "icons": json.loads(hko_status_row["icon_codes"]) if hko_status_row else [],
            "warnings": json.loads(hko_status_row["warning_messages"]) if hko_status_row else [],
            "warnsum": json.loads(hko_status_row["warnsum_json"]) if hko_status_row else {},
            "local_forecast": {
                "update_time": hko_flw_row["update_time"],
                "period": hko_flw_row["forecast_period"],
                "general_situation": hko_flw_row["general_situation"],
                "desc": hko_flw_row["forecast_desc"],
                "outlook": hko_flw_row["outlook"],
            } if hko_flw_row else None,
            "nine_day_forecast": hko_fnd_rows,
        },
        "history_24h": history_24h,
        "forecast_48h": forecast_48h,
        "ensemble": ensemble_summary,
        "microclimate_profile": {
            "sample_hours": profile["sample_hours"],
            "window_hours_used": profile["window_hours_used"],
            "half_life_days": profile["half_life_days"],
            "global_temp_bias_c": round(profile["global_temp_bias"], 2),
            "global_hum_bias_pct": round(profile["global_hum_bias"], 1),
            "global_pressure_bias_hpa": round(profile["global_pressure_bias"], 2),
            "current_temp_residual_c": round(cur_t_residual, 2),
            "daytime_cloud_delta_c": round(profile.get("cloud_delta", 0.0), 2),
            "wind_calibration": wind_cal,
            "wind_regimes": profile["wind_regimes"],
            "hourly_curve": [
                {
                    "hour": h,
                    "label": f"{h:02d}:00",
                    "temp_bias_c": round(profile["hourly_temp_bias"][h], 2),
                    "hum_bias_pct": round(profile["hourly_hum_bias"][h], 1),
                }
                for h in range(24)
            ],
        },
        "backtest": backtest,
        "light_pollution": light_pollution,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Siu Sai Wan hybrid weather forecast engine and generate dashboard_data.json."
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to SQLite weather.db")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH, help="Output JSON path")
    parser.add_argument("--print-summary", action="store_true", help="Print key forecast & backtest results")
    args = parser.parse_args(argv)

    conn = sqlite3.connect(str(args.db))
    conn.row_factory = sqlite3.Row
    try:
        data = build_dashboard_data(conn)
    finally:
        conn.close()

    json_text = json.dumps(data, indent=2, ensure_ascii=False)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json_text, encoding="utf-8")
    print(f"[OK] Generated {args.out} ({args.out.stat().st_size:,} bytes)")

    web_dir = Path(__file__).resolve().parent.parent / "web"
    if web_dir.is_dir():
        web_out = web_dir / "data" / "dashboard_data.json"
        web_out.parent.mkdir(parents=True, exist_ok=True)
        web_out.write_text(json_text, encoding="utf-8")
        print(f"[OK] Synced    {web_out}")

    if args.print_summary:
        cur = data["current"]
        nc = data["nowcast"]
        ens = data.get("ensemble", {})
        print(f"\n=== 小西灣實況 ({cur['observed_at']}) ===")
        print(
            f"氣溫 {cur['temp_out']}°C | 濕度 {cur['humidity_out']}% | 露點 {cur['dew_point']}°C ({cur['moisture_label']}) | "
            f"校正氣壓 {cur['barometer_msl']} hPa ({nc['zambretti']['trend']['arrow']} {cur['barometer_delta_3h']} hPa/3h)"
        )
        print(f"Zambretti 短臨預報：{nc['zambretti']['summary']}（級別 {nc['zambretti']['z_score']}/26）")
        print(f"降雨風險：{nc['rain_risk']['score']}/100 — {nc['rain_risk']['level_label']}")
        for tip in nc["rain_risk"]["tips"]:
            print(f"  {tip}")

        if ens:
            w_str = " | ".join(
                f"{m['short_label']} {m['weight_pct']}% (cal MAE {m['cal_temp_mae_c']}°C)"
                for m in ens.get("active_models", [])
            )
            print(f"\n=== 多模式動態集成與預報信心 ===")
            print(f"權重分配：{w_str}")
            print(f"預報信心：{ens.get('confidence_label')}（{ens.get('confidence_desc')}）")

        print("\n=== 未來 6 小時多模式微氣候集成預報 ===")
        for f in data["forecast_48h"][:6]:
            ifs_s = f"IFS={f['ecmwf_ifs_cal']}°C" if f.get("ecmwf_ifs_cal") is not None else ""
            aifs_s = f"AIFS={f['ecmwf_aifs_cal']}°C" if f.get("ecmwf_aifs_cal") is not None else ""
            print(
                f"  +{f['lead_hours']:2d}h ({f['hour_label']}) | "
                f"集成修正 {f['corrected_temp']:4.1f}°C (原BM {f['model_temp']:4.1f}°C {ifs_s} {aifs_s}) | "
                f"濕度 {f['corrected_hum']}% | 降雨機率 {int(f['precip_prob'] or 0):2d}% | {f['weather_icon']} {f['weather_label']}"
            )

        print("\n=== 嚴格因果滾動回測（Raw Open-Meteo vs. 多模式小西灣集成版） ===")
        bt = data["backtest"]
        if bt.get("evaluated"):
            for h in bt["horizons"]:
                print(
                    f"  +{h['lead_hours']:2d}h (n={h['samples']:3d}) | "
                    f"氣溫 MAE: {h['temp_raw_mae_c']:.2f}°C -> {h['temp_corrected_mae_c']:.2f}°C "
                    f"({h['temp_mae_improvement_pct']:+.1f}%) | "
                    f"濕度 MAE: {h['hum_raw_mae_pct']:.1f}% -> {h['hum_corrected_mae_pct']:.1f}%"
                )

    return 0


if __name__ == "__main__":
    sys.exit(main())
