"""בדיקות למצב המקומי: עיבוד מ-bytes בשרת, ודילוג הקליטה בשרת."""
import asyncio
import json

import pytest

from app import db, tutor, tutor_rg


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db(); tutor.init_tables(); tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)


def run(c): return asyncio.run(c)


def test_local_mode_server_does_not_touch_the_site(monkeypatch):
    monkeypatch.setattr(tutor_rg, "MODE", "local")
    calls = []

    async def boom(*a, **k):
        calls.append(a); raise AssertionError("השרת לא אמור לפנות לאתר במצב מקומי")

    monkeypatch.setattr(tutor_rg, "_get", boom)

    async def notify(t): pass
    assert run(tutor_rg.tick(notify, force=True)) == "מצב מקומי — הקליטה רצה מהמחשב"
    assert calls == []
    assert "מהמחשב שלך" in tutor_rg.status_text()


def test_ingest_video_bytes_builds_unit_and_marks_done(monkeypatch):
    async def fake_tr(raw): return "תמלול של שיעור בכלכלה. " * 10
    async def fake_llm(p, max_tokens=4000): return "[]"
    monkeypatch.setattr(tutor, "transcribe_audio", fake_tr)
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    url = "https://www.regevgutman.co.il/courses/economics-isa/lessons/l1/topic/t/"
    res = run(tutor_rg.ingest_video_bytes("economics", url, "l1", "יחידה 1", b"mp3"))
    assert "תווים" in res
    assert tutor._one("SELECT kind FROM tutor_units")["kind"] == "transcript"
    assert tutor_rg.done_urls() == [url]
    # אותה כתובת לא תיקלט פעמיים
    assert url in set(tutor_rg.done_urls())


def test_ingest_booklet_bytes(monkeypatch):
    async def fake_ocr(images): return "חוברת. " * 30 + str(len(images))
    async def fake_llm(p, max_tokens=4000): return "[]"
    monkeypatch.setattr(tutor, "ocr_images", fake_ocr)
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    url = "https://www.regevgutman.co.il/wp-content/themes/flipbook/l1/questions/FlipBook/questions.html"
    res = run(tutor_rg.ingest_booklet_bytes("accounting", url, "l1", "חוברת", [b"a", b"b"]))
    assert "2 עמודים" in res
    u = tutor._one("SELECT * FROM tutor_units")
    assert (u["exam"], u["kind"]) == ("accounting", "booklet")
    assert tutor_rg.done_urls() == [url]


def test_processing_items_are_not_refetched_and_failures_requeue(monkeypatch):
    url = "https://www.regevgutman.co.il/courses/economics-isa/lessons/l1/topic/x/"
    tutor_rg.mark_processing("economics", "video", url, "l1", "x")
    assert tutor_rg.done_urls() == [url]              # בעיבוד: לא להביא שוב

    async def boom(raw):
        raise RuntimeError("groq down")
    monkeypatch.setattr(tutor, "transcribe_audio", boom)
    run(tutor_rg._ingest_job("economics", "video", url, "l1", "x", [b"a"]))
    assert tutor_rg.done_urls() == []                 # נכשל: חוזר לתור
    assert tutor._one("SELECT state, attempts FROM tutor_rg_items")["attempts"] == 1

    async def ok(raw):
        return "תמלול תקין של השיעור. " * 10
    async def fake_llm(p, max_tokens=4000):
        return "[]"
    monkeypatch.setattr(tutor, "transcribe_audio", ok)
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    tutor_rg.mark_processing("economics", "video", url, "l1", "x")
    run(tutor_rg._ingest_job("economics", "video", url, "l1", "x", [b"a"]))
    assert tutor._one("SELECT state FROM tutor_rg_items")["state"] == "done"


def test_stuck_processing_is_requeued_on_startup():
    tutor_rg.mark_processing("economics", "video", "u1", "l", "t")
    tutor_rg.reset_stuck()
    assert tutor_rg.done_urls() == []


def test_remote_start_and_stop_in_local_mode(monkeypatch):
    monkeypatch.setattr(tutor_rg, "MODE", "local")
    assert tutor_rg.local_command() == {"run": False}
    msg = run(tutor_rg.study_source("run_now"))
    assert "ביקשתי מהמחשב" in msg
    assert tutor_rg.local_command() == {"run": True}
    assert "קולט ברצף" in tutor_rg.status_text()
    assert "לעצור" in run(tutor_rg.study_source("pause"))
    assert tutor_rg.local_command() == {"run": False}
    # בקשה ישנה פגה מעצמה
    tutor_rg.kv_set("rg_local_request", "2026-01-01T00:00:00+02:00")
    assert tutor_rg.local_command() == {"run": False}
    assert tutor_rg.kv_get("rg_local_request") is None


def test_bulk_ingest_queues_questions_and_tick_paces_them(monkeypatch):
    calls = []

    async def fake_tr(raw):
        return "תמלול של שיעור בכלכלה. " * 10 + str(len(calls))
    async def fake_llm(prompt, max_tokens=4000):
        calls.append(tutor._background.get())
        return None if len(calls) == 1 else "[]"
    monkeypatch.setattr(tutor, "transcribe_audio", fake_tr)
    monkeypatch.setattr(tutor, "_llm", fake_llm)

    run(tutor_rg.ingest_video_bytes("economics", "u1", "l1", "שיעור 1", b"a"))
    assert calls == []                              # בלי קריאה למודל בזמן הקליטה
    assert tutor.questions_pending() == 1
    assert "ממתינים להכנת שאלות: 1" in tutor_rg.status_text()

    assert "עמוס" in run(tutor.qgen_tick())         # המודל לא ענה: נשאר בתור
    assert tutor.questions_pending() == 1
    assert "שיעור 1" in run(tutor.qgen_tick())
    assert tutor.questions_pending() == 0
    assert calls == [True, True]                    # תמיד במצב רקע
    assert run(tutor.qgen_tick()) == "אין יחידות בתור"
    assert tutor._background.get() is False
