"""SQLite storage. Listings are stored as JSON so rescoring never needs a re-scrape."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS listings (
  listing_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,     -- seen in the latest scrape of its kind
  data TEXT NOT NULL,                    -- the listing record as JSON
  detail_text TEXT,                      -- full detail-page text, for keyword rescoring
  detail_fetched_at TEXT,
  score REAL,
  last_seen_at TEXT NOT NULL
);

-- One row per physical property, so relisted units keep their first-seen date.
CREATE TABLE IF NOT EXISTS identities (
  identity_key TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  latest_listing_id TEXT
);

CREATE TABLE IF NOT EXISTS station_codes (
  prefecture TEXT NOT NULL,
  code TEXT NOT NULL,
  name TEXT NOT NULL,
  PRIMARY KEY (prefecture, code)
);

-- Your curation: liked / maybe / rejected, plus a free-text note.
CREATE TABLE IF NOT EXISTS marks (
  listing_id TEXT PRIMARY KEY,
  status TEXT,                           -- liked | maybe | rejected | NULL
  note TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS amenity_cache (
  cache_key TEXT PRIMARY KEY,            -- coords + radius + tag set
  data TEXT NOT NULL,
  fetched_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def age_days(iso: str | None) -> float | None:
    if not iso:
        return None
    return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 86400


def connect(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(data_dir / "house_browser.sqlite3", timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


# -- listings ---------------------------------------------------------------

def load_listings(conn: sqlite3.Connection, kind: str, active_only: bool = True) -> dict[str, dict]:
    query = "SELECT listing_id, data, detail_text, detail_fetched_at FROM listings WHERE kind = ?"
    if active_only:
        query += " AND active = 1"
    out = {}
    for row in conn.execute(query, (kind,)):
        record = json.loads(row["data"])
        record["detail_text"] = row["detail_text"] or ""
        record["detail_fetched_at"] = row["detail_fetched_at"]
        out[row["listing_id"]] = record
    return out


def load_listing_data(conn: sqlite3.Connection, active_only: bool = True) -> list[dict]:
    """Every listing record without the bulky detail text: for browsing."""
    query = "SELECT data FROM listings" + (" WHERE active = 1" if active_only else "")
    return [json.loads(row["data"]) for row in conn.execute(query)]


def load_listing(conn: sqlite3.Connection, listing_id: str) -> dict | None:
    row = conn.execute(
        "SELECT data, detail_text, detail_fetched_at, active FROM listings WHERE listing_id = ?", (listing_id,)
    ).fetchone()
    if row is None:
        return None
    record = json.loads(row["data"])
    record["detail_text"] = row["detail_text"] or ""
    record["detail_fetched_at"] = row["detail_fetched_at"]
    record["active"] = bool(row["active"])
    return record


def listings_version(conn: sqlite3.Connection) -> tuple:
    """Changes whenever a scrape or rescore writes listings: a cheap cache key."""
    return tuple(conn.execute("SELECT count(*), max(last_seen_at), total(score) FROM listings").fetchone())


# -- marks ------------------------------------------------------------------

MARK_STATUSES = ("liked", "maybe", "rejected")


def load_marks(conn: sqlite3.Connection) -> dict[str, dict]:
    return {
        row["listing_id"]: {"status": row["status"], "note": row["note"], "updated_at": row["updated_at"]}
        for row in conn.execute("SELECT listing_id, status, note, updated_at FROM marks")
    }


def save_mark(conn: sqlite3.Connection, listing_id: str, status: str | None, note: str | None) -> dict:
    """Set status and/or note; None leaves that field unchanged, "" clears it."""
    current = load_marks(conn).get(listing_id, {"status": None, "note": ""})
    if status is not None:
        if status not in MARK_STATUSES and status != "":
            raise ValueError(f"status must be one of {', '.join(MARK_STATUSES)} or empty")
        current["status"] = status or None
    if note is not None:
        current["note"] = note
    current["updated_at"] = now_iso()
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO marks (listing_id, status, note, updated_at) VALUES (?, ?, ?, ?)",
            (listing_id, current["status"], current["note"], current["updated_at"]),
        )
    return current


def save_listings(conn: sqlite3.Connection, kind: str, listings: dict[str, dict], mark_inactive: bool) -> None:
    """Upsert listings. With mark_inactive, every other listing of this kind is marked gone."""
    seen_at = now_iso()
    with conn:
        if mark_inactive:
            conn.execute("UPDATE listings SET active = 0 WHERE kind = ?", (kind,))
        for listing_id, record in listings.items():
            data = {k: v for k, v in record.items() if k not in ("detail_text", "detail_fetched_at")}
            conn.execute(
                """
                INSERT INTO listings (listing_id, kind, active, data, detail_text, detail_fetched_at, score, last_seen_at)
                VALUES (?, ?, 1, ?, ?, ?, ?, ?)
                ON CONFLICT(listing_id) DO UPDATE SET
                  active = 1, data = excluded.data, detail_text = excluded.detail_text,
                  detail_fetched_at = excluded.detail_fetched_at, score = excluded.score,
                  last_seen_at = excluded.last_seen_at
                """,
                (
                    listing_id, kind, json.dumps(data, ensure_ascii=False),
                    record.get("detail_text"), record.get("detail_fetched_at"),
                    record.get("score"), seen_at,
                ),
            )


# -- identities -------------------------------------------------------------

def first_seen_dates(conn: sqlite3.Connection, kind: str) -> dict[str, str]:
    rows = conn.execute("SELECT identity_key, first_seen_at FROM identities WHERE kind = ?", (kind,))
    return {row["identity_key"]: row["first_seen_at"] for row in rows}


def save_identities(conn: sqlite3.Connection, kind: str, listings: dict[str, dict]) -> None:
    seen_at = now_iso()
    with conn:
        for record in listings.values():
            conn.execute(
                """
                INSERT INTO identities (identity_key, kind, first_seen_at, last_seen_at, latest_listing_id)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(identity_key) DO UPDATE SET
                  last_seen_at = excluded.last_seen_at, latest_listing_id = excluded.latest_listing_id
                """,
                (record["identity_key"], kind, record["first_seen_at"], seen_at, record["listing_id"]),
            )


# -- station codes ----------------------------------------------------------

def station_codes(conn: sqlite3.Connection, prefecture: str) -> dict[str, list[str]]:
    """name -> codes. Some names have several codes (e.g. JR and subway platforms)."""
    out: dict[str, list[str]] = {}
    for row in conn.execute("SELECT name, code FROM station_codes WHERE prefecture = ?", (prefecture,)):
        out.setdefault(row["name"], []).append(row["code"])
    return out


def save_station_codes(conn: sqlite3.Connection, prefecture: str, codes: dict[str, str]) -> None:
    """codes: code -> name."""
    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO station_codes (prefecture, code, name) VALUES (?, ?, ?)",
            [(prefecture, code, name) for code, name in codes.items()],
        )


# -- amenity cache ----------------------------------------------------------

def cached_amenities(conn: sqlite3.Connection, key: str, max_age_days: float) -> dict | None:
    row = conn.execute("SELECT data, fetched_at FROM amenity_cache WHERE cache_key = ?", (key,)).fetchone()
    if row is None or age_days(row["fetched_at"]) > max_age_days:
        return None
    return json.loads(row["data"])


def save_amenities(conn: sqlite3.Connection, key: str, data: dict) -> None:
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO amenity_cache (cache_key, data, fetched_at) VALUES (?, ?, ?)",
            (key, json.dumps(data, ensure_ascii=False), now_iso()),
        )
