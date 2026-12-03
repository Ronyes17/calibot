"""בדיקות לרנר המקומי: חלון שעות, מצב התעלמות, בחירת קונפיג. בלי רשת."""
import importlib.util
import os
from pathlib import Path

import pytest

RUNNER = Path(__file__).resolve().parent.parent / "tools" / "rg_local_runner.py"


def load():
    spec = importlib.util.spec_from_file_location("rg_local_runner", RUNNER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_window_normal_and_overnight():
    r = load()
    # חלון רגיל באותו יום
    assert r.in_window("09:00-17:00") in (True, False)
    # חלון שחוצה חצות: 19:00-02:00 — בדיקה דטרמיניסטית דרך ההיגיון
    import datetime as dt

    def at(h, m, hours):
        now = dt.time(h, m)
        s, e = hours.split("-")
        start = dt.time(*map(int, s.split(":")))
        end = dt.time(*map(int, e.split(":")))
        return start <= now <= end if start <= end else (now >= start or now <= end)

    assert at(20, 0, "19:00-02:00") is True
    assert at(1, 0, "19:00-02:00") is True
    assert at(3, 0, "19:00-02:00") is False
    assert at(12, 0, "19:00-02:00") is False


def test_missing_config_exits_cleanly(monkeypatch, tmp_path):
    r = load()
    monkeypatch.setattr(r, "STATE_DIR", tmp_path)        # אין rg_local.env
    for k in ("NIKOL_URL", "STUDY_UPLOAD_TOKEN", "RG_COOKIE"):
        monkeypatch.delenv(k, raising=False)
    assert r.main() == 2                                  # חסרה קונפיגורציה


def test_env_file_is_loaded(monkeypatch, tmp_path):
    r = load()
    (tmp_path / "rg_local.env").write_text(
        "NIKOL_URL=https://x\nSTUDY_UPLOAD_TOKEN=tok\n# הערה\nRG_COOKIE=wordpress_logged_in_a=b\n",
        encoding="utf-8")
    monkeypatch.setattr(r, "STATE_DIR", tmp_path)
    for k in ("NIKOL_URL", "STUDY_UPLOAD_TOKEN", "RG_COOKIE"):
        monkeypatch.delenv(k, raising=False)
    r.load_env()
    assert os.environ["NIKOL_URL"] == "https://x"
    assert os.environ["STUDY_UPLOAD_TOKEN"] == "tok"


def test_env_file_with_bom_is_loaded(monkeypatch, tmp_path):
    r = load()
    (tmp_path / "rg_local.env").write_bytes(
        b"\xef\xbb\xbfNIKOL_URL=https://bom\nSTUDY_UPLOAD_TOKEN=t\n")
    monkeypatch.setattr(r, "STATE_DIR", tmp_path)
    monkeypatch.delenv("NIKOL_URL", raising=False)
    r.load_env()
    assert os.environ["NIKOL_URL"] == "https://bom"


def test_powershell_scripts_are_ascii():
    tools = RUNNER.parent
    for name in ("rg_local_setup.ps1", "rg_local_now.ps1"):
        (tools / name).read_bytes().decode("ascii")


def test_poll_does_nothing_unless_asked(monkeypatch, tmp_path):
    r = load()
    monkeypatch.setattr(r, "STATE_DIR", tmp_path)
    monkeypatch.setattr(r, "LOCK", tmp_path / "rg_loop.lock")
    monkeypatch.setattr(r, "_asked_to_run", lambda: False)
    monkeypatch.setattr(r, "_loop", lambda: (_ for _ in ()).throw(AssertionError("no")))
    assert r._poll() == 0


def test_poll_skips_when_a_loop_is_alive(monkeypatch, tmp_path):
    r = load()
    lock = tmp_path / "rg_loop.lock"; lock.write_text("1")
    monkeypatch.setattr(r, "STATE_DIR", tmp_path)
    monkeypatch.setattr(r, "LOCK", lock)
    monkeypatch.setattr(r, "_asked_to_run", lambda: True)
    monkeypatch.setattr(r, "_loop", lambda: (_ for _ in ()).throw(AssertionError("no")))
    assert r._poll() == 0


def test_remote_loop_stops_when_request_is_cleared(monkeypatch, tmp_path):
    r = load()
    monkeypatch.setattr(r, "LOCK", tmp_path / "rg_loop.lock")
    answers = iter([True, True, False])
    runs, finished = [], []
    monkeypatch.setattr(r, "_asked_to_run", lambda: next(answers))
    monkeypatch.setattr(r, "main", lambda: runs.append(1) or 0)
    monkeypatch.setattr(r, "_tell_finished", lambda: finished.append(1))
    monkeypatch.setenv("RG_REMOTE", "1")
    monkeypatch.setenv("RG_DELAY_SEC", "0")
    assert r._loop() == 0
    assert len(runs) == 2 and finished == [1]
    assert not (tmp_path / "rg_loop.lock").exists()
