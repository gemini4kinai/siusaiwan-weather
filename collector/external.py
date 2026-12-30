"""Fetchers and parsers for Hong Kong Observatory (HKO) and Open-Meteo APIs.

Coordinates target Lingnan Hang Yee Memorial Secondary School (Siu Sai Wan):
  lat = 22.2644, lon = 114.2498, elevation ~ 32 m.
"""

from __future__ import annotations

import csv
import email.utils
import io
import json
import logging
import math
import re
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

HKT = timezone(timedelta(hours=8))
USER_AGENT = "SiuSaiWanWeatherCollector/1.3 (+polite-weather-and-light-research)"

SIU_SAI_WAN_LAT = 22.2644
SIU_SAI_WAN_LON = 114.2498

HKO_ENDPOINTS: dict[str, str] = {
    "hko_rhrread": "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=rhrread&lang=tc",
    "hko_flw": "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=flw&lang=tc",
    "hko_fnd": "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=fnd&lang=tc",
    "hko_warnsum": "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=warnsum&lang=tc",
    "hko_ltmv": "https://data.weather.gov.hk/weatherAPI/opendata/opendata.php?dataType=LTMV&lang=tc&rformat=json",
}

EPD_AQHI_INDIVIDUAL_URL = "https://dashboard.data.gov.hk/api/aqhi-individual?format=json"
EPD_24H_POLLUTANT_XML_URL = "https://www.aqhi.gov.hk/epd/ddata/html/out/24pc_Eng.xml"
HKO_GRASS_TEMP_CSV_URL = (
    "https://data.weather.gov.hk/weatherAPI/hko_data/regional-weather/latest_1min_grass_uc.csv"
)
HKO_SOLAR_RAD_CSV_URL = (
    "https://data.weather.gov.hk/weatherAPI/hko_data/regional-weather/latest_1min_solar_uc.csv"
)
HKO_SKY_CAMERAS: list[tuple[str, str, str]] = [
    ("CWB", "清水灣", "https://www.hko.gov.hk/wxinfo/aws/hko_mica/cwb/latest_CWB.jpg"),
    ("VPB", "太平山", "https://www.hko.gov.hk/wxinfo/aws/hko_mica/vpb/latest_VPB.jpg"),
    ("WGL", "橫瀾島", "https://www.hko.gov.hk/wxinfo/aws/hko_mica/wgl/latest_WGL.jpg"),
    ("CP1", "中環碼頭", "https://www.hko.gov.hk/wxinfo/aws/hko_mica/cp1/latest_CP1.jpg"),
]
HYD_LAMPPOST_CSV_URL = "https://plis.hyd.gov.hk/datagovhk/plis/lamppost_tc.csv"
DPO_SMART_LAMPPOST_CSV_URL = (
    "https://www.digitalpolicy.gov.hk/open_data/smart_lampposts/"
    "summary_of_functions_on_smart_lampposts.csv"
)

# Official Hong Kong 18-district land areas (km^2, Lands Department)
HK_DISTRICT_AREA_KM2: dict[str, float] = {
    "中西區": 12.55,
    "灣仔": 10.64,
    "東區": 18.13,
    "南區": 38.84,
    "油尖旺": 6.99,
    "深水埗": 9.36,
    "九龍城": 10.02,
    "黃大仙": 9.30,
    "觀塘": 11.27,
    "葵青": 23.34,
    "荃灣": 61.94,
    "屯門": 82.89,
    "元朗": 138.46,
    "北區": 136.61,
    "大埔": 136.15,
    "沙田": 68.71,
    "西貢": 129.65,
    "離島": 176.97,
}

EPD_STATION_META: dict[str, tuple[str, str]] = {
    "Central/Western": ("中西區", "general"),
    "Southern": ("南區", "general"),
    "Eastern": ("東區", "general"),
    "Kwun Tong": ("觀塘", "general"),
    "Sham Shui Po": ("深水埗", "general"),
    "Kwai Chung": ("葵涌", "general"),
    "Tsuen Wan": ("荃灣", "general"),
    "Tseung Kwan O": ("將軍澳", "general"),
    "Yuen Long": ("元朗", "general"),
    "Tuen Mun": ("屯門", "general"),
    "Tung Chung": ("東涌", "general"),
    "Tai Po": ("大埔", "general"),
    "Sha Tin": ("沙田", "general"),
    "North": ("北區", "general"),
    "Tap Mun": ("塔門", "general"),
    "Causeway Bay": ("銅鑼灣", "roadside"),
    "Central": ("中環", "roadside"),
    "Mong Kok": ("旺角", "roadside"),
}

OPEN_METEO_HOURLY_VARS = [
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "apparent_temperature",
    "precipitation_probability",
    "precipitation",
    "rain",
    "weather_code",
    "pressure_msl",
    "cloud_cover",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "shortwave_radiation",
    "uv_index",
]

OPEN_METEO_MODELS = [
    "best_match",
    "ecmwf_ifs025",
    "ecmwf_aifs025_single",
    "jma_seamless",
    "gfs_seamless",
    "icon_seamless",
]

logger = logging.getLogger("collector.external")


def build_open_meteo_url(past_days: int = 0, forecast_days: int = 3) -> str:
    params = urllib.parse.urlencode(
        {
            "latitude": SIU_SAI_WAN_LAT,
            "longitude": SIU_SAI_WAN_LON,
            "models": ",".join(OPEN_METEO_MODELS),
            "hourly": ",".join(OPEN_METEO_HOURLY_VARS),
            "timezone": "Asia/Hong_Kong",
            "past_days": past_days,
            "forecast_days": forecast_days,
        }
    )
    return f"https://api.open-meteo.com/v1/forecast?{params}"


def fetch_json(url: str, timeout: int = 20, retries: int = 3) -> Any:
    """Fetch JSON from an HTTP endpoint with retries and polite backoff."""
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_err = exc
            if attempt < retries:
                sleep_s = 2 ** attempt
                logger.warning(
                    "JSON fetch failed (%d/%d) for %s: %s; retrying in %ds",
                    attempt,
                    retries,
                    url,
                    exc,
                    sleep_s,
                )
                time.sleep(sleep_s)
    raise RuntimeError(f"Failed to fetch JSON from {url} after {retries} attempts: {last_err}")


def parse_open_meteo_forecast(
    payload: dict[str, Any],
    *,
    source: str,
    fetched_at: str,
    issued_dt: datetime | None = None,
) -> list[dict[str, Any]]:
    """Convert multi-model Open-Meteo hourly JSON payload into rows keyed by (issued_hour, target_time)."""
    hourly = payload.get("hourly") or {}
    times: list[str] = hourly.get("time") or []
    if not times:
        return []

    if issued_dt is None:
        issued_dt = datetime.fromisoformat(fetched_at).astimezone(HKT)
    issued_hour_dt = issued_dt.replace(minute=0, second=0, microsecond=0)
    issued_hour = issued_hour_dt.isoformat()

    def col(key: str, model_suffix: str | None = "best_match") -> list[Any]:
        if model_suffix:
            suffixed = hourly.get(f"{key}_{model_suffix}")
            if isinstance(suffixed, list):
                return suffixed
        vals = hourly.get(key)
        return vals if isinstance(vals, list) else [None] * len(times)

    temp = col("temperature_2m")
    hum = col("relative_humidity_2m")
    dew = col("dew_point_2m")
    app = col("apparent_temperature")
    pprob = col("precipitation_probability")
    precip = col("precipitation")
    rain = col("rain")
    wcode = col("weather_code")
    press = col("pressure_msl")
    cloud = col("cloud_cover")
    wspd = col("wind_speed_10m")
    wdir = col("wind_direction_10m")
    wgst = col("wind_gusts_10m")
    srad = col("shortwave_radiation")
    uv = col("uv_index")

    ifs_temp = col("temperature_2m", "ecmwf_ifs025")
    ifs_hum = col("relative_humidity_2m", "ecmwf_ifs025")
    ifs_rain = col("rain", "ecmwf_ifs025")
    aifs_temp = col("temperature_2m", "ecmwf_aifs025_single")
    aifs_hum = col("relative_humidity_2m", "ecmwf_aifs025_single")
    aifs_rain = col("rain", "ecmwf_aifs025_single")
    jma_temp = col("temperature_2m", "jma_seamless")
    jma_hum = col("relative_humidity_2m", "jma_seamless")
    jma_rain = col("rain", "jma_seamless")
    gfs_temp = col("temperature_2m", "gfs_seamless")
    gfs_hum = col("relative_humidity_2m", "gfs_seamless")
    gfs_rain = col("rain", "gfs_seamless")
    icon_temp = col("temperature_2m", "icon_seamless")
    icon_hum = col("relative_humidity_2m", "icon_seamless")
    icon_rain = col("rain", "icon_seamless")

    rows: list[dict[str, Any]] = []
    for i, raw_t in enumerate(times):
        # Open-Meteo returns local HKT timestamps like "2026-12-15T23:00"
        target_dt = datetime.fromisoformat(raw_t).replace(tzinfo=HKT)
        lead_hours = int(round((target_dt - issued_hour_dt).total_seconds() / 3600.0))
        rows.append(
            {
                "issued_hour": issued_hour,
                "target_time": target_dt.isoformat(),
                "lead_hours": lead_hours,
                "temp_2m": temp[i],
                "humidity_2m": hum[i],
                "dew_point_2m": dew[i],
                "apparent_temp": app[i],
                "precip_prob": pprob[i],
                "precipitation": precip[i],
                "rain": rain[i],
                "weather_code": wcode[i],
                "pressure_msl": press[i],
                "cloud_cover": cloud[i],
                "wind_speed_10m": wspd[i],
                "wind_dir_10m": wdir[i],
                "wind_gusts_10m": wgst[i],
                "shortwave_rad": srad[i],
                "uv_index": uv[i],
                "ecmwf_ifs_temp": ifs_temp[i],
                "ecmwf_ifs_hum": ifs_hum[i],
                "ecmwf_ifs_rain": ifs_rain[i],
                "ecmwf_aifs_temp": aifs_temp[i],
                "ecmwf_aifs_hum": aifs_hum[i],
                "ecmwf_aifs_rain": aifs_rain[i],
                "jma_temp": jma_temp[i],
                "jma_hum": jma_hum[i],
                "jma_rain": jma_rain[i],
                "gfs_temp": gfs_temp[i],
                "gfs_hum": gfs_hum[i],
                "gfs_rain": gfs_rain[i],
                "icon_temp": icon_temp[i],
                "icon_hum": icon_hum[i],
                "icon_rain": icon_rain[i],
                "source": source,
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_hko_rhrread(
    payload: dict[str, Any],
    *,
    warnsum: dict[str, Any] | None,
    fetched_at: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse HKO rhrread into regional observation rows + current status snapshot."""
    obs_rows: list[dict[str, Any]] = []
    update_time = payload.get("updateTime") or fetched_at

    # 1. Station temperatures
    temp_block = payload.get("temperature") or {}
    temp_time = temp_block.get("recordTime") or update_time
    for item in temp_block.get("data") or []:
        if item.get("place") is not None and item.get("value") is not None:
            obs_rows.append(
                {
                    "recorded_at": temp_time,
                    "metric": "temperature",
                    "place": str(item["place"]),
                    "value": float(item["value"]),
                    "value_min": None,
                    "unit": str(item.get("unit") or "C"),
                    "fetched_at": fetched_at,
                }
            )

    # 2. Humidity
    hum_block = payload.get("humidity") or {}
    hum_time = hum_block.get("recordTime") or update_time
    for item in hum_block.get("data") or []:
        if item.get("place") is not None and item.get("value") is not None:
            obs_rows.append(
                {
                    "recorded_at": hum_time,
                    "metric": "humidity",
                    "place": str(item["place"]),
                    "value": float(item["value"]),
                    "value_min": None,
                    "unit": str(item.get("unit") or "percent"),
                    "fetched_at": fetched_at,
                }
            )

    # 3. District rainfall (past hour ending at endTime)
    rain_block = payload.get("rainfall") or {}
    rain_time = rain_block.get("endTime") or update_time
    for item in rain_block.get("data") or []:
        if item.get("place") is not None and item.get("max") is not None:
            obs_rows.append(
                {
                    "recorded_at": rain_time,
                    "metric": "rainfall_1h",
                    "place": str(item["place"]),
                    "value": float(item["max"]),
                    "value_min": float(item["min"]) if item.get("min") is not None else None,
                    "unit": str(item.get("unit") or "mm"),
                    "fetched_at": fetched_at,
                }
            )

    # 4. UV index (may be empty string "" at night)
    uv_block = payload.get("uvindex")
    if isinstance(uv_block, dict):
        uv_time = uv_block.get("recordTime") or update_time
        for item in uv_block.get("data") or []:
            if item.get("place") is not None and item.get("value") is not None:
                obs_rows.append(
                    {
                        "recorded_at": uv_time,
                        "metric": "uv_index",
                        "place": str(item["place"]),
                        "value": float(item["value"]),
                        "value_min": None,
                        "unit": "index",
                        "fetched_at": fetched_at,
                    }
                )

    icons = payload.get("icon") or []
    warn_msgs = payload.get("warningMessage")
    if isinstance(warn_msgs, str):
        warn_msgs = [warn_msgs] if warn_msgs.strip() else []
    tc_msgs = payload.get("tcmessage")
    if isinstance(tc_msgs, str):
        tc_msgs = [tc_msgs] if tc_msgs.strip() else []

    status_row = {
        "update_time": update_time,
        "icon_codes": json.dumps(icons, ensure_ascii=False),
        "warning_messages": json.dumps(warn_msgs or [], ensure_ascii=False),
        "tc_messages": json.dumps(tc_msgs or [], ensure_ascii=False),
        "warnsum_json": json.dumps(warnsum or {}, ensure_ascii=False),
        "fetched_at": fetched_at,
    }
    return obs_rows, status_row


def parse_hko_flw(payload: dict[str, Any], *, fetched_at: str) -> dict[str, Any]:
    """Parse HKO Local Weather Forecast (flw)."""
    update_time = payload.get("updateTime") or fetched_at
    return {
        "update_time": update_time,
        "forecast_period": payload.get("forecastPeriod") or "",
        "general_situation": payload.get("generalSituation") or "",
        "forecast_desc": payload.get("forecastDesc") or "",
        "outlook": payload.get("outlook") or "",
        "tc_info": payload.get("tcInfo") or "",
        "fire_danger_warning": payload.get("fireDangerWarning") or "",
        "fetched_at": fetched_at,
    }


def parse_hko_fnd(payload: dict[str, Any], *, fetched_at: str) -> list[dict[str, Any]]:
    """Parse HKO 9-Day Weather Forecast (fnd)."""
    update_time = payload.get("updateTime") or fetched_at
    sea_temp = payload.get("seaTemp") or {}
    sea_temp_val = sea_temp.get("value")

    rows: list[dict[str, Any]] = []
    for item in payload.get("weatherForecast") or []:
        raw_date = str(item.get("forecastDate") or "")
        if len(raw_date) == 8 and raw_date.isdigit():
            fmt_date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
        else:
            fmt_date = raw_date

        rows.append(
            {
                "update_time": update_time,
                "forecast_date": fmt_date,
                "week": item.get("week") or "",
                "temp_max": (item.get("forecastMaxtemp") or {}).get("value"),
                "temp_min": (item.get("forecastMintemp") or {}).get("value"),
                "rh_max": (item.get("forecastMaxrh") or {}).get("value"),
                "rh_min": (item.get("forecastMinrh") or {}).get("value"),
                "psr": item.get("PSR") or "",
                "forecast_icon": item.get("ForecastIcon"),
                "forecast_wind": item.get("forecastWind") or "",
                "forecast_weather": item.get("forecastWeather") or "",
                "sea_temp_north_point": float(sea_temp_val) if sea_temp_val is not None else None,
                "fetched_at": fetched_at,
            }
        )
    return rows


# =============================================================================
# Light Pollution & Night-Sky Optical Environment Open Data Fetchers / Parsers
# =============================================================================

def fetch_text(url: str, timeout: int = 35, retries: int = 3) -> str:
    """Fetch UTF-8 text (e.g. CSV) from an HTTP endpoint with polite retries."""
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/csv,text/plain,*/*",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8-sig", errors="replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            if attempt < retries:
                sleep_s = 2 ** attempt
                logger.warning(
                    "Text fetch failed (%d/%d) for %s: %s; retrying in %ds",
                    attempt,
                    retries,
                    url,
                    exc,
                    sleep_s,
                )
                time.sleep(sleep_s)
    raise RuntimeError(f"Failed to fetch text from {url} after {retries} attempts: {last_err}")


def build_hko_astronomy_url(data_type: str, year: int, month: int) -> str:
    """Build HKO SRS (sunrise/sunset) or MRS (moonrise/moonset) monthly JSON URL."""
    params = urllib.parse.urlencode(
        {
            "dataType": data_type,
            "rformat": "json",
            "year": year,
            "month": month,
        }
    )
    return f"https://data.weather.gov.hk/weatherAPI/opendata/opendata.php?{params}"


def build_open_meteo_air_quality_url(past_days: int = 2, forecast_days: int = 2) -> str:
    """Build Open-Meteo Air Quality URL for Siu Sai Wan (PM2.5, PM10, AOD, dust)."""
    params = urllib.parse.urlencode(
        {
            "latitude": SIU_SAI_WAN_LAT,
            "longitude": SIU_SAI_WAN_LON,
            "hourly": "pm2_5,pm10,aerosol_optical_depth,dust",
            "timezone": "Asia/Hong_Kong",
            "past_days": past_days,
            "forecast_days": forecast_days,
        }
    )
    return f"https://air-quality-api.open-meteo.com/v1/air-quality?{params}"


def parse_hko_visibility(payload: dict[str, Any], *, fetched_at: str) -> list[dict[str, Any]]:
    """Parse HKO LTMV JSON rows into normalized visibility observations."""
    rows: list[dict[str, Any]] = []
    for item in payload.get("data") or []:
        if not isinstance(item, list) or len(item) < 3:
            continue
        raw_dt = str(item[0] or "").strip()
        station = str(item[1] or "").strip()
        raw_val = str(item[2] or "").strip()
        if not station or len(raw_dt) < 12:
            continue
        try:
            dt = datetime(
                int(raw_dt[0:4]),
                int(raw_dt[4:6]),
                int(raw_dt[6:8]),
                int(raw_dt[8:10]),
                int(raw_dt[10:12]),
                tzinfo=HKT,
            )
            recorded_at = dt.isoformat()
        except ValueError:
            recorded_at = fetched_at

        vis_km: float | None = None
        m = re.search(r"(\d+(?:\.\d+)?)", raw_val)
        if m:
            num = float(m.group(1))
            if "米" in raw_val and "公里" not in raw_val:
                vis_km = round(num / 1000.0, 2)
            else:
                vis_km = round(num, 2)

        rows.append(
            {
                "recorded_at": recorded_at,
                "station": station,
                "visibility_km": vis_km,
                "raw_text": raw_val,
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_epd_aqhi(payload: list[dict[str, Any]], *, fetched_at: str) -> list[dict[str, Any]]:
    """Parse EPD individual station AQHI JSON array into normalized rows."""
    rows: list[dict[str, Any]] = []
    if not isinstance(payload, list):
        return rows
    for item in payload:
        station = str(item.get("station") or "").strip()
        if not station:
            continue
        raw_dt = str(item.get("publish_date") or "").strip()
        try:
            dt = datetime.fromisoformat(raw_dt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=HKT)
            recorded_at = dt.isoformat()
        except ValueError:
            recorded_at = fetched_at

        raw_aqhi = item.get("aqhi")
        aqhi_text = str(raw_aqhi if raw_aqhi is not None else "").strip()
        aqhi_int: int | None = None
        if aqhi_text == "10+":
            aqhi_int = 11
        else:
            try:
                aqhi_int = int(aqhi_text)
            except ValueError:
                aqhi_int = None

        station_zh, station_type = EPD_STATION_META.get(station, (station, "general"))
        rows.append(
            {
                "recorded_at": recorded_at,
                "station": station,
                "station_zh": station_zh,
                "station_type": station_type,
                "aqhi": aqhi_int,
                "aqhi_text": aqhi_text or "--",
                "health_risk": str(item.get("health_risk") or "").strip(),
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_open_meteo_air_quality(
    payload: dict[str, Any], *, fetched_at: str
) -> list[dict[str, Any]]:
    """Parse Open-Meteo Air Quality hourly payload for Siu Sai Wan."""
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    pm25 = hourly.get("pm2_5") or [None] * len(times)
    pm10 = hourly.get("pm10") or [None] * len(times)
    aod = hourly.get("aerosol_optical_depth") or [None] * len(times)
    dust = hourly.get("dust") or [None] * len(times)

    rows: list[dict[str, Any]] = []
    for i, raw_t in enumerate(times):
        try:
            target_dt = datetime.fromisoformat(str(raw_t)).replace(tzinfo=HKT)
        except ValueError:
            continue
        rows.append(
            {
                "target_time": target_dt.isoformat(),
                "pm2_5": pm25[i] if i < len(pm25) else None,
                "pm10": pm10[i] if i < len(pm10) else None,
                "aerosol_optical_depth": aod[i] if i < len(aod) else None,
                "dust": dust[i] if i < len(dust) else None,
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_hko_astronomy(
    srs_payload: dict[str, Any] | None,
    mrs_payload: dict[str, Any] | None,
    *,
    fetched_at: str,
) -> list[dict[str, Any]]:
    """Merge HKO monthly SRS (sun) and MRS (moon) JSON payloads by YYYY-MM-DD."""
    by_date: dict[str, dict[str, Any]] = {}

    for row in (srs_payload or {}).get("data") or []:
        if not isinstance(row, list) or len(row) < 4:
            continue
        d = str(row[0] or "").strip()
        if not d:
            continue
        rec = by_date.setdefault(
            d,
            {
                "obs_date": d,
                "sunrise": None,
                "sun_transit": None,
                "sunset": None,
                "moonrise": None,
                "moon_transit": None,
                "moonset": None,
                "fetched_at": fetched_at,
            },
        )
        rec["sunrise"] = str(row[1] or "").strip() or None
        rec["sun_transit"] = str(row[2] or "").strip() or None
        rec["sunset"] = str(row[3] or "").strip() or None

    for row in (mrs_payload or {}).get("data") or []:
        if not isinstance(row, list) or len(row) < 4:
            continue
        d = str(row[0] or "").strip()
        if not d:
            continue
        rec = by_date.setdefault(
            d,
            {
                "obs_date": d,
                "sunrise": None,
                "sun_transit": None,
                "sunset": None,
                "moonrise": None,
                "moon_transit": None,
                "moonset": None,
                "fetched_at": fetched_at,
            },
        )
        rec["moonrise"] = str(row[1] or "").strip() or None
        rec["moon_transit"] = str(row[2] or "").strip() or None
        rec["moonset"] = str(row[3] or "").strip() or None

    return [by_date[k] for k in sorted(by_date)]


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    earth_r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * earth_r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def parse_hyd_lamppost_summary(
    csv_text: str, *, fetched_at: str
) -> tuple[int, dict[str, Any]]:
    """Aggregate ~145k Highways Dept public lamp posts into compact district + grid stats."""
    # Fixed Hong Kong bounding box for compact 2D spatial density grid
    lat_min, lat_max = 22.19, 22.56
    lon_min, lon_max = 113.84, 114.38
    cols, rows = 54, 37

    total = 0
    district_counts: Counter[str] = Counter()
    near_streets: Counter[str] = Counter()
    near_500 = 0
    near_1000 = 0
    near_2000 = 0
    grid_counts: dict[tuple[int, int], int] = defaultdict(int)

    for rec in csv.DictReader(io.StringIO(csv_text)):
        total += 1
        district = (rec.get("地區") or "其他").strip() or "其他"
        district_counts[district] += 1
        loc_name = (rec.get("位置") or "").strip()
        try:
            lat = float(rec["緯度"])
            lon = float(rec["經度"])
        except (KeyError, TypeError, ValueError):
            continue

        if lat_min <= lat <= lat_max and lon_min <= lon <= lon_max:
            cx = min(cols - 1, max(0, int((lon - lon_min) / (lon_max - lon_min) * cols)))
            # Row 0 = north (lat_max) for direct SVG top-down rendering
            ry = min(rows - 1, max(0, int((lat_max - lat) / (lat_max - lat_min) * rows)))
            grid_counts[(cx, ry)] += 1

        dist_m = _haversine_m(SIU_SAI_WAN_LAT, SIU_SAI_WAN_LON, lat, lon)
        if dist_m <= 2000.0:
            near_2000 += 1
            if dist_m <= 1000.0:
                near_1000 += 1
                if loc_name:
                    near_streets[loc_name] += 1
                if dist_m <= 500.0:
                    near_500 += 1

    districts_list: list[dict[str, Any]] = []
    for d_name, cnt in district_counts.items():
        area = HK_DISTRICT_AREA_KM2.get(d_name)
        if area is None:
            continue
        districts_list.append(
            {
                "district": d_name,
                "count": cnt,
                "area_km2": area,
                "density_per_km2": round(cnt / area, 1),
            }
        )
    districts_list.sort(key=lambda x: x["density_per_km2"], reverse=True)

    # Circle area = pi * r^2
    area_500 = math.pi * (0.5 ** 2)
    area_1000 = math.pi * (1.0 ** 2)
    area_2000 = math.pi * (2.0 ** 2)

    station_col = round((SIU_SAI_WAN_LON - lon_min) / (lon_max - lon_min) * cols, 2)
    station_row = round((lat_max - SIU_SAI_WAN_LAT) / (lat_max - lat_min) * rows, 2)

    max_cell = max(grid_counts.values()) if grid_counts else 1
    cells = [[c, r, v] for (c, r), v in sorted(grid_counts.items())]

    summary = {
        "updated_at": fetched_at,
        "source": "香港路政署・街燈位置資料（DATA.GOV.HK）",
        "total_lampposts": total,
        "other_unassigned_count": district_counts.get("其他", 0),
        "siusaiwan_nearby": {
            "within_500m": near_500,
            "density_500m_per_km2": round(near_500 / area_500, 1),
            "within_1km": near_1000,
            "density_1km_per_km2": round(near_1000 / area_1000, 1),
            "within_2km": near_2000,
            "density_2km_per_km2": round(near_2000 / area_2000, 1),
            "top_streets_1km": [
                {"street": st, "count": c} for st, c in near_streets.most_common(6)
            ],
        },
        "districts": districts_list,
        "grid": {
            "cols": cols,
            "rows": rows,
            "lat_min": lat_min,
            "lat_max": lat_max,
            "lon_min": lon_min,
            "lon_max": lon_max,
            "max_cell": max_cell,
            "station_col": station_col,
            "station_row": station_row,
            "cells": cells,
        },
    }
    return total, summary


def parse_smart_lamppost_summary(
    csv_text: str, *, fetched_at: str
) -> tuple[int, dict[str, Any]]:
    """Aggregate Digital Policy Office Multi-functional Smart Lampposts CSV."""
    total = 0
    meteo_count = 0
    traffic_count = 0
    wifi_count = 0
    positioning_count = 0
    nearest_dist_km: float | None = None
    nearest_loc: str | None = None

    for rec in csv.DictReader(io.StringIO(csv_text)):
        total += 1
        for key, val in rec.items():
            if not key or str(val or "").strip().upper() != "Y":
                continue
            k_low = key.lower()
            if "meteorological" in k_low:
                meteo_count += 1
            elif "traffic" in k_low:
                traffic_count += 1
            elif "wi-fi" in k_low:
                wifi_count += 1
            elif "bluetooth" in k_low:
                positioning_count += 1

        try:
            lat = float(rec.get("Latitude") or "")
            lon = float(rec.get("Longitude") or "")
            d_km = _haversine_m(SIU_SAI_WAN_LAT, SIU_SAI_WAN_LON, lat, lon) / 1000.0
            if nearest_dist_km is None or d_km < nearest_dist_km:
                nearest_dist_km = round(d_km, 2)
                nearest_loc = (rec.get("Location / Road Segment") or "").strip() or None
        except ValueError:
            pass

    summary = {
        "updated_at": fetched_at,
        "source": "香港數字政策辦公室・多功能智慧燈柱功能總覽（DATA.GOV.HK）",
        "total_smart_lampposts": total,
        "with_meteo_sensors": meteo_count,
        "with_traffic_sensors": traffic_count,
        "with_bluetooth_beacon": positioning_count,
        "with_free_wifi": wifi_count,
        "nearest_to_siusaiwan_km": nearest_dist_km,
        "nearest_location": nearest_loc,
    }
    return total, summary


def _parse_float_or_none(raw: str | None) -> float | None:
    if raw is None:
        return None
    txt = str(raw).strip()
    if not txt or txt in {"-", "--", "N/A", "n/a"}:
        return None
    try:
        return float(txt)
    except ValueError:
        return None


def parse_epd_24h_pollutants(
    xml_text: str, *, fetched_at: str
) -> list[dict[str, Any]]:
    """Parse EPD past 24-hour pollutant concentration XML across all 18 HK stations."""
    root = ET.fromstring(xml_text.encode("utf-8"))
    rows: list[dict[str, Any]] = []
    for item in root.findall(".//PollutantConcentration"):
        station = (item.findtext("StationName") or "").strip()
        raw_dt = (item.findtext("DateTime") or "").strip()
        if not station or not raw_dt:
            continue
        try:
            dt = email.utils.parsedate_to_datetime(raw_dt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=HKT)
            else:
                dt = dt.astimezone(HKT)
            recorded_at = dt.replace(microsecond=0).isoformat()
        except (TypeError, ValueError):
            continue

        station_zh, _ = EPD_STATION_META.get(station, (station, "general"))
        rows.append(
            {
                "recorded_at": recorded_at,
                "station": station,
                "station_zh": station_zh,
                "pm2_5": _parse_float_or_none(item.findtext("PM2.5")),
                "pm10": _parse_float_or_none(item.findtext("PM10")),
                "no2": _parse_float_or_none(item.findtext("NO2")),
                "o3": _parse_float_or_none(item.findtext("O3")),
                "so2": _parse_float_or_none(item.findtext("SO2")),
                "co": _parse_float_or_none(item.findtext("CO")),
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_open_meteo_air_quality_snapshots(
    payload: dict[str, Any], *, fetched_at: str
) -> list[dict[str, Any]]:
    """Parse Open-Meteo AQ hourly payload into lead-hour snapshots for causal backtesting."""
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    if not times:
        return []
    issued_dt = datetime.fromisoformat(fetched_at).astimezone(HKT)
    issued_hour_dt = issued_dt.replace(minute=0, second=0, microsecond=0)
    issued_hour = issued_hour_dt.isoformat()

    pm25 = hourly.get("pm2_5") or [None] * len(times)
    pm10 = hourly.get("pm10") or [None] * len(times)
    aod = hourly.get("aerosol_optical_depth") or [None] * len(times)
    dust = hourly.get("dust") or [None] * len(times)

    rows: list[dict[str, Any]] = []
    for i, raw_t in enumerate(times):
        try:
            target_dt = datetime.fromisoformat(str(raw_t)).replace(tzinfo=HKT)
        except ValueError:
            continue
        lead_hours = int(round((target_dt - issued_hour_dt).total_seconds() / 3600.0))
        rows.append(
            {
                "issued_hour": issued_hour,
                "target_time": target_dt.isoformat(),
                "lead_hours": lead_hours,
                "pm2_5": pm25[i] if i < len(pm25) else None,
                "pm10": pm10[i] if i < len(pm10) else None,
                "aerosol_optical_depth": aod[i] if i < len(aod) else None,
                "dust": dust[i] if i < len(dust) else None,
                "fetched_at": fetched_at,
            }
        )
    return rows


def _parse_hko_csv_ts(raw_dt: str, fallback: str) -> str:
    s = (raw_dt or "").strip()
    if len(s) >= 12 and s[:12].isdigit():
        try:
            return datetime(
                int(s[0:4]),
                int(s[4:6]),
                int(s[6:8]),
                int(s[8:10]),
                int(s[10:12]),
                tzinfo=HKT,
            ).isoformat()
        except ValueError:
            pass
    return fallback


def parse_hko_grass_temp(csv_text: str, *, fetched_at: str) -> list[dict[str, Any]]:
    """Parse HKO latest 1-minute grass temperature CSV (17:00-08:00 HKT)."""
    rows: list[dict[str, Any]] = []
    reader = csv.reader(io.StringIO(csv_text))
    header = next(reader, None)
    if not header:
        return rows
    for line in reader:
        if len(line) < 3:
            continue
        recorded_at = _parse_hko_csv_ts(line[0], fetched_at)
        station = line[1].strip()
        val = _parse_float_or_none(line[2])
        if not station or val is None:
            continue
        rows.append(
            {
                "recorded_at": recorded_at,
                "metric": "grass_temp",
                "station": station,
                "value": val,
                "unit": "C",
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_hko_solar_radiation(csv_text: str, *, fetched_at: str) -> list[dict[str, Any]]:
    """Parse HKO latest 1-minute global, direct, and diffuse solar radiation CSV."""
    rows: list[dict[str, Any]] = []
    reader = csv.reader(io.StringIO(csv_text))
    header = next(reader, None)
    if not header:
        return rows
    for line in reader:
        if len(line) < 5:
            continue
        recorded_at = _parse_hko_csv_ts(line[0], fetched_at)
        station = line[1].strip()
        if not station:
            continue
        g_val = _parse_float_or_none(line[2])
        d_val = _parse_float_or_none(line[3])
        diff_val = _parse_float_or_none(line[4])
        for metric, val in (
            ("solar_global", g_val),
            ("solar_direct", d_val),
            ("solar_diffuse", diff_val),
        ):
            if val is not None:
                rows.append(
                    {
                        "recorded_at": recorded_at,
                        "metric": metric,
                        "station": station,
                        "value": val,
                        "unit": "W/m2",
                        "fetched_at": fetched_at,
                    }
                )
        if g_val is not None and diff_val is not None and g_val >= 20.0:
            frac = max(0.0, min(1.0, diff_val / g_val))
            rows.append(
                {
                    "recorded_at": recorded_at,
                    "metric": "diffuse_fraction",
                    "station": station,
                    "value": round(frac, 3),
                    "unit": "ratio",
                    "fetched_at": fetched_at,
                }
            )
    return rows


def fetch_hko_sky_camera_photometry(
    *, is_night: bool, fetched_at: str, timeout: int = 15
) -> list[dict[str, Any]]:
    """Fetch HKO weather camera JPEGs in memory and extract upper-sky photometry numbers.

    Crops x=[12%..88%], y=[10%..28%] to exclude HKO's top header strip and lower city/horizon.
    Never saves images to disk. Requires Pillow (gracefully returns [] if unavailable).
    """
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError:
        logger.warning("Pillow not installed; skipping HKO sky camera photometry.")
        return []

    rows: list[dict[str, Any]] = []
    for code, zh_name, url in HKO_SKY_CAMERAS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                lm_hdr = resp.headers.get("Last-Modified")
                raw_bytes = resp.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            logger.warning("Failed fetching HKO camera %s: %s", code, exc)
            continue

        recorded_at = fetched_at
        if lm_hdr:
            try:
                lm_dt = email.utils.parsedate_to_datetime(lm_hdr).astimezone(HKT)
                recorded_at = lm_dt.replace(second=0, microsecond=0).isoformat()
            except (TypeError, ValueError):
                pass

        try:
            im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
            w, h = im.size
            # Pure upper-sky ROI: avoids HKO top header bar (0-7%) and lower terrain/lights
            crop = im.crop((int(w * 0.12), int(h * 0.10), int(w * 0.88), int(h * 0.28)))
            if hasattr(crop, "get_flattened_data"):
                pixels = list(crop.get_flattened_data())
            else:
                pixels = list(crop.getdata())
            if not pixels:
                continue

            # Downsample stride if large to stay fast (< 5ms per image)
            step = max(1, len(pixels) // 4000)
            sample = pixels[::step]
            lumas = [0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in sample]
            lumas_sorted = sorted(lumas)
            n = len(lumas_sorted)

            mean_r = sum(p[0] for p in sample) / n
            mean_g = sum(p[1] for p in sample) / n
            mean_b = sum(p[2] for p in sample) / n
            mean_luma = sum(lumas_sorted) / n
            med_luma = lumas_sorted[n // 2]
            p90_luma = lumas_sorted[min(n - 1, int(n * 0.90))]
            std_luma = statistics.pstdev(lumas_sorted) if n > 1 else 0.0
            rb_ratio = mean_r / max(1.0, mean_b)

            rows.append(
                {
                    "recorded_at": recorded_at,
                    "camera_code": code,
                    "camera_zh": zh_name,
                    "is_night": 1 if is_night else 0,
                    "sky_luma_mean": round(mean_luma, 2),
                    "sky_luma_median": round(med_luma, 2),
                    "sky_luma_p90": round(p90_luma, 2),
                    "sky_r": round(mean_r, 1),
                    "sky_g": round(mean_g, 1),
                    "sky_b": round(mean_b, 1),
                    "rb_ratio": round(rb_ratio, 3),
                    "sky_std": round(std_luma, 2),
                    "fetched_at": fetched_at,
                }
            )
        except Exception as exc:
            logger.warning("Failed analyzing HKO camera %s image: %s", code, exc)

    return rows


