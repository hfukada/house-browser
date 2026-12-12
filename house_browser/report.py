"""Write the shortlist as Markdown and JSON."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .config import Config, PropertyType
from .running import M_PER_MILE
from .scoring import target_walk

_JSON_FIELDS = (
    "listing_id", "url", "title", "property_name", "address", "price_man", "area_sqm",
    "land_area_sqm", "layout", "built_year", "access_text", "coords", "preview_image_url",
    "score", "strict_match", "breakdown", "station_matches", "amenities", "running_path", "large_park", "keyword_hits",
    "detail_summary", "first_seen_at",
)


def _price(price_man: float | None) -> str:
    if not price_man:
        return "n/a"
    oku, man = divmod(int(price_man), 10000)
    if not oku:
        return f"{man}万円"
    return f"{oku}億{man}万円" if man else f"{oku}億円"


def _amenity_line(record: dict, config: Config) -> str:
    found = record.get("amenities")
    if found is None:
        return "unknown (store lookup failed)" if record.get("coords") else "unknown (no map pin)"
    parts = []
    for amenity in config.amenities:
        hit = found.get(amenity.key)
        if hit is None:
            parts.append(f"{amenity.label}: none within {config.amenity_search.radius_m} m")
        else:
            name = f" ({hit['name']})" if hit["name"] else ""
            count = f", {hit['count']} within {amenity.count_radius_m} m" if "count" in hit else ""
            parts.append(f"{amenity.label}: {hit['walk_min']} min / {hit['distance_m']} m{name}{count}")
    return "; ".join(parts)


def _running_line(record: dict) -> str:
    hit = record.get("running_path")
    return f"{hit['name']}, {hit['distance_m'] / M_PER_MILE:.2f} mi direct" if hit else "unknown"


def _park_line(record: dict, config: Config) -> str:
    hit = record.get("large_park")
    if hit is None:
        return "unknown"
    if not hit:
        return f"none within {config.amenity_search.radius_m} m"
    return f"{hit['name'] or 'unnamed'}, {hit['walk_min']} min / {hit['distance_m']} m ({hit['area_sqm'] / 10000:.1f} ha)"


def write_markdown(shortlist: list[dict], ptype: PropertyType, config: Config, path: Path) -> None:
    lines = [f"# Top {len(shortlist)} {ptype.label}s — {date.today().isoformat()}", ""]
    for rank, r in enumerate(shortlist, 1):
        matches = r.get("station_matches", {})
        walk = target_walk(matches.get("exact", {}), matches.get("nearby", {}))
        station = f"{walk[0]} {walk[1]} min" if walk else "n/a"
        breakdown = ", ".join(f"{k} {v:+g}" for k, v in sorted(r["breakdown"].items(), key=lambda kv: -kv[1]))
        lines += [
            f"## {rank}. {r.get('property_name') or r.get('title')}",
            "",
            f"- **Score {r['score']:g}**{'' if r.get('strict_match') else ' (outside strict criteria)'}",
            f"- {_price(r.get('price_man'))} · {r.get('area_sqm') or '?'} ㎡ · {r.get('layout') or '?'}"
            f" · built {r.get('built_year') or '?'}",
            f"- Station: {station}",
            f"- Nearby: {_amenity_line(r, config)}",
            *([f"- Running path: {_running_line(r)}"] if config.running.paths else []),
            *([f"- Large park: {_park_line(r, config)}"] if config.large_park else []),
            f"- Address: {r.get('address') or 'n/a'}",
            f"- Points: {breakdown}",
            f"- {r['url']}",
            "",
        ]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_json(shortlist: list[dict], path: Path) -> None:
    rows = [{k: r.get(k) for k in _JSON_FIELDS} for r in shortlist]
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def write_reports(shortlist: list[dict], ptype: PropertyType, config: Config) -> tuple[Path, Path]:
    config.output_dir.mkdir(parents=True, exist_ok=True)
    md = config.output_dir / f"top_{ptype.kind}.md"
    js = config.output_dir / f"top_{ptype.kind}.json"
    write_markdown(shortlist, ptype, config, md)
    write_json(shortlist, js)
    return md, js
