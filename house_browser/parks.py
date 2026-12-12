"""Walk to the edge of the nearest large park.

Parks are areas, so this measures to the outline rather than the centre, and skips
anything under [large_park] min_area_sqm (neighbourhood playgrounds)."""

from __future__ import annotations

import hashlib
import logging
import math
import sqlite3

from . import db
from .amenities import _tag_filter, query_overpass, tiles_around
from .config import Config
from .http import Fetcher
from .running import M_PER_DEG_LAT, Point, nearest_path

LOG = logging.getLogger(__name__)

TILE_DEG = 0.1  # about 10 km: large parks are few, so a handful of queries covers everything


def build_park_query(bbox: tuple[float, float, float, float], config: Config) -> str:
    """Outlines of big-enough ways; relations are few, so they are measured after download."""
    box = "({:.4f},{:.4f},{:.4f},{:.4f})".format(*bbox)
    # No shape encloses more than a circle does, so a shorter outline can't reach the minimum area.
    min_outline_m = math.floor(0.95 * 2 * math.sqrt(math.pi * config.large_park.min_area_sqm))
    parts = "".join(
        f"way{_tag_filter(k, v)}{box}(if:length()>{min_outline_m});relation{_tag_filter(k, v)}{box};"
        for k, v in config.large_park.tags
    )
    # not "out geom tags": that drops relation members, and big parks are often relations
    return f"[out:json][timeout:60];({parts});out geom;"


def _join_rings(lines: list[list[Point]]) -> list[list[Point]]:
    """A relation's outline often comes as several ways: join them end to end."""
    todo, rings = [list(line) for line in lines if len(line) > 1], []
    while todo:
        ring = todo.pop()
        while ring[0] != ring[-1]:
            for i, line in enumerate(todo):
                if ring[-1] in (line[0], line[-1]):
                    del todo[i]
                    ring += (line if line[0] == ring[-1] else line[::-1])[1:]
                    break
            else:
                break
        rings.append(ring)
    return rings


def area_sqm(ring: list[Point]) -> float:
    if len(ring) < 4 or ring[0] != ring[-1]:
        return 0.0
    lat0, lon0 = ring[0]
    kx = M_PER_DEG_LAT * math.cos(math.radians(lat0))
    xy = [((lon - lon0) * kx, (lat - lat0) * M_PER_DEG_LAT) for lat, lon in ring]
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(xy, xy[1:]))) / 2


def parse_parks(elements: list[dict], min_area_sqm: float) -> list[dict]:
    """[{id, name, area_sqm, rings}] for the parks that are big enough."""
    parks = []
    for element in elements:
        if element["type"] == "way":
            geometries = [element.get("geometry", [])]
        else:
            geometries = [m.get("geometry", []) for m in element.get("members", []) if m.get("role") in ("outer", "")]
        rings = _join_rings([[(p["lat"], p["lon"]) for p in g if p] for g in geometries])
        area = sum(area_sqm(ring) for ring in rings)
        if area >= min_area_sqm:
            parks.append({"id": f"{element['type']}/{element['id']}", "name": element.get("tags", {}).get("name", ""),
                          "area_sqm": round(area), "rings": rings})
    return parks


class ParkSource:
    """Fetches and caches large parks per map tile for one run."""

    def __init__(self, config: Config, conn: sqlite3.Connection, fetcher: Fetcher):
        self.config, self.conn, self.fetcher = config, conn, fetcher
        self.tiles: dict[tuple[int, int], list[dict] | None] = {}

    def _tile(self, tile: tuple[int, int]) -> list[dict] | None:
        if tile not in self.tiles:
            self.tiles[tile] = self._load(tile)
        return self.tiles[tile]

    def _load(self, tile: tuple[int, int]) -> list[dict] | None:
        r, c = tile
        query = build_park_query((r * TILE_DEG, c * TILE_DEG, (r + 1) * TILE_DEG, (c + 1) * TILE_DEG), self.config)
        # the minimum area is in the key because the outline filter rounds it
        text = f"{query}|{self.config.large_park.min_area_sqm}"
        key = "parks|" + hashlib.sha1(text.encode()).hexdigest()[:12]
        cached = db.cached_amenities(self.conn, key, self.config.amenity_search.cache_days)
        if cached is None:
            elements = query_overpass(query, self.config, self.fetcher)
            if elements is None:
                cached = db.cached_amenities(self.conn, key, math.inf)  # parks don't move: old data is fine
                if cached is None:
                    LOG.warning("parks in map tile %s: lookup failed; `house-browser rescore` will retry", tile)
                    return None
            else:
                cached = {"parks": parse_parks(elements, self.config.large_park.min_area_sqm)}
                db.save_amenities(self.conn, key, cached)
        parks = cached["parks"]
        for park in parks:
            points = [p for ring in park["rings"] for p in ring]
            park["bbox"] = (min(p[0] for p in points), min(p[1] for p in points),
                            max(p[0] for p in points), max(p[1] for p in points))
        return parks

    def nearest(self, lat: float, lon: float) -> dict | None:
        """{name, area_sqm, distance_m, walk_min, lat, lon}; {} if none within the search
        radius; None if the lookup failed."""
        search = self.config.amenity_search
        dlat = search.radius_m / M_PER_DEG_LAT
        dlon = dlat / math.cos(math.radians(lat))
        near = {}
        for tile in tiles_around(lat, lon, search.radius_m, TILE_DEG):
            parks = self._tile(tile)
            if parks is None:
                return None
            for park in parks:
                south, west, north, east = park["bbox"]
                if south - dlat <= lat <= north + dlat and west - dlon <= lon <= east + dlon:
                    near[park["id"]] = park
        hit = nearest_path(lat, lon, {key: park["rings"] for key, park in near.items()})
        if hit is None or hit["distance_m"] > search.radius_m:
            return {}
        park = near[hit["name"]]
        street_m = hit["distance_m"] * search.detour_factor
        return {**hit, "name": park["name"], "area_sqm": park["area_sqm"],
                "walk_min": max(1, math.ceil(street_m / search.walk_speed_m_per_min))}
