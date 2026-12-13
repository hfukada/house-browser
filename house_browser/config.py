"""Load and validate config.toml."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Station:
    name: str
    priority: str  # "exact" | "nearby"
    preference: float
    prefecture: str = "tokyo"
    codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class PropertyType:
    kind: str  # "mansion" | "house"
    label: str
    base_path: str  # SUUMO path without prefecture, e.g. "ms/chuko"
    size_field: str  # list-page row holding the floor area
    walk_target_min: int
    walk_max_min: int


@dataclass(frozen=True)
class Amenity:
    key: str
    label: str
    tags: tuple[tuple[str, str], ...]  # (key, value); value "*" matches any
    weight: float
    ideal_walk_min: float
    max_walk_min: float
    # Count mode: score how many matches lie within count_radius_m instead of the nearest's walk.
    # count_points[n] = share of the full 20 points for n places; the last entry covers n and up.
    count_radius_m: int | None = None
    count_points: tuple[float, ...] = ()


@dataclass(frozen=True)
class AmenitySearch:
    radius_m: int
    walk_speed_m_per_min: float
    detour_factor: float
    cache_days: int
    overpass_endpoints: tuple[str, ...]


@dataclass(frozen=True)
class RunningPath:
    name: str
    osm: tuple[tuple[str, str], ...]  # OSM (key, value) of its ways, e.g. ("name", "善福寺川")
    min_lon: float = -180.0  # cut the path to this longitude range
    max_lon: float = 180.0
    bonus: float = 0.0  # extra points when the path is within the last band


@dataclass(frozen=True)
class Running:
    """Direct distance to the nearest path: points of the first band it falls in, else 0."""
    paths: tuple[RunningPath, ...] = ()
    bands: tuple[tuple[float, float], ...] = ()  # (within_mi, points), nearest first
    search_box: tuple[float, float, float, float] = (35.5, 139.4, 35.8, 139.85)  # south, west, north, east


@dataclass(frozen=True)
class LargePark:
    """Walk to the edge of the nearest park of at least min_area_sqm: points of the first band reached, else 0."""
    tags: tuple[tuple[str, str], ...]
    min_area_sqm: float
    bands: tuple[tuple[float, float], ...]  # (walk_min, points), nearest first


@dataclass(frozen=True)
class Budget:
    min: float
    ideal: float
    target_max: float
    hard_max: float


@dataclass(frozen=True)
class Thresholds:
    min_area_sqm: float
    min_built_year: int
    min_rooms: int
    require_ldk: bool = False


@dataclass(frozen=True)
class Config:
    stations: tuple[Station, ...]
    property_types: tuple[PropertyType, ...]
    budget: Budget
    prefilter: Thresholds
    strict: Thresholds
    amenity_search: AmenitySearch
    amenities: tuple[Amenity, ...]
    weights: dict[str, float]
    keywords: dict[str, tuple[str, ...]]
    running: Running
    large_park: LargePark | None  # None = not scored
    request_delay_s: float
    detail_refresh_days: int
    shortlist_size: int
    data_dir: Path
    output_dir: Path
    max_station_walk_min: float = 15.0  # stations farther than this on foot never count
    station_by_name: dict[str, Station] = field(default_factory=dict)

    kind_budgets: dict[str, Budget] = field(default_factory=dict)  # from [budget.mansion] / [budget.house]

    def budget_for(self, kind: str) -> Budget:
        return self.kind_budgets.get(kind, self.budget)

    def weight(self, factor: str) -> float:
        return self.weights.get(factor, 1.0)


# SUUMO paths and list-page field names, fixed per property kind.
_PROPERTY_DEFAULTS = {
    "mansion": ("used mansion", "ms/chuko", "専有面積", 10, 12),
    "house": ("used house", "chukoikkodate", "建物面積", 12, 14),
}

WEIGHT_FACTORS = (
    "station", "station_walk", "area", "layout", "price", "age", "dishwasher",
    "brightness", "ceiling", "basement", "house_stories", "land_area",
    "freshness", "missing_detail", "running_path", "large_park",
)


def _require(table: dict, key: str, where: str):
    if key not in table:
        raise ConfigError(f"{where}: missing '{key}'")
    return table[key]


def _parse_tag(text: str, where: str) -> tuple[str, str]:
    if "=" not in text:
        raise ConfigError(f"{where}: tag '{text}' must look like key=value or key=*")
    key, value = text.split("=", 1)
    return key.strip(), value.strip()


def _parse_budget(table: dict, where: str) -> Budget:
    budget = Budget(
        min=float(table.get("min", 8000)),
        ideal=float(table.get("ideal", 11000)),
        target_max=float(table.get("target_max", 15000)),
        hard_max=float(table.get("hard_max", 16000)),
    )
    if not budget.min <= budget.ideal <= budget.target_max <= budget.hard_max:
        raise ConfigError(f"{where}: need min <= ideal <= target_max <= hard_max")
    return budget


def _parse_running(raw: dict) -> Running:
    paths = []
    for i, entry in enumerate(raw.get("paths", [])):
        where = f"running.paths[{i}]"
        path = RunningPath(
            name=str(_require(entry, "name", where)),
            osm=tuple(_parse_tag(t, where) for t in _require(entry, "osm", where)),
            min_lon=float(entry.get("min_lon", -180)),
            max_lon=float(entry.get("max_lon", 180)),
            bonus=float(entry.get("bonus", 0)),
        )
        if not path.osm:
            raise ConfigError(f"{where}: 'osm' is empty")
        if path.name in {p.name for p in paths}:
            raise ConfigError(f"{where}: path '{path.name}' is listed twice")
        paths.append(path)
    bands = tuple(
        (float(_require(b, "within_mi", "running.bands")), float(_require(b, "points", "running.bands")))
        for b in raw.get("bands", [])
    )
    if paths and not bands:
        raise ConfigError("running: 'bands' is empty")
    if any(near[0] >= far[0] for near, far in zip(bands, bands[1:])):
        raise ConfigError("running.bands: within_mi must increase from one band to the next")
    box = tuple(float(x) for x in raw.get("search_box", Running.search_box))
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ConfigError("running.search_box: need [south, west, north, east]")
    return Running(tuple(paths), bands, box)


def _parse_large_park(raw: dict) -> LargePark | None:
    if not raw:
        return None
    where = "large_park"
    park = LargePark(
        tags=tuple(_parse_tag(t, where) for t in raw.get("tags", ["leisure=park"])),
        min_area_sqm=float(raw.get("min_area_sqm", 10000)),
        bands=tuple((float(_require(b, "walk_min", f"{where}.bands")), float(_require(b, "points", f"{where}.bands")))
                    for b in _require(raw, "bands", where)),
    )
    if not park.tags or not park.bands:
        raise ConfigError(f"{where}: 'tags' and 'bands' must not be empty")
    if park.min_area_sqm <= 0:
        raise ConfigError(f"{where}: min_area_sqm must be more than 0")
    if any(near[0] >= far[0] for near, far in zip(park.bands, park.bands[1:])):
        raise ConfigError(f"{where}.bands: walk_min must increase from one band to the next")
    return park


def load_config(path: str | Path) -> Config:
    path = Path(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from None
    base_dir = path.parent

    stations = []
    seen = set()
    for i, entry in enumerate(_require(raw, "stations", "config")):
        where = f"stations[{i}]"
        name = str(_require(entry, "name", where)).strip()
        priority = entry.get("priority", "exact")
        if priority not in ("exact", "nearby"):
            raise ConfigError(f"{where} ({name}): priority must be 'exact' or 'nearby'")
        preference = float(entry.get("preference", 4.5))
        if not 0 <= preference <= 10:
            raise ConfigError(f"{where} ({name}): preference must be between 0 and 10")
        if name in seen:
            raise ConfigError(f"{where}: station '{name}' is listed twice")
        seen.add(name)
        stations.append(
            Station(
                name=name,
                priority=priority,
                preference=preference,
                prefecture=entry.get("prefecture", "tokyo"),
                codes=tuple(str(c) for c in entry.get("codes", [])),
            )
        )
    if not stations:
        raise ConfigError("config: 'stations' is empty")

    scrape = raw.get("scrape", {})
    prop_raw = raw.get("property", {})
    property_types = []
    for kind in scrape.get("property_types", ["mansion", "house"]):
        if kind not in _PROPERTY_DEFAULTS:
            raise ConfigError(f"scrape.property_types: unknown kind '{kind}' (mansion, house)")
        label, base_path, size_field, walk_target, walk_max = _PROPERTY_DEFAULTS[kind]
        overrides = prop_raw.get(kind, {})
        property_types.append(
            PropertyType(
                kind=kind,
                label=label,
                base_path=base_path,
                size_field=size_field,
                walk_target_min=int(overrides.get("walk_target_min", walk_target)),
                walk_max_min=int(overrides.get("walk_max_min", walk_max)),
            )
        )

    b = raw.get("budget", {})
    budget = _parse_budget(b, "budget")
    kind_budgets = {}
    for kind in _PROPERTY_DEFAULTS:
        overrides = b.get(kind, {})
        if not isinstance(overrides, dict):
            raise ConfigError(f"budget.{kind}: must be a section, e.g. budget.{kind}.hard_max")
        kind_budgets[kind] = _parse_budget({**b, **overrides}, f"budget.{kind}")

    pf = raw.get("prefilter", {})
    max_station_walk = float(pf.get("max_station_walk_min", 15))
    if max_station_walk <= 0:
        raise ConfigError("prefilter: max_station_walk_min must be more than 0")
    prefilter = Thresholds(
        min_area_sqm=float(pf.get("min_area_sqm", 60)),
        min_built_year=int(pf.get("min_built_year", 1995)),
        min_rooms=int(pf.get("min_rooms", 2)),
    )
    st = raw.get("strict", {})
    strict = Thresholds(
        min_area_sqm=float(st.get("min_area_sqm", 65)),
        min_built_year=int(st.get("min_built_year", 2000)),
        min_rooms=int(st.get("min_rooms", 2)),
        require_ldk=bool(st.get("require_ldk", True)),
    )

    s = raw.get("amenity_search", {})
    amenity_search = AmenitySearch(
        radius_m=int(s.get("radius_m", 1200)),
        walk_speed_m_per_min=float(s.get("walk_speed_m_per_min", 80)),
        detour_factor=float(s.get("detour_factor", 1.25)),
        cache_days=int(s.get("cache_days", 30)),
        overpass_endpoints=tuple(
            s.get("overpass_endpoints", ["https://overpass-api.de/api/interpreter"])
        ),
    )

    amenities = []
    for key, entry in raw.get("amenities", {}).items():
        where = f"amenities.{key}"
        tags = tuple(_parse_tag(t, where) for t in _require(entry, "tags", where))
        if not tags:
            raise ConfigError(f"{where}: 'tags' is empty")
        amenity = Amenity(
            key=key,
            label=entry.get("label", key),
            tags=tags,
            weight=float(entry.get("weight", 1.0)),
            ideal_walk_min=float(entry.get("ideal_walk_min", 3)),
            max_walk_min=float(entry.get("max_walk_min", 12)),
            count_radius_m=int(entry["count_radius_m"]) if "count_radius_m" in entry else None,
            count_points=tuple(float(x) for x in entry.get("count_points", [])),
        )
        if amenity.weight < 0:
            raise ConfigError(f"{where}: weight must be 0 or more")
        if amenity.max_walk_min <= amenity.ideal_walk_min:
            raise ConfigError(f"{where}: max_walk_min must be greater than ideal_walk_min")
        if amenity.count_radius_m is not None:
            if not 0 < amenity.count_radius_m <= amenity_search.radius_m:
                raise ConfigError(f"{where}: count_radius_m must be between 1 and amenity_search.radius_m "
                                  f"({amenity_search.radius_m})")
            if len(amenity.count_points) < 2 or any(not 0 <= x <= 1 for x in amenity.count_points):
                raise ConfigError(f"{where}: count_points needs 2+ shares between 0 and 1, e.g. [0, 0.5, 0.5, 1]")
        elif amenity.count_points:
            raise ConfigError(f"{where}: count_points needs count_radius_m")
        amenities.append(amenity)

    weights = {name: 1.0 for name in WEIGHT_FACTORS}
    for name, value in raw.get("weights", {}).items():
        if name not in weights:
            raise ConfigError(f"weights: unknown factor '{name}' (known: {', '.join(WEIGHT_FACTORS)})")
        if float(value) < 0:
            raise ConfigError(f"weights.{name}: must be 0 or more (0 turns the factor off)")
        weights[name] = float(value)

    kw = raw.get("keywords", {})
    keywords = {
        group: tuple(kw.get(group, ()))
        for group in ("dishwasher", "brightness", "ceiling")
    }

    return Config(
        stations=tuple(stations),
        property_types=tuple(property_types),
        budget=budget,
        kind_budgets=kind_budgets,
        prefilter=prefilter,
        max_station_walk_min=max_station_walk,
        strict=strict,
        amenity_search=amenity_search,
        amenities=tuple(amenities),
        weights=weights,
        keywords=keywords,
        running=_parse_running(raw.get("running", {})),
        large_park=_parse_large_park(raw.get("large_park", {})),
        request_delay_s=float(scrape.get("request_delay_s", 1.0)),
        detail_refresh_days=int(scrape.get("detail_refresh_days", 7)),
        shortlist_size=int(scrape.get("shortlist_size", 20)),
        data_dir=base_dir / scrape.get("data_dir", "data"),
        output_dir=base_dir / scrape.get("output_dir", "output"),
        station_by_name={station.name: station for station in stations},
    )
