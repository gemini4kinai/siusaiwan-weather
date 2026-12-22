"""Fetchers and parsers for Hong Kong Observatory (HKO) and Open-Meteo APIs.

Coordinates target Lingnan Hang Yee Memorial Secondary School (Siu Sai Wan):
  lat = 22.2644, lon = 114.2498, elevation ~ 32 m.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

HKT = timezone(timedelta(hours=8))
USER_AGENT = "SiuSaiWanWeatherCollector/1.1 (+polite-weather-research)"

SIU_SAI_WAN_LAT = 22.2644
SIU_SAI_WAN_LON = 114.2498

HKO_ENDPOINTS: dict[str, str] = {
    "hko_rhrread": "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=rhrread&lang=tc",
    "hko_flw": "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=flw&lang=tc",
    "hko_fnd": "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=fnd&lang=tc",
    "hko_warnsum": "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=warnsum&lang=tc",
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
