"""Collect SUUMO listings per station and enrich them from their detail pages."""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .config import Config, PropertyType, Station
from .http import Fetcher
from .parse import (
    layout_room_count,
    normalize_layout,
    parse_coords,
    parse_float,
    parse_price_man,
    parse_walk_min,
    parse_year,
    walk_min_for_station,
)

LOG = logging.getLogger(__name__)
SUUMO = "https://suumo.jp"


def station_url(ptype: PropertyType, station: Station, code: str) -> str:
    return f"{SUUMO}/{ptype.base_path}/{station.prefecture}/ek_{code}/"


def _page_count(soup: BeautifulSoup) -> int:
    pages = [1]
    for anchor in soup.select("a[href*='page=']"):
        match = re.search(r"page=(\d+)", anchor["href"])
        if match:
            pages.append(int(match.group(1)))
    return max(pages)


def _rows(item) -> dict[str, str]:
    """The dt/dd pairs of one search-result card."""
    rows = {}
    for line in item.select("div.dottable-line"):
        cells = [cell.get_text(" ", strip=True) for cell in line.select("dt,dd")]
        for i in range(0, len(cells) - 1, 2):
            rows[cells[i]] = cells[i + 1]
    return rows


def _parse_results(soup: BeautifulSoup, ptype: PropertyType) -> list[dict]:
    records = []
    for item in soup.select("div.property_unit"):
        anchor = item.select_one("h2 a[href]")
        if anchor is None:
            continue
        url = urljoin(SUUMO, anchor["href"])
        match = re.search(r"/nc_(\d+)/", url)
        if not match:
            continue
        rows = _rows(item)
        blurb = item.select_one("div.storecomment-txt") or item.select_one("div.moreinfo")
        access = rows.get("沿線・駅", "")
        records.append(
            {
                "listing_id": match.group(1),
                "kind": ptype.kind,
                "url": url,
                "title": anchor.get_text(" ", strip=True),
                "property_name": rows.get("物件名", ""),
                "address": rows.get("所在地", ""),
                "access_text": access,
                "price_man": parse_price_man(rows.get("販売価格")),
                "area_sqm": parse_float(rows.get(ptype.size_field)),
                "land_area_sqm": parse_float(rows.get("土地面積")),
                "layout": normalize_layout(rows.get("間取り")),
                "balcony_sqm": parse_float(rows.get("バルコニー")),
                "walk_min": parse_walk_min(access),
                "built_year": parse_year(rows.get("築年月")),
                "built_text": rows.get("築年月", ""),
                "list_blurb": blurb.get_text(" ", strip=True) if blurb else "",
            }
        )
    return records


def collect(config: Config, ptype: PropertyType, fetcher: Fetcher, station_codes: dict[str, list[str]]) -> dict[str, dict]:
    """Every listing on every configured station's result pages, keyed by listing id."""
    collected: dict[str, dict] = {}
    for station in config.stations:
        for code in station_codes.get(station.name, []):
            base = station_url(ptype, station, code)
            html = fetcher.get_text(base)
            if html is None:
                LOG.warning("skipping %s (%s): result page failed", station.name, base)
                continue
            first = BeautifulSoup(html, "html.parser")
            pages = _page_count(first)
            LOG.info("%s %s: %d page(s)", ptype.kind, station.name, pages)
            for page in range(1, pages + 1):
                if page == 1:
                    soup = first
                else:
                    page_html = fetcher.get_text(f"{base}?page={page}")
                    if page_html is None:
                        continue
                    soup = BeautifulSoup(page_html, "html.parser")
                for record in _parse_results(soup, ptype):
                    existing = collected.get(record["listing_id"])
                    if existing is None:
                        collected[record["listing_id"]] = record
                    elif record["access_text"] and record["access_text"] not in existing["access_text"]:
                        # Different station pages can show different access lines; keep them all.
                        existing["access_text"] += " " + record["access_text"]
                        existing["walk_min"] = parse_walk_min(existing["access_text"])
    return collected


def passes_prefilter(record: dict, config: Config) -> bool:
    """Worth fetching the detail page for?"""
    pf = config.prefilter
    price = record.get("price_man") or 0
    return (
        config.budget_for(record["kind"]).min <= price
        and not is_over_hard_budget(price, record["kind"], config)
        and (record.get("area_sqm") or 0) >= pf.min_area_sqm
        and (record.get("built_year") or 0) >= pf.min_built_year
        and (layout_room_count(record.get("layout")) or 0) >= pf.min_rooms
        and _near_a_station(record, config)
    )


def _near_a_station(record: dict, config: Config) -> bool:
    for station in config.stations:
        walk = walk_min_for_station(record.get("access_text"), station.name)
        if walk is not None and walk <= config.max_station_walk_min:
            return True
    return False


def is_over_hard_budget(price_man: float | None, kind: str, config: Config) -> bool:
    if not price_man:
        return False
    if kind == "mansion":
        return price_man >= config.budget_for(kind).hard_max
    return price_man > config.budget_for(kind).hard_max


# -- detail pages -----------------------------------------------------------

def _overview(soup: BeautifulSoup) -> dict[str, str]:
    """th/td pairs from the 物件概要 tables."""
    overview = {}
    for tr in soup.select("table tr"):
        cells = [cell.get_text(" ", strip=True) for cell in tr.select("th,td")]
        for i in range(0, len(cells) - 1, 2):
            label = cells[i].replace(" ヒント", "").strip()
            if label and label not in overview:
                overview[label] = cells[i + 1]
    return overview


def _feature_summary(soup: BeautifulSoup) -> tuple[str, list[str]]:
    """The agent's 物件の特徴 text, split into prose and slash-separated tags."""
    heading = next(
        (h for h in soup.find_all(["h2", "h3"]) if h.get_text(strip=True) == "物件の特徴"), None
    )
    if heading is None:
        return "", []
    text = heading.parent.get_text("\n", strip=True)
    text = text.split("イベント情報", 1)[0].split("物件詳細情報", 1)[0].replace("物件の特徴", "", 1)
    lines = [line.strip(" -/") for line in text.splitlines()]
    lines = [line for line in lines if line and line != "特徴ピックアップ"]
    tags = [part.strip() for line in lines if "/" in line for part in line.split("/") if part.strip()]
    prose = [line for line in lines if "/" not in line][:8]
    return " ".join(prose), list(dict.fromkeys(tags))


def _preview_image(soup: BeautifulSoup, page_url: str) -> str:
    for node in soup.select("img.js-scrollLazy-image[rel], input[id$='orgn'][value]"):
        value = (node.get("rel") or node.get("value") or "")
        value = (value[0] if isinstance(value, list) else value).split(",", 1)[0].strip()
        if "img01.suumo.com" in value:
            return value
    meta = soup.select_one('meta[property="og:image"]')
    return urljoin(page_url, meta["content"]) if meta and meta.get("content") else ""


def fetch_detail(record: dict, fetcher: Fetcher) -> bool:
    """Fill a record from its detail page. False if the page could not be loaded."""
    html = fetcher.get_text(record["url"])
    if html is None:
        return False
    soup = BeautifulSoup(html, "html.parser")
    overview = _overview(soup)
    summary, tags = _feature_summary(soup)
    record["overview"] = overview
    record["detail_summary"] = summary
    record["feature_tags"] = tags
    record["preview_image_url"] = _preview_image(soup, record["url"])
    record["coords"] = parse_coords(html)
    record["detail_text"] = soup.get_text(" ", strip=True)
    merge_overview(record)
    return True


DETAIL_FIELDS = ("overview", "detail_summary", "feature_tags", "preview_image_url", "coords", "detail_text")


def merge_overview(record: dict) -> None:
    """Fill gaps in the list-page fields from the detail page's overview table."""
    overview = record.get("overview", {})
    access = overview.get("交通", "")
    if access and access not in record["access_text"]:
        record["access_text"] = (record["access_text"] + " " + access).strip()
        record["walk_min"] = parse_walk_min(record["access_text"])
    record["address"] = record.get("address") or overview.get("所在地", "")
    size_field = "専有面積" if record["kind"] == "mansion" else "建物面積"
    record["area_sqm"] = record.get("area_sqm") or parse_float(overview.get(size_field))
    record["land_area_sqm"] = record.get("land_area_sqm") or parse_float(overview.get("土地面積"))
    record["layout"] = record.get("layout") or normalize_layout(overview.get("間取り"))
    if not record.get("built_year"):
        record["built_year"] = parse_year(
            overview.get("完成時期(築年月)") or overview.get("完成時期（築年月）") or overview.get("築年月")
        )
