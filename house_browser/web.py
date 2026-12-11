"""Web UI + JSON API + MCP (/mcp), all in one process."""

from __future__ import annotations

import logging
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import mcp_server
from .config import ConfigError
from .service import HouseBrowser

LOG = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


def create_app(config_path: str | Path, port: int) -> FastAPI:
    browser = HouseBrowser(config_path)
    mcp_server.browser = browser
    mcp = mcp_server.build_server(web_url=f"http://{socket.gethostname()}:{port}/")
    # Must be built before session_manager exists; the manager runs in the lifespan below.
    mcp_app = mcp.streamable_http_app(stateless_http=True, transport_security=mcp_server.transport_security())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="house-browser", lifespan=lifespan)

    @app.exception_handler(ConfigError)
    @app.exception_handler(ValueError)
    async def bad_request(request: Request, exc: Exception):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(KeyError)
    async def not_found(request: Request, exc: KeyError):
        return JSONResponse(status_code=404, content={"detail": str(exc.args[0]) if exc.args else "not found"})

    @app.exception_handler(RuntimeError)
    async def conflict(request: Request, exc: RuntimeError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    # -- listings --------------------------------------------------------------

    @app.get("/api/listings")
    def listings(
        kind: str | None = None, q: str = "", station: str | None = None,
        price_min: float | None = None, price_max: float | None = None, area_min: float | None = None,
        walk_max: int | None = None, built_min: int | None = None, status: str = "not_rejected",
        strict_only: bool = False, include_unscored: bool = False, dedupe: bool = True,
        sort: str = "score", limit: int = 60, offset: int = 0,
    ):
        return browser.search(
            kind=kind, q=q, station=station, price_min=price_min, price_max=price_max, area_min=area_min,
            walk_max=walk_max, built_min=built_min, status=status, strict_only=strict_only,
            include_unscored=include_unscored, dedupe=dedupe, sort=sort, limit=min(limit, 500), offset=offset,
        )

    @app.get("/api/listings/{listing_id}")
    def listing(listing_id: str):
        found = browser.get(listing_id)
        if found is None:
            raise HTTPException(404, f"no listing {listing_id}")
        return found

    @app.put("/api/listings/{listing_id}/mark")
    def mark(listing_id: str, body: dict[str, Any] = Body(...)):
        return browser.mark(listing_id, status=body.get("status"), note=body.get("note"))

    @app.get("/api/stats")
    def stats():
        return browser.stats()

    # -- config ----------------------------------------------------------------

    @app.get("/api/config")
    def get_config():
        return browser.config_view()

    @app.post("/api/config/station")
    def set_station(body: dict[str, Any] = Body(...)):
        return browser.set_station(body["name"].strip(), body.get("priority"), body.get("preference"),
                                   body.get("prefecture"))

    @app.delete("/api/config/station/{name}")
    def remove_station(name: str):
        return browser.remove_station(name)

    @app.post("/api/config/weights")
    def set_weights(body: dict[str, float] = Body(...)):
        """Several weights at once; one rescore."""
        result = None
        items = list(body.items())
        for i, (factor, value) in enumerate(items):
            result = browser.set_weight(factor, value, rescore=i == len(items) - 1)
        return result or {"config": browser.config_view()}

    @app.post("/api/config/amenity")
    def set_amenity(body: dict[str, Any] = Body(...)):
        return browser.set_amenity(body["key"], body.get("label"), body.get("tags"), body.get("weight"),
                                   body.get("ideal_walk_min"), body.get("max_walk_min"),
                                   body.get("count_radius_m"), body.get("count_points"))

    @app.delete("/api/config/amenity/{key}")
    def remove_amenity(key: str):
        return browser.remove_amenity(key)

    @app.post("/api/config/setting")
    def set_setting(body: dict[str, Any] = Body(...)):
        return browser.set_setting(body["path"], body["value"])

    # -- jobs ------------------------------------------------------------------

    @app.get("/api/jobs")
    def jobs():
        return browser.jobs.status()

    @app.post("/api/jobs/scrape")
    def scrape(body: dict[str, Any] = Body(default={})):
        return browser.start_scrape(body.get("kind"), body.get("stations"))

    @app.post("/api/jobs/rescore")
    def rescore():
        return browser.start_rescore()

    # -- UI + MCP --------------------------------------------------------------

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    # Lift the transport's exact /mcp route onto this app: a nested mount would serve /mcp/mcp
    # or rely on a trailing-slash redirect that not every MCP client follows.
    app.router.routes.extend(mcp_app.routes)
    return app


def serve(config_path: str, host: str, port: int) -> None:
    import uvicorn

    uvicorn.run(create_app(config_path, port), host=host, port=port, log_level="info")
