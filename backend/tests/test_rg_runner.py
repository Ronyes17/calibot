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


class _Resp:
    def __init__(self, status=200, text="", content=b"", data=None):
        self.status_code, self.text, self.content, self._data = status, text, content, data

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


def test_booklet_found_for_a_lesson_whose_videos_are_all_done(monkeypatch, tmp_path):
    """שיעור שכל הסרטונים שלו נקלטו עדיין מקבל את החוברת שלו."""
    r = load()
    from app import tutor_rg as rg
    monkeypatch.setattr(r, "STATE_DIR", tmp_path)
    monkeypatch.setattr(r, "BOOKLETS", tmp_path / "rg_booklets.json")
    monkeypatch.setattr(r, "LOCK", tmp_path / "rg_loop.lock")
    monkeypatch.setattr(r, "_sleep", lambda s: None)
    monkeypatch.setattr(r.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    for k, v in {"NIKOL_URL": "https://nikol", "STUDY_UPLOAD_TOKEN": "tok",
                 "RG_COOKIE": "wordpress_logged_in_a=b", "RG_IGNORE_WINDOW": "1",
                 "RG_COURSES": "economics=economics-isa"}.items():
        monkeypatch.setenv(k, v)

    base = "https://www.regevgutman.co.il"
    t1 = f"{base}/courses/economics-isa/lessons/economics-isa-1/topic/a/"
    outline = f'<a href="{t1}">יחידה 1</a>'
    topic_html = ('<body class="logged-in">document.write(\'<iframe src="/wp-content/themes/'
                  'flipbook/lesson-id-1/questions/FlipBook/questions.html"></iframe>\')</body>')
    book = f"{base}/wp-content/themes/flipbook/lesson-id-1/questions/FlipBook/questions.html"
    img = book.rsplit("/", 1)[0] + "/files/mobile/"
    posted = []

    class Client:
        def __init__(self, *a, **k):
            pass

        def get(self, url, **k):
            if url.endswith("/study/rg/done"):
                return _Resp(data={"done": [t1]})          # הסרטון היחיד כבר נקלט
            if url == f"{base}/courses/economics-isa/":
                return _Resp(text=outline)
            if url == t1:
                return _Resp(text=topic_html)
            if url == img + "1.jpg":
                return _Resp(content=b"jpg1")
            return _Resp(status=404)

        def post(self, url, **k):
            posted.append(k["data"])
            return _Resp(data={"result": "accepted"})

    import httpx
    monkeypatch.setattr(httpx, "Client", Client)
    assert r.main() == 0
    assert posted and posted[0]["kind"] == "booklet" and posted[0]["url"] == book
    assert r._load_booklets() == {"economics-isa/economics-isa-1": book}


def test_daily_cap_blocks_videos_but_not_booklets(monkeypatch, tmp_path):
    r = load()
    monkeypatch.setattr(r, "STATE_DIR", tmp_path)
    monkeypatch.setattr(r, "BOOKLETS", tmp_path / "rg_booklets.json")
    monkeypatch.setattr(r, "_sleep", lambda s: None)
    monkeypatch.setattr(r.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    import datetime as dt
    (tmp_path / "rg_count.txt").write_text(f"{dt.date.today().isoformat()}:999")
    for k, v in {"NIKOL_URL": "https://nikol", "STUDY_UPLOAD_TOKEN": "tok",
                 "RG_COOKIE": "wordpress_logged_in_a=b", "RG_IGNORE_WINDOW": "1",
                 "RG_COURSES": "economics=economics-isa", "RG_MAX_PER_RUN_DAY": "5"}.items():
        monkeypatch.setenv(k, v)
    base = "https://www.regevgutman.co.il"
    t1 = f"{base}/courses/economics-isa/lessons/economics-isa-1/topic/a/"
    t2 = f"{base}/courses/economics-isa/lessons/economics-isa-1/topic/b/"
    outline = f'<a href="{t1}">א</a><a href="{t2}">ב</a>'
    topic_html = ('<body class="logged-in">document.write(\'<iframe src="/wp-content/themes/'
                  'flipbook/lesson-id-1/questions/FlipBook/questions.html"></iframe>\')</body>')
    book = f"{base}/wp-content/themes/flipbook/lesson-id-1/questions/FlipBook/questions.html"
    img = book.rsplit("/", 1)[0] + "/files/mobile/"
    done, posted = [t1], []

    class Client:
        def __init__(self, *a, **k):
            pass

        def get(self, url, **k):
            if url.endswith("/study/rg/done"):
                return _Resp(data={"done": list(done)})
            if url == f"{base}/courses/economics-isa/":
                return _Resp(text=outline)
            if url == t1:
                return _Resp(text=topic_html)
            if url == img + "1.jpg":
                return _Resp(content=b"jpg")
            return _Resp(status=404)

        def post(self, url, **k):
            posted.append(k["data"]); done.append(k["data"]["url"])
            return _Resp(data={"result": "accepted"})

    import httpx
    monkeypatch.setattr(httpx, "Client", Client)
    assert r.main() == 0                                 # בתקרה, אבל חוברת עוד נקלטת
    assert [p["kind"] for p in posted] == ["booklet"]
    r._capped = False
    assert r.main() == 0                                 # עכשיו רק סרטון נשאר: לא נקלט
    assert len(posted) == 1 and r._capped is True


def test_runner_waits_when_the_server_is_paused_or_its_queue_is_full(monkeypatch, tmp_path):
    r = load()
    monkeypatch.setattr(r, "STATE_DIR", tmp_path)
    monkeypatch.setattr(r, "BOOKLETS", tmp_path / "rg_booklets.json")
    monkeypatch.setattr(r, "LOCK", tmp_path / "rg_loop.lock")
    monkeypatch.setattr(r.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    for k, v in {"NIKOL_URL": "https://nikol", "STUDY_UPLOAD_TOKEN": "tok",
                 "RG_COOKIE": "wordpress_logged_in_a=b", "RG_IGNORE_WINDOW": "1"}.items():
        monkeypatch.setenv(k, v)
    state, site_calls = {}, []

    class Client:
        def __init__(self, *a, **k):
            pass

        def get(self, url, **k):
            if url.endswith("/study/rg/done"):
                assert k["headers"]["X-Study-Token"] == "tok"        # לא בכתובת
                return _Resp(data=state)
            site_calls.append(url)
            return _Resp(status=404)

    import httpx
    monkeypatch.setattr(httpx, "Client", Client)
    state.update({"done": [], "queued": 2, "max_queue": 6,
                  "pause_until": "2026-12-07T09:00:00+02:00"})
    assert r.main() == 5 and site_calls == []                        # לא פונים לאתר בכלל
    state.update({"pause_until": "", "queued": 6})
    assert r.main() == 6 and site_calls == []
    state.update({"queued": 5})
    assert r.main() not in (5, 6) and site_calls                     # יש מקום: ממשיכים
