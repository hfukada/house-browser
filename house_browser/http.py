"""Polite HTTP: one session, a fixed pause between requests, retries with backoff."""

from __future__ import annotations

import logging
import time

import requests

LOG = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)


class Fetcher:
    def __init__(self, delay_s: float = 1.0, attempts: int = 4, timeout_s: tuple[int, int] = (10, 30)):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.delay_s = delay_s
        self.attempts = attempts
        self.timeout_s = timeout_s
        self._last_request = 0.0
        self.requests_made = 0

    def _wait(self) -> None:
        pause = self.delay_s - (time.monotonic() - self._last_request)
        if pause > 0:
            time.sleep(pause)
        self._last_request = time.monotonic()

    def get_text(self, url: str) -> str | None:
        """GET a page; None after all attempts fail or on 404."""
        for attempt in range(1, self.attempts + 1):
            self._wait()
            self.requests_made += 1
            try:
                response = self.session.get(url, timeout=self.timeout_s)
                if response.status_code == 404:
                    LOG.info("404: %s", url)
                    return None
                response.raise_for_status()
                response.encoding = response.encoding or response.apparent_encoding
                return response.text
            except requests.RequestException as exc:
                LOG.warning("attempt %d/%d failed for %s: %s", attempt, self.attempts, url, exc)
                time.sleep(2 * attempt)
        return None

    def post_json(self, url: str, data: dict, headers: dict | None = None) -> dict | None:
        """POST form data and parse JSON; None on any failure (caller may retry or try another host)."""
        self._wait()
        self.requests_made += 1
        try:
            response = self.session.post(url, data=data, headers=headers, timeout=(10, 90))
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            LOG.warning("POST %s failed: %s", url, str(exc)[:120])
            return None
