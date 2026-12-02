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
