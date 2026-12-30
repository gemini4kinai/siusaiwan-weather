#!/usr/bin/env python3
"""CLI collector for Siu Sai Wan (LHYMSS) + HKO + Open-Meteo weather data.

Usage examples:
  python3 -m collector.main --mode backfill --export-csv --stats
  python3 -m collector.main --mode poll --export-csv
  python3 -m collector.main --mode external-only --stats
  python3 -m collector.main --mode daemon --interval 300
  python3 -m collector.main --stats
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, external, parsers

BASE_URL = "http://weather.lhymss.edu.hk/weather/"
USER_AGENT = "SiuSaiWanWeatherCollector/1.1 (+polite-5min-research-project)"
HKT = timezone(timedelta(hours=8))

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "weather.db"
DEFAULT_EXPORT_DIR = Path(__file__).resolve().parent.parent / "data" / "exports"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("collector")


def now_hkt_iso() -> str:
    return datetime.now(HKT).replace(microsecond=0).isoformat()


def fetch_bytes(filename: str, timeout: int = 20, retries: int = 3) -> bytes:
    """Fetch an LHYMSS file with polite headers and exponential backoff."""
    url = BASE_URL + filename
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            if attempt < retries:
                sleep_s = 2 ** attempt
                logger.warning(
                    "Fetch failed for %s (attempt %d/%d): %s; retrying in %ds",
                    filename,
                    attempt,
                    retries,
                    exc,
                    sleep_s,
                )
                time.sleep(sleep_s)
    raise RuntimeError(f"Failed to fetch {url} after {retries} attempts: {last_err}")


def collect_lhymss_source(conn: sqlite3.Connection, filename: str) -> None:
    """Fetch, parse, persist, and audit-log one LHYMSS source file."""
    started = time.monotonic()
    fetched_at = now_hkt_iso()
    try:
        raw = fetch_bytes(filename)
        if filename in {"downld02.txt", "downld08.txt"}:
            parsed = parsers.parse_downld_txt(raw, source=filename, fetched_at=fetched_at)
            n_parsed, n_changed = db.upsert_observations_1min(conn, parsed)
        elif filename == "Weather_Summary_LHYMSS.htm":
            snap = parsers.parse_summary_html(raw, fetched_at=fetched_at)
            n_parsed, n_changed = db.upsert_live_snapshot(conn, snap)
        elif filename in {"NOAAMO.TXT", "NOAAPRMO.TXT"}:
            parsed = parsers.parse_noaa_monthly(raw, source=filename, fetched_at=fetched_at)
            n_parsed, n_changed = db.upsert_daily_summaries(conn, parsed)
        elif filename in {"NOAAYR.TXT", "NOAAPRYR.TXT"}:
            parsed = parsers.parse_noaa_annual(raw, source=filename, fetched_at=fetched_at)
            n_parsed, n_changed = db.upsert_monthly_summaries(conn, parsed)
        else:
            raise ValueError(f"Unsupported LHYMSS source filename: {filename}")

        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source=filename,
            status="ok",
            rows_parsed=n_parsed,
            rows_changed=n_changed,
            duration_ms=elapsed_ms,
        )
        logger.info(
            "%-28s | parsed=%5d | upserted=%5d | %4dms",
            filename,
            n_parsed,
            n_changed,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source=filename,
            status="error",
            rows_parsed=0,
            rows_changed=0,
            duration_ms=elapsed_ms,
            error_msg=str(exc),
        )
        logger.error("Failed collecting %s: %s", filename, exc)


def collect_open_meteo(
    conn: sqlite3.Connection, *, past_days: int = 0, forecast_days: int = 3
) -> None:
    """Fetch and persist Open-Meteo hourly forecast snapshot for Siu Sai Wan."""
    source = "open_meteo_backfill" if past_days > 0 else "open_meteo_forecast"
    started = time.monotonic()
    fetched_at = now_hkt_iso()
    try:
        url = external.build_open_meteo_url(past_days=past_days, forecast_days=forecast_days)
        payload = external.fetch_json(url)
        rows = external.parse_open_meteo_forecast(
            payload, source=source, fetched_at=fetched_at
        )
        n_parsed, n_changed = db.upsert_open_meteo_forecasts(conn, rows)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source=source,
            status="ok",
            rows_parsed=n_parsed,
            rows_changed=n_changed,
            duration_ms=elapsed_ms,
        )
        logger.info(
            "%-28s | parsed=%5d | upserted=%5d | %4dms",
            source,
            n_parsed,
            n_changed,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source=source,
            status="error",
            rows_parsed=0,
            rows_changed=0,
            duration_ms=elapsed_ms,
            error_msg=str(exc),
        )
        logger.error("Failed collecting %s: %s", source, exc)


def collect_hko(
    conn: sqlite3.Connection, *, include_fnd: bool = True
) -> None:
    """Fetch and persist HKO rhrread, warnsum, flw, and optionally 9-day fnd."""
    # 1. rhrread + warnsum
    started = time.monotonic()
    fetched_at = now_hkt_iso()
    try:
        rhr_payload = external.fetch_json(external.HKO_ENDPOINTS["hko_rhrread"])
        warnsum_payload = external.fetch_json(external.HKO_ENDPOINTS["hko_warnsum"])
        obs_rows, status_row = external.parse_hko_rhrread(
            rhr_payload, warnsum=warnsum_payload, fetched_at=fetched_at
        )
        p1, c1 = db.upsert_hko_regional_obs(conn, obs_rows)
        p2, c2 = db.upsert_hko_current_status(conn, status_row)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="hko_rhrread+warnsum",
            status="ok",
            rows_parsed=p1 + p2,
            rows_changed=c1 + c2,
            duration_ms=elapsed_ms,
        )
        logger.info(
            "%-28s | parsed=%5d | upserted=%5d | %4dms",
            "hko_rhrread+warnsum",
            p1 + p2,
            c1 + c2,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="hko_rhrread+warnsum",
            status="error",
            rows_parsed=0,
            rows_changed=0,
            duration_ms=elapsed_ms,
            error_msg=str(exc),
        )
        logger.error("Failed collecting hko_rhrread+warnsum: %s", exc)

    # 2. Local Weather Forecast (flw)
    started = time.monotonic()
    fetched_at = now_hkt_iso()
    try:
        flw_payload = external.fetch_json(external.HKO_ENDPOINTS["hko_flw"])
        flw_row = external.parse_hko_flw(flw_payload, fetched_at=fetched_at)
        n_parsed, n_changed = db.upsert_hko_local_forecast(conn, flw_row)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="hko_flw",
            status="ok",
            rows_parsed=n_parsed,
            rows_changed=n_changed,
            duration_ms=elapsed_ms,
        )
        logger.info(
            "%-28s | parsed=%5d | upserted=%5d | %4dms",
            "hko_flw",
            n_parsed,
            n_changed,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="hko_flw",
            status="error",
            rows_parsed=0,
            rows_changed=0,
            duration_ms=elapsed_ms,
            error_msg=str(exc),
        )
        logger.error("Failed collecting hko_flw: %s", exc)

    # 3. 9-Day Forecast (fnd)
    if include_fnd:
        started = time.monotonic()
        fetched_at = now_hkt_iso()
        try:
            fnd_payload = external.fetch_json(external.HKO_ENDPOINTS["hko_fnd"])
            fnd_rows = external.parse_hko_fnd(fnd_payload, fetched_at=fetched_at)
            n_parsed, n_changed = db.upsert_hko_nine_day_forecasts(conn, fnd_rows)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            db.log_fetch(
                conn,
                fetched_at=fetched_at,
                source="hko_fnd",
                status="ok",
                rows_parsed=n_parsed,
                rows_changed=n_changed,
                duration_ms=elapsed_ms,
            )
            logger.info(
                "%-28s | parsed=%5d | upserted=%5d | %4dms",
                "hko_fnd",
                n_parsed,
                n_changed,
                elapsed_ms,
            )
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            db.log_fetch(
                conn,
                fetched_at=fetched_at,
                source="hko_fnd",
                status="error",
                rows_parsed=0,
                rows_changed=0,
                duration_ms=elapsed_ms,
                error_msg=str(exc),
            )
            logger.error("Failed collecting hko_fnd: %s", exc)


def collect_light_and_env(
    conn: sqlite3.Connection,
    *,
    aq_past_days: int = 2,
    force_inventory: bool = False,
) -> None:
    """Fetch HK Gov open data for light pollution & night-sky optical environment.

    Sources:
      1. HKO 10-minute mean visibility (LTMV: Sai Wan Ho, Central, CLK, Waglan)
      2. EPD hourly AQHI across 18 Hong Kong monitoring stations
      3. Open-Meteo Air Quality (PM2.5, PM10, Aerosol Optical Depth) at Siu Sai Wan
      4. HKO monthly sunrise/sunset (SRS) & moonrise/moonset (MRS)
      5. HyD public lamp post inventory & DPO smart lampposts (refreshed every 7 days)
    """
    # 1. HKO 10-min Mean Visibility (LTMV)
    started = time.monotonic()
    fetched_at = now_hkt_iso()
    try:
        vis_payload = external.fetch_json(external.HKO_ENDPOINTS["hko_ltmv"])
        vis_rows = external.parse_hko_visibility(vis_payload, fetched_at=fetched_at)
        n_parsed, n_changed = db.upsert_hko_visibility(conn, vis_rows)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="hko_ltmv",
            status="ok",
            rows_parsed=n_parsed,
            rows_changed=n_changed,
            duration_ms=elapsed_ms,
        )
        logger.info(
            "%-28s | parsed=%5d | upserted=%5d | %4dms",
            "hko_ltmv",
            n_parsed,
            n_changed,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="hko_ltmv",
            status="error",
            rows_parsed=0,
            rows_changed=0,
            duration_ms=elapsed_ms,
            error_msg=str(exc),
        )
        logger.error("Failed collecting hko_ltmv: %s", exc)

    # 2. EPD Individual Station AQHI
    started = time.monotonic()
    fetched_at = now_hkt_iso()
    try:
        aqhi_payload = external.fetch_json(external.EPD_AQHI_INDIVIDUAL_URL)
        aqhi_rows = external.parse_epd_aqhi(aqhi_payload, fetched_at=fetched_at)
        n_parsed, n_changed = db.upsert_epd_aqhi(conn, aqhi_rows)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="epd_aqhi",
            status="ok",
            rows_parsed=n_parsed,
            rows_changed=n_changed,
            duration_ms=elapsed_ms,
        )
        logger.info(
            "%-28s | parsed=%5d | upserted=%5d | %4dms",
            "epd_aqhi",
            n_parsed,
            n_changed,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="epd_aqhi",
            status="error",
            rows_parsed=0,
            rows_changed=0,
            duration_ms=elapsed_ms,
            error_msg=str(exc),
        )
        logger.error("Failed collecting epd_aqhi: %s", exc)

    # 3. Open-Meteo Air Quality (PM2.5, PM10, AOD) + Lead-Hour Snapshots for Causal Backtesting
    started = time.monotonic()
    fetched_at = now_hkt_iso()
    try:
        aq_url = external.build_open_meteo_air_quality_url(
            past_days=aq_past_days, forecast_days=2
        )
        aq_payload = external.fetch_json(aq_url)
        aq_rows = external.parse_open_meteo_air_quality(aq_payload, fetched_at=fetched_at)
        aq_snaps = external.parse_open_meteo_air_quality_snapshots(
            aq_payload, fetched_at=fetched_at
        )
        n_parsed, n_changed = db.upsert_air_quality_hourly(conn, aq_rows)
        _, snap_changed = db.upsert_air_quality_snapshots(conn, aq_snaps)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="open_meteo_aq",
            status="ok",
            rows_parsed=n_parsed,
            rows_changed=n_changed + snap_changed,
            duration_ms=elapsed_ms,
        )
        logger.info(
            "%-28s | parsed=%5d | upserted=%5d | %4dms",
            "open_meteo_aq+snaps",
            n_parsed,
            n_changed + snap_changed,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="open_meteo_aq",
            status="error",
            rows_parsed=0,
            rows_changed=0,
            duration_ms=elapsed_ms,
            error_msg=str(exc),
        )
        logger.error("Failed collecting open_meteo_aq: %s", exc)

    # 3b. EPD Past 24-Hour Pollutant Concentrations XML (PM2.5, PM10, NO2, O3, SO2, CO)
    started = time.monotonic()
    fetched_at = now_hkt_iso()
    try:
        xml_text = external.fetch_text(external.EPD_24H_POLLUTANT_XML_URL, timeout=25)
        poll_rows = external.parse_epd_24h_pollutants(xml_text, fetched_at=fetched_at)
        n_parsed, n_changed = db.upsert_epd_pollutants(conn, poll_rows)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="epd_24h_pollutants",
            status="ok",
            rows_parsed=n_parsed,
            rows_changed=n_changed,
            duration_ms=elapsed_ms,
        )
        logger.info(
            "%-28s | parsed=%5d | upserted=%5d | %4dms",
            "epd_24h_pollutants",
            n_parsed,
            n_changed,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="epd_24h_pollutants",
            status="error",
            rows_parsed=0,
            rows_changed=0,
            duration_ms=elapsed_ms,
            error_msg=str(exc),
        )
        logger.error("Failed collecting epd_24h_pollutants: %s", exc)

    # 4. HKO Astronomy (SRS + MRS) — only fetch monthly schedule if today or tomorrow is absent
    now_dt = datetime.now(HKT)
    check_dates = [now_dt.date(), (now_dt + timedelta(days=2)).date()]
    months_needed: set[tuple[int, int]] = set()
    for d in check_dates:
        if not db.has_hko_astronomy_for_date(conn, d.isoformat()):
            months_needed.add((d.year, d.month))

    for year, month in sorted(months_needed):
        started = time.monotonic()
        fetched_at = now_hkt_iso()
        src_name = f"hko_astro_{year}_{month:02d}"
        try:
            srs_payload = external.fetch_json(
                external.build_hko_astronomy_url("SRS", year, month)
            )
            mrs_payload = external.fetch_json(
                external.build_hko_astronomy_url("MRS", year, month)
            )
            astro_rows = external.parse_hko_astronomy(
                srs_payload, mrs_payload, fetched_at=fetched_at
            )
            n_parsed, n_changed = db.upsert_hko_astronomy(conn, astro_rows)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            db.log_fetch(
                conn,
                fetched_at=fetched_at,
                source=src_name,
                status="ok",
                rows_parsed=n_parsed,
                rows_changed=n_changed,
                duration_ms=elapsed_ms,
            )
            logger.info(
                "%-28s | parsed=%5d | upserted=%5d | %4dms",
                src_name,
                n_parsed,
                n_changed,
                elapsed_ms,
            )
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            db.log_fetch(
                conn,
                fetched_at=fetched_at,
                source=src_name,
                status="error",
                rows_parsed=0,
                rows_changed=0,
                duration_ms=elapsed_ms,
                error_msg=str(exc),
            )
            logger.error("Failed collecting %s: %s", src_name, exc)

    # 4b. HKO Grass Temperature (17:00-08:00) & Direct/Diffuse Solar Radiation
    started = time.monotonic()
    fetched_at = now_hkt_iso()
    try:
        opt_rows: list[dict[str, object]] = []
        grass_csv = external.fetch_text(external.HKO_GRASS_TEMP_CSV_URL, timeout=15)
        opt_rows.extend(external.parse_hko_grass_temp(grass_csv, fetched_at=fetched_at))
        solar_csv = external.fetch_text(external.HKO_SOLAR_RAD_CSV_URL, timeout=15)
        opt_rows.extend(external.parse_hko_solar_radiation(solar_csv, fetched_at=fetched_at))
        n_parsed, n_changed = db.upsert_hko_optical_obs(conn, opt_rows)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="hko_grass_solar",
            status="ok",
            rows_parsed=n_parsed,
            rows_changed=n_changed,
            duration_ms=elapsed_ms,
        )
        logger.info(
            "%-28s | parsed=%5d | upserted=%5d | %4dms",
            "hko_grass_solar",
            n_parsed,
            n_changed,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="hko_grass_solar",
            status="error",
            rows_parsed=0,
            rows_changed=0,
            duration_ms=elapsed_ms,
            error_msg=str(exc),
        )
        logger.error("Failed collecting hko_grass_solar: %s", exc)

    # 4c. HKO Weather Camera Upper-Sky Photometry (CWB, VPB, WGL, CP1 — numbers only, no images stored)
    started = time.monotonic()
    fetched_at = now_hkt_iso()
    try:
        astro_row = conn.execute(
            "SELECT sunrise, sunset FROM hko_astronomy_daily WHERE obs_date = ?",
            (now_dt.date().isoformat(),),
        ).fetchone()
        sunrise_s = (astro_row["sunrise"] if astro_row and astro_row["sunrise"] else "06:45")
        sunset_s = (astro_row["sunset"] if astro_row and astro_row["sunset"] else "18:00")
        cur_hhmm = now_dt.strftime("%H:%M")
        is_night = cur_hhmm >= sunset_s or cur_hhmm < sunrise_s

        cam_rows = external.fetch_hko_sky_camera_photometry(
            is_night=is_night, fetched_at=fetched_at
        )
        n_parsed, n_changed = db.upsert_hko_sky_camera_obs(conn, cam_rows)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="hko_sky_cameras",
            status="ok",
            rows_parsed=n_parsed,
            rows_changed=n_changed,
            duration_ms=elapsed_ms,
        )
        logger.info(
            "%-28s | parsed=%5d | upserted=%5d | %4dms",
            "hko_sky_cameras",
            n_parsed,
            n_changed,
            elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        db.log_fetch(
            conn,
            fetched_at=fetched_at,
            source="hko_sky_cameras",
            status="error",
            rows_parsed=0,
            rows_changed=0,
            duration_ms=elapsed_ms,
            error_msg=str(exc),
        )
        logger.error("Failed collecting hko_sky_cameras: %s", exc)

    # 5. HyD Lamp Post Inventory (~145k rows -> compact JSON summary, refresh weekly)
    lamp_age = db.get_hk_light_inventory_age_days(conn, "hyd_lamppost_summary")
    if force_inventory or lamp_age is None or lamp_age >= 7.0:
        started = time.monotonic()
        fetched_at = now_hkt_iso()
        try:
            csv_text = external.fetch_text(external.HYD_LAMPPOST_CSV_URL, timeout=45)
            total_cnt, summary = external.parse_hyd_lamppost_summary(
                csv_text, fetched_at=fetched_at
            )
            n_parsed, n_changed = db.upsert_hk_light_inventory(
                conn,
                dataset_key="hyd_lamppost_summary",
                updated_at=fetched_at,
                record_count=total_cnt,
                payload_json=json.dumps(summary, ensure_ascii=False),
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            db.log_fetch(
                conn,
                fetched_at=fetched_at,
                source="hyd_lamppost_csv",
                status="ok",
                rows_parsed=n_parsed,
                rows_changed=n_changed,
                duration_ms=elapsed_ms,
            )
            logger.info(
                "%-28s | parsed=%5d | upserted=%5d | %4dms",
                "hyd_lamppost_csv",
                n_parsed,
                n_changed,
                elapsed_ms,
            )
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            db.log_fetch(
                conn,
                fetched_at=fetched_at,
                source="hyd_lamppost_csv",
                status="error",
                rows_parsed=0,
                rows_changed=0,
                duration_ms=elapsed_ms,
                error_msg=str(exc),
            )
            logger.error("Failed collecting hyd_lamppost_csv: %s", exc)

    # 6. DPO Smart Lampposts Summary (refresh weekly)
    slp_age = db.get_hk_light_inventory_age_days(conn, "dpo_smart_lamppost_summary")
    if force_inventory or slp_age is None or slp_age >= 7.0:
        started = time.monotonic()
        fetched_at = now_hkt_iso()
        try:
            csv_text = external.fetch_text(external.DPO_SMART_LAMPPOST_CSV_URL, timeout=25)
            total_cnt, summary = external.parse_smart_lamppost_summary(
                csv_text, fetched_at=fetched_at
            )
            n_parsed, n_changed = db.upsert_hk_light_inventory(
                conn,
                dataset_key="dpo_smart_lamppost_summary",
                updated_at=fetched_at,
                record_count=total_cnt,
                payload_json=json.dumps(summary, ensure_ascii=False),
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            db.log_fetch(
                conn,
                fetched_at=fetched_at,
                source="dpo_smart_lamppost_csv",
                status="ok",
                rows_parsed=n_parsed,
                rows_changed=n_changed,
                duration_ms=elapsed_ms,
            )
            logger.info(
                "%-28s | parsed=%5d | upserted=%5d | %4dms",
                "dpo_smart_lamppost_csv",
                n_parsed,
                n_changed,
                elapsed_ms,
            )
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            db.log_fetch(
                conn,
                fetched_at=fetched_at,
                source="dpo_smart_lamppost_csv",
                status="error",
                rows_parsed=0,
                rows_changed=0,
                duration_ms=elapsed_ms,
                error_msg=str(exc),
            )
            logger.error("Failed collecting dpo_smart_lamppost_csv: %s", exc)


def run_backfill(
    conn: sqlite3.Connection,
    *,
    skip_external: bool = False,
    force_inventory: bool = False,
) -> None:
    """Full initial collection: LHYMSS 8-day + NOAA + Open-Meteo (past 8d + 3d) + HKO + Light/Env."""
    sources = [
        "downld08.txt",
        "Weather_Summary_LHYMSS.htm",
        "NOAAMO.TXT",
        "NOAAPRMO.TXT",
        "NOAAYR.TXT",
        "NOAAPRYR.TXT",
    ]
    for i, src in enumerate(sources):
        if i > 0:
            time.sleep(1.0)
        collect_lhymss_source(conn, src)

    if not skip_external:
        collect_open_meteo(conn, past_days=8, forecast_days=3)
        collect_hko(conn, include_fnd=True)
        collect_light_and_env(conn, aq_past_days=5, force_inventory=force_inventory)


def run_poll(
    conn: sqlite3.Connection,
    *,
    include_monthly: bool = False,
    skip_external: bool = False,
    include_open_meteo: bool = True,
    include_fnd: bool = True,
    force_inventory: bool = False,
) -> None:
    """Lightweight incremental poll of LHYMSS + HKO + Open-Meteo + HK Gov Light/Env."""
    sources = ["downld02.txt", "Weather_Summary_LHYMSS.htm"]
    if include_monthly:
        sources.append("NOAAMO.TXT")
    for i, src in enumerate(sources):
        if i > 0:
            time.sleep(1.0)
        collect_lhymss_source(conn, src)

    if not skip_external:
        collect_hko(conn, include_fnd=include_fnd)
        if include_open_meteo:
            collect_open_meteo(conn, past_days=0, forecast_days=3)
        collect_light_and_env(conn, aq_past_days=2, force_inventory=force_inventory)


def run_external_only(
    conn: sqlite3.Connection,
    *,
    past_days: int = 0,
    force_inventory: bool = False,
) -> None:
    """Collect only HKO Open Data, Open-Meteo, and HK Gov Light/Env datasets."""
    collect_open_meteo(conn, past_days=past_days, forecast_days=3)
    collect_hko(conn, include_fnd=True)
    collect_light_and_env(
        conn, aq_past_days=max(2, min(past_days, 7)), force_inventory=force_inventory
    )


def run_daemon(
    conn: sqlite3.Connection,
    interval_s: int,
    export_dir: Path | None,
    skip_external: bool = False,
) -> None:
    """Continuously poll at polite source-appropriate cadences."""
    if interval_s < 300:
        logger.warning(
            "Interval %ds is under 300s; clamping to 300s to be polite to servers.",
            interval_s,
        )
        interval_s = 300

    stop_requested = False

    def _handle_signal(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        logger.info("Received signal %d, stopping after current cycle...", signum)
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    cycle = 0
    while not stop_requested:
        cycle += 1
        is_hourly = cycle % 12 == 1      # ~every 60 min (at 300s base interval)
        is_quarter = cycle % 3 == 1      # ~every 15 min
        logger.info("--- Poll cycle #%d ---", cycle)
        run_poll(
            conn,
            include_monthly=is_hourly,
            skip_external=skip_external or (not is_quarter),
            include_open_meteo=is_hourly,
            include_fnd=is_hourly,
        )
        if export_dir is not None:
            db.export_tables_to_csv(conn, export_dir)
        for _ in range(interval_s):
            if stop_requested:
                break
            time.sleep(1)


def print_stats(conn: sqlite3.Connection) -> None:
    stats = db.get_stats(conn)
    print(json.dumps(stats, indent=2, ensure_ascii=False))


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Collect Siu Sai Wan (LHYMSS) + HKO + Open-Meteo + HK Gov Light/Env data into SQLite & CSV."
    )
    p.add_argument(
        "--mode",
        choices=["backfill", "poll", "external-only", "daemon"],
        default=None,
        help=(
            "backfill: 8-day LHYMSS + NOAA + 8-day Open-Meteo + HKO + Light/Env; "
            "poll: 2-day LHYMSS + live HTML + HKO + Open-Meteo + Light/Env; "
            "external-only: HKO + Open-Meteo + Light/Env only; "
            "daemon: continuous polite polling loop"
        ),
    )
    p.add_argument(
        "--past-days",
        type=int,
        default=0,
        help="For external-only mode: include N past days from Open-Meteo (default 0).",
    )
    p.add_argument(
        "--skip-external",
        action="store_true",
        help="Skip HKO, Open-Meteo, and HK Gov Light/Env API calls (collect LHYMSS only).",
    )
    p.add_argument(
        "--refresh-inventory",
        action="store_true",
        help="Force refreshing weekly HK Gov lamp post and smart lamppost inventory snapshots.",
    )
    p.add_argument(
        "--interval",
        type=int,
        default=300,
        help="Polling interval in seconds for daemon mode (minimum 300s, default 300s).",
    )
    p.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"SQLite database path (default: {DEFAULT_DB_PATH})",
    )
    p.add_argument(
        "--export-csv",
        action="store_true",
        help="Export all tables and comparison views to CSV files under --export-dir.",
    )
    p.add_argument(
        "--export-dir",
        type=Path,
        default=DEFAULT_EXPORT_DIR,
        help=f"CSV export directory (default: {DEFAULT_EXPORT_DIR})",
    )
    p.add_argument(
        "--prune",
        action="store_true",
        help="Archive 1-min observations older than --keep-days into hourly table and prune old high-volume rows to prevent repo bloat.",
    )
    p.add_argument(
        "--keep-days",
        type=int,
        default=30,
        help="Retention window in days for 1-min observations and full forecast runs when --prune is set (default 30).",
    )
    p.add_argument(
        "--stats",
        action="store_true",
        help="Print database summary statistics as JSON.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    if args.mode is None and not args.export_csv and not args.stats and not args.prune:
        args.mode = "poll"

    conn = db.connect(args.db)
    try:
        if args.mode == "backfill":
            run_backfill(
                conn,
                skip_external=args.skip_external,
                force_inventory=args.refresh_inventory,
            )
        elif args.mode == "poll":
            run_poll(
                conn,
                include_monthly=True,
                skip_external=args.skip_external,
                force_inventory=args.refresh_inventory,
            )
        elif args.mode == "external-only":
            run_external_only(
                conn,
                past_days=args.past_days,
                force_inventory=args.refresh_inventory,
            )
        elif args.mode == "daemon":
            run_daemon(
                conn,
                interval_s=args.interval,
                export_dir=args.export_dir if args.export_csv else None,
                skip_external=args.skip_external,
            )

        if args.prune and args.mode != "daemon":
            prune_res = db.prune_and_archive(
                conn,
                keep_1min_days=args.keep_days,
                keep_logs_days=args.keep_days,
                archived_at=now_hkt_iso(),
            )
            logger.info("Retention maintenance: %s", json.dumps(prune_res, ensure_ascii=False))

        if args.export_csv and args.mode != "daemon":
            written = db.export_tables_to_csv(conn, args.export_dir)
            logger.info("Exported %d CSV files to %s", len(written), args.export_dir)

        if args.stats:
            print_stats(conn)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
