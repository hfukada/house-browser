"""Nearest amenities (convenience store, grocery, ...) from OpenStreetMap via Overpass.

Places are fetched per map tile (TILE_DEG square, about 2 km), not per listing:
listings cluster around the same stations, so a few dozen cached tile queries
cover hundreds of listings and keep load on the shared Overpass servers low."""

from __future__ import annotations

import hashlib
import logging
import math
import sqlite3
import time

from . import db
from .config import Amenity, Config
from .http import Fetcher

LOG = logging.getLogger(__name__)

TILE_DEG = 0.02
# Overpass blocks browser-like User-Agents (HTTP 406); identify the tool honestly.
OVERPASS_HEADERS = {"User-Agent": "house-browser/0.1 (personal SUUMO listing ranker)"}
RETRY_PAUSES_S = (0, 20, 60)  # pause before each round over all endpoints


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _tag_filter(key: str, value: str) -> str:
    def q(s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"[{q(key)}]" if value == "*" else f"[{q(key)}={q(value)}]"


def _all_tags(amenities: tuple[Amenity, ...]) -> list[tuple[str, str]]:
    return sorted({tag for amenity in amenities for tag in amenity.tags})


def _tag_hash(amenities: tuple[Amenity, ...]) -> str:
    text = ";".join(f"{k}={v}" for k, v in _all_tags(amenities))
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def build_query(bbox: tuple[float, float, float, float], amenities: tuple[Amenity, ...]) -> str:
    """bbox = (south, west, north, east)."""
    box = "({:.4f},{:.4f},{:.4f},{:.4f})".format(*bbox)
    parts = "".join(f"nwr{_tag_filter(k, v)}{box};" for k, v in _all_tags(amenities))
    return f"[out:json][timeout:60];({parts});out center tags;"


def tiles_around(lat: float, lon: float, radius_m: float, size: float = TILE_DEG) -> set[tuple[int, int]]:
    """Grid tiles that overlap a circle of radius_m around the point."""
    dlat = radius_m / 111_320
    dlon = radius_m / (111_320 * math.cos(math.radians(lat)))
    rows = range(math.floor((lat - dlat) / size), math.floor((lat + dlat) / size) + 1)
    cols = range(math.floor((lon - dlon) / size), math.floor((lon + dlon) / size) + 1)
    return {(r, c) for r in rows for c in cols}


def _tile_bbox(tile: tuple[int, int]) -> tuple[float, float, float, float]:
    r, c = tile
    return r * TILE_DEG, c * TILE_DEG, (r + 1) * TILE_DEG, (c + 1) * TILE_DEG


def query_overpass(query: str, config: Config, fetcher: Fetcher) -> list[dict] | None:
    """Run a query, trying every endpoint in a few rounds; None if all of them fail."""
    for pause in RETRY_PAUSES_S:
        time.sleep(pause)
        for endpoint in config.amenity_search.overpass_endpoints:
            payload = fetcher.post_json(endpoint, {"data": query}, headers=OVERPASS_HEADERS)
            if payload is None or "elements" not in payload:
                continue
            if payload.get("remark", "").startswith("runtime error"):
                LOG.warning("Overpass %s: %s", endpoint, payload["remark"][:120])
                continue
            return payload["elements"]
    return None


class PlaceSource:
    """Fetches and caches OSM places per tile for one run."""

    def __init__(self, config: Config, conn: sqlite3.Connection, fetcher: Fetcher):
        self.config = config
        self.conn = conn
        self.fetcher = fetcher
        self.tag_hash = _tag_hash(config.amenities)
        self.failed_tiles: set[tuple[int, int]] = set()

    def _tile(self, tile: tuple[int, int]) -> list[dict] | None:
        key = f"tile|{TILE_DEG}|{tile[0]},{tile[1]}|{self.tag_hash}"
        cached = db.cached_amenities(self.conn, key, self.config.amenity_search.cache_days)
        if cached is not None:
            return cached["places"]
        if tile in self.failed_tiles:
            return None
        query = build_query(_tile_bbox(tile), self.config.amenities)
        elements = query_overpass(query, self.config, self.fetcher)
        if elements is None:
            LOG.warning("map tile %s: every Overpass server failed; `house-browser rescore` will retry", tile)
            self.failed_tiles.add(tile)
            return None
        places = []
        for element in elements:
            point = element if "lat" in element else element.get("center")
            if point:
                places.append({"lat": point["lat"], "lon": point["lon"], "tags": element.get("tags", {})})
        db.save_amenities(self.conn, key, {"places": places})
        return places

    def places_near(self, lat: float, lon: float) -> list[dict] | None:
        """Every matching place within the search radius, or None if any covering tile failed."""
        radius = self.config.amenity_search.radius_m
        places = []
        for tile in sorted(tiles_around(lat, lon, radius)):
            tile_places = self._tile(tile)
            if tile_places is None:
                return None
            places.extend(tile_places)
        return [p for p in places if haversine_m(lat, lon, p["lat"], p["lon"]) <= radius]


def _matches(amenity: Amenity, tags: dict[str, str]) -> bool:
    return any(k in tags and (v == "*" or tags[k] == v) for k, v in amenity.tags)


def nearest_amenities(lat: float, lon: float, places: list[dict], config: Config) -> dict[str, dict | None]:
    """amenity key -> {name, distance_m, walk_min} of the nearest match, or None if none in radius.
    Count-mode amenities also get count: matches within their count_radius_m."""
    search = config.amenity_search
    out: dict[str, dict | None] = {}
    for amenity in config.amenities:
        best = None
        count = 0
        for place in places:
            if not _matches(amenity, place["tags"]):
                continue
            distance = haversine_m(lat, lon, place["lat"], place["lon"])
            if amenity.count_radius_m is not None and distance <= amenity.count_radius_m:
                count += 1
            if best is None or distance < best["distance_m"]:
                best = {"name": place["tags"].get("name", ""), "distance_m": round(distance),
                        "lat": place["lat"], "lon": place["lon"]}
        if best is not None:
            street_m = best["distance_m"] * search.detour_factor
            best["walk_min"] = max(1, math.ceil(street_m / search.walk_speed_m_per_min))
            if amenity.count_radius_m is not None:
                best["count"] = count
        out[amenity.key] = best
    return out
