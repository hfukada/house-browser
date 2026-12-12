from pathlib import Path

import pytest

from house_browser import db, scoring
from house_browser.config import ConfigError, load_config
from house_browser.service import HouseBrowser

CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


def _record(listing_id, access, price=9000, area=75, coords=None, **extra):
    r = {
        "listing_id": listing_id, "kind": "mansion", "url": f"https://suumo.jp/x/nc_{listing_id}/",
        "title": f"listing {listing_id}", "property_name": f"building {listing_id}",
        "address": f"東京都渋谷区{listing_id}", "access_text": access, "price_man": price, "area_sqm": area,
        "layout": "2LDK", "built_year": 2020, "detail_summary": "x", "detail_text": "",
        "coords": coords, "amenities": None, "first_seen_at": "2026-12-01T00:00:00+00:00",
    }
    r.update(extra)
    return r


@pytest.fixture
def browser(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    config = load_config(cfg)
    listings = {
        # near 中目黒 by 3 min, 祐天寺 by 9
        "1": _record("1", "東急東横線「中目黒」歩3分 東急東横線「祐天寺」歩9分", coords=(35.64, 139.70)),
        # 祐天寺 5 min, 中目黒 13 min: must not pass "中目黒 within 5 min"
        "2": _record("2", "東急東横線「祐天寺」歩5分 東急東横線「中目黒」歩13分", coords=(35.63, 139.69)),
        # nowhere configured: rejected
        "3": _record("3", "京王井の頭線「浜田山」歩3分"),
    }
    mansion = next(p for p in config.property_types if p.kind == "mansion")
    for r in listings.values():
        scoring.score_listing(r, mansion, config)
    conn = db.connect(config.data_dir)
    db.save_listings(conn, "mansion", listings, mark_inactive=True)
    conn.close()
    return HouseBrowser(cfg)


def test_search_excludes_rejected_and_sorts(browser):
    result = browser.search(kind="mansion")
    assert [r["id"] for r in result["results"]] == ["1", "2"]


def test_walk_limit_applies_to_filtered_station(browser):
    ids = [r["id"] for r in browser.search(station="中目黒", walk_max=5)["results"]]
    assert ids == ["1"]
    ids = [r["id"] for r in browser.search(station="祐天寺", walk_max=5)["results"]]
    assert ids == ["2"]


def test_marks_filter_and_hide_rejected(browser):
    browser.mark("1", status="rejected", note="too dark")
    assert [r["id"] for r in browser.search()["results"]] == ["2"]
    rejected = browser.search(status="rejected")["results"]
    assert rejected[0]["mark"]["note"] == "too dark"
    browser.mark("1", status="")
    assert len(browser.search()["results"]) == 2
    with pytest.raises(KeyError):
        browser.mark("nope", status="liked")


def test_config_edit_keeps_comments_and_validates(browser):
    browser.set_station("二子玉川", priority="exact", preference=7, rescore=False)
    text = browser.config_path.read_text(encoding="utf-8")
    assert "二子玉川" in text and "# Stations." in text  # comments survive
    browser.set_weight("station", 2.0, rescore=False)
    assert browser.config().weight("station") == 2.0
    before = browser.config_path.read_text(encoding="utf-8")
    with pytest.raises(ConfigError):
        browser.set_setting("budget.ideal", 999999, rescore=False)  # above hard_max
    with pytest.raises(ConfigError):
        browser.set_weight("area", -1, rescore=False)
    assert browser.config_path.read_text(encoding="utf-8") == before  # rejected edits leave the file alone
    browser.remove_station("二子玉川", rescore=False)
    assert "二子玉川" not in browser.config().station_by_name


def test_new_amenity_needs_tags(browser):
    with pytest.raises(ConfigError, match="needs tags"):
        browser.set_amenity("park", rescore=False)
    browser.set_amenity("park", tags=["leisure=park"], weight=0.5, rescore=False)
    assert any(a.key == "park" and a.weight == 0.5 for a in browser.config().amenities)


def test_budget_setting_per_kind(browser):
    browser.set_setting("budget.mansion.ideal", 8200, rescore=False)
    budget = browser.config_view()["budget"]
    assert budget["mansion"]["ideal"] == 8200 and budget["house"]["ideal"] != 8200
    with pytest.raises(ConfigError):
        browser.set_setting("budget.mansion", 9000, rescore=False)  # a section, not a value
