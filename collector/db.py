"""SQLite database schema, UPSERT persistence, statistics, and CSV export."""

from __future__ import annotations

import csv
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- 1-minute resolution archive from downld02.txt / downld08.txt
CREATE TABLE IF NOT EXISTS observations_1min (
    observed_at       TEXT PRIMARY KEY,  -- ISO 8601 e.g. 2026-12-15T22:45:00+08:00
    temp_out          REAL,              -- Outside temperature (°C)
    temp_hi           REAL,              -- Interval high temperature (°C)
    temp_low          REAL,              -- Interval low temperature (°C)
    humidity_out      INTEGER,           -- Outside relative humidity (%)
    dew_point         REAL,              -- Dew point (°C)
    wind_speed        REAL,              -- Average wind speed (km/hr)
    wind_dir          TEXT,              -- 16-point compass direction (e.g. ENE)
    wind_dir_deg      REAL,              -- Wind direction in degrees (0-337.5)
    wind_run          REAL,              -- Wind run (km)
    wind_gust         REAL,              -- Interval high wind speed (km/hr)
    wind_gust_dir     TEXT,              -- Gust direction
    wind_gust_dir_deg REAL,              -- Gust direction in degrees
    wind_chill        REAL,              -- Wind chill (°C)
    heat_index        REAL,              -- Heat index (°C)
    thw_index         REAL,              -- Temp-Humidity-Wind index (°C)
    thsw_index        REAL,              -- Temp-Humidity-Sun-Wind index (°C)
    barometer         REAL,              -- Atmospheric pressure (hPa)
    rain              REAL,              -- Rainfall in interval (mm)
    rain_rate         REAL,              -- Rain rate (mm/hr)
    solar_rad         INTEGER,           -- Solar radiation (W/m^2)
    solar_energy      REAL,              -- Solar energy (Ly)
    solar_rad_hi      INTEGER,           -- Peak solar radiation (W/m^2)
    uv_index          REAL,              -- UV index
    uv_dose           REAL,              -- UV dose (MEDs)
    uv_hi             REAL,              -- Peak UV index
    heat_dd           REAL,              -- Heating degree days
    cool_dd           REAL,              -- Cooling degree days
    et                REAL,              -- Evapotranspiration (mm)
    wind_samp         INTEGER,           -- Wind sample count
    iss_recept        REAL,              -- Wireless sensor reception (%)
    arc_int           INTEGER,           -- Archive interval (minutes)
    source            TEXT NOT NULL,     -- downld02.txt / downld08.txt
    fetched_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_obs_1min_temp ON observations_1min (observed_at, temp_out);
CREATE INDEX IF NOT EXISTS idx_obs_1min_rain ON observations_1min (observed_at, rain);

-- 5-minute summary snapshots from Weather_Summary_LHYMSS.htm
CREATE TABLE IF NOT EXISTS live_snapshots (
    observed_at          TEXT PRIMARY KEY,
    temp_out             REAL,
    humidity_out         INTEGER,
    barometer            REAL,
    heat_index           REAL,
    wind_chill           REAL,
    wind_dir             TEXT,
    wind_dir_deg         REAL,
    wind_speed_10m       REAL,
    rain_rate            REAL,
    rain_daily           REAL,
    temp_daily_hi        REAL,
    temp_daily_hi_time   TEXT,
    temp_daily_low       REAL,
    temp_daily_low_time  TEXT,
    hum_daily_hi         INTEGER,
    hum_daily_hi_time    TEXT,
    hum_daily_low        INTEGER,
    hum_daily_low_time   TEXT,
    uv_index             REAL,
    uv_daily_hi          REAL,
    uv_daily_hi_time     TEXT,
    solar_rad            INTEGER,
    solar_rad_daily_hi   INTEGER,
    solar_rad_daily_time TEXT,
    fetched_at           TEXT NOT NULL
);

-- Daily climatological summaries from NOAAMO.TXT / NOAAPRMO.TXT
CREATE TABLE IF NOT EXISTS daily_summaries (
    summary_date     TEXT PRIMARY KEY,   -- YYYY-MM-DD
    temp_mean        REAL,
    temp_hi          REAL,
    temp_hi_time     TEXT,
    temp_low         REAL,
    temp_low_time    TEXT,
    heat_deg_days    REAL,
    cool_deg_days    REAL,
    rain_total       REAL,
    wind_speed_avg   REAL,
    wind_gust_hi     REAL,
    wind_gust_time   TEXT,
    wind_dom_dir     TEXT,
    wind_dom_dir_deg REAL,
    source           TEXT NOT NULL,
    fetched_at       TEXT NOT NULL
);

-- Monthly climatological summaries from NOAAYR.TXT / NOAAPRYR.TXT
CREATE TABLE IF NOT EXISTS monthly_summaries (
    year_month       TEXT PRIMARY KEY,   -- YYYY-MM
    temp_mean_max    REAL,
    temp_mean_min    REAL,
    temp_mean        REAL,
    heat_deg_days    REAL,
    cool_deg_days    REAL,
    temp_hi          REAL,
    temp_hi_day      INTEGER,
    temp_low         REAL,
    temp_low_day     INTEGER,
    days_max_ge_32   INTEGER,
    rain_total       REAL,
    rain_max_day     REAL,
    rain_max_date    INTEGER,
    rain_days_gt_02  INTEGER,
    rain_days_gt_2   INTEGER,
    rain_days_gt_20  INTEGER,
    wind_speed_avg   REAL,
    wind_gust_hi     REAL,
    wind_gust_day    INTEGER,
    wind_dom_dir     TEXT,
    wind_dom_dir_deg REAL,
    source           TEXT NOT NULL,
    fetched_at       TEXT NOT NULL
);

-- Open-Meteo hourly forecast snapshots for Siu Sai Wan (22.2644, 114.2498)
CREATE TABLE IF NOT EXISTS open_meteo_forecasts (
    issued_hour     TEXT NOT NULL,       -- HKT hour when forecast was fetched (ISO 8601)
    target_time     TEXT NOT NULL,       -- Forecast target hour (ISO 8601 +08:00)
    lead_hours      INTEGER NOT NULL,    -- target_time - issued_hour (<=0 for past_days backfill)
    temp_2m         REAL,
    humidity_2m     REAL,
    dew_point_2m    REAL,
    apparent_temp   REAL,
    precip_prob     REAL,
    precipitation   REAL,
    rain            REAL,
    weather_code    INTEGER,
    pressure_msl    REAL,
    cloud_cover     REAL,
    wind_speed_10m  REAL,
    wind_dir_10m    REAL,
    wind_gusts_10m  REAL,
    shortwave_rad   REAL,
    uv_index        REAL,
    ecmwf_ifs_temp  REAL,
    ecmwf_ifs_hum   REAL,
    ecmwf_ifs_rain  REAL,
    ecmwf_aifs_temp REAL,
    ecmwf_aifs_hum  REAL,
    ecmwf_aifs_rain REAL,
    jma_temp        REAL,
    jma_hum         REAL,
    jma_rain        REAL,
    gfs_temp        REAL,
    gfs_hum         REAL,
    gfs_rain        REAL,
    icon_temp       REAL,
    icon_hum        REAL,
    icon_rain       REAL,
    source          TEXT NOT NULL,       -- open_meteo_backfill / open_meteo_forecast
    fetched_at      TEXT NOT NULL,
    PRIMARY KEY (issued_hour, target_time)
);

CREATE INDEX IF NOT EXISTS idx_om_target ON open_meteo_forecasts (target_time, lead_hours);

-- HKO regional observations from rhrread (nearby stations temp, district rainfall, humidity, UV)
CREATE TABLE IF NOT EXISTS hko_regional_obs (
    recorded_at TEXT NOT NULL,           -- ISO 8601 +08:00
    metric      TEXT NOT NULL,           -- temperature / humidity / rainfall_1h / uv_index
    place       TEXT NOT NULL,           -- e.g. 筲箕灣, 將軍澳, 香港天文台, 東區
    value       REAL NOT NULL,           -- value (or max for rainfall)
    value_min   REAL,                    -- min for rainfall when present
    unit        TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (recorded_at, metric, place)
);

CREATE INDEX IF NOT EXISTS idx_hko_obs_place ON hko_regional_obs (place, metric, recorded_at);

-- HKO current weather icons, warning messages, and warnsum JSON
CREATE TABLE IF NOT EXISTS hko_current_status (
    update_time      TEXT PRIMARY KEY,
    icon_codes       TEXT NOT NULL,      -- JSON array of HKO icon codes
    warning_messages TEXT NOT NULL,      -- JSON array of warning strings
    tc_messages      TEXT NOT NULL,      -- JSON array of tropical cyclone messages
    warnsum_json     TEXT NOT NULL,      -- Raw JSON from dataType=warnsum
    fetched_at       TEXT NOT NULL
);

-- HKO Local Weather Forecast (flw)
CREATE TABLE IF NOT EXISTS hko_local_forecasts (
    update_time         TEXT PRIMARY KEY,
    forecast_period     TEXT NOT NULL,
    general_situation   TEXT NOT NULL,
    forecast_desc       TEXT NOT NULL,
    outlook             TEXT NOT NULL,
    tc_info             TEXT NOT NULL,
    fire_danger_warning TEXT NOT NULL,
    fetched_at          TEXT NOT NULL
);

-- HKO 9-Day Weather Forecast (fnd)
CREATE TABLE IF NOT EXISTS hko_nine_day_forecasts (
    update_time          TEXT NOT NULL,
    forecast_date        TEXT NOT NULL,  -- YYYY-MM-DD
    week                 TEXT NOT NULL,
    temp_max             REAL,
    temp_min             REAL,
    rh_max               REAL,
    rh_min               REAL,
    psr                  TEXT NOT NULL,  -- Probability of Significant Rain (低/中低/中/中高/高)
    forecast_icon        INTEGER,
    forecast_wind        TEXT NOT NULL,
    forecast_weather     TEXT NOT NULL,
    sea_temp_north_point REAL,
    fetched_at           TEXT NOT NULL,
    PRIMARY KEY (update_time, forecast_date)
);

-- Permanent hourly archive (downsampled from observations_1min before 30-day pruning)
CREATE TABLE IF NOT EXISTS observations_hourly (
    hour_ts          TEXT PRIMARY KEY,   -- ISO 8601 e.g. 2026-12-08T00:00:00+08:00
    obs_minutes      INTEGER NOT NULL,
    actual_temp      REAL,
    temp_hi          REAL,
    temp_low         REAL,
    actual_hum       REAL,
    actual_dew       REAL,
    actual_barometer REAL,
    actual_rain      REAL,
    actual_wind_speed REAL,
    wind_gust_max    REAL,
    actual_solar_rad REAL,
    uv_max           REAL,
    archived_at      TEXT NOT NULL
);

-- Operational audit log for monitoring collection health
CREATE TABLE IF NOT EXISTS fetch_logs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    fetched_at   TEXT NOT NULL,
    source       TEXT NOT NULL,
    status       TEXT NOT NULL,          -- ok / error
    rows_parsed  INTEGER NOT NULL DEFAULT 0,
    rows_changed INTEGER NOT NULL DEFAULT 0,
    duration_ms  INTEGER NOT NULL DEFAULT 0,
    error_msg    TEXT
);
"""

VIEW_SQL = """
-- Aligned hourly view comparing Siu Sai Wan actual observations vs best_match, ECMWF IFS & ECMWF AIFS
DROP VIEW IF EXISTS v_hourly_model_vs_actual;
CREATE VIEW v_hourly_model_vs_actual AS
WITH live_hourly AS (
    SELECT
        substr(observed_at, 1, 13) || ':00:00+08:00' AS hour_ts,
        COUNT(*) AS obs_minutes,
        ROUND(AVG(temp_out), 2) AS actual_temp,
        ROUND(AVG(humidity_out), 1) AS actual_hum,
        ROUND(AVG(dew_point), 2) AS actual_dew,
        ROUND(AVG(barometer), 2) AS actual_barometer,
        ROUND(SUM(COALESCE(rain, 0)), 2) AS actual_rain,
        ROUND(AVG(wind_speed), 2) AS actual_wind_speed,
        ROUND(AVG(solar_rad), 1) AS actual_solar_rad
    FROM observations_1min
    GROUP BY substr(observed_at, 1, 13)
),
actual_hourly AS (
    SELECT * FROM live_hourly
    UNION ALL
    SELECT
        h.hour_ts,
        h.obs_minutes,
        h.actual_temp,
        h.actual_hum,
        h.actual_dew,
        h.actual_barometer,
        h.actual_rain,
        h.actual_wind_speed,
        h.actual_solar_rad
    FROM observations_hourly h
    WHERE NOT EXISTS (SELECT 1 FROM live_hourly l WHERE l.hour_ts = h.hour_ts)
),
best_model AS (
    SELECT
        target_time,
        issued_hour,
        lead_hours,
        temp_2m,
        humidity_2m,
        dew_point_2m,
        pressure_msl,
        rain AS model_rain,
        precip_prob,
        wind_speed_10m,
        wind_dir_10m,
        cloud_cover,
        shortwave_rad,
        weather_code,
        ROW_NUMBER() OVER (
            PARTITION BY target_time
            ORDER BY
                CASE WHEN lead_hours >= 1 THEN 0 ELSE 1 END,
                ABS(lead_hours) ASC,
                issued_hour DESC
        ) AS rn
    FROM open_meteo_forecasts
),
best_ecmwf AS (
    SELECT
        target_time,
        ecmwf_ifs_temp,
        ecmwf_ifs_hum,
        ecmwf_ifs_rain,
        ecmwf_aifs_temp,
        ecmwf_aifs_hum,
        ecmwf_aifs_rain,
        ROW_NUMBER() OVER (
            PARTITION BY target_time
            ORDER BY
                CASE WHEN lead_hours >= 1 THEN 0 ELSE 1 END,
                ABS(lead_hours) ASC,
                issued_hour DESC
        ) AS rn
    FROM open_meteo_forecasts
    WHERE ecmwf_ifs_temp IS NOT NULL OR ecmwf_aifs_temp IS NOT NULL
),
best_extra AS (
    SELECT
        target_time,
        jma_temp,
        jma_hum,
        jma_rain,
        gfs_temp,
        gfs_hum,
        gfs_rain,
        icon_temp,
        icon_hum,
        icon_rain,
        ROW_NUMBER() OVER (
            PARTITION BY target_time
            ORDER BY
                CASE WHEN lead_hours >= 1 THEN 0 ELSE 1 END,
                ABS(lead_hours) ASC,
                issued_hour DESC
        ) AS rn
    FROM open_meteo_forecasts
    WHERE jma_temp IS NOT NULL OR gfs_temp IS NOT NULL OR icon_temp IS NOT NULL
)
SELECT
    a.hour_ts,
    a.obs_minutes,
    a.actual_temp,
    m.temp_2m AS model_temp,
    ROUND(a.actual_temp - m.temp_2m, 2) AS temp_bias,
    a.actual_hum,
    m.humidity_2m AS model_hum,
    ROUND(a.actual_hum - m.humidity_2m, 1) AS hum_bias,
    a.actual_barometer,
    m.pressure_msl AS model_pressure,
    ROUND(a.actual_barometer - m.pressure_msl, 2) AS pressure_bias,
    a.actual_rain,
    m.model_rain,
    m.precip_prob,
    a.actual_wind_speed,
    m.wind_speed_10m AS model_wind_speed,
    m.wind_dir_10m AS model_wind_dir,
    a.actual_solar_rad,
    m.shortwave_rad AS model_solar_rad,
    m.cloud_cover,
    m.weather_code,
    m.issued_hour AS model_issued_hour,
    m.lead_hours AS model_lead_hours,
    e.ecmwf_ifs_temp,
    e.ecmwf_ifs_hum,
    e.ecmwf_ifs_rain,
    e.ecmwf_aifs_temp,
    e.ecmwf_aifs_hum,
    e.ecmwf_aifs_rain,
    x.jma_temp,
    x.jma_hum,
    x.jma_rain,
    x.gfs_temp,
    x.gfs_hum,
    x.gfs_rain,
    x.icon_temp,
    x.icon_hum,
    x.icon_rain
FROM actual_hourly a
LEFT JOIN best_model m
    ON a.hour_ts = m.target_time AND m.rn = 1
LEFT JOIN best_ecmwf e
    ON a.hour_ts = e.target_time AND e.rn = 1
LEFT JOIN best_extra x
    ON a.hour_ts = x.target_time AND x.rn = 1;
"""

OPEN_METEO_EXTRA_COLUMNS: list[tuple[str, str]] = [
    ("ecmwf_ifs_temp", "REAL"),
    ("ecmwf_ifs_hum", "REAL"),
    ("ecmwf_ifs_rain", "REAL"),
    ("ecmwf_aifs_temp", "REAL"),
    ("ecmwf_aifs_hum", "REAL"),
    ("ecmwf_aifs_rain", "REAL"),
    ("jma_temp", "REAL"),
    ("jma_hum", "REAL"),
    ("jma_rain", "REAL"),
    ("gfs_temp", "REAL"),
    ("gfs_hum", "REAL"),
    ("gfs_rain", "REAL"),
    ("icon_temp", "REAL"),
    ("icon_hum", "REAL"),
    ("icon_rain", "REAL"),
]


def _ensure_columns(
    conn: sqlite3.Connection, table: str, columns: list[tuple[str, str]]
) -> None:
    """Idempotently add missing columns to an existing SQLite table."""
    existing = {
        row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }
    for col_name, col_type in columns:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")


def connect(db_path: Path) -> sqlite3.Connection:
    """Open SQLite database, run idempotent migrations, and ensure views exist."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    _ensure_columns(conn, "open_meteo_forecasts", OPEN_METEO_EXTRA_COLUMNS)
    conn.executescript(VIEW_SQL)
    return conn


def upsert_observations_1min(
    conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]
) -> tuple[int, int]:
    """Insert or update 1-minute archive rows. Returns (parsed_count, changed_count)."""
    rows_list = list(rows)
    if not rows_list:
        return 0, 0

    before = conn.total_changes
    sql = """
    INSERT INTO observations_1min (
        observed_at, temp_out, temp_hi, temp_low, humidity_out, dew_point,
        wind_speed, wind_dir, wind_dir_deg, wind_run, wind_gust, wind_gust_dir,
        wind_gust_dir_deg, wind_chill, heat_index, thw_index, thsw_index,
        barometer, rain, rain_rate, solar_rad, solar_energy, solar_rad_hi,
        uv_index, uv_dose, uv_hi, heat_dd, cool_dd, et, wind_samp,
        iss_recept, arc_int, source, fetched_at
    ) VALUES (
        :observed_at, :temp_out, :temp_hi, :temp_low, :humidity_out, :dew_point,
        :wind_speed, :wind_dir, :wind_dir_deg, :wind_run, :wind_gust, :wind_gust_dir,
        :wind_gust_dir_deg, :wind_chill, :heat_index, :thw_index, :thsw_index,
        :barometer, :rain, :rain_rate, :solar_rad, :solar_energy, :solar_rad_hi,
        :uv_index, :uv_dose, :uv_hi, :heat_dd, :cool_dd, :et, :wind_samp,
        :iss_recept, :arc_int, :source, :fetched_at
    )
    ON CONFLICT(observed_at) DO UPDATE SET
        temp_out          = excluded.temp_out,
        temp_hi           = excluded.temp_hi,
        temp_low          = excluded.temp_low,
        humidity_out      = excluded.humidity_out,
        dew_point         = excluded.dew_point,
        wind_speed        = excluded.wind_speed,
        wind_dir          = excluded.wind_dir,
        wind_dir_deg      = excluded.wind_dir_deg,
        wind_run          = excluded.wind_run,
        wind_gust         = excluded.wind_gust,
        wind_gust_dir     = excluded.wind_gust_dir,
        wind_gust_dir_deg = excluded.wind_gust_dir_deg,
        wind_chill        = excluded.wind_chill,
        heat_index        = excluded.heat_index,
        thw_index         = excluded.thw_index,
        thsw_index        = excluded.thsw_index,
        barometer         = excluded.barometer,
        rain              = excluded.rain,
        rain_rate         = excluded.rain_rate,
        solar_rad         = excluded.solar_rad,
        solar_energy      = excluded.solar_energy,
        solar_rad_hi      = excluded.solar_rad_hi,
        uv_index          = excluded.uv_index,
        uv_dose           = excluded.uv_dose,
        uv_hi             = excluded.uv_hi,
        heat_dd           = excluded.heat_dd,
        cool_dd           = excluded.cool_dd,
        et                = excluded.et,
        wind_samp         = excluded.wind_samp,
        iss_recept        = excluded.iss_recept,
        arc_int           = excluded.arc_int,
        source            = excluded.source,
        fetched_at        = excluded.fetched_at
    WHERE
        observations_1min.temp_out     IS NOT excluded.temp_out OR
        observations_1min.humidity_out IS NOT excluded.humidity_out OR
        observations_1min.barometer    IS NOT excluded.barometer OR
        observations_1min.rain         IS NOT excluded.rain OR
        observations_1min.solar_rad    IS NOT excluded.solar_rad OR
        observations_1min.wind_speed   IS NOT excluded.wind_speed
    """
    with conn:
        conn.executemany(sql, rows_list)
    return len(rows_list), conn.total_changes - before


def upsert_live_snapshot(
    conn: sqlite3.Connection, row: dict[str, Any]
) -> tuple[int, int]:
    """Insert or update a 5-minute HTML summary snapshot."""
    before = conn.total_changes
    sql = """
    INSERT INTO live_snapshots (
        observed_at, temp_out, humidity_out, barometer, heat_index, wind_chill,
        wind_dir, wind_dir_deg, wind_speed_10m, rain_rate, rain_daily,
        temp_daily_hi, temp_daily_hi_time, temp_daily_low, temp_daily_low_time,
        hum_daily_hi, hum_daily_hi_time, hum_daily_low, hum_daily_low_time,
        uv_index, uv_daily_hi, uv_daily_hi_time, solar_rad,
        solar_rad_daily_hi, solar_rad_daily_time, fetched_at
    ) VALUES (
        :observed_at, :temp_out, :humidity_out, :barometer, :heat_index, :wind_chill,
        :wind_dir, :wind_dir_deg, :wind_speed_10m, :rain_rate, :rain_daily,
        :temp_daily_hi, :temp_daily_hi_time, :temp_daily_low, :temp_daily_low_time,
        :hum_daily_hi, :hum_daily_hi_time, :hum_daily_low, :hum_daily_low_time,
        :uv_index, :uv_daily_hi, :uv_daily_hi_time, :solar_rad,
        :solar_rad_daily_hi, :solar_rad_daily_time, :fetched_at
    )
    ON CONFLICT(observed_at) DO UPDATE SET
        temp_out             = excluded.temp_out,
        humidity_out         = excluded.humidity_out,
        barometer            = excluded.barometer,
        heat_index           = excluded.heat_index,
        wind_chill           = excluded.wind_chill,
        wind_dir             = excluded.wind_dir,
        wind_dir_deg         = excluded.wind_dir_deg,
        wind_speed_10m       = excluded.wind_speed_10m,
        rain_rate            = excluded.rain_rate,
        rain_daily           = excluded.rain_daily,
        temp_daily_hi        = excluded.temp_daily_hi,
        temp_daily_hi_time   = excluded.temp_daily_hi_time,
        temp_daily_low       = excluded.temp_daily_low,
        temp_daily_low_time  = excluded.temp_daily_low_time,
        hum_daily_hi         = excluded.hum_daily_hi,
        hum_daily_hi_time    = excluded.hum_daily_hi_time,
        hum_daily_low        = excluded.hum_daily_low,
        hum_daily_low_time   = excluded.hum_daily_low_time,
        uv_index             = excluded.uv_index,
        uv_daily_hi          = excluded.uv_daily_hi,
        uv_daily_hi_time     = excluded.uv_daily_hi_time,
        solar_rad            = excluded.solar_rad,
        solar_rad_daily_hi   = excluded.solar_rad_daily_hi,
        solar_rad_daily_time = excluded.solar_rad_daily_time,
        fetched_at           = excluded.fetched_at
    """
    with conn:
        conn.execute(sql, row)
    return 1, conn.total_changes - before


def upsert_daily_summaries(
    conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]
) -> tuple[int, int]:
    """Insert or update daily summary rows from NOAA monthly reports."""
    rows_list = list(rows)
    if not rows_list:
        return 0, 0

    before = conn.total_changes
    sql = """
    INSERT INTO daily_summaries (
        summary_date, temp_mean, temp_hi, temp_hi_time, temp_low, temp_low_time,
        heat_deg_days, cool_deg_days, rain_total, wind_speed_avg, wind_gust_hi,
        wind_gust_time, wind_dom_dir, wind_dom_dir_deg, source, fetched_at
    ) VALUES (
        :summary_date, :temp_mean, :temp_hi, :temp_hi_time, :temp_low, :temp_low_time,
        :heat_deg_days, :cool_deg_days, :rain_total, :wind_speed_avg, :wind_gust_hi,
        :wind_gust_time, :wind_dom_dir, :wind_dom_dir_deg, :source, :fetched_at
    )
    ON CONFLICT(summary_date) DO UPDATE SET
        temp_mean        = excluded.temp_mean,
        temp_hi          = excluded.temp_hi,
        temp_hi_time     = excluded.temp_hi_time,
        temp_low         = excluded.temp_low,
        temp_low_time    = excluded.temp_low_time,
        heat_deg_days    = excluded.heat_deg_days,
        cool_deg_days    = excluded.cool_deg_days,
        rain_total       = excluded.rain_total,
        wind_speed_avg   = excluded.wind_speed_avg,
        wind_gust_hi     = excluded.wind_gust_hi,
        wind_gust_time   = excluded.wind_gust_time,
        wind_dom_dir     = excluded.wind_dom_dir,
        wind_dom_dir_deg = excluded.wind_dom_dir_deg,
        source           = excluded.source,
        fetched_at       = excluded.fetched_at
    """
    with conn:
        conn.executemany(sql, rows_list)
    return len(rows_list), conn.total_changes - before


def upsert_monthly_summaries(
    conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]
) -> tuple[int, int]:
    """Insert or update monthly summary rows from NOAA annual reports."""
    rows_list = list(rows)
    if not rows_list:
        return 0, 0

    before = conn.total_changes
    sql = """
    INSERT INTO monthly_summaries (
        year_month, temp_mean_max, temp_mean_min, temp_mean, heat_deg_days,
        cool_deg_days, temp_hi, temp_hi_day, temp_low, temp_low_day,
        days_max_ge_32, rain_total, rain_max_day, rain_max_date,
        rain_days_gt_02, rain_days_gt_2, rain_days_gt_20, wind_speed_avg,
        wind_gust_hi, wind_gust_day, wind_dom_dir, wind_dom_dir_deg,
        source, fetched_at
    ) VALUES (
        :year_month, :temp_mean_max, :temp_mean_min, :temp_mean, :heat_deg_days,
        :cool_deg_days, :temp_hi, :temp_hi_day, :temp_low, :temp_low_day,
        :days_max_ge_32, :rain_total, :rain_max_day, :rain_max_date,
        :rain_days_gt_02, :rain_days_gt_2, :rain_days_gt_20, :wind_speed_avg,
        :wind_gust_hi, :wind_gust_day, :wind_dom_dir, :wind_dom_dir_deg,
        :source, :fetched_at
    )
    ON CONFLICT(year_month) DO UPDATE SET
        temp_mean_max    = excluded.temp_mean_max,
        temp_mean_min    = excluded.temp_mean_min,
        temp_mean        = excluded.temp_mean,
        heat_deg_days    = excluded.heat_deg_days,
        cool_deg_days    = excluded.cool_deg_days,
        temp_hi          = excluded.temp_hi,
        temp_hi_day      = excluded.temp_hi_day,
        temp_low         = excluded.temp_low,
        temp_low_day     = excluded.temp_low_day,
        days_max_ge_32   = excluded.days_max_ge_32,
        rain_total       = excluded.rain_total,
        rain_max_day     = excluded.rain_max_day,
        rain_max_date    = excluded.rain_max_date,
        rain_days_gt_02  = excluded.rain_days_gt_02,
        rain_days_gt_2   = excluded.rain_days_gt_2,
        rain_days_gt_20  = excluded.rain_days_gt_20,
        wind_speed_avg   = excluded.wind_speed_avg,
        wind_gust_hi     = excluded.wind_gust_hi,
        wind_gust_day    = excluded.wind_gust_day,
        wind_dom_dir     = excluded.wind_dom_dir,
        wind_dom_dir_deg = excluded.wind_dom_dir_deg,
        source           = excluded.source,
        fetched_at       = excluded.fetched_at
    """
    with conn:
        conn.executemany(sql, rows_list)
    return len(rows_list), conn.total_changes - before


def upsert_open_meteo_forecasts(
    conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]
) -> tuple[int, int]:
    """Insert or update Open-Meteo hourly forecast rows keyed by (issued_hour, target_time)."""
    rows_list = list(rows)
    if not rows_list:
        return 0, 0

    before = conn.total_changes
    sql = """
    INSERT INTO open_meteo_forecasts (
        issued_hour, target_time, lead_hours, temp_2m, humidity_2m,
        dew_point_2m, apparent_temp, precip_prob, precipitation, rain,
        weather_code, pressure_msl, cloud_cover, wind_speed_10m, wind_dir_10m,
        wind_gusts_10m, shortwave_rad, uv_index,
        ecmwf_ifs_temp, ecmwf_ifs_hum, ecmwf_ifs_rain,
        ecmwf_aifs_temp, ecmwf_aifs_hum, ecmwf_aifs_rain,
        jma_temp, jma_hum, jma_rain,
        gfs_temp, gfs_hum, gfs_rain,
        icon_temp, icon_hum, icon_rain,
        source, fetched_at
    ) VALUES (
        :issued_hour, :target_time, :lead_hours, :temp_2m, :humidity_2m,
        :dew_point_2m, :apparent_temp, :precip_prob, :precipitation, :rain,
        :weather_code, :pressure_msl, :cloud_cover, :wind_speed_10m, :wind_dir_10m,
        :wind_gusts_10m, :shortwave_rad, :uv_index,
        :ecmwf_ifs_temp, :ecmwf_ifs_hum, :ecmwf_ifs_rain,
        :ecmwf_aifs_temp, :ecmwf_aifs_hum, :ecmwf_aifs_rain,
        :jma_temp, :jma_hum, :jma_rain,
        :gfs_temp, :gfs_hum, :gfs_rain,
        :icon_temp, :icon_hum, :icon_rain,
        :source, :fetched_at
    )
    ON CONFLICT(issued_hour, target_time) DO UPDATE SET
        lead_hours      = excluded.lead_hours,
        temp_2m         = excluded.temp_2m,
        humidity_2m     = excluded.humidity_2m,
        dew_point_2m    = excluded.dew_point_2m,
        apparent_temp   = excluded.apparent_temp,
        precip_prob     = excluded.precip_prob,
        precipitation   = excluded.precipitation,
        rain            = excluded.rain,
        weather_code    = excluded.weather_code,
        pressure_msl    = excluded.pressure_msl,
        cloud_cover     = excluded.cloud_cover,
        wind_speed_10m  = excluded.wind_speed_10m,
        wind_dir_10m    = excluded.wind_dir_10m,
        wind_gusts_10m  = excluded.wind_gusts_10m,
        shortwave_rad   = excluded.shortwave_rad,
        uv_index        = excluded.uv_index,
        ecmwf_ifs_temp  = COALESCE(excluded.ecmwf_ifs_temp, open_meteo_forecasts.ecmwf_ifs_temp),
        ecmwf_ifs_hum   = COALESCE(excluded.ecmwf_ifs_hum, open_meteo_forecasts.ecmwf_ifs_hum),
        ecmwf_ifs_rain  = COALESCE(excluded.ecmwf_ifs_rain, open_meteo_forecasts.ecmwf_ifs_rain),
        ecmwf_aifs_temp = COALESCE(excluded.ecmwf_aifs_temp, open_meteo_forecasts.ecmwf_aifs_temp),
        ecmwf_aifs_hum  = COALESCE(excluded.ecmwf_aifs_hum, open_meteo_forecasts.ecmwf_aifs_hum),
        ecmwf_aifs_rain = COALESCE(excluded.ecmwf_aifs_rain, open_meteo_forecasts.ecmwf_aifs_rain),
        jma_temp        = COALESCE(excluded.jma_temp, open_meteo_forecasts.jma_temp),
        jma_hum         = COALESCE(excluded.jma_hum, open_meteo_forecasts.jma_hum),
        jma_rain        = COALESCE(excluded.jma_rain, open_meteo_forecasts.jma_rain),
        gfs_temp        = COALESCE(excluded.gfs_temp, open_meteo_forecasts.gfs_temp),
        gfs_hum         = COALESCE(excluded.gfs_hum, open_meteo_forecasts.gfs_hum),
        gfs_rain        = COALESCE(excluded.gfs_rain, open_meteo_forecasts.gfs_rain),
        icon_temp       = COALESCE(excluded.icon_temp, open_meteo_forecasts.icon_temp),
        icon_hum        = COALESCE(excluded.icon_hum, open_meteo_forecasts.icon_hum),
        icon_rain       = COALESCE(excluded.icon_rain, open_meteo_forecasts.icon_rain),
        source          = excluded.source,
        fetched_at      = excluded.fetched_at
    WHERE
        open_meteo_forecasts.temp_2m IS NOT excluded.temp_2m OR
        open_meteo_forecasts.rain IS NOT excluded.rain OR
        open_meteo_forecasts.precip_prob IS NOT excluded.precip_prob OR
        open_meteo_forecasts.pressure_msl IS NOT excluded.pressure_msl OR
        open_meteo_forecasts.ecmwf_ifs_temp IS NOT excluded.ecmwf_ifs_temp OR
        open_meteo_forecasts.ecmwf_aifs_temp IS NOT excluded.ecmwf_aifs_temp OR
        open_meteo_forecasts.jma_temp IS NOT excluded.jma_temp OR
        open_meteo_forecasts.gfs_temp IS NOT excluded.gfs_temp OR
        open_meteo_forecasts.icon_temp IS NOT excluded.icon_temp
    """
    with conn:
        conn.executemany(sql, rows_list)
    return len(rows_list), conn.total_changes - before


def upsert_hko_regional_obs(
    conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]
) -> tuple[int, int]:
    """Insert or update HKO regional station observations."""
    rows_list = list(rows)
    if not rows_list:
        return 0, 0

    before = conn.total_changes
    sql = """
    INSERT INTO hko_regional_obs (
        recorded_at, metric, place, value, value_min, unit, fetched_at
    ) VALUES (
        :recorded_at, :metric, :place, :value, :value_min, :unit, :fetched_at
    )
    ON CONFLICT(recorded_at, metric, place) DO UPDATE SET
        value      = excluded.value,
        value_min  = excluded.value_min,
        unit       = excluded.unit,
        fetched_at = excluded.fetched_at
    WHERE
        hko_regional_obs.value IS NOT excluded.value OR
        hko_regional_obs.value_min IS NOT excluded.value_min
    """
    with conn:
        conn.executemany(sql, rows_list)
    return len(rows_list), conn.total_changes - before


def upsert_hko_current_status(
    conn: sqlite3.Connection, row: dict[str, Any]
) -> tuple[int, int]:
    """Insert or update HKO current icons & warning snapshot."""
    before = conn.total_changes
    sql = """
    INSERT INTO hko_current_status (
        update_time, icon_codes, warning_messages, tc_messages, warnsum_json, fetched_at
    ) VALUES (
        :update_time, :icon_codes, :warning_messages, :tc_messages, :warnsum_json, :fetched_at
    )
    ON CONFLICT(update_time) DO UPDATE SET
        icon_codes       = excluded.icon_codes,
        warning_messages = excluded.warning_messages,
        tc_messages      = excluded.tc_messages,
        warnsum_json     = excluded.warnsum_json,
        fetched_at       = excluded.fetched_at
    WHERE
        hko_current_status.icon_codes IS NOT excluded.icon_codes OR
        hko_current_status.warning_messages IS NOT excluded.warning_messages OR
        hko_current_status.warnsum_json IS NOT excluded.warnsum_json
    """
    with conn:
        conn.execute(sql, row)
    return 1, conn.total_changes - before


def upsert_hko_local_forecast(
    conn: sqlite3.Connection, row: dict[str, Any]
) -> tuple[int, int]:
    """Insert or update HKO Local Weather Forecast (flw)."""
    before = conn.total_changes
    sql = """
    INSERT INTO hko_local_forecasts (
        update_time, forecast_period, general_situation, forecast_desc,
        outlook, tc_info, fire_danger_warning, fetched_at
    ) VALUES (
        :update_time, :forecast_period, :general_situation, :forecast_desc,
        :outlook, :tc_info, :fire_danger_warning, :fetched_at
    )
    ON CONFLICT(update_time) DO UPDATE SET
        forecast_period     = excluded.forecast_period,
        general_situation   = excluded.general_situation,
        forecast_desc       = excluded.forecast_desc,
        outlook             = excluded.outlook,
        tc_info             = excluded.tc_info,
        fire_danger_warning = excluded.fire_danger_warning,
        fetched_at          = excluded.fetched_at
    WHERE
        hko_local_forecasts.forecast_desc IS NOT excluded.forecast_desc OR
        hko_local_forecasts.outlook IS NOT excluded.outlook
    """
    with conn:
        conn.execute(sql, row)
    return 1, conn.total_changes - before


def upsert_hko_nine_day_forecasts(
    conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]
) -> tuple[int, int]:
    """Insert or update HKO 9-Day Weather Forecast rows."""
    rows_list = list(rows)
    if not rows_list:
        return 0, 0

    before = conn.total_changes
    sql = """
    INSERT INTO hko_nine_day_forecasts (
        update_time, forecast_date, week, temp_max, temp_min, rh_max, rh_min,
        psr, forecast_icon, forecast_wind, forecast_weather,
        sea_temp_north_point, fetched_at
    ) VALUES (
        :update_time, :forecast_date, :week, :temp_max, :temp_min, :rh_max, :rh_min,
        :psr, :forecast_icon, :forecast_wind, :forecast_weather,
        :sea_temp_north_point, :fetched_at
    )
    ON CONFLICT(update_time, forecast_date) DO UPDATE SET
        temp_max             = excluded.temp_max,
        temp_min             = excluded.temp_min,
        rh_max               = excluded.rh_max,
        rh_min               = excluded.rh_min,
        psr                  = excluded.psr,
        forecast_icon        = excluded.forecast_icon,
        forecast_wind        = excluded.forecast_wind,
        forecast_weather     = excluded.forecast_weather,
        sea_temp_north_point = excluded.sea_temp_north_point,
        fetched_at           = excluded.fetched_at
    WHERE
        hko_nine_day_forecasts.temp_max IS NOT excluded.temp_max OR
        hko_nine_day_forecasts.temp_min IS NOT excluded.temp_min OR
        hko_nine_day_forecasts.forecast_weather IS NOT excluded.forecast_weather
    """
    with conn:
        conn.executemany(sql, rows_list)
    return len(rows_list), conn.total_changes - before


def log_fetch(
    conn: sqlite3.Connection,
    *,
    fetched_at: str,
    source: str,
    status: str,
    rows_parsed: int,
    rows_changed: int,
    duration_ms: int,
    error_msg: str | None = None,
) -> None:
    """Append an execution audit row to fetch_logs."""
    with conn:
        conn.execute(
            """
            INSERT INTO fetch_logs (
                fetched_at, source, status, rows_parsed, rows_changed,
                duration_ms, error_msg
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fetched_at,
                source,
                status,
                rows_parsed,
                rows_changed,
                duration_ms,
                error_msg,
            ),
        )


def export_tables_to_csv(conn: sqlite3.Connection, export_dir: Path) -> list[Path]:
    """Export weather tables and aligned comparison view to CSV files."""
    export_dir.mkdir(parents=True, exist_ok=True)
    exports = [
        ("observations_1min", "observed_at ASC"),
        ("live_snapshots", "observed_at ASC"),
        ("daily_summaries", "summary_date ASC"),
        ("monthly_summaries", "year_month ASC"),
        ("open_meteo_forecasts", "issued_hour ASC, target_time ASC"),
        ("hko_regional_obs", "recorded_at ASC, metric ASC, place ASC"),
        ("hko_local_forecasts", "update_time ASC"),
        ("hko_nine_day_forecasts", "update_time ASC, forecast_date ASC"),
        ("v_hourly_model_vs_actual", "hour_ts ASC"),
    ]
    written: list[Path] = []
    for name, order_clause in exports:
        cursor = conn.execute(f"SELECT * FROM {name} ORDER BY {order_clause}")
        cols = [d[0] for d in cursor.description]
        out_path = export_dir / f"{name}.csv"
        with out_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(cols)
            writer.writerows(cursor.fetchall())
        written.append(out_path)
    return written


def get_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return summary metrics across local, HKO, Open-Meteo, and model-bias views."""
    obs_row = conn.execute(
        """
        SELECT
            COUNT(*) AS cnt,
            MIN(observed_at) AS min_ts,
            MAX(observed_at) AS max_ts,
            ROUND(AVG(temp_out), 2) AS avg_temp,
            MIN(temp_out) AS min_temp,
            MAX(temp_out) AS max_temp,
            ROUND(SUM(COALESCE(rain, 0)), 2) AS total_rain
        FROM observations_1min
        """
    ).fetchone()

    latest_obs = conn.execute(
        """
        SELECT observed_at, temp_out, humidity_out, dew_point, barometer,
               wind_dir, wind_speed, rain_rate, solar_rad, uv_index
        FROM observations_1min
        ORDER BY observed_at DESC
        LIMIT 1
        """
    ).fetchone()

    live_row = conn.execute(
        "SELECT COUNT(*) AS cnt, MAX(observed_at) AS max_ts FROM live_snapshots"
    ).fetchone()
    daily_row = conn.execute(
        "SELECT COUNT(*) AS cnt, MIN(summary_date) AS min_d, MAX(summary_date) AS max_d FROM daily_summaries"
    ).fetchone()
    monthly_row = conn.execute(
        "SELECT COUNT(*) AS cnt, MIN(year_month) AS min_m, MAX(year_month) AS max_m FROM monthly_summaries"
    ).fetchone()
    om_row = conn.execute(
        """
        SELECT
            COUNT(*) AS cnt,
            COUNT(DISTINCT issued_hour) AS issued_runs,
            MIN(target_time) AS min_target,
            MAX(target_time) AS max_target
        FROM open_meteo_forecasts
        """
    ).fetchone()
    hko_obs_row = conn.execute(
        """
        SELECT COUNT(*) AS cnt, MAX(recorded_at) AS max_ts, COUNT(DISTINCT place) AS places
        FROM hko_regional_obs
        """
    ).fetchone()
    hko_flw_row = conn.execute(
        "SELECT COUNT(*) AS cnt, MAX(update_time) AS max_ts FROM hko_local_forecasts"
    ).fetchone()
    hko_fnd_row = conn.execute(
        "SELECT COUNT(*) AS cnt, MAX(update_time) AS max_ts FROM hko_nine_day_forecasts"
    ).fetchone()
    bias_row = conn.execute(
        """
        SELECT
            COUNT(*) AS paired_hours,
            ROUND(AVG(temp_bias), 2) AS mean_temp_bias_c,
            ROUND(AVG(ABS(temp_bias)), 2) AS temp_mae_c,
            ROUND(AVG(hum_bias), 1) AS mean_hum_bias_pct,
            ROUND(AVG(pressure_bias), 2) AS mean_pressure_bias_hpa
        FROM v_hourly_model_vs_actual
        WHERE model_temp IS NOT NULL
        """
    ).fetchone()

    hourly_arch_row = conn.execute(
        "SELECT COUNT(*) AS cnt, MIN(hour_ts) AS min_ts, MAX(hour_ts) AS max_ts FROM observations_hourly"
    ).fetchone()

    return {
        "observations_1min": dict(obs_row) if obs_row else {},
        "observations_hourly_archive": dict(hourly_arch_row) if hourly_arch_row else {},
        "latest_observation": dict(latest_obs) if latest_obs else {},
        "live_snapshots": dict(live_row) if live_row else {},
        "daily_summaries": dict(daily_row) if daily_row else {},
        "monthly_summaries": dict(monthly_row) if monthly_row else {},
        "open_meteo_forecasts": dict(om_row) if om_row else {},
        "hko_regional_obs": dict(hko_obs_row) if hko_obs_row else {},
        "hko_local_forecasts": dict(hko_flw_row) if hko_flw_row else {},
        "hko_nine_day_forecasts": dict(hko_fnd_row) if hko_fnd_row else {},
        "siusaiwan_vs_open_meteo_bias": dict(bias_row) if bias_row else {},
    }


def prune_and_archive(
    conn: sqlite3.Connection,
    *,
    keep_1min_days: int = 30,
    keep_logs_days: int = 30,
    keep_hko_obs_days: int = 90,
    archived_at: str | None = None,
) -> dict[str, int]:
    """Archive old 1-minute data into permanent hourly summaries and prune bulky rows.

    Keeps weather.db compact (< ~25 MB) for multi-year free GitHub hosting without losing
    hourly climate history, daily/monthly summaries, or canonical forecast-vs-actual pairs.
    """
    hkt = timezone(timedelta(hours=8))
    now_dt = datetime.now(hkt).replace(microsecond=0)
    if archived_at is None:
        archived_at = now_dt.isoformat()

    cutoff_1min = (now_dt - timedelta(days=keep_1min_days)).replace(minute=0, second=0).isoformat()
    cutoff_logs = (now_dt - timedelta(days=keep_logs_days)).isoformat()
    cutoff_hko = (now_dt - timedelta(days=keep_hko_obs_days)).isoformat()

    with conn:
        # 1. Archive completed hours older than keep_1min_days into permanent observations_hourly
        arch_cur = conn.execute(
            """
            INSERT INTO observations_hourly (
                hour_ts, obs_minutes, actual_temp, temp_hi, temp_low,
                actual_hum, actual_dew, actual_barometer, actual_rain,
                actual_wind_speed, wind_gust_max, actual_solar_rad, uv_max,
                archived_at
            )
            SELECT
                substr(observed_at, 1, 13) || ':00:00+08:00' AS hour_ts,
                COUNT(*) AS obs_minutes,
                ROUND(AVG(temp_out), 2),
                MAX(temp_hi),
                MIN(temp_low),
                ROUND(AVG(humidity_out), 1),
                ROUND(AVG(dew_point), 2),
                ROUND(AVG(barometer), 2),
                ROUND(SUM(COALESCE(rain, 0)), 2),
                ROUND(AVG(wind_speed), 2),
                MAX(wind_gust),
                ROUND(AVG(solar_rad), 1),
                MAX(uv_index),
                ?
            FROM observations_1min
            WHERE observed_at < ?
            GROUP BY substr(observed_at, 1, 13)
            ON CONFLICT(hour_ts) DO UPDATE SET
                obs_minutes       = excluded.obs_minutes,
                actual_temp       = excluded.actual_temp,
                temp_hi           = excluded.temp_hi,
                temp_low          = excluded.temp_low,
                actual_hum        = excluded.actual_hum,
                actual_dew        = excluded.actual_dew,
                actual_barometer  = excluded.actual_barometer,
                actual_rain       = excluded.actual_rain,
                actual_wind_speed = excluded.actual_wind_speed,
                wind_gust_max     = excluded.wind_gust_max,
                actual_solar_rad  = excluded.actual_solar_rad,
                uv_max            = excluded.uv_max,
                archived_at       = excluded.archived_at
            """,
            (archived_at, cutoff_1min),
        )
        archived_hours = arch_cur.rowcount

        # 2. Prune 1-minute rows already archived
        pruned_1min = conn.execute(
            "DELETE FROM observations_1min WHERE observed_at < ?",
            (cutoff_1min,),
        ).rowcount

        # 3. Prune non-canonical Open-Meteo lead hours older than keep_1min_days
        #    (retain lead_hours <= 0 backfill + canonical 1/3/6/12/24h evaluation snapshots forever)
        pruned_om = conn.execute(
            """
            DELETE FROM open_meteo_forecasts
            WHERE target_time < ?
              AND lead_hours > 0
              AND lead_hours NOT IN (1, 3, 6, 12, 24)
            """,
            (cutoff_1min,),
        ).rowcount

        # 4. Prune high-frequency HKO regional obs older than keep_hko_obs_days
        pruned_hko = conn.execute(
            "DELETE FROM hko_regional_obs WHERE recorded_at < ?",
            (cutoff_hko,),
        ).rowcount

        # 5. Prune old operational fetch logs
        pruned_logs = conn.execute(
            "DELETE FROM fetch_logs WHERE fetched_at < ?",
            (cutoff_logs,),
        ).rowcount

    total_pruned = pruned_1min + pruned_om + pruned_hko + pruned_logs
    if total_pruned > 0:
        conn.execute("VACUUM")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    return {
        "archived_hours": archived_hours,
        "pruned_1min": pruned_1min,
        "pruned_open_meteo": pruned_om,
        "pruned_hko_obs": pruned_hko,
        "pruned_fetch_logs": pruned_logs,
    }
