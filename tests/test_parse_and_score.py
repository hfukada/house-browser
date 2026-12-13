import math
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from house_browser import db, parks, running, scoring
from house_browser.amenities import build_query, haversine_m, nearest_amenities, tiles_around
from house_browser.config import Budget, ConfigError, RunningPath, load_config
from house_browser.parse import (
    parse_coords,
    parse_price_man,
    parse_walk_min,
    walk_min_for_station,
)

CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


@pytest.fixture(scope="module")
def config():
    """The real config, with the reference budget so price tests don't depend on the owner's limits."""
    return replace(load_config(CONFIG), budget=Budget(min=8000, ideal=11000, target_max=15000, hard_max=16000),
                   kind_budgets={})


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
    assert scoring.standard_price_points(11000, config.budget) == 10.5
    assert scoring.standard_price_points(12000, config.budget) == 10.3
    assert scoring.standard_price_points(14000, config.budget) == 4.0
    assert scoring.standard_price_points(16500, config.budget) == -8
    assert scoring.mansion_price_points(13900, config.budget) == 10.5
    assert scoring.mansion_price_points(15000, config.budget) == 5.0
    assert scoring.mansion_price_points(16000, config.budget) == -8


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
    w = {a.key: a.weight for a in config.amenities}
    assert b["convenience"] == round(20 * w["convenience"], 2)
    assert b["grocery"] == round(scoring.walk_curve(15, 3, 12) * w["grocery"], 2)
    assert b["cafe"] == 0  # no cafe in the fixture
    assert b["dishwasher"] == round(10 * config.weight("dishwasher"), 2) and b["brightness"] == 3.0 and b["ceiling"] == 2.0
    assert r["score"] == round(sum(b.values()), 2)


def test_unknown_location_penalised(config):
    r = _listing(amenities=None)
    scoring.score_listing(r, ptype(config, "mansion"), config)
    w = {a.key: a.weight for a in config.amenities}
    assert r["breakdown"]["convenience"] == round(-4 * w["convenience"], 2)
    assert r["breakdown"]["grocery"] == round(-4 * w["grocery"], 2)
    assert r["breakdown"]["cafe"] == 0  # count mode: unknown scores nothing


@pytest.mark.parametrize("count,share", [(0, 0), (1, 0.5), (2, 0.5), (3, 1), (7, 1)])
def test_cafe_count_points(config, count, share):
    cafe = next(a for a in config.amenities if a.key == "cafe")
    r = _listing()
    r["amenities"]["cafe"] = {"name": "", "distance_m": 50, "walk_min": 1, "count": count} if count else None
    scoring.score_listing(r, ptype(config, "mansion"), config)
    assert r["breakdown"]["cafe"] == round(20 * share * cafe.weight, 2)


def test_rejections(config):
    mansion = ptype(config, "mansion")
    assert scoring.score_listing(_listing(access_text="「浜田山」徒歩3分"), mansion, config) == scoring.REJECTED
    assert scoring.score_listing(_listing(price_man=16000), mansion, config) == scoring.REJECTED
    house = _listing(kind="house", overview={"土地権利": "旧法借地権"})
    assert scoring.score_listing(house, ptype(config, "house"), config) == scoring.REJECTED


def test_weights_scale_factors(config, tmp_path):
    text = CONFIG.read_text(encoding="utf-8").replace("area = 1.0", "area = 0.5")
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    half = replace(load_config(path), budget=config.budget, kind_budgets={})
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
    assert "count" not in found["convenience"]
    assert found["cafe"] is None
    assert '["shop"="convenience"]' in build_query((35.66, 139.66, 35.68, 139.68), config.amenities)


def test_cafe_count_within_radius(config):
    lat, lon = 35.6770, 139.6749
    places = [  # ~11 m, ~333 m, ~667 m north
        {"lat": 35.6771, "lon": 139.6749, "tags": {"amenity": "cafe"}},
        {"lat": 35.6800, "lon": 139.6749, "tags": {"shop": "coffee"}},
        {"lat": 35.6830, "lon": 139.6749, "tags": {"amenity": "cafe"}},
    ]
    found = nearest_amenities(lat, lon, places, config)
    assert found["cafe"]["count"] == 2  # third is beyond count_radius_m = 500


def test_count_radius_must_fit_search_radius(tmp_path):
    text = (CONFIG.read_text(encoding="utf-8")
            .replace("count_radius_m = 500", "count_radius_m = 5000"))
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="count_radius_m"):
        load_config(path)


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


def test_station_walk_hard_limit(config):
    limit = config.max_station_walk_min
    near = _listing(access_text=f"小田急線「代々木上原」徒歩{int(limit)}分")
    far = _listing(access_text=f"小田急線「代々木上原」徒歩{int(limit) + 1}分")
    mansion = ptype(config, "mansion")
    assert scoring.score_listing(near, mansion, config) != scoring.REJECTED
    assert scoring.score_listing(far, mansion, config) == scoring.REJECTED
    assert "min walk" in far["rejected"]


# -- running paths ----------------------------------------------------------

@pytest.mark.parametrize("miles,points", [(0.0, 20), (0.29, 20), (0.31, 18), (0.69, 18), (0.71, 13), (0.99, 13), (1.01, 0)])
def test_running_path_bands(config, miles, points):
    r = _listing(running_path={"name": "x", "distance_m": round(miles * running.M_PER_MILE), "lat": 0, "lon": 0})
    scoring.score_listing(r, ptype(config, "mansion"), config)
    assert r["breakdown"]["running_path"] == points * config.weight("running_path")


def test_running_path_unknown_scores_zero(config):
    r = _listing()
    scoring.score_listing(r, ptype(config, "mansion"), config)
    assert r["breakdown"]["running_path"] == 0


def test_nearest_path_measures_to_the_line_not_its_points():
    # a 2-point line passing ~222 m north of the listing, whose ends are ~1.8 km away
    paths = {"far": [[(35.70, 139.65), (35.70, 139.69)]], "near": [[(35.679, 139.65), (35.679, 139.69)]]}
    hit = running.nearest_path(35.677, 139.67, paths)
    assert hit["name"] == "near"
    assert hit["distance_m"] == round(haversine_m(35.677, 139.67, 35.679, 139.67))
    assert (hit["lat"], hit["lon"]) == (35.679, 139.67)


def test_path_lines_filters_by_name_and_longitude():
    path = RunningPath("Kanda", (("name", "神田川"),), max_lon=139.73)
    geometry = [{"lat": 35.7, "lon": lon} for lon in (139.70, 139.72, 139.74)]
    elements = [{"tags": {"name": "神田川"}, "geometry": geometry}, {"tags": {"name": "他"}, "geometry": geometry}]
    assert running.path_lines(path, elements) == [[(35.7, 139.70), (35.7, 139.72)]]


def test_budget_per_kind(tmp_path):
    text = CONFIG.read_text(encoding="utf-8")
    start, end = text.index("[budget]"), text.index("# Cheap filter applied")
    path = tmp_path / "config.toml"
    path.write_text(text[:start] + """[budget]
min = 8000
ideal = 9000
target_max = 10000
hard_max = 10001
[budget.mansion]
ideal = 8500
target_max = 9000
hard_max = 9001
""" + text[end:], encoding="utf-8")
    cfg = load_config(path)
    assert cfg.budget_for("mansion").min == 8000  # inherited
    for kind, price, over in (("mansion", 9000, False), ("mansion", 9001, True), ("house", 10000, False), ("house", 10002, True)):
        r = _listing(kind=kind, price_man=price)
        scoring.score_listing(r, ptype(cfg, kind), cfg)
        assert (r["rejected"] == "over hard budget") is over, (kind, price)


# -- large parks ------------------------------------------------------------

@pytest.mark.parametrize("walk,points", [(1, 10), (8, 10), (9, 5), (10, 5), (11, 0)])
def test_large_park_bands(config, walk, points):
    r = _listing(large_park={"name": "x", "walk_min": walk})
    scoring.score_listing(r, ptype(config, "mansion"), config)
    assert r["breakdown"]["large_park"] == points * config.weight("large_park")


@pytest.mark.parametrize("found", [None, {}])
def test_no_large_park_scores_zero(config, found):
    r = _listing(large_park=found)
    scoring.score_listing(r, ptype(config, "mansion"), config)
    assert r["breakdown"]["large_park"] == 0


def _square(lat, lon, side_m):
    d, e = side_m / 111_195, side_m / 111_195 / math.cos(math.radians(lat))
    return [{"lat": a, "lon": o} for a, o in ((lat, lon), (lat, lon + e), (lat + d, lon + e), (lat + d, lon), (lat, lon))]


def test_parse_parks_drops_small_and_joins_relation_outlines():
    big = _square(35.68, 139.67, 200)
    elements = [
        {"type": "way", "id": 1, "tags": {"name": "playground"}, "geometry": _square(35.68, 139.67, 50)},
        {"type": "way", "id": 2, "tags": {"name": "big"}, "geometry": big},
        {"type": "relation", "id": 3, "tags": {}, "members": [  # second half runs backwards
            {"role": "outer", "geometry": big[:3]}, {"role": "outer", "geometry": big[2:][::-1]}]},
    ]
    found = parks.parse_parks(elements, 10000)
    assert [p["id"] for p in found] == ["way/2", "relation/3"]
    assert all(p["area_sqm"] == pytest.approx(40000, rel=0.01) for p in found)


def test_large_park_walk_is_to_the_edge(config, tmp_path):
    class FakeFetcher:
        def post_json(self, url, data, headers=None):
            # 2 km wide park whose south edge is 500 m north of the listing
            return {"elements": [{"type": "way", "id": 1, "tags": {"name": "big"},
                                  "geometry": _square(35.65 + 500 / 111_195, 139.64, 2000)}]}
    source = parks.ParkSource(config, db.connect(tmp_path), FakeFetcher())
    hit = source.nearest(35.65, 139.65)
    assert hit["name"] == "big" and hit["distance_m"] == 500 and hit["walk_min"] == 8
    assert source.nearest(35.62, 139.65) == {}


def test_park_query_keeps_relation_members(config):
    assert parks.build_park_query((35.6, 139.6, 35.7, 139.7), config).endswith("out geom;")


def test_favourite_path_bonus(config):
    cfg = replace(config, running=replace(config.running, paths=(
        RunningPath("plain", (("name", "a"),)), RunningPath("fav", (("name", "b"),), bonus=5))))
    north = lambda miles: 35.65 + miles * running.M_PER_MILE / 111_195  # noqa: E731
    line = lambda miles: [[(north(miles), 139.6), (north(miles), 139.7)]]  # noqa: E731

    def best(plain, fav):
        hit = running.best_path(35.65, 139.65, {"plain": line(plain), "fav": line(fav)}, cfg)
        return hit["name"], running.path_points(hit, cfg)
    assert best(0.1, 0.2) == ("fav", 25)    # both in the top band: the favourite wins
    assert best(0.2, 0.9) == ("plain", 20)  # 13 + 5 is still less than 20
    assert best(1.2, 1.1) == ("fav", 0)     # no bonus beyond the last band
