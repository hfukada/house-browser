"""Score listings. Factor formulas follow the reference househunt script; each factor
is multiplied by its [weights] entry, and the per-factor points are kept so the
report can show why a listing ranked where it did."""

from __future__ import annotations

import math
from datetime import date, datetime

from .config import Budget, Config, PropertyType
from .parse import (
    floor_level,
    layout_room_count,
    normalize_address,
    normalize_name,
    parse_jp_date,
    walk_min_for_station,
)
from .running import M_PER_MILE
from .suumo import is_over_hard_budget

REJECTED = -999.0


# -- individual factors (unweighted) ---------------------------------------

def walk_curve(minutes: float | None, ideal: float, maximum: float) -> float:
    """20 pts at <= ideal, convex decay to 2 pts at maximum, then -2.5/min (floor -10).
    Unknown distance: -4."""
    if minutes is None:
        return -4.0
    if minutes <= ideal:
        return 20.0
    if minutes <= maximum:
        progress = (minutes - ideal) / (maximum - ideal)
        return round(20.0 - 18.0 * progress**0.85, 2)
    return round(max(-10.0, 2.0 - 2.5 * (minutes - maximum)), 2)


def station_matches(record: dict, config: Config) -> tuple[dict[str, int], dict[str, int]]:
    """Configured stations within max_station_walk_min on foot per the access text:
    (exact, nearby), name -> walk min."""
    exact, nearby = {}, {}
    for station in config.stations:
        walk = walk_min_for_station(record.get("access_text"), station.name)
        if walk is not None and walk <= config.max_station_walk_min:
            (exact if station.priority == "exact" else nearby)[station.name] = walk
    return exact, nearby


def station_points(exact: dict[str, int], nearby: dict[str, int], config: Config) -> float:
    def pref(names):
        return max(config.station_by_name[n].preference for n in names)
    if exact:
        return round(10.0 + pref(exact) * 1.5 + min(2.0, (len(exact) - 1) * 0.5), 2)
    if nearby:
        return round(4.0 + pref(nearby) * 1.5 * 0.8 + min(1.5, (len(nearby) - 1) * 0.5), 2)
    return 0.0


def target_walk(exact: dict[str, int], nearby: dict[str, int]) -> tuple[str, int] | None:
    """Closest target station: exact stations if any matched, otherwise nearby ones."""
    group = exact or nearby
    if not group:
        return None
    name = min(group, key=group.get)
    return name, group[name]


def area_points(area: float | None) -> float:
    if not area:
        return -6
    for threshold, points in ((75, 18), (70, 16), (65, 12), (60, 3)):
        if area >= threshold:
            return points
    return -10


def layout_points(layout: str | None) -> float:
    layout = layout or ""
    rooms = layout_room_count(layout)
    if not rooms:
        return -8
    if ("SLDK" in layout or "+S" in layout) and rooms >= 2:
        return 16
    if "LDK" in layout and rooms >= 3:
        return 15
    if "LDK" in layout and rooms >= 2:
        return 12
    return -8


def standard_price_points(price: float | None, b: Budget) -> float:
    if not price:
        return -6
    if price > b.ideal:
        over = price - b.ideal  # in 万円
        if over <= 1000:
            raw = 10.5 - 0.2 * over / 1000
        elif over <= 2000:
            raw = 10.3 - 1.3 * (over - 1000) / 1000
        elif over <= 3000:
            raw = 9.0 - 5.0 * (over - 2000) / 1000
        else:
            raw = 4.0 - 3.5 * (over - 3000) / 1000
    else:
        under = (b.ideal - price) / 1000
        raw = 10.5 - 1.1 * under - 0.35 * under**2
    if b.min <= price <= b.target_max:
        return round(max(0.5, raw), 2)
    if b.min - 1000 <= price < b.min or b.target_max < price <= b.hard_max:
        return round(max(-3.0, raw - 3.0), 2)
    return -8


def mansion_price_points(price: float | None, b: Budget) -> float:
    """Like the standard curve, but flat at the top from ideal to ideal+3000."""
    if not price:
        return -6
    if price >= b.hard_max:
        return -8
    if price <= b.ideal:
        return standard_price_points(price, b)
    plateau_end = min(b.ideal + 3000, b.target_max)
    if price <= plateau_end:
        return 10.5
    if price <= b.target_max:
        return round(10.5 - 5.5 * (price - plateau_end) / 1000, 2)
    return round(max(-3.0, 5.0 - 8.0 * (price - b.target_max) / 1000), 2)


def age_points(built_year: int | None, today: date) -> float:
    if not built_year:
        return -4
    age = max(0, today.year - built_year)
    if age <= 10:
        return round(13.0 - 0.3 * age, 2)
    if age <= 26:
        return round(10.0 - 9.0 * ((age - 10) / 16.0) ** 1.1, 2)
    return round(max(-8.0, 1.0 - 0.65 * (age - 26)), 2)


def keyword_hits(record: dict, config: Config) -> dict[str, list[str]]:
    text = record.get("detail_text", "")
    return {group: [kw for kw in words if kw in text] for group, words in config.keywords.items()}


def is_basement_like(record: dict) -> bool:
    overview = record.get("overview", {})
    floor_text = overview.get("所在階", "") or overview.get("所在階/構造・階建", "")
    text = " ".join(
        record.get(k, "") or "" for k in ("title", "property_name", "detail_summary", "list_blurb")
    )
    level = floor_level(floor_text) if floor_text else None
    if level is not None:
        return level < 0 or "半地下" in text or "メゾネット" in text
    return any(term in text + floor_text for term in ("地下", "半地下", "B1", "メゾネット"))


def house_story_points(record: dict) -> float:
    text = " ".join(
        [record.get(k, "") or "" for k in ("title", "property_name", "detail_summary", "list_blurb")]
        + [record.get("overview", {}).get("構造・工法", "")]
    )
    if "2階建" in text:
        return 3.0
    if "3階建" in text:
        return -3.0
    return 0.0


def freshness_points(record: dict, today: date) -> float:
    ages = []
    info_date = parse_jp_date(record.get("overview", {}).get("情報提供日"))
    if info_date:
        ages.append((today - info_date).days)
    if record.get("first_seen_at"):
        ages.append((today - datetime.fromisoformat(record["first_seen_at"]).date()).days)
    if not ages:
        return 0.0
    days = max(ages)
    for limit, points in ((3, 2.0), (7, 1.0), (14, 0.0), (30, -0.5), (60, -1.0)):
        if days <= limit:
            return points
    return -2.0


def land_rights_text(record: dict) -> str:
    overview = record.get("overview", {})
    fields = [
        overview.get("土地権利", ""), overview.get("土地権利・借地権", ""),
        overview.get("借地期間・地代", ""), record.get("detail_summary", ""), record.get("title", ""),
    ]
    return " ".join(f for f in fields if f)


def is_freehold(record: dict) -> bool:
    """Houses only: reject leasehold land. Unknown counts as freehold."""
    if record["kind"] != "house":
        return True
    text = land_rights_text(record)
    if not text or "所有権" in text:
        return True
    return not any(t in text for t in ("借地権", "定期借地権", "地上権", "賃借権"))


def amenity_minutes_beyond_radius(config: Config) -> float:
    s = config.amenity_search
    return math.ceil(s.radius_m * s.detour_factor / s.walk_speed_m_per_min) + 1


def count_points(count: int, amenity) -> float:
    """Count-mode amenity: share of 20 points by how many lie within count_radius_m."""
    shares = amenity.count_points
    return 20.0 * shares[min(count, len(shares) - 1)]


def running_path_points(record: dict, config: Config) -> float:
    """Points of the first distance band reached; 0 beyond the last band or if unknown."""
    hit = record.get("running_path")
    if hit:
        for within_mi, points in config.running.bands:
            if hit["distance_m"] <= within_mi * M_PER_MILE:
                return points
    return 0.0


def large_park_points(record: dict, config: Config) -> float:
    """Points of the first walk-time band reached; 0 beyond the last band or if unknown."""
    hit = record.get("large_park")
    if hit:
        for walk_min, points in config.large_park.bands:
            if hit["walk_min"] <= walk_min:
                return points
    return 0.0


# -- whole-listing score ----------------------------------------------------

def score_listing(record: dict, ptype: PropertyType, config: Config, today: date | None = None) -> float:
    """Set record['score'], record['breakdown'] (factor -> weighted points) and record['rejected']."""
    today = today or date.today()
    exact, nearby = station_matches(record, config)
    record["station_matches"] = {"exact": exact, "nearby": nearby}
    record["breakdown"] = {}
    record["rejected"] = None

    if not exact and not nearby:
        record["rejected"] = f"no configured station within {config.max_station_walk_min:g} min walk"
    elif is_over_hard_budget(record.get("price_man"), record["kind"], config):
        record["rejected"] = "over hard budget"
    elif not is_freehold(record):
        record["rejected"] = "leasehold land"
    if record["rejected"]:
        record["score"] = REJECTED
        return REJECTED

    hits = keyword_hits(record, config)
    record["keyword_hits"] = hits
    walk = target_walk(exact, nearby)
    price_fn = mansion_price_points if record["kind"] == "mansion" else standard_price_points

    raw = {
        "station": station_points(exact, nearby, config),
        "station_walk": walk_curve(walk[1] if walk else None, 3.0, ptype.walk_max_min),
        "area": area_points(record.get("area_sqm")),
        "layout": layout_points(record.get("layout")),
        "price": price_fn(record.get("price_man"), config.budget_for(record["kind"])),
        "age": age_points(record.get("built_year"), today),
        "dishwasher": 10.0 if hits["dishwasher"] else -3.0,
        "brightness": min(8.0, len(hits["brightness"]) * 1.5),
        "ceiling": min(5.0, len(hits["ceiling"]) * 2.0),
        "basement": -14.0 if is_basement_like(record) else 0.0,
        "freshness": freshness_points(record, today),
        "missing_detail": 0.0 if record.get("detail_summary") else -2.0,
    }
    if config.running.paths:
        raw["running_path"] = running_path_points(record, config)
    if config.large_park:
        raw["large_park"] = large_park_points(record, config)
    if record["kind"] == "house":
        raw["house_stories"] = house_story_points(record)
        land = record.get("land_area_sqm")
        raw["land_area"] = min(4.0, max(0.0, (land - 80) / 20)) if land else 0.0

    breakdown = {factor: round(points * config.weight(factor), 2) for factor, points in raw.items()}

    found = record.get("amenities")
    for amenity in config.amenities:
        if amenity.count_radius_m is not None:
            hit = (found or {}).get(amenity.key)
            breakdown[amenity.key] = round(count_points(hit.get("count", 0) if hit else 0, amenity) * amenity.weight, 2)
            continue
        if found is None:  # no map pin, or Overpass failed: distance unknown
            minutes = None
        elif found.get(amenity.key) is None:  # nothing within the search radius
            minutes = amenity_minutes_beyond_radius(config)
        else:
            minutes = found[amenity.key]["walk_min"]
        points = walk_curve(minutes, amenity.ideal_walk_min, amenity.max_walk_min)
        breakdown[amenity.key] = round(points * amenity.weight, 2)

    record["breakdown"] = breakdown
    record["score"] = round(sum(breakdown.values()), 2)
    return record["score"]


def strict_match(record: dict, ptype: PropertyType, config: Config) -> bool:
    s, b = config.strict, config.budget_for(record["kind"])
    price = record.get("price_man") or 0
    if record["kind"] == "mansion":
        in_budget = b.min <= price < b.hard_max
    else:
        in_budget = b.min <= price <= b.target_max
    matches = record.get("station_matches", {})
    walk = target_walk(matches.get("exact", {}), matches.get("nearby", {}))
    layout = record.get("layout") or ""
    return (
        in_budget
        and (record.get("area_sqm") or 0) >= s.min_area_sqm
        and walk is not None and walk[1] <= ptype.walk_target_min
        and (record.get("built_year") or 0) >= s.min_built_year
        and (layout_room_count(layout) or 0) >= s.min_rooms
        and (not s.require_ldk or "LDK" in layout or "+S" in layout)
        and is_freehold(record)
    )


def identity_key(record: dict) -> str:
    """Stable across relistings of the same property."""
    anchor = normalize_address(record.get("address")) or normalize_name(
        record.get("property_name") or record.get("title")
    ) or record["listing_id"]
    parts = [
        record["kind"], anchor, str(record.get("built_year") or ""),
        f"{record['area_sqm']:.1f}" if record.get("area_sqm") else "",
        f"{record['land_area_sqm']:.1f}" if record["kind"] == "house" and record.get("land_area_sqm") else "",
        record.get("layout") or "",
    ]
    return "|".join(p for p in parts if p)


def building_key(record: dict) -> str:
    """Same building: used to show one unit per building in the shortlist.
    The map pin is the most reliable signal: agents write the same address differently."""
    if record.get("coords"):
        lat, lon = record["coords"]
        return f"pin|{lat:.4f},{lon:.4f}|{record.get('built_year') or ''}"
    address = normalize_address(record.get("address"))
    name = normalize_name(record.get("property_name") or record.get("title"))
    year = str(record.get("built_year") or "")
    if year and (address or name):
        return f"{address or name}|{year}"
    return name or record["listing_id"]


def shortlist(listings: list[dict], ptype: PropertyType, config: Config) -> list[dict]:
    """Best strict matches first, topped up with the best other positive scores; one per building."""
    positive = sorted((r for r in listings if r["score"] > 0), key=lambda r: r["score"], reverse=True)
    picked, buildings = [], set()
    for pool in ([r for r in positive if strict_match(r, ptype, config)], positive):
        for record in pool:
            if len(picked) >= config.shortlist_size:
                return picked
            key = building_key(record)
            if key in buildings:
                continue
            buildings.add(key)
            record["strict_match"] = strict_match(record, ptype, config)
            picked.append(record)
    return picked
