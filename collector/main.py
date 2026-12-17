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


def run_backfill(conn: sqlite3.Connection, *, skip_external: bool = False) -> None:
    """Full initial collection: LHYMSS 8-day + NOAA + Open-Meteo (past 8d + 3d) + HKO."""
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


def run_poll(
    conn: sqlite3.Connection,
    *,
    include_monthly: bool = False,
    skip_external: bool = False,
    include_open_meteo: bool = True,
    include_fnd: bool = True,
) -> None:
    """Lightweight incremental poll of LHYMSS + HKO + Open-Meteo."""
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


def run_external_only(conn: sqlite3.Connection, *, past_days: int = 0) -> None:
    """Collect only HKO Open Data and Open-Meteo forecast snapshots."""
    collect_open_meteo(conn, past_days=past_days, forecast_days=3)
    collect_hko(conn, include_fnd=True)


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
        description="Collect Siu Sai Wan (LHYMSS) + HKO + Open-Meteo weather data into SQLite & CSV."
    )
    p.add_argument(
        "--mode",
        choices=["backfill", "poll", "external-only", "daemon"],
        default=None,
        help=(
            "backfill: 8-day LHYMSS + NOAA + 8-day Open-Meteo + HKO; "
            "poll: 2-day LHYMSS + live HTML + HKO + Open-Meteo; "
            "external-only: HKO + Open-Meteo only; "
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
        help="Skip HKO and Open-Meteo API calls (collect LHYMSS only).",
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
            run_backfill(conn, skip_external=args.skip_external)
        elif args.mode == "poll":
            run_poll(conn, include_monthly=True, skip_external=args.skip_external)
        elif args.mode == "external-only":
            run_external_only(conn, past_days=args.past_days)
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
