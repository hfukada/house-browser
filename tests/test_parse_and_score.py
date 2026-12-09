from datetime import date
from pathlib import Path

import pytest

from house_browser import scoring
from house_browser.amenities import build_query, haversine_m, nearest_amenities, tiles_around
from house_browser.config import ConfigError, load_config
from house_browser.parse import (
    parse_coords,
    parse_price_man,
    parse_walk_min,
    walk_min_for_station,
)

CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


@pytest.fixture(scope="module")
def config():
    return load_config(CONFIG)


def ptype(config, kind):
    return next(p for p in config.property_types if p.kind == kind)


# -- parsing ----------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("9980万円", 9980), ("1億2500万円", 12500), ("1億円", 10000),
    ("1億1,000万円", 11000), ("8000万円～9000万円", 8000), ("価格未定", None), (None, None),
])
def test_price(text, expected):
    assert parse_price_man(text) == expected


def test_walk_times():
    text = "小田急線「代々木上原」徒歩5分 千代田線「代々木公園」歩12分 京王線「笹塚」バス10分停歩2分"
    assert walk_min_for_station(text, "代々木上原") == 5
    assert walk_min_for_station(text, "代々木公園") == 12
    assert walk_min_for_station(text, "代々木") is None  # prefix of another name
    assert walk_min_for_station(text, "笹塚") is None    # bus, not walking
    assert parse_walk_min(text) == 5
    assert walk_min_for_station("「代々木上原」徒歩５分", "代々木上原") == 5  # full-width digit


def test_coords():
    html = "initIdo : '35.6769814696674', initKeido : '139.674911387086'"
    assert parse_coords(html) == (35.6769814696674, 139.674911387086)
    assert parse_coords("initIdo : '0', initKeido : '0'") is None


# -- scoring: reference values ----------------------------------------------

def test_walk_curve_matches_reference():
    assert scoring.walk_curve(3, 3, 12) == 20.0
    assert scoring.walk_curve(12, 3, 12) == 2.0
    assert scoring.walk_curve(14, 3, 12) == -3.0
    assert scoring.walk_curve(None, 3, 12) == -4.0


def test_price_matches_reference(config):
    assert scoring.standard_price_points(11000, config) == 10.5
    assert scoring.standard_price_points(12000, config) == 10.3
    assert scoring.standard_price_points(14000, config) == 4.0
    assert scoring.standard_price_points(16500, config) == -8
    assert scoring.mansion_price_points(13900, config) == 10.5
    assert scoring.mansion_price_points(15000, config) == 5.0
    assert scoring.mansion_price_points(16000, config) == -8


def test_age(config):
    assert scoring.age_points(2026, date(2026, 12, 8)) == 13.0
    assert scoring.age_points(2016, date(2026, 12, 8)) == 10.0
    assert scoring.age_points(2000, date(2026, 12, 8)) == 1.0


def _listing(**overrides):
    record = {
        "listing_id": "1", "kind": "mansion", "url": "u", "title": "t",
        "access_text": "小田急線「代々木上原」徒歩3分", "price_man": 11000, "area_sqm": 75,
        "layout": "2SLDK", "built_year": 2024, "detail_summary": "x",
        "detail_text": "食器洗乾燥機 南向き 角住戸 天井高",
        "amenities": {"convenience": {"name": "", "distance_m": 100, "walk_min": 2},
                      "grocery": {"name": "", "distance_m": 900, "walk_min": 15}},
    }
    record.update(overrides)
    return record


def test_score_breakdown(config):
    r = _listing()
    scoring.score_listing(r, ptype(config, "mansion"), config, today=date(2026, 12, 8))
    b = r["breakdown"]
    assert b["station"] == 10 + 9.0 * 1.5
    assert b["station_walk"] == 20
    assert b["convenience"] == 20
    assert b["grocery"] == scoring.walk_curve(15, 3, 12)
    assert b["dishwasher"] == 10 and b["brightness"] == 3.0 and b["ceiling"] == 2.0
    assert r["score"] == round(sum(b.values()), 2)


def test_unknown_location_penalised(config):
    r = _listing(amenities=None)
    scoring.score_listing(r, ptype(config, "mansion"), config)
    assert r["breakdown"]["convenience"] == -4 and r["breakdown"]["grocery"] == -4


def test_rejections(config):
    mansion = ptype(config, "mansion")
    assert scoring.score_listing(_listing(access_text="「笹塚」徒歩3分"), mansion, config) == scoring.REJECTED
    assert scoring.score_listing(_listing(price_man=16000), mansion, config) == scoring.REJECTED
    house = _listing(kind="house", overview={"土地権利": "旧法借地権"})
    assert scoring.score_listing(house, ptype(config, "house"), config) == scoring.REJECTED


def test_weights_scale_factors(config, tmp_path):
    text = CONFIG.read_text(encoding="utf-8").replace("area = 1.0", "area = 0.5")
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    half = load_config(path)
    r = _listing()
    scoring.score_listing(r, ptype(half, "mansion"), half)
    assert r["breakdown"]["area"] == 9.0


# -- amenities --------------------------------------------------------------

def test_nearest_amenities(config):
    lat, lon = 35.6770, 139.6749
    places = [
        {"lat": 35.6775, "lon": 139.6749, "tags": {"shop": "convenience", "name": "far"}},
        {"lat": 35.6771, "lon": 139.6749, "tags": {"shop": "convenience", "name": "near"}},
        {"lat": 35.6790, "lon": 139.6749, "tags": {"shop": "supermarket"}},
    ]
    found = nearest_amenities(lat, lon, places, config)
    assert found["convenience"]["name"] == "near"
    assert found["grocery"]["distance_m"] == round(haversine_m(lat, lon, 35.6790, 139.6749))
    # 222 m * 1.25 detour / 80 m/min = 3.5 -> rounds up to 4 min
    assert found["grocery"]["walk_min"] == 4
    assert '["shop"="convenience"]' in build_query((35.66, 139.66, 35.68, 139.68), config.amenities)


def test_tiles_cover_radius():
    # point in the middle of a tile: radius 500 m stays inside it
    assert tiles_around(35.67, 139.67, 500) == {(1783, 6983)}
    # 1200 m reaches the neighbouring tiles on every side
    assert len(tiles_around(35.67, 139.67, 1200)) == 9


def test_bad_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('stations = [{ name = "渋谷", priority = "maybe" }]', encoding="utf-8")
    with pytest.raises(ConfigError, match="priority"):
        load_config(path)
