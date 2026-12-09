"""Resolve configured station names to SUUMO station (ek_) codes."""

from __future__ import annotations

import difflib
import logging
import re
import sqlite3
from dataclasses import dataclass

from . import db
from .config import Config, Station
from .http import Fetcher
from .parse import normalize

LOG = logging.getLogger(__name__)
SUUMO = "https://suumo.jp"

_STATION_LINK = re.compile(r'href="[^"]*/ek_(\d+)/[^"]*"[^>]*>([^<]+)<')
_LINE_LINK = re.compile(r'href="(/ms/chuko/[a-z]+/en_[a-z0-9]+/)"')


@dataclass
class Resolution:
    station: Station
    codes: list[str]
    suggestions: list[str]


def _lookup(known: dict[str, list[str]], name: str) -> list[str]:
    target = normalize(name)
    return sorted({code for known_name, codes in known.items() if normalize(known_name) == target for code in codes})


def _scrape_codes(fetcher: Fetcher, conn: sqlite3.Connection, prefecture: str, wanted: set[str]) -> None:
    """Walk the prefecture's line pages, caching every station code seen, until `wanted` are all found."""
    index = fetcher.get_text(f"{SUUMO}/ms/chuko/{prefecture}/ensen/")
    if index is None:
        LOG.error("could not load SUUMO line index for %s", prefecture)
        return
    line_paths = list(dict.fromkeys(_LINE_LINK.findall(index)))
    missing = set(wanted)
    for path in line_paths:
        html = fetcher.get_text(SUUMO + path)
        if html is None:
            continue
        found = {code: name.strip() for code, name in _STATION_LINK.findall(html)}
        db.save_station_codes(conn, prefecture, found)
        missing -= {normalize(name) for name in found.values()}
        if not missing:
            return


def resolve_stations(config: Config, conn: sqlite3.Connection, fetcher: Fetcher, refresh: bool = False) -> list[Resolution]:
    by_pref: dict[str, list[Station]] = {}
    for station in config.stations:
        by_pref.setdefault(station.prefecture, []).append(station)

    results = []
    for prefecture, stations in by_pref.items():
        known = {} if refresh else db.station_codes(conn, prefecture)
        unresolved = {normalize(s.name) for s in stations if not s.codes and not _lookup(known, s.name)}
        if unresolved:
            LOG.info("looking up SUUMO codes for %d station(s) in %s", len(unresolved), prefecture)
            _scrape_codes(fetcher, conn, prefecture, unresolved)
            known = db.station_codes(conn, prefecture)
        for station in stations:
            codes = list(station.codes) or _lookup(known, station.name)
            suggestions = [] if codes else difflib.get_close_matches(station.name, list(known), n=3, cutoff=0.5)
            results.append(Resolution(station, codes, suggestions))
    return results
