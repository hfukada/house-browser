"""Parsers for the Japanese text found on SUUMO pages."""

from __future__ import annotations

import re
import unicodedata
from datetime import date

# Characters that can be part of a station name; used to stop "池上" matching "池上線".
_NAME_CHARS = r"一-龥々ぁ-んァ-ヶーA-Za-z0-9"
# Text between a station name and its walk time must not mention another
# station (「) or a non-walking leg (bus, car, taxi).
_WALK_GAP = r"(?:(?!「|バス|車|タクシー).){0,40}?(?:徒歩|歩)(\d+)分"


def normalize(text: str | None) -> str:
    """NFKC-normalise: full-width digits and letters become ASCII."""
    return unicodedata.normalize("NFKC", text or "")


def parse_float(text: str | None) -> float | None:
    match = re.search(r"\d+(?:\.\d+)?", normalize(text).replace(",", ""))
    return float(match.group()) if match else None


def parse_price_man(text: str | None) -> float | None:
    """'1億2500万円' -> 12500.0, '9980万円' -> 9980.0. Ranges use the first value."""
    compact = normalize(text).replace(",", "").replace(" ", "")
    for match in re.finditer(r"(?:(\d+(?:\.\d+)?)億)?(?:(\d+(?:\.\d+)?)万)?", compact):
        if match.group(0):
            oku, man = match.group(1), match.group(2)
            return float(oku or 0) * 10000 + float(man or 0)
    return None


def parse_year(text: str | None) -> int | None:
    match = re.search(r"(\d{4})年", normalize(text))
    return int(match.group(1)) if match else None


def parse_jp_date(text: str | None) -> date | None:
    match = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", normalize(text))
    if not match:
        return None
    return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))


def parse_walk_min(text: str | None) -> int | None:
    """Shortest walk to any station named in an access text."""
    values = [int(m) for m in re.findall(r"「[^」]+」" + _WALK_GAP, normalize(text))]
    return min(values) if values else None


def walk_min_for_station(text: str | None, station_name: str) -> int | None:
    """Shortest walk to one named station, e.g. 小田急線「代々木上原」歩5分 -> 5."""
    text = normalize(text)
    name = normalize(station_name)
    if not text or not name:
        return None
    pattern = (
        rf"(?<![{_NAME_CHARS}]){re.escape(name)}(?:駅)?(?![{_NAME_CHARS}])" + _WALK_GAP
    )
    values = [int(m) for m in re.findall(pattern, text)]
    return min(values) if values else None


def normalize_layout(text: str | None) -> str:
    return normalize(text).strip().upper()


def layout_room_count(layout: str | None) -> int | None:
    match = re.match(r"(\d+)", layout or "")
    return int(match.group(1)) if match else None


def normalize_name(text: str | None) -> str:
    text = normalize(text)
    text = re.sub(r"[【】\[\]◇◆◎○●■□☆★…・\s]", "", text)
    return re.sub(r"(号室|\d+階|中古マンション|中古住宅|中古一戸建て)$", "", text)


def normalize_address(text: str | None) -> str:
    return re.sub(r"\s+", "", normalize(text).split("[", 1)[0])


def parse_coords(html: str) -> tuple[float, float] | None:
    """Map pin from a SUUMO detail page: initIdo / initKeido = latitude / longitude."""
    lat = re.search(r"initIdo\s*:\s*'([\d.]+)'", html)
    lon = re.search(r"initKeido\s*:\s*'([\d.]+)'", html)
    if not lat or not lon:
        return None
    lat_f, lon_f = float(lat.group(1)), float(lon.group(1))
    if not (20 < lat_f < 50 and 120 < lon_f < 155):  # outside Japan: bogus pin
        return None
    return lat_f, lon_f


def floor_level(text: str | None) -> int | None:
    """'3階/RC10階建' -> 3, '地下1階' -> -1."""
    first = normalize(text).split("/", 1)[0]
    basement = re.search(r"(?:地下|B)\s*(\d+)\s*階", first, re.IGNORECASE)
    if basement:
        return -int(basement.group(1))
    level = re.search(r"(\d+)\s*階", first)
    return int(level.group(1)) if level else None
