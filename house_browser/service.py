"""Operations shared by the web UI and the MCP server: browse, curate, configure, run jobs."""

from __future__ import annotations

import collections
import logging
import os
import tempfile
import threading
import traceback
from dataclasses import dataclass, field
from pathlib import Path

import tomlkit

from . import cli, db, scoring
from .config import WEIGHT_FACTORS, Config, ConfigError, load_config
from .http import Fetcher

LOG = logging.getLogger(__name__)

SORTS = {
    "score": (lambda s: s["score"], True),
    "price": (lambda s: s["price_man"] or 1e12, False),
    "price_desc": (lambda s: s["price_man"] or 0, True),
    "area": (lambda s: s["area_sqm"] or 0, True),
    "newest": (lambda s: s["first_seen_at"] or "", True),
    "walk": (lambda s: s["station_walk_min"] if s["station_walk_min"] is not None else 999, False),
    "built": (lambda s: s["built_year"] or 0, True),
}
STATUS_FILTERS = ("not_rejected", "any", "liked", "maybe", "rejected", "unmarked")
# Settings that set_setting may change, as "section.key".
EDITABLE_SECTIONS = ("budget", "budget.mansion", "budget.house", "prefilter", "strict", "property.mansion", "property.house", "amenity_search", "scrape")


def _summary(record: dict, config: Config) -> dict:
    matches = record.get("station_matches") or {}
    exact, nearby = matches.get("exact", {}), matches.get("nearby", {})
    walk = scoring.target_walk(exact, nearby)
    ptype = next((p for p in config.property_types if p.kind == record["kind"]), None)
    score = record.get("score", scoring.REJECTED)
    amenities = record.get("amenities")
    return {
        "id": record["listing_id"],
        "kind": record["kind"],
        "name": record.get("property_name") or record.get("title") or "",
        "headline": record.get("title") or "",
        "url": record["url"],
        "address": record.get("address") or "",
        "price_man": record.get("price_man"),
        "area_sqm": record.get("area_sqm"),
        "land_area_sqm": record.get("land_area_sqm"),
        "layout": record.get("layout") or "",
        "built_year": record.get("built_year"),
        "score": score,
        "rejected": record.get("rejected"),
        "strict": bool(ptype and score > 0 and scoring.strict_match(record, ptype, config)),
        "station": walk[0] if walk else None,
        "station_walk_min": walk[1] if walk else None,
        "stations": sorted({**exact, **nearby}, key=lambda n: {**exact, **nearby}[n]),
        "station_walks": {**nearby, **exact},  # name -> walk minutes, every matched station
        "amenities": None if amenities is None else {
            k: (None if v is None else {"walk_min": v["walk_min"], "distance_m": v["distance_m"], "name": v["name"],
                       **({"count": v["count"]} if "count" in v else {})})
            for k, v in amenities.items()
        },
        "running_path": record.get("running_path"),  # {name, distance_m, lat, lon}
        "large_park": record.get("large_park"),  # {name, area_sqm, distance_m, walk_min, lat, lon}, {} = none near
        "breakdown": record.get("breakdown") or {},
        "image": record.get("preview_image_url") or "",
        "coords": record.get("coords"),
        "first_seen_at": record.get("first_seen_at"),
        "has_detail": bool(record.get("overview")),
        "building": scoring.building_key(record),
    }


# -- background jobs --------------------------------------------------------

@dataclass
class Job:
    id: int
    kind: str  # scrape | rescore
    args: dict
    state: str = "running"  # running | done | failed
    started_at: str = field(default_factory=db.now_iso)
    finished_at: str | None = None
    log: collections.deque = field(default_factory=lambda: collections.deque(maxlen=300))

    def view(self, log_lines: int = 20) -> dict:
        return {
            "id": self.id, "kind": self.kind, "args": self.args, "state": self.state,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "log": list(self.log)[-log_lines:],
        }


class _JobLogHandler(logging.Handler):
    """Copies log lines emitted by the job's own thread into the job's log."""

    def __init__(self, job: Job, thread_id: int):
        super().__init__(logging.INFO)
        self.job, self.thread_id = job, thread_id
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread == self.thread_id and not record.name.startswith("house_browser.http"):
            self.job.log.append(self.format(record))


class Jobs:
    """One job at a time. A rescore requested while a job runs is queued behind it."""

    def __init__(self, browser: "HouseBrowser"):
        self.browser = browser
        self.lock = threading.Lock()
        self.current: Job | None = None
        self.history: collections.deque[Job] = collections.deque(maxlen=10)
        self.rescore_pending = False
        self._next_id = 1

    def start(self, kind: str, **args) -> dict:
        with self.lock:
            if self.current and self.current.state == "running":
                if kind == "rescore":
                    self.rescore_pending = True
                    return {"queued": True, "running": self.current.view()}
                raise RuntimeError(f"a {self.current.kind} job is already running (id {self.current.id})")
            job = Job(self._next_id, kind, args)
            self._next_id += 1
            self.current = job
            self.history.appendleft(job)
        threading.Thread(target=self._run, args=(job,), daemon=True, name=f"job-{job.id}").start()
        return job.view()

    def _run(self, job: Job) -> None:
        handler = _JobLogHandler(job, threading.get_ident())
        root = logging.getLogger("house_browser")
        root.addHandler(handler)
        try:
            config = self.browser.config()
            conn = db.connect(config.data_dir)
            fetcher = Fetcher(delay_s=config.request_delay_s)
            kinds = [p for p in config.property_types if job.args.get("kind") in (None, p.kind)]
            for ptype in kinds:
                if job.kind == "scrape":
                    cli.scrape(config, ptype, conn, fetcher, job.args.get("stations"))
                else:
                    cli.rescore(config, ptype, conn, fetcher)
            conn.close()
            job.state = "done"
            job.log.append(f"finished: {fetcher.requests_made} HTTP requests")
        except Exception as exc:  # report, never kill the server
            job.state = "failed"
            job.log.append(f"failed: {exc}")
            LOG.error("job %s failed:\n%s", job.id, traceback.format_exc())
        finally:
            job.finished_at = db.now_iso()
            root.removeHandler(handler)
            with self.lock:
                run_rescore = self.rescore_pending
                self.rescore_pending = False
            if run_rescore:
                self.start("rescore")

    def status(self) -> dict:
        with self.lock:
            return {
                "current": self.current.view() if self.current else None,
                "rescore_pending": self.rescore_pending,
                "recent": [j.view(log_lines=0) for j in list(self.history)[1:6]],
            }


# -- the service ------------------------------------------------------------

class HouseBrowser:
    def __init__(self, config_path: str | Path):
        self.config_path = Path(config_path).resolve()
        self.config()  # fail fast on a broken config
        self.jobs = Jobs(self)
        self._config_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._cache_key: tuple | None = None
        self._summaries: list[dict] = []

    def config(self) -> Config:
        return load_config(self.config_path)

    def _conn(self, config: Config | None = None):
        return db.connect((config or self.config()).data_dir)

    def _all_summaries(self) -> list[dict]:
        config = self.config()
        conn = self._conn(config)
        try:
            key = (db.listings_version(conn), self.config_path.stat().st_mtime)
            with self._cache_lock:
                if key != self._cache_key:
                    self._summaries = [_summary(r, config) for r in db.load_listing_data(conn)]
                    self._cache_key = key
                return self._summaries
        finally:
            conn.close()

    # browse ------------------------------------------------------------------

    def search(
        self, kind: str | None = None, q: str = "", station: str | None = None,
        price_min: float | None = None, price_max: float | None = None,
        area_min: float | None = None, walk_max: int | None = None, built_min: int | None = None,
        status: str = "not_rejected", strict_only: bool = False, include_unscored: bool = False,
        dedupe: bool = True, sort: str = "score", limit: int = 50, offset: int = 0,
    ) -> dict:
        if sort not in SORTS:
            raise ValueError(f"sort must be one of {', '.join(SORTS)}")
        if status not in STATUS_FILTERS:
            raise ValueError(f"status must be one of {', '.join(STATUS_FILTERS)}")
        conn = self._conn()
        marks = db.load_marks(conn)
        conn.close()
        q = q.strip().lower()

        def walk_of(s: dict) -> int | None:
            """With a station filter, walks are to that station; otherwise to the best target station."""
            return s["station_walks"].get(station) if station else s["station_walk_min"]

        def keep(s: dict) -> bool:
            mark = (marks.get(s["id"]) or {}).get("status")
            return (
                (kind in (None, "", "all") or s["kind"] == kind)
                and (include_unscored or s["score"] > 0 or mark)
                and (not q or q in f"{s['name']} {s['headline']} {s['address']}".lower())
                and (not station or station in s["stations"])
                and (price_min is None or (s["price_man"] or 0) >= price_min)
                and (price_max is None or (s["price_man"] or 1e12) <= price_max)
                and (area_min is None or (s["area_sqm"] or 0) >= area_min)
                and (walk_max is None or (walk_of(s) is not None and walk_of(s) <= walk_max))
                and (built_min is None or (s["built_year"] or 0) >= built_min)
                and (not strict_only or s["strict"])
                and (status == "any"
                     or (status == "not_rejected" and mark != "rejected")
                     or (status == "unmarked" and not mark)
                     or status == mark)
            )

        key_fn, reverse = SORTS[sort]
        if sort == "walk" and station:
            key_fn = lambda s: walk_of(s) if walk_of(s) is not None else 999  # noqa: E731
        rows = sorted((s for s in self._all_summaries() if keep(s)), key=key_fn, reverse=reverse)
        if dedupe:  # one unit per building: the best-ranked by this sort
            seen, unique = set(), []
            for s in rows:
                if s["building"] not in seen:
                    seen.add(s["building"])
                    unique.append(s)
            rows = unique
        page = [dict(s, mark=marks.get(s["id"])) for s in rows[offset: offset + limit]]
        return {"total": len(rows), "offset": offset, "results": page}

    def get(self, listing_id: str) -> dict | None:
        config = self.config()
        conn = self._conn(config)
        try:
            record = db.load_listing(conn, listing_id)
            if record is None:
                return None
            mark = db.load_marks(conn).get(listing_id)
        finally:
            conn.close()
        out = _summary(record, config)
        out.update(
            mark=mark,
            active=record["active"],
            access_text=record.get("access_text") or "",
            station_matches=record.get("station_matches") or {},
            amenities_detail=record.get("amenities"),
            keyword_hits=record.get("keyword_hits") or {},
            detail_summary=record.get("detail_summary") or "",
            feature_tags=record.get("feature_tags") or [],
            overview=record.get("overview") or {},
            list_blurb=record.get("list_blurb") or "",
            balcony_sqm=record.get("balcony_sqm"),
            built_text=record.get("built_text") or "",
        )
        return out

    def stats(self) -> dict:
        summaries = self._all_summaries()
        conn = self._conn()
        marks = db.load_marks(conn)
        conn.close()
        out = {}
        for kind in ("mansion", "house"):
            rows = [s for s in summaries if s["kind"] == kind]
            out[kind] = {
                "listings": len(rows),
                "scored_above_0": sum(1 for s in rows if s["score"] > 0),
                "strict_matches": sum(1 for s in rows if s["strict"]),
                "with_store_distances": sum(1 for s in rows if s["amenities"] is not None),
            }
        statuses = collections.Counter(m["status"] for m in marks.values() if m["status"])
        out["marks"] = dict(statuses)
        return out

    # curate ------------------------------------------------------------------

    def mark(self, listing_id: str, status: str | None = None, note: str | None = None) -> dict:
        conn = self._conn()
        try:
            if db.load_listing(conn, listing_id) is None:
                raise KeyError(f"no listing {listing_id}")
            return db.save_mark(conn, listing_id, status, note)
        finally:
            conn.close()

    # configure ---------------------------------------------------------------

    def config_view(self) -> dict:
        c = self.config()
        return {
            "stations": [
                {"name": s.name, "priority": s.priority, "preference": s.preference,
                 "prefecture": s.prefecture, "codes": list(s.codes)}
                for s in c.stations
            ],
            "weights": c.weights,
            "budget": {p.kind: vars(c.budget_for(p.kind)) for p in c.property_types},
            "prefilter": vars(c.prefilter),
            "strict": vars(c.strict),
            "property": {p.kind: {"walk_target_min": p.walk_target_min, "walk_max_min": p.walk_max_min}
                         for p in c.property_types},
            "amenities": [
                {"key": a.key, "label": a.label, "tags": [f"{k}={v}" for k, v in a.tags],
                 "weight": a.weight, "ideal_walk_min": a.ideal_walk_min, "max_walk_min": a.max_walk_min,
                 "count_radius_m": a.count_radius_m, "count_points": list(a.count_points)}
                for a in c.amenities
            ],
            "amenity_search": {k: v for k, v in vars(c.amenity_search).items() if k != "overpass_endpoints"},
            "running": {
                "paths": [p.name for p in c.running.paths],
                "bands": [{"within_mi": mi, "points": points} for mi, points in c.running.bands],
            },
            "large_park": c.large_park and {
                "min_area_sqm": c.large_park.min_area_sqm,
                "bands": [{"walk_min": m, "points": points} for m, points in c.large_park.bands],
            },
            "keywords": {k: list(v) for k, v in c.keywords.items()},
            "scrape": {"property_types": [p.kind for p in c.property_types],
                       "request_delay_s": c.request_delay_s, "detail_refresh_days": c.detail_refresh_days,
                       "shortlist_size": c.shortlist_size},
            "weight_factors": list(WEIGHT_FACTORS),
        }

    def _edit_config(self, change, rescore: bool = True) -> dict:
        """Apply `change(doc)` to config.toml, keeping comments; refuse it if the result doesn't validate."""
        with self._config_lock:
            doc = tomlkit.parse(self.config_path.read_text(encoding="utf-8"))
            change(doc)
            text = tomlkit.dumps(doc)
            fd, tmp = tempfile.mkstemp(dir=self.config_path.parent, prefix=".config-", suffix=".toml")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(text)
                load_config(tmp)  # raises ConfigError: the live file stays untouched
                os.replace(tmp, self.config_path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        result = {"config": self.config_view()}
        if rescore:
            result["rescore"] = self.jobs.start("rescore")
        return result

    def set_station(self, name: str, priority: str | None = None, preference: float | None = None,
                    prefecture: str | None = None, rescore: bool = True) -> dict:
        def change(doc):
            stations = doc["stations"]
            entry = next((s for s in stations if s["name"] == name), None)
            if entry is None:
                entry = tomlkit.inline_table()
                entry["name"] = name
                entry["priority"] = priority or "exact"
                entry["preference"] = float(preference if preference is not None else 5.0)
                if prefecture and prefecture != "tokyo":
                    entry["prefecture"] = prefecture
                stations.append(entry)
                return
            if priority is not None:
                entry["priority"] = priority
            if preference is not None:
                entry["preference"] = float(preference)
            if prefecture is not None:
                entry["prefecture"] = prefecture
        return self._edit_config(change, rescore)

    def remove_station(self, name: str, rescore: bool = True) -> dict:
        def change(doc):
            stations = doc["stations"]
            idx = next((i for i, s in enumerate(stations) if s["name"] == name), None)
            if idx is None:
                raise KeyError(f"station '{name}' is not configured")
            del stations[idx]
        return self._edit_config(change, rescore)

    def set_weight(self, factor: str, value: float, rescore: bool = True) -> dict:
        if factor not in WEIGHT_FACTORS:
            raise ConfigError(f"unknown factor '{factor}' (known: {', '.join(WEIGHT_FACTORS)})")
        def change(doc):
            doc.setdefault("weights", tomlkit.table())[factor] = float(value)
        return self._edit_config(change, rescore)

    def set_amenity(self, key: str, label: str | None = None, tags: list[str] | None = None,
                    weight: float | None = None, ideal_walk_min: float | None = None,
                    max_walk_min: float | None = None, count_radius_m: int | None = None,
                    count_points: list[float] | None = None, rescore: bool = True) -> dict:
        def change(doc):
            amenities = doc.setdefault("amenities", tomlkit.table(is_super_table=True))
            if key not in amenities:
                if not tags:
                    raise ConfigError(f"new amenity '{key}' needs tags, e.g. ['leisure=park']")
                amenities[key] = tomlkit.table()
            entry = amenities[key]
            for name, value in (("label", label), ("tags", tags), ("weight", weight),
                                ("ideal_walk_min", ideal_walk_min), ("max_walk_min", max_walk_min),
                                ("count_radius_m", count_radius_m), ("count_points", count_points)):
                if value is not None:
                    entry[name] = value
        return self._edit_config(change, rescore)

    def remove_amenity(self, key: str, rescore: bool = True) -> dict:
        def change(doc):
            if key not in doc.get("amenities", {}):
                raise KeyError(f"amenity '{key}' is not configured")
            del doc["amenities"][key]
        return self._edit_config(change, rescore)

    def set_setting(self, path: str, value, rescore: bool = True) -> dict:
        """e.g. set_setting('budget.mansion.hard_max', 9001) or set_setting('strict.min_area_sqm', 70)."""
        section, _, key = path.rpartition(".")
        if section not in EDITABLE_SECTIONS or not key:
            raise ConfigError(f"'{path}' is not editable; use one of {', '.join(EDITABLE_SECTIONS)} + '.<key>'")
        def change(doc):
            table = doc
            for part in section.split("."):
                table = table.setdefault(part, tomlkit.table())
            table[key] = value
        return self._edit_config(change, rescore)

    def set_keywords(self, group: str, words: list[str], rescore: bool = True) -> dict:
        if group not in ("dishwasher", "brightness", "ceiling"):
            raise ConfigError("group must be dishwasher, brightness or ceiling")
        def change(doc):
            doc.setdefault("keywords", tomlkit.table())[group] = words
        return self._edit_config(change, rescore)

    # jobs --------------------------------------------------------------------

    def start_scrape(self, kind: str | None = None, stations: list[str] | None = None) -> dict:
        if kind not in (None, "mansion", "house"):
            raise ValueError("kind must be mansion, house or omitted for both")
        if stations:
            unknown = set(stations) - set(self.config().station_by_name)
            if unknown:
                raise ValueError(f"not configured: {', '.join(sorted(unknown))}")
        return self.jobs.start("scrape", kind=kind, stations=stations or None)

    def start_rescore(self) -> dict:
        return self.jobs.start("rescore")
