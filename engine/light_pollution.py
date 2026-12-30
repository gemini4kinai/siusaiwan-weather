"""Light Pollution & Night-Sky Optical Environment Engine for Siu Sai Wan (LHYMSS).

Combines:
  - LHYMSS Siu Sai Wan weather station observations (humidity, dew point, wind, rain)
  - HKO 10-minute mean visibility (LTMV: Sai Wan Ho, Central, Waglan Island, CLK)
  - HKO sunrise/sunset (SRS) & moonrise/moonset (MRS) + synodic moon phase
  - EPD hourly AQHI across 18 Hong Kong monitoring stations (focus: Eastern)
  - Open-Meteo cloud cover, PM2.5, PM10, and Aerosol Optical Depth (AOD 550nm)
  - HyD public lamp post inventory (~145k posts) & DPO smart lampposts

Zero external dependencies (Python standard library only).
"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

HKT = timezone(timedelta(hours=8))

# Known New Moon epoch: 2000-01-06 18:14 UTC (JD 2451550.2597)
NEW_MOON_EPOCH_UTC = datetime(2000, 1, 6, 18, 14, 0, tzinfo=timezone.utc)
SYNODIC_MONTH_DAYS = 29.53058867

AQHI_RISK_ZH: dict[str, str] = {
    "Low": "低",
    "Moderate": "中",
    "High": "高",
    "Very High": "甚高",
    "Serious": "嚴重",
}


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _round_or_none(val: float | None, digits: int = 1) -> float | None:
    return round(val, digits) if val is not None else None


def compute_moon_phase(dt: datetime) -> dict[str, Any]:
    """Compute moon age, illuminated fraction (0-100%), and Chinese phase label."""
    dt_utc = dt.astimezone(timezone.utc)
    days_since = (dt_utc - NEW_MOON_EPOCH_UTC).total_seconds() / 86400.0
    age = days_since % SYNODIC_MONTH_DAYS
    phase_frac = age / SYNODIC_MONTH_DAYS  # 0 = New, 0.5 = Full
    illum_pct = round(0.5 * (1.0 - math.cos(2.0 * math.pi * phase_frac)) * 100.0, 1)

    if age < 1.85 or age >= 27.68:
        label, icon = "新月（朔）", "🌑"
    elif age < 5.54:
        label, icon = "蛾眉月", "🌒"
    elif age < 9.23:
        label, icon = "上弦月", "🌓"
    elif age < 12.92:
        label, icon = "盈凸月", "🌔"
    elif age < 16.61:
        label, icon = "滿月（望）", "🌕"
    elif age < 20.30:
        label, icon = "虧凸月", "🌖"
    elif age < 23.99:
        label, icon = "下弦月", "🌗"
    else:
        label, icon = "殘月", "🌘"

    return {
        "age_days": round(age, 1),
        "phase_fraction": round(phase_frac, 3),
        "illumination_pct": illum_pct,
        "label": label,
        "icon": icon,
    }


def _add_minutes_hhmm(hhmm: str | None, minutes: int) -> str | None:
    if not hhmm or ":" not in hhmm:
        return None
    try:
        h, m = map(int, hhmm.split(":")[:2])
        total = (h * 60 + m + minutes) % (24 * 60)
        return f"{total // 60:02d}:{total % 60:02d}"
    except ValueError:
        return None


def compute_scattering_and_stargazing(
    *,
    cloud_cover: float | None,
    humidity: float | None,
    dew_spread: float | None,
    visibility_km: float | None,
    eastern_aqhi: int | None,
    aod: float | None,
    pm25: float | None,
    rain_mm: float | None,
    precip_prob: float | None,
    moon_illum_pct: float,
) -> dict[str, Any]:
    """Compute physical light-pollution scattering index (0-100) & stargazing score (0-100).

    Components of Light Pollution Scattering Amplification Index (0 = clearest dry air,
    100 = extreme urban skyglow amplification by cloud reflection & haze):
      1. Cloud reflection (0..40 pts): low/mid cloud cover strongly reflects urban ALAN.
      2. Humidity / Mie scattering (0..25 pts): water vapor swells aerosols (HK R ~ 0.68).
      3. Aerosol & visibility (0..25 pts): Sai Wan Ho visibility + Eastern AQHI + AOD/PM2.5.
      4. Precipitation / fog washout (0..10 pts): active rain or heavy rain probability.
    """
    # 1. Cloud reflection (0..40)
    cc = float(cloud_cover) if cloud_cover is not None else 40.0
    cloud_pts = round(_clamp(cc / 100.0, 0.0, 1.0) * 40.0, 1)

    # 2. Humidity / Mie scattering (0..25)
    rh = float(humidity) if humidity is not None else 70.0
    hum_norm = _clamp((rh - 45.0) / 50.0, 0.0, 1.0)
    hum_pts = hum_norm * 20.0
    if dew_spread is not None and dew_spread <= 2.5:
        hum_pts += _clamp((2.5 - dew_spread) / 2.5, 0.0, 1.0) * 5.0
    hum_pts = round(_clamp(hum_pts, 0.0, 25.0), 1)

    # 3. Aerosol & Visibility (0..25)
    aero_subscores: list[float] = []
    if visibility_km is not None:
        # >= 25 km -> 0.0; <= 5 km -> 1.0
        aero_subscores.append(_clamp((25.0 - float(visibility_km)) / 20.0, 0.0, 1.0))
    if eastern_aqhi is not None:
        # AQHI 2 -> 0.12, AQHI 4 -> 0.37, AQHI 7 -> 0.75, AQHI 9+ -> 1.0
        aero_subscores.append(_clamp((float(eastern_aqhi) - 1.0) / 8.0, 0.0, 1.0))
    if aod is not None:
        # AOD 0.08 -> ~0, AOD 0.60+ -> 1.0
        aero_subscores.append(_clamp((float(aod) - 0.08) / 0.52, 0.0, 1.0))
    elif pm25 is not None:
        aero_subscores.append(_clamp((float(pm25) - 8.0) / 52.0, 0.0, 1.0))

    aero_norm = sum(aero_subscores) / len(aero_subscores) if aero_subscores else 0.35
    aerosol_pts = round(_clamp(aero_norm, 0.0, 1.0) * 25.0, 1)

    # 4. Rain / Fog penalty (0..10)
    rain_pts = 0.0
    if rain_mm is not None and rain_mm > 0.0:
        rain_pts = 10.0 if rain_mm >= 1.0 else 6.0
    elif precip_prob is not None and precip_prob >= 40.0:
        rain_pts = round(_clamp((float(precip_prob) - 35.0) / 55.0, 0.0, 1.0) * 8.0, 1)

    scattering_index = int(round(_clamp(cloud_pts + hum_pts + aerosol_pts + rain_pts, 0.0, 100.0)))

    if scattering_index >= 70:
        scat_level, scat_label = "high", "高度放大"
    elif scattering_index >= 45:
        scat_level, scat_label = "medium", "中度散射"
    else:
        scat_level, scat_label = "low", "低度散射"

    # Stargazing score (0-100): penalizes clouds, haze, rain, and moonlight
    moon_penalty = round(_clamp(moon_illum_pct / 100.0, 0.0, 1.0) * 18.0, 1)
    stargazing_score = int(round(_clamp(100.0 - scattering_index * 0.85 - moon_penalty, 0.0, 100.0)))

    if stargazing_score >= 70:
        star_level, star_label = "good", "良好（適合觀星）"
    elif stargazing_score >= 45:
        star_level, star_label = "moderate", "尚可（可見亮星與行星）"
    else:
        star_level, star_label = "poor", "欠佳（受雲霧或強光散射影響）"

    # Estimated coastal Eastern HK urban zenith brightness model (mag/arcsec^2)
    # Reference baseline from HKU NSN urban/coastal eastern HK: ~18.2 on crisp clear dry nights,
    # dropping ~2.2 mag/arcsec^2 under heavy cloud reflection & urban haze.
    est_nsb = round(18.35 - (cloud_pts / 40.0) * 1.85 - (hum_pts / 25.0) * 0.45 - (aerosol_pts / 25.0) * 0.40, 2)
    est_nsb = _clamp(est_nsb, 15.4, 18.6)
    if est_nsb >= 18.0:
        bortle_label = "Bortle 7–8 級（港島東海旁市郊過渡）"
    elif est_nsb >= 17.0:
        bortle_label = "Bortle 8 級（香港典型市區夜空）"
    else:
        bortle_label = "Bortle 9 級（雲霧反射強化市區光害）"

    return {
        "scattering_index": scattering_index,
        "scattering_level": scat_level,
        "scattering_label": scat_label,
        "stargazing_score": stargazing_score,
        "stargazing_level": star_level,
        "stargazing_label": star_label,
        "estimated_nsb_mag": round(est_nsb, 2),
        "bortle_reference": bortle_label,
        "breakdown": {
            "cloud_reflection": {"score": cloud_pts, "max": 40, "value_pct": _round_or_none(cloud_cover, 0)},
            "humidity_mie": {"score": hum_pts, "max": 25, "value_pct": _round_or_none(humidity, 0)},
            "aerosol_visibility": {
                "score": aerosol_pts,
                "max": 25,
                "visibility_km": _round_or_none(visibility_km, 1),
                "eastern_aqhi": eastern_aqhi,
                "aod": _round_or_none(aod, 2),
                "pm2_5": _round_or_none(pm25, 1),
            },
            "rain_fog": {"score": rain_pts, "max": 10},
            "moonlight_penalty": moon_penalty,
        },
    }


def _build_insights(
    *,
    current_eval: dict[str, Any],
    current: dict[str, Any],
    vis_swh: float | None,
    eastern_aqhi: int | None,
    aod: float | None,
    cloud_cover: float | None,
    moon: dict[str, Any],
    lampposts: dict[str, Any] | None,
    best_window: dict[str, Any] | None,
) -> list[str]:
    tips: list[str] = []
    rh = current.get("humidity_out")
    if cloud_cover is not None and cloud_cover >= 65:
        tips.append(
            f"雲層偏厚（雲量約 {int(round(cloud_cover))}%），市區向上溢散的人造燈光易經雲底反射，令小西灣夜空明顯變亮。"
        )
    elif cloud_cover is not None and cloud_cover <= 25:
        tips.append(
            f"上空雲量偏少（約 {int(round(cloud_cover))}%），減少了雲層光害反射，有利觀察明亮恆星與行星。"
        )

    if rh is not None and rh >= 80:
        tips.append(
            f"本校氣象站錄得相對濕度 {int(round(rh))}%（偏潮濕），水氣會增強大氣米氏散射，使市區光害穹頂更明顯。"
        )
    elif rh is not None and rh <= 60:
        tips.append(
            f"本校實測相對濕度僅 {int(round(rh))}%（乾爽清澈），大氣水氣散射較低，夜空通透度表現較佳。"
        )

    if vis_swh is not None:
        if vis_swh >= 15:
            tips.append(f"鄰近的西灣河站 10 分鐘平均能見度達 {vis_swh:.0f} 公里，大氣光學透明度良好。")
        elif vis_swh < 10:
            tips.append(f"西灣河站能見度降至 {vis_swh:.1f} 公里，煙霞或薄霧會顯著放大周邊街燈與樓宇泛光。")

    if eastern_aqhi is not None and aod is not None:
        tips.append(
            f"環保署東區 AQHI 為 {eastern_aqhi}，小西灣氣溶膠光學厚度（AOD）約 {aod:.2f}，可同步追蹤懸浮粒子對夜空散射的貢獻。"
        )

    if best_window:
        tips.append(
            f"今夜推算最佳低光害散射時段：{best_window['label']}（觀星評分 {best_window['stargazing_score']}/100）；晚上 23:00《戶外燈光約章》熄燈後背景人造光通常進一步下降。"
        )
    elif moon["illumination_pct"] >= 70:
        tips.append(
            f"目前月相為{moon['label']}（照明率 {moon['illumination_pct']:.0f}%），自然月光偏強，深空天體對比度會略為下降。"
        )

    if lampposts and lampposts.get("siusaiwan_nearby"):
        nb = lampposts["siusaiwan_nearby"]
        tips.append(
            f"根據路政署開放數據，本校半徑 1 公里內共有 {nb['within_1km']:,} 支公共街燈（密度 {nb['density_1km_per_km2']:.0f} 支/km²），遠低於油尖旺等核心商業區。"
        )

    return tips[:5]


def build_light_pollution_panel(
    conn: sqlite3.Connection,
    *,
    latest_dt: datetime,
    current: dict[str, Any],
    forecast_48h: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble the complete light_pollution JSON section for dashboard_data.json."""
    # 1. Latest HKO Visibility stations
    vis_ts_row = conn.execute(
        "SELECT MAX(recorded_at) AS max_ts FROM hko_visibility_obs"
    ).fetchone()
    vis_updated_at = vis_ts_row["max_ts"] if vis_ts_row else None
    vis_stations: list[dict[str, Any]] = []
    vis_swh: float | None = None
    if vis_updated_at:
        for r in conn.execute(
            """
            SELECT station, visibility_km, raw_text
            FROM hko_visibility_obs
            WHERE recorded_at = ?
            ORDER BY CASE station
                WHEN '西灣河' THEN 1
                WHEN '橫瀾島' THEN 2
                WHEN '中環' THEN 3
                ELSE 4
            END
            """,
            (vis_updated_at,),
        ).fetchall():
            item = {
                "station": r["station"],
                "visibility_km": r["visibility_km"],
                "raw_text": r["raw_text"],
                "is_nearest": r["station"] == "西灣河",
            }
            vis_stations.append(item)
            if r["station"] == "西灣河":
                vis_swh = r["visibility_km"]

    # 2. Latest EPD AQHI stations
    aqhi_ts_row = conn.execute(
        "SELECT MAX(recorded_at) AS max_ts FROM epd_aqhi_obs"
    ).fetchone()
    aqhi_updated_at = aqhi_ts_row["max_ts"] if aqhi_ts_row else None
    aqhi_stations: list[dict[str, Any]] = []
    eastern_aqhi: int | None = None
    eastern_risk_zh: str | None = None
    if aqhi_updated_at:
        for r in conn.execute(
            """
            SELECT station, station_zh, station_type, aqhi, aqhi_text, health_risk
            FROM epd_aqhi_obs
            WHERE recorded_at = ?
            ORDER BY
                CASE station
                    WHEN 'Eastern' THEN 1
                    WHEN 'Tseung Kwan O' THEN 2
                    WHEN 'Causeway Bay' THEN 3
                    WHEN 'Southern' THEN 4
                    WHEN 'Kwun Tong' THEN 5
                    WHEN 'Central/Western' THEN 6
                    WHEN 'Central' THEN 7
                    WHEN 'Mong Kok' THEN 8
                    ELSE 20
                END,
                aqhi DESC
            """,
            (aqhi_updated_at,),
        ).fetchall():
            risk_zh = AQHI_RISK_ZH.get(r["health_risk"], r["health_risk"] or "--")
            item = {
                "station": r["station"],
                "station_zh": r["station_zh"],
                "station_type": r["station_type"],
                "aqhi": r["aqhi"],
                "aqhi_text": r["aqhi_text"],
                "health_risk": r["health_risk"],
                "health_risk_zh": risk_zh,
                "is_local": r["station"] == "Eastern",
            }
            aqhi_stations.append(item)
            if r["station"] == "Eastern":
                eastern_aqhi = r["aqhi"]
                eastern_risk_zh = risk_zh

    # 3. Open-Meteo Air Quality (PM2.5, PM10, AOD) map by target_time
    aq_rows = conn.execute(
        """
        SELECT target_time, pm2_5, pm10, aerosol_optical_depth, dust
        FROM air_quality_hourly
        ORDER BY target_time ASC
        """
    ).fetchall()
    aq_by_hour: dict[str, dict[str, Any]] = {r["target_time"]: dict(r) for r in aq_rows}

    cur_hour_key = latest_dt.replace(minute=0, second=0, microsecond=0).isoformat()
    cur_aq = aq_by_hour.get(cur_hour_key)
    if cur_aq is None and aq_rows:
        # Nearest available AQ hour
        cur_aq = min(
            (dict(r) for r in aq_rows),
            key=lambda x: abs(
                (datetime.fromisoformat(x["target_time"]) - latest_dt).total_seconds()
            ),
        )

    # Current cloud cover from nearest forecast_48h or open_meteo_forecasts
    cur_cloud: float | None = None
    om_cur = conn.execute(
        """
        SELECT cloud_cover FROM open_meteo_forecasts
        WHERE target_time = ?
        ORDER BY ABS(lead_hours) ASC, issued_hour DESC
        LIMIT 1
        """,
        (cur_hour_key,),
    ).fetchone()
    if om_cur and om_cur["cloud_cover"] is not None:
        cur_cloud = float(om_cur["cloud_cover"])
    elif forecast_48h:
        cur_cloud = forecast_48h[0].get("cloud_cover")

    # 4. HKO Astronomy (today & tomorrow) + Moon Phase
    today_str = latest_dt.date().isoformat()
    tomorrow_str = (latest_dt.date() + timedelta(days=1)).isoformat()
    astro_today_row = conn.execute(
        "SELECT * FROM hko_astronomy_daily WHERE obs_date = ?",
        (today_str,),
    ).fetchone()
    astro_tmr_row = conn.execute(
        "SELECT * FROM hko_astronomy_daily WHERE obs_date = ?",
        (tomorrow_str,),
    ).fetchone()

    moon_info = compute_moon_phase(latest_dt)
    sunset_today = astro_today_row["sunset"] if astro_today_row else "17:50"
    sunrise_today = astro_today_row["sunrise"] if astro_today_row else "07:00"
    astro_twilight_end = _add_minutes_hhmm(sunset_today, 78)
    astro_twilight_start = _add_minutes_hhmm(sunrise_today, -78)

    # Determine current sky phase
    cur_hhmm = latest_dt.strftime("%H:%M")
    if sunrise_today and sunset_today and sunrise_today <= cur_hhmm < sunset_today:
        sky_phase = "日間（展示大氣光學條件與今夜預測）"
        is_currently_night = False
    elif sunset_today and astro_twilight_end and sunset_today <= cur_hhmm < astro_twilight_end:
        sky_phase = "暮光過渡期（天色漸暗）"
        is_currently_night = True
    elif cur_hhmm >= "23:00" or (sunrise_today and cur_hhmm < sunrise_today):
        sky_phase = "深夜低燈光時段（《戶外燈光約章》23:00 熄燈後）"
        is_currently_night = True
    else:
        sky_phase = "夜間市區亮燈高峰期（19:00–23:00）"
        is_currently_night = True

    astronomy = {
        "date": today_str,
        "sunrise": sunrise_today,
        "sun_transit": astro_today_row["sun_transit"] if astro_today_row else None,
        "sunset": sunset_today,
        "astro_twilight_end": astro_twilight_end,
        "astro_twilight_start": astro_twilight_start,
        "moonrise": astro_today_row["moonrise"] if astro_today_row else None,
        "moon_transit": astro_today_row["moon_transit"] if astro_today_row else None,
        "moonset": astro_today_row["moonset"] if astro_today_row else None,
        "tomorrow_sunrise": astro_tmr_row["sunrise"] if astro_tmr_row else None,
        "tomorrow_sunset": astro_tmr_row["sunset"] if astro_tmr_row else None,
        "charter_lights_off": "23:00",
        "moon_phase": moon_info,
        "sky_phase": sky_phase,
        "is_currently_night": is_currently_night,
    }

    # 5. Current optical evaluation
    current_eval = compute_scattering_and_stargazing(
        cloud_cover=cur_cloud,
        humidity=current.get("humidity_out"),
        dew_spread=current.get("dew_point_spread"),
        visibility_km=vis_swh,
        eastern_aqhi=eastern_aqhi,
        aod=cur_aq["aerosol_optical_depth"] if cur_aq else None,
        pm25=cur_aq["pm2_5"] if cur_aq else None,
        rain_mm=current.get("rain_past_1h"),
        precip_prob=forecast_48h[0].get("precip_prob") if forecast_48h else None,
        moon_illum_pct=moon_info["illumination_pct"],
    )

    # 6. Next 24h hourly optical & night-sky timeline
    timeline_24h: list[dict[str, Any]] = []
    sunset_h = int((sunset_today or "18:00").split(":")[0])
    sunrise_h = int((sunrise_today or "07:00").split(":")[0])

    for f in forecast_48h[:24]:
        t_iso = f["time"]
        t_dt = datetime.fromisoformat(t_iso)
        h_int = t_dt.hour
        is_night = h_int >= sunset_h or h_int < sunrise_h
        aq_h = aq_by_hour.get(t_iso)
        ev = compute_scattering_and_stargazing(
            cloud_cover=f.get("cloud_cover"),
            humidity=f.get("corrected_hum") if f.get("corrected_hum") is not None else f.get("model_hum"),
            dew_spread=None,
            visibility_km=vis_swh if f.get("lead_hours", 99) <= 2 else None,
            eastern_aqhi=eastern_aqhi if f.get("lead_hours", 99) <= 2 else None,
            aod=aq_h["aerosol_optical_depth"] if aq_h else (cur_aq["aerosol_optical_depth"] if cur_aq else None),
            pm25=aq_h["pm2_5"] if aq_h else (cur_aq["pm2_5"] if cur_aq else None),
            rain_mm=f.get("model_rain"),
            precip_prob=f.get("precip_prob"),
            moon_illum_pct=moon_info["illumination_pct"],
        )
        timeline_24h.append(
            {
                "time": t_iso,
                "hour_label": t_dt.strftime("%H:%M"),
                "day_hour_label": t_dt.strftime("%m/%d %H:%M"),
                "is_night": is_night,
                "is_post_charter": is_night and (h_int >= 23 or h_int < sunrise_h),
                "cloud_cover": _round_or_none(f.get("cloud_cover"), 0),
                "humidity": _round_or_none(
                    f.get("corrected_hum") if f.get("corrected_hum") is not None else f.get("model_hum"),
                    0,
                ),
                "pm2_5": _round_or_none(aq_h["pm2_5"], 1) if aq_h else None,
                "aod": _round_or_none(aq_h["aerosol_optical_depth"], 2) if aq_h else None,
                "precip_prob": _round_or_none(f.get("precip_prob"), 0),
                "scattering_index": ev["scattering_index"],
                "stargazing_score": ev["stargazing_score"],
                "estimated_nsb_mag": ev["estimated_nsb_mag"],
            }
        )

    # Best nighttime window from upcoming 24h
    night_slots = [x for x in timeline_24h if x["is_night"]]
    best_window: dict[str, Any] | None = None
    if night_slots:
        best_slot = max(night_slots, key=lambda x: (x["stargazing_score"], 1 if x["is_post_charter"] else 0))
        best_window = {
            "time": best_slot["time"],
            "label": best_slot["day_hour_label"],
            "stargazing_score": best_slot["stargazing_score"],
            "scattering_index": best_slot["scattering_index"],
            "cloud_cover": best_slot["cloud_cover"],
            "humidity": best_slot["humidity"],
            "is_post_charter": best_slot["is_post_charter"],
        }

    # 7. Historical paired Siu Sai Wan weather vs optical environment (last 24h from view)
    paired_history: list[dict[str, Any]] = []
    for r in conn.execute(
        """
        SELECT hour_ts, is_night_hour, actual_temp, actual_hum, actual_wind_speed,
               cloud_cover, swh_visibility_km, eastern_aqhi,
               epd_eastern_pm2_5, model_pm2_5, aerosol_optical_depth,
               cwb_sky_luma, vpb_sky_luma, kp_grass_temp, kp_diffuse_fraction
        FROM v_hourly_night_environment
        ORDER BY hour_ts DESC
        LIMIT 24
        """
    ).fetchall():
        dt_h = datetime.fromisoformat(r["hour_ts"])
        paired_history.append(
            {
                "time": r["hour_ts"],
                "hour_label": dt_h.strftime("%m/%d %H:%M"),
                "is_night": bool(r["is_night_hour"]),
                "actual_hum": r["actual_hum"],
                "cloud_cover": r["cloud_cover"],
                "swh_visibility_km": r["swh_visibility_km"],
                "eastern_aqhi": r["eastern_aqhi"],
                "epd_pm2_5": _round_or_none(r["epd_eastern_pm2_5"], 1),
                "pm2_5": _round_or_none(r["model_pm2_5"], 1),
                "aod": _round_or_none(r["aerosol_optical_depth"], 2),
                "cwb_sky_luma": r["cwb_sky_luma"],
                "vpb_sky_luma": r["vpb_sky_luma"],
            }
        )
    paired_history.reverse()

    # 8. Continuous Ground-Truth & Causal Backtest Verification Panel
    backtest_verification = _build_optical_backtest(conn, latest_dt)

    # 9. HK Gov Static/Weekly Lighting Inventories (HyD Lamp Posts + DPO Smart Lampposts)
    lampposts: dict[str, Any] | None = None
    smart_lampposts: dict[str, Any] | None = None
    for row in conn.execute(
        "SELECT dataset_key, payload_json FROM hk_light_inventory"
    ).fetchall():
        try:
            parsed = json.loads(row["payload_json"])
        except json.JSONDecodeError:
            continue
        if row["dataset_key"] == "hyd_lamppost_summary":
            lampposts = parsed
        elif row["dataset_key"] == "dpo_smart_lamppost_summary":
            smart_lampposts = parsed

    # Prefer official EPD Eastern PM2.5 when available for display alongside Open-Meteo AOD
    latest_epd_pm25 = (backtest_verification.get("pm25_verification") or {}).get("latest_epd_pm2_5")
    display_pm25 = latest_epd_pm25 if latest_epd_pm25 is not None else (_round_or_none(cur_aq["pm2_5"], 1) if cur_aq else None)

    insights = _build_insights(
        current_eval=current_eval,
        current=current,
        vis_swh=vis_swh,
        eastern_aqhi=eastern_aqhi,
        aod=cur_aq["aerosol_optical_depth"] if cur_aq else None,
        cloud_cover=cur_cloud,
        moon=moon_info,
        lampposts=lampposts,
        best_window=best_window,
    )

    return {
        "current_assessment": current_eval,
        "astronomy": astronomy,
        "best_window_tonight": best_window,
        "visibility": {
            "updated_at": vis_updated_at,
            "sai_wan_ho_km": vis_swh,
            "stations": vis_stations,
        },
        "air_quality": {
            "aqhi_updated_at": aqhi_updated_at,
            "eastern_aqhi": eastern_aqhi,
            "eastern_risk_zh": eastern_risk_zh,
            "siusaiwan_pm2_5": display_pm25,
            "siusaiwan_pm2_5_source": "環保署東區實測" if latest_epd_pm25 is not None else "Open-Meteo 模型",
            "siusaiwan_pm10": _round_or_none(cur_aq["pm10"], 1) if cur_aq else None,
            "siusaiwan_aod": _round_or_none(cur_aq["aerosol_optical_depth"], 2) if cur_aq else None,
            "stations": aqhi_stations,
        },
        "timeline_24h": timeline_24h,
        "paired_history_24h": paired_history,
        "backtest_verification": backtest_verification,
        "lamppost_inventory": lampposts,
        "smart_lamppost_inventory": smart_lampposts,
        "insights": insights,
    }


def _build_optical_backtest(
    conn: sqlite3.Connection, latest_dt: datetime
) -> dict[str, Any]:
    """Build PM2.5 causal backtest, HKO sky camera photometry & grass/solar optical proxies."""
    # A. EPD Eastern actual PM2.5 vs Open-Meteo model PM2.5 (strict causal rolling bias calibration)
    paired_rows = conn.execute(
        """
        SELECT hour_ts, epd_eastern_pm2_5, model_pm2_5, actual_hum, actual_wind_speed
        FROM v_hourly_night_environment
        WHERE epd_eastern_pm2_5 IS NOT NULL AND model_pm2_5 IS NOT NULL
        ORDER BY hour_ts ASC
        """
    ).fetchall()

    latest_epd_row = conn.execute(
        """
        SELECT recorded_at, pm2_5, pm10, no2, o3
        FROM epd_pollutant_obs
        WHERE station = 'Eastern'
        ORDER BY recorded_at DESC
        LIMIT 1
        """
    ).fetchone()

    snap_runs_row = conn.execute(
        "SELECT COUNT(DISTINCT issued_hour) AS runs FROM air_quality_forecast_snapshots"
    ).fetchone()

    series: list[dict[str, Any]] = []
    raw_errs: list[float] = []
    cal_errs: list[float] = []
    signed_biases: list[float] = []  # actual - model

    ewma_ratio = 1.0
    last_actual: float | None = None
    alpha = 0.40  # ~2-hour exponential memory for rapid boundary-layer adaptation

    for i, r in enumerate(paired_rows):
        actual = float(r["epd_eastern_pm2_5"])
        model = float(r["model_pm2_5"])
        signed_err = actual - model
        raw_err = abs(signed_err)

        # Strictly causal: predict hour i using ONLY past observations (<= i-1)
        if i >= 2 and last_actual is not None:
            ratio_pred = model * _clamp(ewma_ratio, 0.35, 1.8)
            cal_pred = max(0.0, 0.55 * last_actual + 0.45 * ratio_pred)
            raw_errs.append(raw_err)
            cal_errs.append(abs(actual - cal_pred))
        else:
            cal_pred = model

        # Update causal state AFTER scoring hour i
        obs_ratio = actual / max(3.0, model)
        ewma_ratio = obs_ratio if i == 0 else (alpha * obs_ratio + (1.0 - alpha) * ewma_ratio)
        last_actual = actual
        signed_biases.append(signed_err)
        dt_h = datetime.fromisoformat(r["hour_ts"])
        series.append(
            {
                "time": r["hour_ts"],
                "hour_label": dt_h.strftime("%H:%M"),
                "day_hour_label": dt_h.strftime("%m/%d %H:%M"),
                "epd_pm2_5": round(actual, 1),
                "model_pm2_5": round(model, 1),
                "calibrated_pm2_5": round(cal_pred, 1),
                "actual_hum": r["actual_hum"],
            }
        )

    raw_mae = round(sum(raw_errs) / len(raw_errs), 2) if raw_errs else None
    cal_mae = round(sum(cal_errs) / len(cal_errs), 2) if cal_errs else None
    imp_pct = (
        round((raw_mae - cal_mae) / raw_mae * 100.0, 1)
        if raw_mae and cal_mae is not None and raw_mae > 0
        else None
    )
    mean_model_bias = (
        round(-sum(signed_biases) / len(signed_biases), 2) if signed_biases else None
    )

    pm25_verification = {
        "paired_hours": len(paired_rows),
        "evaluated_hours": len(cal_errs),
        "aq_snapshot_runs": int(snap_runs_row["runs"]) if snap_runs_row else 0,
        "latest_epd_at": latest_epd_row["recorded_at"] if latest_epd_row else None,
        "latest_epd_pm2_5": _round_or_none(latest_epd_row["pm2_5"], 1) if latest_epd_row else None,
        "latest_epd_pm10": _round_or_none(latest_epd_row["pm10"], 1) if latest_epd_row else None,
        "latest_epd_no2": _round_or_none(latest_epd_row["no2"], 1) if latest_epd_row else None,
        "latest_epd_o3": _round_or_none(latest_epd_row["o3"], 1) if latest_epd_row else None,
        "raw_mae_ugm3": raw_mae,
        "calibrated_mae_ugm3": cal_mae,
        "improvement_pct": imp_pct,
        "mean_model_bias_ugm3": mean_model_bias,
        "series_24h": series[-24:],
    }

    # B. HKO Weather Camera Upper-Sky Photometry (CWB, VPB, WGL, CP1)
    cam_latest: list[dict[str, Any]] = []
    for code, zh_name in (("CWB", "清水灣"), ("VPB", "太平山"), ("WGL", "橫瀾島"), ("CP1", "中環碼頭")):
        row = conn.execute(
            """
            SELECT recorded_at, camera_code, camera_zh, is_night,
                   sky_luma_mean, sky_luma_median, sky_luma_p90, rb_ratio, sky_std
            FROM hko_sky_camera_obs
            WHERE camera_code = ?
            ORDER BY recorded_at DESC
            LIMIT 1
            """,
            (code,),
        ).fetchone()
        if row:
            cam_latest.append(
                {
                    "camera_code": row["camera_code"],
                    "camera_zh": row["camera_zh"],
                    "recorded_at": row["recorded_at"],
                    "is_night": bool(row["is_night"]),
                    "sky_luma_median": row["sky_luma_median"],
                    "sky_luma_p90": row["sky_luma_p90"],
                    "rb_ratio": row["rb_ratio"],
                    "sky_std": row["sky_std"],
                }
            )

    cam_stats = conn.execute(
        """
        SELECT
            COUNT(*) AS total_frames,
            SUM(CASE WHEN is_night = 1 THEN 1 ELSE 0 END) AS night_frames,
            COUNT(DISTINCT CASE WHEN is_night = 1 THEN substr(recorded_at, 1, 13) END) AS night_hours
        FROM hko_sky_camera_obs
        """
    ).fetchone()

    # 23:00 Outdoor Lighting Charter drop check on urban-facing cameras (CWB & VPB)
    charter_row = conn.execute(
        """
        SELECT
            AVG(CASE WHEN CAST(substr(recorded_at, 12, 2) AS INTEGER) BETWEEN 19 AND 22 THEN sky_luma_median END) AS pre_23,
            AVG(CASE WHEN CAST(substr(recorded_at, 12, 2) AS INTEGER) IN (23, 0, 1, 2, 3) THEN sky_luma_median END) AS post_23,
            SUM(CASE WHEN CAST(substr(recorded_at, 12, 2) AS INTEGER) BETWEEN 19 AND 22 THEN 1 ELSE 0 END) AS pre_n,
            SUM(CASE WHEN CAST(substr(recorded_at, 12, 2) AS INTEGER) IN (23, 0, 1, 2, 3) THEN 1 ELSE 0 END) AS post_n
        FROM hko_sky_camera_obs
        WHERE is_night = 1 AND camera_code IN ('CWB', 'VPB')
        """
    ).fetchone()

    charter_effect: dict[str, Any] = {
        "evaluated": False,
        "pre_23_luma": None,
        "post_23_luma": None,
        "drop_pct": None,
    }
    if charter_row and charter_row["pre_23"] and charter_row["post_23"] and charter_row["pre_n"] >= 3 and charter_row["post_n"] >= 3:
        pre_v = float(charter_row["pre_23"])
        post_v = float(charter_row["post_23"])
        charter_effect = {
            "evaluated": True,
            "pre_23_luma": round(pre_v, 1),
            "post_23_luma": round(post_v, 1),
            "drop_pct": round((pre_v - post_v) / max(1.0, pre_v) * 100.0, 1),
        }

    sky_cameras = {
        "total_frames": int(cam_stats["total_frames"] or 0) if cam_stats else 0,
        "night_frames": int(cam_stats["night_frames"] or 0) if cam_stats else 0,
        "night_hours": int(cam_stats["night_hours"] or 0) if cam_stats else 0,
        "cameras": cam_latest,
        "charter_23_effect": charter_effect,
    }

    # C. HKO Grass Temperature (Night Radiative Cooling) & Direct/Diffuse Solar Radiation
    grass_row = conn.execute(
        """
        SELECT recorded_at, station, value
        FROM hko_optical_obs
        WHERE metric = 'grass_temp' AND station = '京士柏'
        ORDER BY recorded_at DESC
        LIMIT 1
        """
    ).fetchone()
    kp_air_row = conn.execute(
        """
        SELECT recorded_at, value
        FROM hko_regional_obs
        WHERE metric = 'temperature' AND place IN ('京士柏', '香港天文台')
        ORDER BY recorded_at DESC
        LIMIT 1
        """
    ).fetchone()

    grass_delta: float | None = None
    grass_sky_label = "日間暫無草溫（17:00–08:00 自動收集）"
    if grass_row and kp_air_row and grass_row["value"] is not None:
        grass_delta = round(float(kp_air_row["value"]) - float(grass_row["value"]), 1)
        if grass_delta >= 3.0:
            grass_sky_label = "晴朗強輻射冷卻（雲層薄／少雲）"
        elif grass_delta >= 1.5:
            grass_sky_label = "中等冷卻（局部薄雲）"
        else:
            grass_sky_label = "微弱冷卻（雲層較厚、光害反射強）"

    diff_row = conn.execute(
        """
        SELECT recorded_at, station, value
        FROM hko_optical_obs
        WHERE metric = 'diffuse_fraction' AND station = '京士柏'
        ORDER BY recorded_at DESC
        LIMIT 1
        """
    ).fetchone()
    diff_val = float(diff_row["value"]) if diff_row and diff_row["value"] is not None else None
    if diff_val is None:
        diff_label = "夜間無日照漫射量度"
    elif diff_val <= 0.30:
        diff_label = "晴朗直射為主（大氣通透）"
    elif diff_val <= 0.65:
        diff_label = "局部雲層或輕微氣溶膠散射"
    else:
        diff_label = "雲層／煙霞漫射為主"

    optical_proxies = {
        "grass_temp_c": _round_or_none(grass_row["value"], 1) if grass_row else None,
        "grass_recorded_at": grass_row["recorded_at"] if grass_row else None,
        "radiative_cooling_delta_c": grass_delta,
        "radiative_cooling_label": grass_sky_label,
        "diffuse_fraction": _round_or_none(diff_val, 2),
        "diffuse_fraction_pct": int(round(diff_val * 100)) if diff_val is not None else None,
        "diffuse_recorded_at": diff_row["recorded_at"] if diff_row else None,
        "diffuse_label": diff_label,
    }

    # D. Backtest Readiness Accumulation Counters
    vis_cnt = conn.execute(
        "SELECT COUNT(*) FROM hko_visibility_obs WHERE station = '西灣河'"
    ).fetchone()[0]
    grass_cnt = conn.execute(
        "SELECT COUNT(*) FROM hko_optical_obs WHERE metric = 'grass_temp'"
    ).fetchone()[0]

    readiness = [
        {
            "key": "epd_pm25",
            "label": "東區 PM2.5 實測 vs. 模型對照",
            "samples": len(paired_rows),
            "target": 168,
            "unit": "小時",
            "status": "已啟用因果回測" if len(cal_errs) >= 6 else "累積中",
        },
        {
            "key": "sky_cameras",
            "label": "天文台夜景天空光度（4 站）",
            "samples": sky_cameras["night_frames"],
            "target": 240,
            "unit": "幀夜景",
            "status": "已啟用分析" if sky_cameras["night_frames"] >= 24 else "今晚入夜起自動累積",
        },
        {
            "key": "visibility",
            "label": "西灣河 10 分鐘實測能見度",
            "samples": int(vis_cnt),
            "target": 288,
            "unit": "筆實測",
            "status": "持續每 10 分鐘入庫",
        },
        {
            "key": "grass_temp",
            "label": "夜間草溫輻射冷卻（雲量代理）",
            "samples": int(grass_cnt),
            "target": 120,
            "unit": "筆實測",
            "status": "每日 17:00–08:00 自動收集",
        },
    ]

    return {
        "pm25_verification": pm25_verification,
        "sky_cameras": sky_cameras,
        "optical_proxies": optical_proxies,
        "readiness": readiness,
    }

