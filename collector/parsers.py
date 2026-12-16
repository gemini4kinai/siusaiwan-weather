"""Parsers for LHYMSS (Siu Sai Wan) Davis WeatherLink HTML and TXT files."""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from typing import Any

HKT = timezone(timedelta(hours=8))

COMPASS_DEGREES: dict[str, float] = {
    "N": 0.0,
    "NNE": 22.5,
    "NE": 45.0,
    "ENE": 67.5,
    "E": 90.0,
    "ESE": 112.5,
    "SE": 135.0,
    "SSE": 157.5,
    "S": 180.0,
    "SSW": 202.5,
    "SW": 225.0,
    "WSW": 247.5,
    "W": 270.0,
    "WNW": 292.5,
    "NW": 315.0,
    "NNW": 337.5,
}

MONTH_MAP: dict[str, int] = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}


def compass_to_deg(direction: str | None) -> float | None:
    """Convert 16-point compass label to degrees (0.0-337.5)."""
    if not direction:
        return None
    cleaned = direction.strip().upper()
    return COMPASS_DEGREES.get(cleaned)


def _clean_str(token: str) -> str | None:
    token = token.strip()
    if not token or token in {"---", "----", "N/A", "n/a"}:
        return None
    return token


def _to_float(token: str) -> float | None:
    cleaned = _clean_str(token)
    if cleaned is None:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _to_int(token: str) -> int | None:
    cleaned = _clean_str(token)
    if cleaned is None:
        return None
    try:
        return int(round(float(cleaned)))
    except ValueError:
        return None


def _parse_dmy_hm(date_str: str, time_str: str) -> str:
    """Parse Davis WeatherLink DD/MM/YY and H:MM into ISO 8601 +08:00 timestamp."""
    day_s, month_s, year_s = date_str.strip().split("/")
    year = int(year_s)
    if year < 100:
        year += 2000
    hour_s, minute_s = time_str.strip().split(":")
    dt = datetime(
        year=year,
        month=int(month_s),
        day=int(day_s),
        hour=int(hour_s),
        minute=int(minute_s),
        tzinfo=HKT,
    )
    return dt.isoformat()


def _normalize_hhmm(time_str: str | None) -> str | None:
    if not time_str:
        return None
    m = re.search(r"(\d{1,2}):(\d{2})", time_str)
    if not m:
        return None
    return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"


def parse_downld_txt(
    raw_bytes: bytes, source: str, fetched_at: str
) -> list[dict[str, Any]]:
    """Parse downld02.txt or downld08.txt (38-column 1-minute archive)."""
    text = raw_bytes.decode("latin1", errors="replace")
    rows: list[dict[str, Any]] = []

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("-"):
            continue
        parts = stripped.split()
        # Data rows start with DD/MM/YY and H:MM and contain 38 whitespace tokens
        if len(parts) != 38 or "/" not in parts[0] or ":" not in parts[1]:
            continue

        observed_at = _parse_dmy_hm(parts[0], parts[1])
        wind_dir = _clean_str(parts[8])
        gust_dir = _clean_str(parts[11])

        rows.append(
            {
                "observed_at": observed_at,
                "temp_out": _to_float(parts[2]),
                "temp_hi": _to_float(parts[3]),
                "temp_low": _to_float(parts[4]),
                "humidity_out": _to_int(parts[5]),
                "dew_point": _to_float(parts[6]),
                "wind_speed": _to_float(parts[7]),
                "wind_dir": wind_dir,
                "wind_dir_deg": compass_to_deg(wind_dir),
                "wind_run": _to_float(parts[9]),
                "wind_gust": _to_float(parts[10]),
                "wind_gust_dir": gust_dir,
                "wind_gust_dir_deg": compass_to_deg(gust_dir),
                "wind_chill": _to_float(parts[12]),
                "heat_index": _to_float(parts[13]),
                "thw_index": _to_float(parts[14]),
                "thsw_index": _to_float(parts[15]),
                "barometer": _to_float(parts[16]),
                "rain": _to_float(parts[17]),
                "rain_rate": _to_float(parts[18]),
                "solar_rad": _to_int(parts[19]),
                "solar_energy": _to_float(parts[20]),
                "solar_rad_hi": _to_int(parts[21]),
                "uv_index": _to_float(parts[22]),
                "uv_dose": _to_float(parts[23]),
                "uv_hi": _to_float(parts[24]),
                "heat_dd": _to_float(parts[25]),
                "cool_dd": _to_float(parts[26]),
                "et": _to_float(parts[33]),
                "wind_samp": _to_int(parts[34]),
                "iss_recept": _to_float(parts[36]),
                "arc_int": _to_int(parts[37]),
                "source": source,
                "fetched_at": fetched_at,
            }
        )
    return rows


def _strip_tags(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment)
    text = html.unescape(text).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _extract_first_float(text: str) -> float | None:
    m = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(m.group(0)) if m else None


def parse_summary_html(raw_bytes: bytes, fetched_at: str) -> dict[str, Any]:
    """Parse Weather_Summary_LHYMSS.htm (Big5-encoded live summary page)."""
    text = raw_bytes.decode("cp950", errors="replace")

    ts_match = re.search(
        r"更新日期--\s*(\d{1,2}/\d{1,2}/\d{2,4})\s+更新時間--\s*(\d{1,2}:\d{2})",
        text,
    )
    if not ts_match:
        raise ValueError("Could not find update date/time in Weather_Summary_LHYMSS.htm")
    observed_at = _parse_dmy_hm(ts_match.group(1), ts_match.group(2))

    # Extract key/value pairs from the summary <TABLE>
    kv: dict[str, str] = {}
    for row_html in re.findall(r"<TR[^>]*>(.*?)</TR>", text, flags=re.IGNORECASE | re.DOTALL):
        cells = re.findall(r"<TD[^>]*>(.*?)</TD>", row_html, flags=re.IGNORECASE | re.DOTALL)
        if len(cells) >= 2:
            key = _strip_tags(cells[0])
            val = _strip_tags(cells[1])
            kv[key] = val

    def find_val(substr: str) -> str:
        for k, v in kv.items():
            if substr in k:
                return v
        return ""

    # Wind: e.g. "E at 9.7 km/hr" or "--- at 0.0 km/hr"
    wind_raw = find_val("十分鐘平均風速")
    wind_dir = None
    wind_speed_10m = None
    wm = re.search(r"([A-Z-]+)\s+at\s+(-?\d+(?:\.\d+)?)", wind_raw, flags=re.IGNORECASE)
    if wm:
        wind_dir = _clean_str(wm.group(1).upper())
        wind_speed_10m = float(wm.group(2))

    # Daily high/low temperature: "21.2ºC (at 20:10) ／ 17.8ºC (at 8:00)"
    temp_hl = re.findall(r"(-?\d+(?:\.\d+)?)\s*[º°]?C\s*\(at\s*(\d{1,2}:\d{2})\)", find_val("最高／最低氣溫"))
    hum_hl = re.findall(r"(\d+)\s*%\s*\(at\s*(\d{1,2}:\d{2})\)", find_val("最高／最低相對濕度"))
    uv_hl = re.findall(r"(-?\d+(?:\.\d+)?)\s*index\s*\(at\s*(\d{1,2}:\d{2})\)", find_val("最高UV"), flags=re.IGNORECASE)
    solar_hl = re.findall(r"(\d+)\s*W/m2\s*\(at\s*(\d{1,2}:\d{2})\)", find_val("Solar Radiation"), flags=re.IGNORECASE)

    hum_val = _extract_first_float(find_val("室外相對濕度"))

    return {
        "observed_at": observed_at,
        "temp_out": _extract_first_float(find_val("室外溫度")),
        "humidity_out": int(round(hum_val)) if hum_val is not None else None,
        "barometer": _extract_first_float(find_val("大氣壓力")),
        "heat_index": _extract_first_float(find_val("酷熱指數")),
        "wind_chill": _extract_first_float(find_val("風寒指數")),
        "wind_dir": wind_dir,
        "wind_dir_deg": compass_to_deg(wind_dir),
        "wind_speed_10m": wind_speed_10m,
        "rain_rate": _extract_first_float(find_val("降雨率")),
        "rain_daily": _extract_first_float(find_val("是日累積總雨量")),
        "temp_daily_hi": float(temp_hl[0][0]) if len(temp_hl) >= 1 else None,
        "temp_daily_hi_time": _normalize_hhmm(temp_hl[0][1]) if len(temp_hl) >= 1 else None,
        "temp_daily_low": float(temp_hl[1][0]) if len(temp_hl) >= 2 else None,
        "temp_daily_low_time": _normalize_hhmm(temp_hl[1][1]) if len(temp_hl) >= 2 else None,
        "hum_daily_hi": int(hum_hl[0][0]) if len(hum_hl) >= 1 else None,
        "hum_daily_hi_time": _normalize_hhmm(hum_hl[0][1]) if len(hum_hl) >= 1 else None,
        "hum_daily_low": int(hum_hl[1][0]) if len(hum_hl) >= 2 else None,
        "hum_daily_low_time": _normalize_hhmm(hum_hl[1][1]) if len(hum_hl) >= 2 else None,
        "uv_index": float(uv_hl[0][0]) if len(uv_hl) >= 1 else None,
        "uv_daily_hi": float(uv_hl[1][0]) if len(uv_hl) >= 2 else None,
        "uv_daily_hi_time": _normalize_hhmm(uv_hl[1][1]) if len(uv_hl) >= 2 else None,
        "solar_rad": int(solar_hl[0][0]) if len(solar_hl) >= 1 else None,
        "solar_rad_daily_hi": int(solar_hl[1][0]) if len(solar_hl) >= 2 else None,
        "solar_rad_daily_time": _normalize_hhmm(solar_hl[1][1]) if len(solar_hl) >= 2 else None,
        "fetched_at": fetched_at,
    }


def parse_noaa_monthly(
    raw_bytes: bytes, source: str, fetched_at: str
) -> list[dict[str, Any]]:
    """Parse NOAAMO.TXT or NOAAPRMO.TXT into daily summary records."""
    text = raw_bytes.decode("cp950", errors="replace")
    header_match = re.search(
        r"MONTHLY CLIMATOLOGICAL SUMMARY for\s+([A-Z]{3})\.?\s+(\d{4})",
        text,
        flags=re.IGNORECASE,
    )
    if not header_match:
        raise ValueError(f"Could not find month/year header in {source}")

    month = MONTH_MAP[header_match.group(1).upper()]
    year = int(header_match.group(2))

    rows: list[dict[str, Any]] = []
    in_table = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("---"):
            if not in_table:
                in_table = True
                continue
            break  # End of daily table
        if not in_table or not stripped:
            continue

        parts = stripped.split()
        # Unpopulated future days only have the day number (len == 1)
        if len(parts) < 12 or not parts[0].isdigit():
            continue

        day = int(parts[0])
        dom_dir = _clean_str(parts[12]) if len(parts) >= 13 else None

        rows.append(
            {
                "summary_date": f"{year:04d}-{month:02d}-{day:02d}",
                "temp_mean": _to_float(parts[1]),
                "temp_hi": _to_float(parts[2]),
                "temp_hi_time": _normalize_hhmm(parts[3]),
                "temp_low": _to_float(parts[4]),
                "temp_low_time": _normalize_hhmm(parts[5]),
                "heat_deg_days": _to_float(parts[6]),
                "cool_deg_days": _to_float(parts[7]),
                "rain_total": _to_float(parts[8]),
                "wind_speed_avg": _to_float(parts[9]),
                "wind_gust_hi": _to_float(parts[10]),
                "wind_gust_time": _normalize_hhmm(parts[11]),
                "wind_dom_dir": dom_dir,
                "wind_dom_dir_deg": compass_to_deg(dom_dir),
                "source": source,
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_noaa_annual(
    raw_bytes: bytes, source: str, fetched_at: str
) -> list[dict[str, Any]]:
    """Parse NOAAYR.TXT or NOAAPRYR.TXT into monthly summary records."""
    text = raw_bytes.decode("cp950", errors="replace")
    merged: dict[str, dict[str, Any]] = {}
    section: str | None = None
    in_table = False

    def ensure_ym(yr_tok: str, mo_tok: str) -> dict[str, Any]:
        yr = int(yr_tok)
        if yr < 100:
            yr += 2000
        mo = int(mo_tok)
        ym = f"{yr:04d}-{mo:02d}"
        if ym not in merged:
            merged[ym] = {
                "year_month": ym,
                "temp_mean_max": None,
                "temp_mean_min": None,
                "temp_mean": None,
                "heat_deg_days": None,
                "cool_deg_days": None,
                "temp_hi": None,
                "temp_hi_day": None,
                "temp_low": None,
                "temp_low_day": None,
                "days_max_ge_32": None,
                "rain_total": None,
                "rain_max_day": None,
                "rain_max_date": None,
                "rain_days_gt_02": None,
                "rain_days_gt_2": None,
                "rain_days_gt_20": None,
                "wind_speed_avg": None,
                "wind_gust_hi": None,
                "wind_gust_day": None,
                "wind_dom_dir": None,
                "wind_dom_dir_deg": None,
                "source": source,
                "fetched_at": fetched_at,
            }
        return merged[ym]

    for line in text.splitlines():
        stripped = line.strip()
        upper = stripped.upper()
        if "TEMPERATURE (" in upper:
            section = "temp"
            in_table = False
            continue
        if "PRECIPITATION (" in upper:
            section = "rain"
            in_table = False
            continue
        if "WIND SPEED (" in upper:
            section = "wind"
            in_table = False
            continue

        if stripped.startswith("---"):
            in_table = not in_table
            continue
        if not in_table or not stripped or section is None:
            continue

        parts = stripped.split()
        if len(parts) < 2 or not (parts[0].isdigit() and parts[1].isdigit()):
            continue

        rec = ensure_ym(parts[0], parts[1])
        if section == "temp" and len(parts) >= 13:
            rec["temp_mean_max"] = _to_float(parts[2])
            rec["temp_mean_min"] = _to_float(parts[3])
            rec["temp_mean"] = _to_float(parts[4])
            rec["heat_deg_days"] = _to_float(parts[6])
            rec["cool_deg_days"] = _to_float(parts[7])
            rec["temp_hi"] = _to_float(parts[8])
            rec["temp_hi_day"] = _to_int(parts[9])
            rec["temp_low"] = _to_float(parts[10])
            rec["temp_low_day"] = _to_int(parts[11])
            rec["days_max_ge_32"] = _to_int(parts[12])
        elif section == "rain" and len(parts) >= 9:
            rec["rain_total"] = _to_float(parts[2])
            rec["rain_max_day"] = _to_float(parts[4])
            rec["rain_max_date"] = _to_int(parts[5])
            rec["rain_days_gt_02"] = _to_int(parts[6])
            rec["rain_days_gt_2"] = _to_int(parts[7])
            rec["rain_days_gt_20"] = _to_int(parts[8])
        elif section == "wind" and len(parts) >= 5:
            dom_dir = _clean_str(parts[5]) if len(parts) >= 6 else None
            rec["wind_speed_avg"] = _to_float(parts[2])
            rec["wind_gust_hi"] = _to_float(parts[3])
            rec["wind_gust_day"] = _to_int(parts[4])
            rec["wind_dom_dir"] = dom_dir
            rec["wind_dom_dir_deg"] = compass_to_deg(dom_dir)

    return [merged[k] for k in sorted(merged.keys())]
