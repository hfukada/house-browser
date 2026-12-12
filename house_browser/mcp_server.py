"""MCP tools over the house-browser service, served at /mcp by the web app."""

from __future__ import annotations

import functools
import os
import socket
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from .service import HouseBrowser

INSTRUCTIONS = """\
house-browser ranks used apartments (kind "mansion") and houses ("house") for sale on SUUMO
near the owner's chosen Tokyo stations. Prices are in 万円 (10,000 yen): 11000 = ¥110M.
Each listing has a score (higher is better) with a per-factor breakdown; the owner curates
listings by marking them liked / maybe / rejected with notes.
- Browse with search_listings, then get_listing for one listing's full detail.
- Config changes (stations, weights, budget, amenities, settings) are validated, saved to
  config.toml and trigger a rescore automatically (seconds to a minute).
- start_scrape fetches fresh listings from SUUMO: it takes an hour or more; check job_status.
- Link listings with their SUUMO url and the web UI at {web_url}.
"""

browser: HouseBrowser | None = None  # set by web.create_app


def _svc() -> HouseBrowser:
    if browser is None:
        raise RuntimeError("house-browser service is not initialised")
    return browser


def _allowed_hosts() -> list[str]:
    """Host headers accepted (DNS-rebinding protection): localhost plus this machine's name.
    HOUSE_BROWSER_ALLOWED_HOSTS (comma-separated, ':*' = any port) replaces the default."""
    env = os.environ.get("HOUSE_BROWSER_ALLOWED_HOSTS", "")
    if env.strip():
        return [h.strip() for h in env.split(",") if h.strip()]
    name = socket.gethostname()
    return ["localhost:*", "127.0.0.1:*", f"{name}:*", f"{name}.local:*"]


def transport_security() -> TransportSecuritySettings:
    hosts = _allowed_hosts()
    origin_hosts = sorted({h for host in hosts for h in (host, host.removesuffix(":*"))})
    origins = [f"{scheme}://{h}" for h in origin_hosts for scheme in ("http", "https")]
    return TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)


def _expected(fn):
    """Bad input, unknown ids and busy jobs are the caller's to fix: pass their message on
    (MCP shows the model only a generic error for any other exception)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, KeyError, RuntimeError) as exc:  # ConfigError is a ValueError
            raise ToolError(str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)) from exc
    return wrapper


def build_server(web_url: str) -> MCPServer:
    mcp = MCPServer("house-browser", instructions=INSTRUCTIONS.format(web_url=web_url))

    def tool(fn):
        return mcp.tool()(_expected(fn))

    # -- browse ----------------------------------------------------------------

    @tool
    def search_listings(
        kind: Literal["mansion", "house", "all"] = "all",
        query: str = "",
        station: str | None = None,
        price_min: float | None = None,
        price_max: float | None = None,
        area_min_sqm: float | None = None,
        station_walk_max_min: int | None = None,
        built_after: int | None = None,
        status: Literal["not_rejected", "any", "liked", "maybe", "rejected", "unmarked"] = "not_rejected",
        strict_only: bool = False,
        sort: Literal["score", "price", "price_desc", "area", "newest", "walk", "built"] = "score",
        one_per_building: bool = True,
        limit: int = 10,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search listings that score above 0 (best first by default).
        With one_per_building (default) units in the same building collapse to the best one, so
        `total` counts buildings; use get_stats for listing counts.
        query matches name/address text; station must be a configured station name, and then
        station_walk_max_min and the station fields refer to that station; prices in 万円;
        status filters by the owner's marks."""
        result = _svc().search(
            kind=kind, q=query, station=station, price_min=price_min, price_max=price_max,
            area_min=area_min_sqm, walk_max=station_walk_max_min, built_min=built_after,
            status=status, strict_only=strict_only, sort=sort, dedupe=one_per_building,
            limit=min(limit, 50), offset=offset,
        )
        counted = {a.key for a in _svc().config().amenities if a.count_radius_m is not None}
        compact = []
        for s in result["results"]:
            stores = s["amenities"] or {}
            compact.append({
                "id": s["id"], "kind": s["kind"], "name": s["name"], "score": s["score"],
                "price_man": s["price_man"], "area_sqm": s["area_sqm"], "layout": s["layout"],
                "built_year": s["built_year"],
                "station": station or s["station"],
                "station_walk_min": s["station_walks"].get(station) if station else s["station_walk_min"],
                "store_walk_min": {k: (v or {}).get("walk_min") for k, v in stores.items()},
                "store_count": {k: (v or {}).get("count", 0) for k, v in stores.items()
                                if k in counted},
                "running_path": {"name": s["running_path"]["name"], "distance_m": s["running_path"]["distance_m"]}
                                if s["running_path"] else None,
                "large_park": {k: s["large_park"][k] for k in ("name", "walk_min")} if s["large_park"] else None,
                "strict_match": s["strict"], "mark": (s["mark"] or {}).get("status"),
                "note": (s["mark"] or {}).get("note") or None, "url": s["url"],
            })
        return {"total": result["total"], "offset": offset, "results": compact}

    @tool
    def get_listing(listing_id: str) -> dict[str, Any]:
        """Everything known about one listing: facts, score breakdown, station and store
        distances, matched keywords, the agent's description, the overview table and the owner's mark."""
        listing = _svc().get(listing_id)
        if listing is None:
            raise ValueError(f"no listing {listing_id}")
        listing.pop("building", None)
        return listing

    @tool
    def get_stats() -> dict[str, Any]:
        """Counts of listings, positive scores, strict matches and marks, per property kind."""
        return _svc().stats()

    # -- curate ----------------------------------------------------------------

    @tool
    def mark_listing(
        listing_id: str,
        status: Literal["liked", "maybe", "rejected", "clear"] | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Set the owner's mark on a listing and/or its note. status "clear" removes the mark;
        omit status to change only the note; note "" clears the note."""
        return _svc().mark(listing_id, status="" if status == "clear" else status, note=note)

    # -- configure -------------------------------------------------------------

    @tool
    def get_config() -> dict[str, Any]:
        """Current stations, weights, budget, thresholds, amenities and keywords."""
        return _svc().config_view()

    @tool
    def set_station(
        name: str,
        priority: Literal["exact", "nearby"] | None = None,
        preference: float | None = None,
        prefecture: str | None = None,
    ) -> dict[str, Any]:
        """Add a station (Japanese name as on SUUMO, e.g. 二子玉川) or update one.
        preference 0-10. prefecture is a SUUMO slug (tokyo, kanagawa, ...); default tokyo.
        Listings near a new station appear only after the next scrape."""
        return _brief(_svc().set_station(name, priority, preference, prefecture))

    @tool
    def remove_station(name: str) -> dict[str, Any]:
        """Stop targeting a station."""
        return _brief(_svc().remove_station(name))

    @tool
    def set_weight(factor: str, value: float) -> dict[str, Any]:
        """Multiply one scoring factor (1.0 = default; 0 turns it off). Factors: station,
        station_walk, area, layout, price, age, dishwasher, brightness, ceiling, basement,
        house_stories, land_area, freshness, missing_detail, running_path,
        large_park. Amenity weights: use set_amenity."""
        return _brief(_svc().set_weight(factor, value))

    @tool
    def set_amenity(
        key: str,
        label: str | None = None,
        osm_tags: list[str] | None = None,
        weight: float | None = None,
        ideal_walk_min: float | None = None,
        max_walk_min: float | None = None,
        count_radius_m: int | None = None,
        count_points: list[float] | None = None,
    ) -> dict[str, Any]:
        """Add or change a scored nearby place (existing: convenience, grocery, cafe).
        osm_tags are OpenStreetMap tags like "leisure=park" or "amenity=pharmacy".
        Default (walk) mode: 20 points at <= ideal_walk_min, 2 at max_walk_min, negative beyond.
        Count mode (set count_radius_m): 20 x count_points[n] for n places within count_radius_m,
        last entry covers n and up, e.g. [0, 0.5, 0.5, 1]. Either way times weight."""
        return _brief(_svc().set_amenity(key, label, osm_tags, weight, ideal_walk_min, max_walk_min,
                                         count_radius_m, count_points))

    @tool
    def remove_amenity(key: str) -> dict[str, Any]:
        """Stop scoring distance to an amenity."""
        return _brief(_svc().remove_amenity(key))

    @tool
    def set_setting(path: str, value: float | int | bool | str) -> dict[str, Any]:
        """Change one setting by "section.key". Sections: budget.mansion / budget.house
        (min, ideal, target_max, hard_max in 万円; plain budget.* is the default for both), prefilter / strict (min_area_sqm, min_built_year, min_rooms, require_ldk),
        property.mansion / property.house (walk_target_min, walk_max_min),
        amenity_search (radius_m, detour_factor, ...), scrape (detail_refresh_days, shortlist_size, ...)."""
        return _brief(_svc().set_setting(path, value))

    @tool
    def set_keywords(group: Literal["dishwasher", "brightness", "ceiling"], words: list[str]) -> dict[str, Any]:
        """Replace the Japanese keywords searched for in listing descriptions for one group."""
        return _brief(_svc().set_keywords(group, words))

    # -- jobs ------------------------------------------------------------------

    @tool
    def start_scrape(kind: Literal["mansion", "house"] | None = None, stations: list[str] | None = None) -> dict[str, Any]:
        """Fetch fresh listings from SUUMO (both kinds and all stations by default; an hour or more).
        Runs in the background: poll job_status."""
        return _svc().start_scrape(kind, stations)

    @tool
    def rescore() -> dict[str, Any]:
        """Re-rank stored listings with the current config (config edits already do this)."""
        return _svc().start_rescore()

    @tool
    def job_status() -> dict[str, Any]:
        """The current or last background job (scrape / rescore) with its recent log lines."""
        return _svc().jobs.status()

    return mcp


def _brief(result: dict) -> dict:
    """Config edits return the whole config; keep replies to the changed parts' essentials."""
    c = result["config"]
    out = {
        "saved": True,
        "stations": [f"{s['name']} ({s['priority']}, {s['preference']:g})" for s in c["stations"]],
        "weights": {k: v for k, v in c["weights"].items() if v != 1.0},
        "amenities": {a["key"]: ({"weight": a["weight"], "count_radius_m": a["count_radius_m"],
                                  "count_points": a["count_points"]} if a["count_radius_m"] else
                                 {"weight": a["weight"], "ideal": a["ideal_walk_min"], "max": a["max_walk_min"]})
                      for a in c["amenities"]},
        "budget": c["budget"],
    }
    if "rescore" in result:
        out["rescore"] = "queued behind the running job" if result["rescore"].get("queued") else "started"
    return out
