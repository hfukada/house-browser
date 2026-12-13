"""Command line: `house-browser scrape | rescore | stations`."""

from __future__ import annotations

import argparse
import logging
import sqlite3
import subprocess
import sys

from . import db, running, scoring, suumo, timer
from .amenities import PlaceSource, nearest_amenities
from .config import Config, ConfigError, PropertyType, load_config
from .http import Fetcher
from .parks import ParkSource
from .report import write_reports
from .stations import resolve_stations

LOG = logging.getLogger("house_browser")


def _resolve_codes(config: Config, conn: sqlite3.Connection, fetcher: Fetcher) -> dict[str, list[str]]:
    codes = {}
    for res in resolve_stations(config, conn, fetcher):
        if res.codes:
            codes[res.station.name] = res.codes
        else:
            hint = f" (did you mean: {', '.join(res.suggestions)}?)" if res.suggestions else ""
            LOG.warning("station '%s' not found on SUUMO in %s%s; skipping it",
                        res.station.name, res.station.prefecture, hint)
    return codes


def _attach_amenities(listings: dict[str, dict], config: Config, conn: sqlite3.Connection, fetcher: Fetcher) -> None:
    if not config.amenities:
        return
    source = PlaceSource(config, conn, fetcher)
    missing = 0
    for record in listings.values():
        coords = record.get("coords")
        if not coords:
            record["amenities"] = None
            continue
        places = source.places_near(coords[0], coords[1])
        record["amenities"] = None if places is None else nearest_amenities(coords[0], coords[1], places, config)
        missing += places is None
    if missing:
        LOG.warning("%d listing(s) have no store distances yet; run `house-browser rescore` later", missing)


def _attach_running_path(listings: dict[str, dict], config: Config, conn: sqlite3.Connection, fetcher: Fetcher) -> None:
    paths = running.load_paths(config, conn, fetcher) if config.running.paths else None
    for record in listings.values():
        coords = record.get("coords")
        record["running_path"] = running.best_path(coords[0], coords[1], paths, config) if coords and paths else None


def _attach_large_park(listings: dict[str, dict], config: Config, conn: sqlite3.Connection, fetcher: Fetcher) -> None:
    source = ParkSource(config, conn, fetcher) if config.large_park else None
    for record in listings.values():
        coords = record.get("coords")
        record["large_park"] = source.nearest(coords[0], coords[1]) if coords and source else None


def _rank_and_report(listings: dict[str, dict], ptype: PropertyType, config: Config) -> list[dict]:
    for record in listings.values():
        scoring.score_listing(record, ptype, config)
    top = scoring.shortlist(list(listings.values()), ptype, config)
    md, _ = write_reports(top, ptype, config)
    positive = sum(1 for r in listings.values() if r["score"] > 0)
    LOG.info("%s: %d listings, %d scored above 0, top %d -> %s", ptype.kind, len(listings), positive, len(top), md)
    return top


def scrape(config: Config, ptype: PropertyType, conn: sqlite3.Connection, fetcher: Fetcher,
           only_stations: list[str] | None) -> None:
    codes = _resolve_codes(config, conn, fetcher)
    if only_stations:
        codes = {name: c for name, c in codes.items() if name in only_stations}
    listings = suumo.collect(config, ptype, fetcher, codes)
    LOG.info("%s: collected %d listings", ptype.kind, len(listings))

    previous = db.load_listings(conn, ptype.kind, active_only=False)
    fetched = reused = 0
    for listing_id, record in listings.items():
        if not suumo.passes_prefilter(record, config):
            continue
        old = previous.get(listing_id)
        age = db.age_days(old.get("detail_fetched_at")) if old else None
        if old and age is not None and age < config.detail_refresh_days and old.get("price_man") == record["price_man"]:
            for field in suumo.DETAIL_FIELDS:
                record[field] = old.get(field)
            record["detail_fetched_at"] = old["detail_fetched_at"]
            suumo.merge_overview(record)
            reused += 1
        elif suumo.fetch_detail(record, fetcher):
            record["detail_fetched_at"] = db.now_iso()
            fetched += 1
    LOG.info("%s: fetched %d detail pages, reused %d cached", ptype.kind, fetched, reused)

    history = db.first_seen_dates(conn, ptype.kind)
    for record in listings.values():
        record["identity_key"] = scoring.identity_key(record)
        record["first_seen_at"] = history.get(record["identity_key"], db.now_iso())

    _attach_amenities(listings, config, conn, fetcher)
    _attach_running_path(listings, config, conn, fetcher)
    _attach_large_park(listings, config, conn, fetcher)
    _rank_and_report(listings, ptype, config)
    db.save_identities(conn, ptype.kind, listings)
    db.save_listings(conn, ptype.kind, listings, mark_inactive=not only_stations)


def rescore(config: Config, ptype: PropertyType, conn: sqlite3.Connection, fetcher: Fetcher) -> None:
    listings = db.load_listings(conn, ptype.kind)
    if not listings:
        print(f"{ptype.kind}: nothing stored yet; run `house-browser scrape` first")
        return
    _attach_amenities(listings, config, conn, fetcher)  # cached unless amenity tags changed
    _attach_running_path(listings, config, conn, fetcher)
    _attach_large_park(listings, config, conn, fetcher)
    _rank_and_report(listings, ptype, config)
    db.save_listings(conn, ptype.kind, listings, mark_inactive=False)


def stations(config: Config, conn: sqlite3.Connection, fetcher: Fetcher, refresh: bool) -> int:
    missing = 0
    for res in resolve_stations(config, conn, fetcher, refresh=refresh):
        s = res.station
        if res.codes:
            status = "ek_" + ", ek_".join(res.codes)
        else:
            missing += 1
            status = "NOT FOUND" + (f" — did you mean {', '.join(res.suggestions)}?" if res.suggestions else "")
        print(f"{s.name}\t{s.priority}\t{s.preference:g}\t{s.prefecture}\t{status}")
    return 1 if missing else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="house-browser", description=__doc__)
    parser.add_argument("-c", "--config", default="config.toml", help="config file (default: config.toml)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scrape = sub.add_parser("scrape", help="scrape SUUMO, score and write the shortlist")
    p_scrape.add_argument("--kind", choices=["mansion", "house"], help="only this property type")
    p_scrape.add_argument("--station", action="append", metavar="NAME",
                          help="only these configured stations (repeatable); for quick test runs")
    p_rescore = sub.add_parser("rescore", help="re-rank stored listings after editing the config")
    p_rescore.add_argument("--kind", choices=["mansion", "house"])
    p_stations = sub.add_parser("stations", help="check every configured station resolves to a SUUMO code")
    p_stations.add_argument("--refresh", action="store_true", help="re-download station codes")
    p_serve = sub.add_parser("serve", help="run the web UI and MCP server")
    p_serve.add_argument("--host", default="0.0.0.0", help="bind address (default: all interfaces)")
    p_serve.add_argument("--port", type=int, default=8010)
    p_timer = sub.add_parser("install-timer", help="scrape daily: install and enable a systemd user timer")
    p_timer.add_argument("--time", default="04:00", metavar="HH:MM", help="local time (default: 04:00)")
    p_timer.add_argument("--port", type=int, default=8010, help="port the web service listens on")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # station names are Japanese, whatever the locale
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    if args.command == "install-timer":
        try:
            timer.install(args.time, args.port)
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            print(f"install-timer: {exc}", file=sys.stderr)
            return 1
        return 0
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    if args.command == "serve":
        from .web import serve
        serve(args.config, args.host, args.port)
        return 0
    conn = db.connect(config.data_dir)
    fetcher = Fetcher(delay_s=config.request_delay_s)
    if args.command == "stations":
        return stations(config, conn, fetcher, args.refresh)

    only = getattr(args, "station", None)
    if only:
        unknown = set(only) - set(config.station_by_name)
        if unknown:
            print(f"--station not in config: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
    for ptype in config.property_types:
        if args.kind and ptype.kind != args.kind:
            continue
        if args.command == "scrape":
            scrape(config, ptype, conn, fetcher, only)
        else:
            rescore(config, ptype, conn, fetcher)
    LOG.info("%d HTTP requests", fetcher.requests_made)
    return 0
