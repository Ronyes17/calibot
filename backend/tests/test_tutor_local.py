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


def test_ingest_jobs_run_one_at_a_time_from_disk(monkeypatch):
    monkeypatch.setattr(tutor_rg, "INGEST_GAP", 0)
    monkeypatch.setattr(tutor_rg, "_ingest_lock", None)
    active, peak, seen = [0], [0], []

    async def fake_job(exam, kind, url, lesson, title, blobs):
        active[0] += 1; peak[0] = max(peak[0], active[0]); seen.append(blobs)
        await asyncio.sleep(0.01)
        active[0] -= 1
    monkeypatch.setattr(tutor_rg, "_ingest_job", fake_job)
    spawned = []
    monkeypatch.setattr(tutor, "_spawn", lambda coro: spawned.append(coro))

    for i in range(3):
        tutor_rg.spawn_ingest("economics", "video", f"u{i}", "l", "t", [b"audio%d" % i])

    async def go():
        await asyncio.gather(*spawned)
    run(go())
    assert peak[0] == 1 and sorted(b[0] for b in seen) == [b"audio0", b"audio1", b"audio2"]
    import tempfile, pathlib
    assert not list((pathlib.Path(tempfile.gettempdir()) / "nikol-ingest").glob("*.bin"))


# ---------------------------------------------------------------- מכסה שנגמרה

QUOTA_BODY = ('{"error": {"code": 429, "message": "Quota exceeded ... Generate content requests '
              'per day limit exceeded on Free Tier. Please retry in 20h24m5.94s."}}')


def test_daily_quota_is_parsed_from_the_error(monkeypatch):
    import time
    from app import vision
    monkeypatch.setattr(vision, "quota_until", 0.0)
    vision._note_quota('{"error": "requests per minute exceeded, retry in 20s"}')
    assert vision.quota_blocked() == 0                              # מגבלה לדקה: לא השהיה
    vision._note_quota(QUOTA_BODY)
    assert 20 * 3600 < vision.quota_blocked() <= 20 * 3600 + 25 * 60
    monkeypatch.setattr(vision, "quota_until", time.time() - 5)
    assert vision.quota_blocked() == 0


def test_quota_pauses_the_queue_and_returns_items_instead_of_failing(monkeypatch):
    from app import features, vision
    monkeypatch.setattr(tutor_rg, "INGEST_GAP", 0)
    monkeypatch.setattr(tutor_rg, "_ingest_lock", None)
    monkeypatch.setattr(tutor_rg, "_pause_notified", "")
    monkeypatch.setattr(vision, "quota_until", 0.0)
    told, transcribed = [], []

    async def fake_long(chat_id, text):
        told.append(text)

    async def no_service(audio):
        transcribed.append(audio)
        vision._note_quota(QUOTA_BODY)                               # כמו שקורה בפועל
        return "[מקטע 1 לא תומלל]"
    monkeypatch.setattr(features, "send_long", fake_long)
    monkeypatch.setattr(tutor, "transcribe_audio", no_service)
    spawned = []
    monkeypatch.setattr(tutor, "_spawn", lambda coro: spawned.append(coro))
    base = "https://www.regevgutman.co.il/courses/economics-isa/lessons/l/topic/"
    for i in range(4):
        tutor_rg.mark_processing("economics", "video", f"{base}t{i}/", "l", f"יחידה {i}")
        tutor_rg.spawn_ingest("economics", "video", f"{base}t{i}/", "l", f"יחידה {i}", [b"a%d" % i])

    async def go():
        await asyncio.gather(*spawned)
    run(go())
    # רק הראשון ניסה לתמלל; השאר חזרו לתור מיד, בלי לחכות ובלי להיכשל
    assert len(transcribed) == 1
    states = {r["state"] for r in tutor._rows("SELECT state FROM tutor_rg_items")}
    assert states == {"new"} and tutor_rg.queued() == 0
    assert not tutor._rows("SELECT * FROM tutor_units")
    until = tutor_rg.pause_until()
    assert until and (until - tutor._now()).total_seconds() > 20 * 3600
    assert len(told) == 1 and "הקליטה הושהתה" in told[0] and f"{until:%H:%M}" in told[0]
    assert "⏸ מושהית" in tutor_rg.status_text() if tutor_rg.MODE == "local" else True
    import pathlib, tempfile
    assert not list((pathlib.Path(tempfile.gettempdir()) / "nikol-ingest").glob("*.bin"))
    # כשהמכסה חוזרת, הקליטה ממשיכה
    tutor_rg.kv_set("rg_quota_until", (tutor._now() - tutor_rg.timedelta(minutes=1)).isoformat())
    assert tutor_rg.pause_until() is None


def test_partial_transcript_is_retried_not_saved(monkeypatch):
    from app import vision
    monkeypatch.setattr(vision, "quota_until", 0.0)

    async def partial(audio):
        return "תחילת השיעור על עקומת התמורה. " * 20 + "\n[מקטע 2 לא תומלל]"
    monkeypatch.setattr(tutor, "transcribe_audio", partial)
    url = "https://www.regevgutman.co.il/courses/economics-isa/lessons/l/topic/t/"
    tutor_rg.mark_processing("economics", "video", url, "l", "יחידה")
    run(tutor_rg._ingest_job("economics", "video", url, "l", "יחידה", [b"a"]))
    row = tutor._one("SELECT * FROM tutor_rg_items WHERE url = ?", (url,))
    assert row["state"] == "new" and row["attempts"] == 1 and "חלקי" in row["note"]
    assert not tutor._rows("SELECT * FROM tutor_units")              # בלי יחידה עם חור
    assert tutor_rg.pause_until() is None


# ---------------------------------------------------------------- קליטה קלה ושאלות אחר כך

def test_ingest_only_transcribes_and_questions_come_later(monkeypatch):
    from app import tutor_sessions, vision
    monkeypatch.setattr(vision, "quota_until", 0.0)
    monkeypatch.setattr(tutor_rg, "FILL_GAP", 0)
    generated = []

    async def transcript(audio):
        return "הסבר על פחת בקו ישר ועל ערך גרט. " * 20

    async def fake_generate(exam, unit, n=0, extra=""):
        generated.append(unit["id"])
        tutor._exec("INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, "
                    "created_at) VALUES (?, ?, 'נ', 'open', 'generated', 'שאלה ארוכה מספיק', 'x')",
                    (unit["exam"], unit["id"]))
        return 1
    monkeypatch.setattr(tutor, "transcribe_audio", transcript)
    monkeypatch.setattr(tutor, "generate_questions", fake_generate)
    base = "https://www.regevgutman.co.il/courses/full-accounting-isa-2/lessons/l/topic/"
    for i in range(4):
        tutor_rg.mark_processing("accounting", "video", f"{base}t{i}/", "l", f"יחידה {i}")
        monkeypatch.setattr(tutor, "transcribe_audio",
                            lambda audio, i=i: _text(f"יחידה {i} על פחת. "))
        run(tutor_rg._ingest_job("accounting", "video", f"{base}t{i}/", "l", f"יחידה {i}", [b"a"]))
    units = tutor._rows("SELECT * FROM tutor_units ORDER BY id")
    assert len(units) == 4 and generated == []                       # הקליטה רק תמללה
    assert [u["id"] for u in tutor_rg.units_without_questions()] == [u["id"] for u in units]
    assert "יחידות שעוד אין להן שאלות תרגול: 4" in tutor_rg.status_text() \
        if tutor_rg.MODE == "local" else True

    # היחידה של המפגש הקרוב מקבלת שאלות ראשונה
    tutor_sessions.init_tables()
    tutor._exec("INSERT INTO tutor_plan_sessions (exam, day, units, minutes, title) "
                "VALUES ('accounting', '2026-12-08', ?, 60, 'x')",
                (json.dumps([units[2]["id"]]),))
    monkeypatch.setattr(tutor_rg, "FILL_PER_RUN", 2)
    monkeypatch.setattr(tutor_rg, "FILL_PER_DAY", 3)
    assert "ל-2 יחידות (2/3 היום)" in run(tutor_rg.fill_questions())
    assert generated == [units[2]["id"], units[0]["id"]]
    assert "ל-1 יחידות (3/3 היום)" in run(tutor_rg.fill_questions())  # התקרה היומית
    assert "ל-0 יחידות" in run(tutor_rg.fill_questions()) and len(generated) == 3
    # בזמן השהיה לא נכתבות שאלות
    tutor_rg.kv_set("rg_fill_count", "0")
    tutor_rg._pause(3600)
    assert run(tutor_rg.fill_questions()) == "מושהה" and len(generated) == 3


async def _text(prefix):
    return prefix * 30


def test_fill_stops_when_the_model_is_unavailable_and_retries_later(monkeypatch):
    from app import vision
    monkeypatch.setattr(vision, "quota_until", 0.0)
    monkeypatch.setattr(tutor_rg, "FILL_GAP", 0)
    tutor.save_unit("accounting", "יחידה 1", "transcript", "פחת בקו ישר. " * 30)

    async def nothing(exam, unit, n=0, extra=""):
        return 0

    async def dead(prompt, max_tokens=4000):
        return None
    monkeypatch.setattr(tutor, "generate_questions", nothing)
    monkeypatch.setattr(tutor, "_llm", dead)
    assert "ל-0 יחידות" in run(tutor_rg.fill_questions())
    assert len(tutor_rg.units_without_questions()) == 1              # לא סומנה: ננסה שוב

    async def alive(prompt, max_tokens=4000):
        return "כן"
    monkeypatch.setattr(tutor, "_llm", alive)
    assert "ל-1 יחידות" in run(tutor_rg.fill_questions())
    assert tutor_rg.units_without_questions() == []                  # אין מה לשאול: לא חוזרים


def test_quota_is_reserved_for_the_lesson_on_study_days(monkeypatch):
    from datetime import datetime
    from app import tutor_sessions
    tutor_sessions.init_tables()
    monkeypatch.setattr(tutor_rg, "reserve_until", tutor_rg.REAL_RESERVE)
    clock = {}
    monkeypatch.setattr(tutor, "_now", lambda: clock["now"])
    tutor_rg.kv_set("plan_days", "6,1,2,3")
    tutor_rg.kv_set("plan_start", "16:00")
    tutor_rg.kv_set("plan_end", "20:00")

    def at(day, hour, minute=0):
        clock["now"] = datetime(2026, 12, day, hour, minute, tzinfo=tutor.TZ)
        return tutor_rg.pause_until()
    assert at(7, 12) is None                                         # יום שני: לא יום לימוד
    monkeypatch.setattr(tutor_rg, "RESERVE_FOR_LESSON", False)        # חבילה בתשלום
    assert at(8, 12) is None
    monkeypatch.setattr(tutor_rg, "RESERVE_FOR_LESSON", True)
    assert at(8, 9, 30) is None                                      # שלישי, לפני חידוש המכסה
    until = at(8, 10, 5)
    assert until and f"{until:%H:%M}" == "20:05"
    assert tutor_rg.pause_reason() == "המכסה נשמרת לשיעור של היום"
    assert at(8, 19, 59) and at(8, 20, 0) is None                    # אחרי המפגש: ממשיכים
    # מכסה שנגמרה גוברת כשהיא ארוכה יותר
    clock["now"] = datetime(2026, 12, 8, 12, 0, tzinfo=tutor.TZ)
    tutor_rg._pause(22 * 3600)
    assert f"{tutor_rg.pause_until():%d %H}" == "09 10"
    assert tutor_rg.pause_reason() == "המכסה היומית של שירות התמלול נגמרה"


def test_missing_groq_key_is_reported_and_pause_can_be_cleared(monkeypatch):
    from app import vision
    monkeypatch.setattr(tutor_rg, "MODE", "local")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert "המפתח שלו חסר בשרת" in tutor_rg.status_text()
    monkeypatch.setenv("GROQ_API_KEY", "gsk_x")
    assert "Groq" not in tutor_rg.status_text()
    # שרת שמוגדר בכוונה על Gemini בלבד: אין על מה להזהיר
    monkeypatch.delenv("GROQ_API_KEY")
    monkeypatch.setenv("LLM_MODEL", "gemini/gemini-3.5-flash")
    assert "Groq" not in tutor_rg.status_text()

    monkeypatch.setattr(vision, "quota_until", 0.0)
    vision._note_quota(QUOTA_BODY)
    tutor_rg._pause(vision.quota_blocked())
    assert tutor_rg.pause_until() and "⏸ מושהית" in tutor_rg.status_text()
    out = run(tutor.quick(1, "שחררי את ההשהיה"))
    assert out.startswith("שחררתי את ההשהיה") and "⏸" not in out
    assert tutor_rg.pause_until() is None and vision.quota_blocked() == 0
