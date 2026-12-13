"""Direct distance from a listing to the nearest configured running path.

Paths are lines, not points, so this needs their full geometry (amenities.py only keeps
a centre point per place). All paths come from one cached Overpass query."""

from __future__ import annotations

import hashlib
import logging
import math
import sqlite3

from . import db
from .amenities import _tag_filter, query_overpass
from .config import Config, RunningPath
from .http import Fetcher

LOG = logging.getLogger(__name__)

M_PER_MILE = 1609.344
M_PER_DEG_LAT = 111_195  # matches haversine_m's earth radius

Point = tuple[float, float]  # (lat, lon)


def build_path_query(config: Config) -> str:
    box = "({:.4f},{:.4f},{:.4f},{:.4f})".format(*config.running.search_box)
    tags = sorted({tag for path in config.running.paths for tag in path.osm})
    return f"[out:json][timeout:60];({''.join(f'way{_tag_filter(k, v)}{box};' for k, v in tags)});out geom tags;"


def _selector_matches(path: RunningPath, tags: dict[str, str]) -> bool:
    return any(tags.get(k) == v for k, v in path.osm)


def path_lines(path: RunningPath, elements: list[dict]) -> list[list[Point]]:
    """The path's polylines, cut to its min_lon / max_lon."""
    lines = []
    for element in elements:
        if not _selector_matches(path, element.get("tags", {})):
            continue
        line: list[Point] = []
        for point in element.get("geometry", []):
            if point and path.min_lon <= point["lon"] <= path.max_lon:
                line.append((point["lat"], point["lon"]))
            elif line:
                lines.append(line)
                line = []
        if line:
            lines.append(line)
    return lines


def load_paths(config: Config, conn: sqlite3.Connection, fetcher: Fetcher) -> dict[str, list[list[Point]]] | None:
    """Path name -> polylines, or None if OpenStreetMap is unreachable and nothing is cached."""
    query = build_path_query(config)
    key = "paths|" + hashlib.sha1(query.encode()).hexdigest()[:12]
    cached = db.cached_amenities(conn, key, config.amenity_search.cache_days)
    if cached is None:
        elements = query_overpass(query, config, fetcher)
        if elements:
            cached = {"elements": [{"tags": e.get("tags", {}), "geometry": e.get("geometry", [])} for e in elements]}
            db.save_amenities(conn, key, cached)
        else:
            cached = db.cached_amenities(conn, key, math.inf)  # rivers don't move: old data is fine
            if cached is None:
                LOG.warning("running paths: lookup failed; `house-browser rescore` will retry")
                return None
    paths = {}
    for path in config.running.paths:
        paths[path.name] = path_lines(path, cached["elements"])
        if not paths[path.name]:
            LOG.warning("running path '%s': nothing found on OpenStreetMap; check its osm names", path.name)
    return paths


def nearest_path(lat: float, lon: float, paths: dict[str, list[list[Point]]]) -> dict | None:
    """{name, distance_m, lat, lon} of the closest point on any path, in a straight line."""
    m_per_deg_lon = M_PER_DEG_LAT * math.cos(math.radians(lat))
    best, best_m = None, math.inf
    for name, lines in paths.items():
        for line in lines:
            xy = [((p[1] - lon) * m_per_deg_lon, (p[0] - lat) * M_PER_DEG_LAT) for p in line]
            for (ax, ay), (bx, by) in zip(xy, xy[1:] or xy):
                dx, dy = bx - ax, by - ay
                length2 = dx * dx + dy * dy
                t = max(0.0, min(1.0, -(ax * dx + ay * dy) / length2)) if length2 else 0.0
                x, y = ax + t * dx, ay + t * dy
                distance = math.hypot(x, y)
                if distance < best_m:
                    best_m = distance
                    best = {"name": name, "distance_m": round(distance),
                            "lat": round(lat + y / M_PER_DEG_LAT, 6), "lon": round(lon + x / m_per_deg_lon, 6)}
    return best


def path_points(hit: dict | None, config: Config) -> float:
    """Points of the first distance band reached, plus the path's bonus; 0 beyond the last band or if unknown."""
    if hit:
        for within_mi, points in config.running.bands:
            if hit["distance_m"] <= within_mi * M_PER_MILE:
                return points + next((p.bonus for p in config.running.paths if p.name == hit["name"]), 0.0)
    return 0.0


def best_path(lat: float, lon: float, paths: dict[str, list[list[Point]]], config: Config) -> dict | None:
    """The path worth the most points, the closest one on a tie: a favourite (bonus) can beat a nearer path."""
    hits = [hit for name, lines in paths.items() if (hit := nearest_path(lat, lon, {name: lines}))]
    return max(hits, key=lambda hit: (path_points(hit, config), -hit["distance_m"]), default=None)
