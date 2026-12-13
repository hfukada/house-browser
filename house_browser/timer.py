"""Install a systemd user timer that asks the running web service for a scrape once a day.

Going through the service (rather than running `scrape` directly) keeps the one-job-at-a-time
rule and shows progress in the web UI."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

UNIT = "house-browser-scrape"

SERVICE_TEXT = """\
[Unit]
Description=Start the daily SUUMO scrape (house-browser)
After=house-browser.service

[Service]
Type=oneshot
ExecStart={curl} -fsS --retry 5 --retry-connrefused -X POST http://localhost:{port}/api/jobs/scrape
"""

TIMER_TEXT = """\
[Unit]
Description=Daily SUUMO scrape (house-browser)

[Timer]
OnCalendar=*-*-* {time}:00
RandomizedDelaySec=15min
Persistent=true

[Install]
WantedBy=timers.target
"""


def unit_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"


def install(time: str, port: int) -> None:
    """Write both units (replacing earlier versions) and enable the timer."""
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time):
        raise ValueError(f"time must be HH:MM in 24-hour form, not '{time}'")
    curl = shutil.which("curl")
    if curl is None:
        raise ValueError("curl is not installed")
    folder = unit_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for suffix, text in (("service", SERVICE_TEXT.format(curl=curl, port=port)),
                         ("timer", TIMER_TEXT.format(time=time))):
        path = folder / f"{UNIT}.{suffix}"
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path}")
    for args in (["daemon-reload"], ["enable", f"{UNIT}.timer"], ["restart", f"{UNIT}.timer"]):
        subprocess.run(["systemctl", "--user", *args], check=True)
    subprocess.run(["systemctl", "--user", "list-timers", "--no-pager", f"{UNIT}.timer"], check=True)
    if subprocess.run(["systemctl", "--user", "is-active", "--quiet", "house-browser.service"]).returncode:
        print("note: house-browser.service is not running; the timer needs it (see README)")
