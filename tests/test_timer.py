import pytest

from house_browser import timer


@pytest.fixture
def calls(tmp_path, monkeypatch):
    seen = []

    class Done:
        returncode = 0

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(timer.shutil, "which", lambda name: "/usr/bin/curl")
    monkeypatch.setattr(timer.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or Done())
    return seen


def test_install_writes_units_and_enables(calls, tmp_path):
    timer.install("05:30", 9000)
    folder = tmp_path / "systemd" / "user"
    assert "OnCalendar=*-*-* 05:30:00" in (folder / "house-browser-scrape.timer").read_text()
    assert "http://localhost:9000/api/jobs/scrape" in (folder / "house-browser-scrape.service").read_text()
    assert ["systemctl", "--user", "enable", "house-browser-scrape.timer"] in calls


@pytest.mark.parametrize("bad", ["4:00", "24:00", "04:60", "noon"])
def test_install_rejects_bad_time(calls, tmp_path, bad):
    with pytest.raises(ValueError):
        timer.install(bad, 8010)
    assert not calls and not (tmp_path / "systemd").exists()
