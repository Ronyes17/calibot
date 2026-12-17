"""שיעור חי: חדרים, תורות, לוח, קול ונקודות הקצה. בלי רשת."""
import asyncio
import json
import os
from datetime import timedelta

import pytest

os.environ.setdefault("TELEGRAM_API_TOKEN", "test-token")
os.environ.setdefault("GROQ_API_KEY", "x")

from fastapi import FastAPI                                          # noqa: E402
from fastapi.testclient import TestClient                            # noqa: E402

from app import db, tts, tutor, tutor_live, tutor_rg, tutor_teach    # noqa: E402
from app.api import routes                                           # noqa: E402

CHART = json.dumps({"type": "chart", "title": "עקומת ביקוש", "curves": [
    {"label": "D", "name": "ביקוש", "points": [[0, 10], [10, 0]]}]}, ensure_ascii=False)


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db(); tutor.init_tables(); tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    monkeypatch.setenv("PUBLIC_URL", "https://nikol.example")
    monkeypatch.setattr(routes, "_slow_down", lambda: asyncio.sleep(0))
    tutor_live._visuals.clear(); tutor_live._audio.clear()
    sent = []

    async def fake_tg(method, payload):
        sent.append(payload)
        return {"ok": True, "result": {"message_id": len(sent)}}
    monkeypatch.setattr(tutor, "_tg", fake_tg)
    from app import features

    async def fake_long(chat_id, text):
        sent.append({"text": text})
    monkeypatch.setattr(features, "send_long", fake_long)
    tutor.save_unit("economics", "יחידה 2 – ביקוש והיצע", "transcript",
                    "עקומת הביקוש יורדת משמאל לימין. עקומת ההיצע עולה. " * 10)
    app = FastAPI()
    app.include_router(routes.router)
    return {"sent": sent, "client": TestClient(app)}


def run(c):
    return asyncio.run(c)


def script(monkeypatch, replies):
    prompts, queue = [], list(replies)

    async def fake(prompt, max_tokens=4000):
        prompts.append(prompt)
        return queue.pop(0) if queue else None
    monkeypatch.setattr(tutor, "_llm", fake)
    return prompts


def open_room(fresh, text="שיעור חי על ביקוש והיצע"):
    assert run(tutor.quick(1, text)) == ""
    link = fresh["sent"][-1]["reply_markup"]["inline_keyboard"][0][0]["url"]
    return link.split("t=")[1]


# ---------------------------------------------------------------- פתיחה

def test_command_sends_a_personal_link(fresh):
    token = open_room(fresh)
    msg = fresh["sent"][-1]
    assert "הכיתה מוכנה: «ביקוש והיצע»" in msg["text"]
    assert msg["reply_markup"]["inline_keyboard"][0][0]["url"] == \
        f"https://nikol.example/lesson?t={token}"
    assert len(token) >= 40 and tutor_live.room(token)["topic"] == "ביקוש והיצע"
    assert "עקומת הביקוש יורדת" in tutor_live.room(token)["context"]
    assert open_room(fresh) != token                                  # קישור חדש בכל פעם
    assert "לא מצאתי" in run(tutor.quick(1, "שיעור חי על פיזיקה קוונטית"))


def test_no_link_without_a_secure_public_address(fresh, monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "http://82.0.0.1:8060")
    assert "כתובת ציבורית מאובטחת" in run(tutor.quick(1, "שיעור חי על ביקוש והיצע"))
    monkeypatch.delenv("PUBLIC_URL")
    assert "כתובת ציבורית מאובטחת" in run(tutor.quick(1, "כיתה חיה"))


def test_live_continues_an_open_lesson_and_session_step(fresh, monkeypatch):
    script(monkeypatch, ["צעד ראשון. שאלה?"])
    run(tutor_teach.start_lesson(1, "ביקוש והיצע", None))
    token = open_room(fresh, "בואי נעבור לשיעור חי")
    assert tutor_live.room(token)["topic"] == "ביקוש והיצע"
    unit = tutor._one("SELECT * FROM tutor_units")
    assert run(tutor_live.open_room(1, unit=unit)) == ""
    assert "יחידה 2 – ביקוש והיצע" in fresh["sent"][-1]["text"]


# ---------------------------------------------------------------- שיחה

def test_turns_keep_the_dialogue_draw_the_board_and_finish(fresh, monkeypatch):
    token = open_room(fresh)
    prompts = script(monkeypatch, [
        f"שלום רון. תסתכל על הלוח: הקו יורד. מה קורה לכמות כשהמחיר עולה?\n[המחשה] {CHART}",
        "נכון מאוד. ועכשיו, מה מזיז את כל העקומה?",
        "מצוין. לסיכום: מחיר משנה כמות. הכנסה מזיזה עקומה. זהו.\n[סוף]"])
    first = run(tutor_live.turn(token, ""))
    assert first["text"].startswith("שלום רון") and "[המחשה]" not in first["text"]
    assert first["parts"] == tutor_live.sentences(first["text"]) and not first["done"]
    assert first["visual"]["caption"].startswith("עקומת ביקוש") and "D — ביקוש" in first["visual"]["caption"]
    assert tutor_live._visuals[first["visual"]["id"]][:4] == b"\x89PNG"
    assert "יוקרא בקול" in prompts[0] and "עקומת הביקוש יורדת" in prompts[0]

    second = run(tutor_live.turn(token, "  היא   יורדת  "))
    assert second["visual"] is None
    assert "רון: היא יורדת" in prompts[1] and "ניקול: שלום רון" in prompts[1]
    # טעינה מחדש של הדף באמצע: חוזרים לתור האחרון בלי קריאה למודל
    again = run(tutor_live.turn(token, ""))
    assert again["resumed"] and again["text"] == second["text"] and len(prompts) == 2
    assert again["visual"] == first["visual"]                         # הלוח חוזר כמו שהיה

    last = run(tutor_live.turn(token, "ההכנסה"))
    assert last["done"] and "[סוף]" not in last["text"]
    assert run(tutor_live.turn(token, "עוד משהו")) == {"error": "done"}


def test_errors_busy_limit_expired(fresh, monkeypatch):
    token = open_room(fresh)
    script(monkeypatch, [None])
    assert run(tutor_live.turn(token, "")) == {"error": "busy"}
    assert tutor_live.room(token)["turns"] == 0                       # תור שנכשל לא נספר
    tutor._exec("UPDATE tutor_live SET turns = ?", (tutor_live.MAX_TURNS,))
    assert run(tutor_live.turn(token, "שלום")) == {"error": "limit"}
    for bad in ("", "nope", "a" * 200, "../../etc", "x y"):
        assert tutor_live.room(bad) is None
        assert run(tutor_live.turn(bad, "שלום")) == {"error": "expired"}
    tutor._exec("UPDATE tutor_live SET expires_at = ?",
                ((tutor._now() - timedelta(minutes=1)).isoformat(),))
    assert tutor_live.room(token) is None


def test_sentences_are_short_chunks():
    text = "משפט ראשון קצר. " + "זה משפט ארוך יותר שמסביר את הרעיון בפירוט רב. " * 6 + "סוף?"
    parts = tutor_live.sentences(text)
    assert len(parts) >= 2 and all(len(p) <= 260 for p in parts)
    assert " ".join(parts) == " ".join(text.split())
    assert tutor_live.sentences("") == []


def test_speech_uses_the_natural_voice_then_falls_back_and_caches(monkeypatch):
    calls = []

    async def gemini(text, style=None, timeout=30.0):
        calls.append(("g", text, style))
        return b"pcm" if "נכשל" not in text else None

    async def edge(text):
        calls.append(("e", text))
        return b"pcm2"

    async def ffmpeg(args, data=None):
        return b"mp3:" + data
    monkeypatch.setattr(tts, "GEMINI_TTS_MODEL", "some-tts")
    monkeypatch.setattr(tts, "gemini_pcm", gemini)
    monkeypatch.setattr(tutor_teach, "_edge_pcm", edge)
    monkeypatch.setattr(tutor_teach, "_ffmpeg", ffmpeg)
    assert run(tutor_live.speak("שלום רון")) == b"mp3:pcm"
    assert calls == [("g", "שלום רון", "")]                           # בלי הנחיית סגנון בטקסט
    assert run(tutor_live.speak("שלום רון")) == b"mp3:pcm" and len(calls) == 1   # מהמטמון
    assert run(tutor_live.speak("זה נכשל")) == b"mp3:pcm2"
    assert run(tutor_live.speak("   ")) is None
    assert len(run(tutor_live.speak("א" * 2000))) <= len(b"mp3:") + 4


# ---------------------------------------------------------------- נקודות הקצה

def test_endpoints_need_the_room_link(fresh, monkeypatch):
    client = fresh["client"]
    token = open_room(fresh)
    script(monkeypatch, [f"שלום. שאלה?\n[המחשה] {CHART}"])

    async def fake_speak(text):
        return b"ID3audio"

    async def fake_listen(raw):
        return "תמלול"
    monkeypatch.setattr(tutor_live, "speak", fake_speak)
    monkeypatch.setattr(tutor_live, "listen", fake_listen)

    assert client.get("/lesson").status_code == 404
    assert client.get("/lesson", params={"t": "wrong"}).status_code == 404
    assert client.post("/lesson/turn", json={"t": "wrong", "text": "x"}).status_code == 404
    assert client.post("/lesson/audio", json={"t": "wrong", "text": "x"}).status_code == 404
    assert client.post("/lesson/stt", data={"t": "wrong"},
                       files={"audio": ("s", b"x" * 10)}).status_code == 404

    page = client.get("/lesson", params={"t": token})
    assert page.status_code == 200 and "שיעור חי עם ניקול" in page.text
    assert 'const TOPIC = "ביקוש והיצע";' in page.text
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "no-referrer"

    reply = client.post("/lesson/turn", json={"t": token, "text": ""}).json()
    vid = reply["visual"]["id"]
    assert client.get(f"/lesson/visual/{vid}", params={"t": token}).content[:4] == b"\x89PNG"
    assert client.get(f"/lesson/visual/{vid}").status_code == 404
    assert client.get("/lesson/visual/nope", params={"t": token}).status_code == 404
    audio = client.post("/lesson/audio", json={"t": token, "text": "שלום"})
    assert audio.status_code == 200 and audio.headers["content-type"] == "audio/mpeg"
    assert client.post("/lesson/stt", data={"t": token},
                       files={"audio": ("s", b"x" * 100)}).json() == {"text": "תמלול"}
    monkeypatch.setattr(tutor_live, "MAX_AUDIO_BYTES", 50)
    assert client.post("/lesson/stt", data={"t": token},
                       files={"audio": ("s", b"x" * 100)}).status_code == 413


def test_topic_cannot_break_out_of_the_page_script(fresh):
    link = tutor_live.create_room(1, '</script><script>alert(1)</script>"', "חומר", "economics")
    html = tutor_live.page(link.split("t=")[1])
    assert "</script><script>alert(1)" not in html and "<\\/script>" in html


# ---------------------------------------------------------------- אזור הלמידה

def day_setup(monkeypatch):
    """שני קורסים, יום מחולק לשניים; לכל יחידה שאלה אמריקאית אחת."""
    from app import tutor_sessions as ts
    monkeypatch.setattr(ts, "_calendar", lambda: None)
    tutor._exec("DELETE FROM tutor_units")
    for exam in ("economics", "accounting"):
        for i in range(2):
            uid, _ = tutor.save_unit(exam, f"{exam} יחידה {i + 1}", "transcript", f"תוכן {exam} {i} " * 60)
            tutor._exec(
                "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
                "correct, explanation, verified, created_at) VALUES (?, ?, 'נ', 'mcq', "
                "'generated', ?, ?, 1, 'כי כך', 'calc', 'x')",
                (exam, uid, f"שאלה על {exam} {i}", json.dumps(["א1", "ב2", "ג3", "ד4"])))
    assert ts.set_schedule("ימי לימוד ראשון 16:00-20:00, שני קורסים בכל יום").startswith("עודכן")
    due_review("economics"); due_review("accounting")
    return ts


def due_review(exam="economics"):
    """שאלה ישנה שהגיע זמן החזרה שלה: בלעדיה המפגש מדלג על החימום."""
    tutor._exec(
        "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
        "correct, explanation, verified, created_at) VALUES (?, NULL, 'נ', 'mcq', "
        "'generated', 'שאלת חזרה ישנה', ?, 0, 'ה', 'calc', 'x')",
        (exam, json.dumps(["1", "2", "3", "4"])))
    qid = tutor._one("SELECT MAX(id) AS i FROM tutor_questions")["i"]
    tutor.record_attempt(qid, 5)
    tutor._exec("UPDATE tutor_reviews SET due = '2000-01-01' WHERE question_id = ?", (qid,))
    return qid


def day_token(fresh):
    link = fresh["sent"][-1]["reply_markup"]["inline_keyboard"][0][0]["url"]
    return link.split("t=")[1]


def test_study_day_command_sends_a_link_to_the_learning_area(fresh, monkeypatch):
    day_setup(monkeypatch)
    for text in ("יום לימודים", "התחילי יום לימודים", "מתחילים יום לימודים", "אזור הלמידה"):
        assert run(tutor.quick(1, text)) == ""
    msg = fresh["sent"][-1]
    assert "אזור הלמידה מוכן" in msg["text"]
    assert "economics" in msg["text"] or "כלכלה" in msg["text"]
    assert msg["text"].count("•") == 2                               # כלכלה וחשבונאות
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_live")["n"] == 1   # הקישור הקודם בוטל
    page = fresh["client"].get("/lesson", params={"t": day_token(fresh)})
    assert page.status_code == 200 and "const DAY = true" in page.text
    assert run(tutor.quick(1, "שיעור חי על ביקוש")) is not None      # שיעור חי רגיל עדיין קיים
    assert run(tutor.quick(1, "מה זה יום לימודים ארוך")) != ""       # לא פקודה


def test_learning_area_walks_through_both_courses(fresh, monkeypatch):
    ts = day_setup(monkeypatch)
    script(monkeypatch, ["הסבר ראשון. מה דעתך?", "מצוין, סיכמנו. [סוף]"] + ["הסבר. [סוף]"] * 6)
    run(tutor_live.open_day(1))
    t, c = day_token(fresh), fresh["client"]

    def op(name, **extra):
        return c.post("/lesson/day", json={"t": t, "op": name, **extra}).json()

    j = op("state")
    assert j["between"] and j["minutes"] == 0 and ts.active_session() is None
    j = op("next")                                                   # "מתחילים": המפגש הראשון נפתח
    session = ts.active_session()
    assert session["exam"] == "economics" and j["kind"] == "review" and j["step"] == 0
    assert op("quiz")["q"]["stem"] == "שאלת חזרה ישנה"                # החימום: חזרה שהגיע זמנה
    assert c.post("/lesson/turn", json={"t": t, "text": ""}).json()["error"] == "step"
    j = op("next")
    assert j["kind"] == "teach" and "יחידה 1" in j["label"]
    first = c.post("/lesson/turn", json={"t": t, "text": ""}).json()
    assert first["text"].startswith("הסבר ראשון") and not first["done"]
    assert c.post("/lesson/turn", json={"t": t, "text": "הבנתי"}).json()["done"]
    j = op("next")
    assert j["kind"] == "practice"
    q = op("quiz")
    assert q["q"]["options"] == ["א1", "ב2", "ג3", "ד4"] and q["n"] == 1
    assert op("answer", id=q["q"]["id"] + 99, choice=1)["error"] == "stale"
    assert op("answer", id=q["q"]["id"], choice=9)["error"] == "choice"
    got = op("answer", id=q["q"]["id"], choice=1)
    assert got["right"] and got["correct"] == 1 and got["feedback"] == "כי כך"
    assert op("answer", id=q["q"]["id"], choice=1)["error"] == "stale"   # לא נרשם פעמיים
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_attempts")["n"] == 3   # ועוד שתי חזרות ישנות
    last = op("quiz"); assert last.get("none"), last
    # מעבר שלב מאפס את השיחה: היחידה הבאה מתחילה מהתחלה
    j = op("next")
    assert j["kind"] == "teach" and "יחידה 2" in j["label"]
    assert not c.post("/lesson/turn", json={"t": t, "text": ""}).json().get("resumed")
    while j.get("kind"):                                             # עד סוף המפגש
        j = op("next")
    assert j["between"] and j["minutes"] == 15 and "accounting" in j["next"] or "חשבונאות" in j["next"]
    assert "המפגש הושלם" in j["summary"] and ts.active_session() is None
    done = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'done'")
    assert [d["exam"] for d in done] == ["economics"]
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_plan_done")["n"] == 2
    j = op("next")                                                   # אחרי ההפסקה: חשבונאות
    assert ts.active_session()["exam"] == "accounting" and j["kind"] == "review"
    while j.get("kind"):
        j = op("next")
    assert j["finished"] and op("next")["finished"]


def test_learning_area_stop_and_continue_in_telegram(fresh, monkeypatch):
    ts = day_setup(monkeypatch)
    script(monkeypatch, ["הסבר. מה דעתך?"] * 4)
    run(tutor_live.open_day(1))
    t, c = day_token(fresh), fresh["client"]
    c.post("/lesson/day", json={"t": t, "op": "next"})
    c.post("/lesson/day", json={"t": t, "op": "next"})               # שלב ההסבר
    c.post("/lesson/turn", json={"t": t, "text": ""})
    # ממשיכים בטלגרם: 'הלאה' שם מקדם גם את הדף, והשיחה הישנה לא נגררת
    session = ts.active_session()
    run(tutor.handle_callback({"id": "c", "data": f"tp:n:{session['id']}:1",
                               "message": {"chat": {"id": 1}, "message_id": 1}}))
    j = c.post("/lesson/day", json={"t": t, "op": "state"}).json()
    assert j["kind"] == "practice" and j["step"] == 2
    j = c.post("/lesson/day", json={"t": t, "op": "stop"}).json()
    assert j["finished"] and "עצרנו כאן" in j["summary"]
    assert tutor._rows("SELECT state FROM tutor_plan_sessions WHERE state = 'partial'")
    # קישור של שיעור רגיל לא מקבל את פעולות היום
    link = tutor_live.create_room(1, "נושא", "חומר", "economics")
    bad = c.post("/lesson/day", json={"t": link.split("t=")[1], "op": "next"}).json()
    assert bad["error"] == "expired"
    assert c.post("/lesson/day", json={"t": "nope", "op": "state"}).status_code == 404


def test_live_lesson_teaches_before_it_asks_and_speech_parts_are_long(fresh, monkeypatch):
    prompts = script(monkeypatch, ["נלמד היום על ביקוש. " + "זה משפט הסבר מלא על הרעיון. " * 30])
    link = tutor_live.create_room(1, "ביקוש", "חומר", "economics")
    got = run(tutor_live.turn(link.split("t=")[1], ""))
    assert "ללמד אותו, לא לבחון" in prompts[0] and "אל תפתחי בשאלה" in prompts[0]
    parts = got["parts"]
    assert len(parts[0]) <= tutor_live.FIRST_PART                    # הקול מתחיל מהר
    assert all(250 < len(p) <= tutor_live.PART for p in parts[1:-1])   # מעט תפרים
    assert all(len(p) <= tutor_live.MAX_SPEAK for p in parts)


def test_reload_shows_the_whole_lesson_and_restart_begins_again(fresh, monkeypatch):
    prompts = script(monkeypatch, ["פתיחה והסבר ראשון. מה דעתך?", "הסבר שני וסיכום. [סוף]",
                                   "מתחילים שוב מההתחלה. מה דעתך?"])
    token = tutor_live.create_room(1, "ביקוש", "חומר", "economics").split("t=")[1]
    c = fresh["client"]
    c.post("/lesson/turn", json={"t": token, "text": ""})
    assert c.post("/lesson/turn", json={"t": token, "text": "הבנתי"}).json()["done"]
    back = c.post("/lesson/turn", json={"t": token, "text": ""}).json()   # הדף נטען מחדש
    assert back["resumed"] and back["done"] and len(prompts) == 2
    assert [h["r"] for h in back["history"]] == ["t", "s", "t"]
    assert back["history"][0]["x"].startswith("פתיחה") and back["history"][0]["parts"]
    again = c.post("/lesson/turn", json={"t": token, "text": "", "restart": True}).json()
    assert again["text"].startswith("מתחילים שוב") and not again["done"]
    assert "הבנתי" not in prompts[2]                                 # השיחה הקודמת לא נגררת
    assert "לשמוע שוב" in tutor_live.PAGE and "להסביר שוב מההתחלה" in tutor_live.PAGE


def test_reload_keeps_the_open_question_and_reset_undoes_the_day(fresh, monkeypatch):
    ts = day_setup(monkeypatch)
    script(monkeypatch, ["הסבר. [סוף]"] * 4)
    before = tutor._one("SELECT COUNT(*) AS n FROM tutor_attempts")["n"]
    run(tutor_live.open_day(1))
    t, c = day_token(fresh), fresh["client"]

    def op(name, **extra):
        return c.post("/lesson/day", json={"t": t, "op": name, **extra}).json()

    op("next"); op("next"); op("next")                               # חימום, הסבר, תרגול
    q = op("quiz")["q"]
    assert op("quiz")["q"]["id"] == q["id"]                          # רענון הדף: אותה שאלה, לא "נגמרו"
    op("answer", id=q["id"], choice=0)
    j = op("next")
    while j.get("kind"):
        j = op("next")                                               # המפגש נסגר, יחידות סומנו
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_plan_done")["n"] == 2
    j = op("reset")
    assert j["between"] and j["minutes"] == 0 and ts.active_session() is None
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_attempts")["n"] == before
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_plan_done")["n"] == 0
    assert not tutor._one("SELECT 1 AS x FROM tutor_reviews WHERE question_id = ?", (q["id"],))
    assert not tutor._rows("SELECT 1 AS x FROM tutor_plan_sessions WHERE state != 'planned'")
    assert ts.next_planned()["exam"] == "economics"


def test_first_speech_part_is_not_a_tiny_fragment():
    parts = tutor_live.sentences("נכון מאוד. " + "זה משפט הסבר מלא על הרעיון הזה. " * 20)
    assert len(parts[0]) >= tutor_live.MIN_FIRST


def test_long_lesson_keeps_all_the_material_and_the_whole_dialogue(fresh, monkeypatch):
    # תמלול ארוך: סוף החומר מגיע למודל, וכל השיחה נשארת מולו גם אחרי תורות רבים
    content = "פתיחה. " + "משפט מהשיעור. " * 2500 + "הסוד שבסוף החומר."
    prompts = script(monkeypatch, [f"הסבר מספר {i}. מה דעתך?" for i in range(9)])
    token = tutor_live.create_room(1, "ביקוש", content, "economics").split("t=")[1]
    run(tutor_live.turn(token, ""))
    for i in range(8):
        run(tutor_live.turn(token, f"תשובה {i}"))
    assert "הסוד שבסוף החומר" in prompts[0]
    assert "הסבר מספר 0" in prompts[-1] and "תשובה 0" in prompts[-1]   # לא רק חמשת התורות האחרונים


def test_a_lesson_on_long_material_cannot_end_in_its_first_turns(fresh, monkeypatch):
    script(monkeypatch, ["הסבר קצר וסיימנו. [סוף]", "עוד הסבר. [סוף]", "סיכום אמיתי. [סוף]"])
    token = tutor_live.create_room(1, "ביקוש", "חומר ארוך " * 1000, "economics").split("t=")[1]
    first = run(tutor_live.turn(token, ""))
    assert not first["done"] and "[סוף]" not in first["text"]
    assert not run(tutor_live.turn(token, "הבנתי"))["done"]
    assert run(tutor_live.turn(token, "הבנתי"))["done"]
    # חומר קצר: שיעור קצר יכול להסתיים מיד
    script(monkeypatch, ["הסבר קצר. [סוף]"])
    short = tutor_live.create_room(1, "ביקוש", "חומר קצר", "economics").split("t=")[1]
    assert run(tutor_live.turn(short, ""))["done"]


def test_question_text_loses_emphasis_marks_but_keeps_math():
    assert tutor_live._plain("נע *על* גבי העקומה") == "נע על גבי העקומה"
    assert tutor_live._plain("**חשוב**: מה קורה?") == "חשוב: מה קורה?"
    assert tutor_live._plain("כמה זה 2*3*4?") == "כמה זה 2*3*4?"
    assert tutor_live._plain("מחיר * כמות") == "מחיר * כמות"


def test_speech_part_ends_with_a_short_pause_and_is_not_clipped(monkeypatch):
    import math, struct, subprocess
    from app import tts, tutor_teach
    if not tts._FFMPEG:
        pytest.skip("אין ffmpeg")
    rate = tutor_teach.SAMPLE_RATE
    loud = struct.pack(f"<{rate}h", *[int(32767 * math.sin(i / 20)) for i in range(rate)])  # שנייה, מלוא העוצמה

    async def fake_pcm(text, style="", timeout=60.0):
        return loud
    monkeypatch.setattr(tts, "GEMINI_TTS_MODEL", "x")
    monkeypatch.setattr(tts, "gemini_pcm", fake_pcm)
    tutor_live._audio.clear()
    mp3 = run(tutor_live.speak("משפט לבדיקה."))
    raw = subprocess.run([tts._FFMPEG, "-loglevel", "error", "-i", "pipe:0", "-f", "s16le",
                          "-ac", "1", "-ar", str(rate), "pipe:1"], input=mp3,
                         capture_output=True).stdout
    samples = struct.unpack(f"<{len(raw) // 2}h", raw)
    assert 1.2 <= len(samples) / rate <= 1.5                         # שנייה ועוד השקט שבסוף
    assert max(abs(v) for v in samples[:rate]) < 30000               # מתחת לעוצמה המרבית
    assert max(abs(v) for v in samples[-int(rate * 0.15):]) < 600    # הסוף שקט


def test_learning_area_can_start_with_another_course(fresh, monkeypatch):
    ts = day_setup(monkeypatch)
    run(tutor_live.open_day(1))
    t, c = day_token(fresh), fresh["client"]
    j = c.post("/lesson/day", json={"t": t, "op": "state"}).json()
    assert [o["exam"] for o in j["others"]] == ["accounting"]        # כלכלה בתור, ואפשר גם חשבונאות
    j = c.post("/lesson/day", json={"t": t, "op": "next", "exam": "accounting"}).json()
    assert ts.active_session()["exam"] == "accounting" and j["kind"]
    while j.get("kind"):
        j = c.post("/lesson/day", json={"t": t, "op": "next"}).json()
    assert j["between"] and "economics" in j["next"] or "כלכלה" in j["next"]   # אחריה: הקורס שלא נלמד
    # קורס שאין לו מפגש מתוכנן: נשארים עם הבא בתור
    run(tutor_live.open_day(1))
    t = day_token(fresh)
    c.post("/lesson/day", json={"t": t, "op": "next", "exam": "no-such"})
    assert ts.active_session()["exam"] == "economics"


def test_lesson_length_follows_the_material(fresh, monkeypatch):
    prompts = script(monkeypatch, ["הסבר. מה דעתך?"] * 2)
    short = tutor_live.create_room(1, "נושא", "חומר קצר " * 250, "economics").split("t=")[1]
    long = tutor_live.create_room(1, "נושא", "חומר ארוך " * 2000, "economics").split("t=")[1]
    run(tutor_live.turn(short, ""))
    run(tutor_live.turn(long, ""))
    assert "לכ-3 תורות" in prompts[0] and "לכ-10 תורות" in prompts[1]
    assert "הציגי את השאלה עצמה" in prompts[0]                       # יחידה שהיא פתרון של שאלה


def test_a_reply_is_spoken_in_few_long_parts_split_between_paragraphs():
    line = "זה משפט הסבר מלא על הרעיון הזה ועל ההיגיון שלו. "
    reply = "היום נלמד על ביקוש והיצע בשוק.\n\n" + line * 18 + "\n\nהאם זה ברור לך עד כאן?"
    parts = tutor_live.sentences(reply)
    assert len(parts) == 3                                           # פתיחה, קטע בינוני, והשאר: לא שישה
    assert tutor_live.MIN_FIRST <= len(parts[0]) <= tutor_live.FIRST_PART
    assert len(parts[1]) <= tutor_live.SECOND_PART
    assert parts[-1].endswith("האם זה ברור לך עד כאן?")               # השאלה נשארת עם הפסקה שלפניה
    assert all(p.endswith((".", "?")) for p in parts)                # תמיד בסוף משפט
    # פסקה שלא נכנסת בשלמותה פותחת קטע חדש
    two = tutor_live.sentences("פתיחה. " + line * 5 + "\n\n" + line * 12 + "\n\n" + line * 12)
    assert all(p.endswith(".") for p in two) and len(two) <= 4
    assert all(len(p) <= tutor_live.MAX_SPEAK for p in parts + two)


def test_speech_part_fades_in_and_out(monkeypatch):
    import struct, subprocess
    from app import tts, tutor_teach
    if not tts._FFMPEG:
        pytest.skip("אין ffmpeg")
    rate = tutor_teach.SAMPLE_RATE
    flat = struct.pack(f"<{rate}h", *([20000] * rate))               # שנייה שנחתכת בבת אחת בשני הקצוות

    async def fake_pcm(text, style="", timeout=60.0):
        return flat
    monkeypatch.setattr(tts, "GEMINI_TTS_MODEL", "x")
    monkeypatch.setattr(tts, "gemini_pcm", fake_pcm)
    tutor_live._audio.clear()
    mp3 = run(tutor_live.speak("משפט אחר לבדיקה."))
    raw = subprocess.run([tts._FFMPEG, "-loglevel", "error", "-i", "pipe:0", "-f", "s16le",
                          "-ac", "1", "-ar", str(rate), "pipe:1"], input=mp3,
                         capture_output=True).stdout
    v = struct.unpack(f"<{len(raw) // 2}h", raw)
    loud = [i for i, x in enumerate(v) if abs(x) > 8000]
    end = loud[-1]
    assert abs(v[end + int(rate * 0.1)]) < 800                       # אחרי היציאה: שקט, בלי נקישה
    assert max(abs(x) for x in v[end + int(rate * 0.12):]) < 800


STEPS = ('{"type": "chart", "title": "ביקוש", "x": {"label": "Q", "name": "כמות"}, '
         '"y": {"label": "P", "name": "מחיר"}, "curves": [{"label": "D", "name": "ביקוש", '
         '"points": [[0, 10], [10, 0]]}]%s}')
STEP1 = STEPS % ""
STEP2 = STEPS % ', "marks": [{"x": 5, "y": 5, "label": "A", "name": "נקודה"}]'
LINE = "זה משפט הסבר מלא על הרעיון הזה ועל ההיגיון שלו. "


def test_the_board_changes_during_the_turn(fresh, monkeypatch):
    reply = ("היום נלמד על עקומת הביקוש ועל מה שהיא מראה לנו.\n[המחשה] " + STEP1 + "\n"
             + LINE * 8 + "\n[המחשה] " + STEP2 + "\n" + LINE * 8 + "\n\nהאם זה ברור?")
    script(monkeypatch, [reply])
    token = tutor_live.create_room(1, "ביקוש", "חומר", "economics").split("t=")[1]
    got = run(tutor_live.turn(token, ""))
    assert "{" not in got["text"] and tutor_live.MARK not in got["text"]
    assert all(tutor_live.MARK not in p for p in got["parts"])
    first, second, third = got["visuals"]                            # השנייה נבנית בשני שלבים
    assert (first["part"], first["at"]) == (0, 0.0)                  # הלוח מתמלא מתחילת התור
    assert (second["part"], second["at"]) > (0, 0.0)                 # והשנייה עולה בהמשך ההסבר, לא בתחילתו
    assert (third["part"], third["at"]) > (second["part"], second["at"])
    assert len({first["id"], second["id"], third["id"]}) == 3 and got["visual"]["id"] == third["id"]
    second = third
    page = fresh["client"].get(f"/lesson/visual/{first['id']}", params={"t": token})
    assert page.status_code == 200 and page.content[:4] == b"\x89PNG"
    # רענון הדף מציג את המצב האחרון של הלוח
    assert run(tutor_live.turn(token, ""))["visual"]["id"] == second["id"]


def test_a_turn_without_a_visual_gets_one_and_broken_json_is_dropped(fresh, monkeypatch):
    prompts = script(monkeypatch, [LINE * 10 + "מה דעתך?", STEP1,
                                   "פתיחה קצרה. [המחשה] {\"type\": \"chart\", \"title\": " + LINE * 6 + "מה דעתך?"])
    token = tutor_live.create_room(1, "ביקוש", "חומר", "economics").split("t=")[1]
    got = run(tutor_live.turn(token, ""))
    assert len(prompts) == 2 and "המחשה חזותית אחת ללוח" in prompts[1]   # בקשה נפרדת ללוח
    assert [(v["part"], v["at"]) for v in got["visuals"]] == [(0, 0.0)]
    text, visuals = tutor_live.split_visuals("טקסט. [המחשה] " + STEP1 + " עוד. {\"rows\": 5} סוף.")
    assert len(visuals) == 1 and text.count(tutor_live.MARK) == 1 and "rows" not in text
    cut, none = tutor_live.split_visuals("טקסט. [המחשה] {\"type\": \"chart\", \"title\": \"קטוע")
    assert cut.strip() == "טקסט." and none == []


def test_page_has_the_teacher_character_and_it_can_be_turned_off():
    page = tutor_live.PAGE
    assert 'id="guide"' in page and 'class="beakLow"' in page        # הדמות, והפה שזז
    assert 'id="withGuide"' in page and "pointer-events:none" in page   # אפשר לכבות, ולא חוסמת לחיצות
    assert "guideTalk(true)" in page and "guideTalk(false)" in page  # הפה זז רק כשהקול מתנגן
    assert "prefers-reduced-motion" in page


def test_page_has_a_side_rail_with_the_lesson_plan_and_a_character_builder():
    page = tutor_live.PAGE
    assert 'id="rail"' in page and 'data-pane="plan"' in page and 'data-pane="look"' in page
    assert 'id="steps"' in page and 'id="stop"' in page              # הפירוט של מערך השיעור, כמו קודם
    assert 'id="menu"' not in page
    for option in ("אישה", "גבר", "ינשופה", "צבע עור", "שיער", "זקן", "משקפיים", "כובע", "בגדים"):
        assert option in page
    assert "cleanLook" in page                                       # מה שנשמר בדפדפן נבדק לפני שהוא מצויר


def test_transcription_errors_in_terms_are_fixed_on_the_way_in_and_out(fresh, monkeypatch):
    assert tutor.fix_terms("גבול אפשרויות התיצרוכת ואקומת התמורה") == "גבול אפשרויות התצרוכת ועקומת התמורה"
    assert tutor.fix_terms("עקומת העצה זזה, וביקוש ועצה נפגשים", "economics") == \
        "עקומת ההיצע זזה, וביקוש והיצע נפגשים"
    assert tutor.fix_terms("יש לי עצה בשבילך", "accounting") == "יש לי עצה בשבילך"   # רק בכלכלה
    assert tutor.fix_terms("מעצמה והמלצה", "economics") == "מעצמה והמלצה"           # רק מילה שלמה
    prompts = script(monkeypatch, ["עקומת העצה עולה, וגבול אפשרויות התיצרוכת נשאר. מה דעתך?"])
    token = tutor_live.create_room(1, "היצע", "בתמלול כתוב: עקומת העצה.", "economics").split("t=")[1]
    got = run(tutor_live.turn(token, ""))
    assert "עקומת ההיצע" in prompts[0] and "העצה" not in prompts[0].split("חומר הקורס:")[1]
    assert "ההיצע" in got["text"] and "התצרוכת" in got["text"] and "העצה" not in " ".join(got["parts"])


def test_old_text_style_questions_are_rewritten_once(fresh, monkeypatch):
    tutor._exec("DELETE FROM tutor_questions")
    for stem in ("לפי הטקסט, מהו הגורם לקיום מדע הכלכלה?", "מהי עלות אלטרנטיבית של ייצור יחידה?",
                 "מדוע הטקסט טוען שכסף אינו העיקר?"):
        tutor._exec(
            "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
            "correct, explanation, verified, created_at) VALUES ('economics', NULL, 'נ', 'mcq', "
            "'generated', ?, ?, 1, 'כי המשאבים מוגבלים.', 'calc', 'x')",
            (stem, json.dumps(["א", "ב", "ג", "ד"])))
    prompts = script(monkeypatch, [
        json.dumps({"stem": "מהו הגורם המרכזי לקיומו של מדע הכלכלה?", "explanation": "המחסור."}),
        json.dumps({"stem": "לפי הטקסט, שוב אותו דבר?", "explanation": "x"})])
    assert run(tutor.restyle_questions()).startswith("נוסחו מחדש 1")
    stems = [r["stem"] for r in tutor._rows("SELECT stem FROM tutor_questions ORDER BY id")]
    assert stems[0] == "מהו הגורם המרכזי לקיומו של מדע הכלכלה?"      # נוסח מחדש
    assert stems[1] == "מהי עלות אלטרנטיבית של ייצור יחידה?"          # היה בסדר, לא נגעו בו
    assert stems[2] == "מדוע הטקסט טוען שכסף אינו העיקר?"            # הניסוח החדש לא היה טוב יותר
    assert len(prompts) == 2 and "התשובה הנכונה: ב" in prompts[0]
    row = tutor._one("SELECT options, correct FROM tutor_questions ORDER BY id LIMIT 1")
    assert json.loads(row["options"]) == ["א", "ב", "ג", "ד"] and row["correct"] == 1
    assert run(tutor.restyle_questions()).startswith("נוסחו מחדש 0") and len(prompts) == 2   # פעם אחת


def test_warm_up_reviews_only_what_was_learned_in_sessions(fresh, monkeypatch):
    ts = day_setup(monkeypatch)
    unit = tutor._one("SELECT id FROM tutor_units WHERE exam = 'economics' ORDER BY id DESC LIMIT 1")
    q = tutor._one("SELECT id FROM tutor_questions WHERE unit_id = ?", (unit["id"],))
    tutor._exec("DELETE FROM tutor_reviews")
    tutor._exec("DELETE FROM tutor_attempts")
    tutor.record_attempt(q["id"], 0)                                 # נענתה פעם, על יחידה שעוד לא נלמדה
    tutor._exec("UPDATE tutor_reviews SET due = '2000-01-01'")
    assert ts._due_question("economics") is None
    tutor._exec("INSERT INTO tutor_plan_done (unit_id, at) VALUES (?, 'x')", (unit["id"],))
    assert ts._due_question("economics")["id"] == q["id"]


def test_flashcards_run_inside_the_learning_area(fresh, monkeypatch):
    from app import tutor_teach
    ts = day_setup(monkeypatch)
    script(monkeypatch, ["הסבר. [סוף]"] * 4)
    for i in range(2):
        tutor._exec("INSERT INTO tutor_cards (exam, unit_id, front, back, due, created_at) "
                    "VALUES ('economics', NULL, ?, ?, '2000-01-01', 'x')",
                    (f"מהי אקומת תמורה {i}?", f"תשובה {i}"))
    run(tutor_live.open_day(1))
    t, c = day_token(fresh), fresh["client"]

    def op(name, **extra):
        return c.post("/lesson/day", json={"t": t, "op": name, **extra}).json()

    j = op("next")
    assert op("card")["error"] == "step"                             # רק בשלב הכרטיסיות
    while j.get("kind") != "cards":
        j = op("next")
    first = op("card")
    assert first["card"]["front"].startswith("מהי עקומת תמורה") and first["n"] == 1   # עם תיקון המונח
    assert op("card")["card"]["id"] == first["card"]["id"]           # רענון הדף: אותה כרטיסייה
    assert op("grade", id=first["card"]["id"], grade=7)["error"] == "choice"
    assert op("grade", id=first["card"]["id"] + 50, grade=5)["error"] == "stale"
    assert "back" in op("grade", id=first["card"]["id"], grade=5)
    assert op("grade", id=first["card"]["id"], grade=5)["error"] == "stale"   # לא נרשם פעמיים
    second = op("card")
    assert second["card"]["id"] != first["card"]["id"] and second["n"] == 2
    op("grade", id=second["card"]["id"], grade=5)
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_cards WHERE due > '2001-01-01'")["n"] == 2


def test_a_single_visual_is_built_up_in_stages_across_the_turn(fresh, monkeypatch):
    two = ('{"type": "chart", "title": "צמיחה", "x": {"label": "X", "name": "מוצר"}, '
           '"y": {"label": "Y", "name": "מוצר"}, "curves": [{"label": "PPF1", "name": "לפני", '
           '"points": [[0, 10], [10, 0]]}, {"label": "PPF2", "name": "אחרי", "points": [[0, 20], [20, 0]]}], '
           '"marks": [{"x": 5, "y": 5, "label": "A", "name": "נקודה"}]}')
    script(monkeypatch, ["נלמד על צמיחה כלכלית ועל מה שהיא עושה לעקומה.\n[המחשה] " + two + "\n"
                         + LINE * 16 + "\n\nברור?"])
    token = tutor_live.create_room(1, "צמיחה", "חומר", "economics").split("t=")[1]
    got = run(tutor_live.turn(token, ""))
    cues = [(v["part"], v["at"]) for v in got["visuals"]]
    assert len(cues) == 3 and cues[0] == (0, 0.0) and cues == sorted(cues)   # עקומה, שתי עקומות, ונקודה
    assert len({v["id"] for v in got["visuals"]}) == 3
    # שלבי הבנייה: אותם צירים בכל שלב, והשלב האחרון הוא ההמחשה המלאה
    kind, spec = tutor_live.split_visuals("[המחשה] " + two)[1][0]
    built = tutor_live.stages((kind, spec))
    assert [(len(s["curves"]), len(s["marks"])) for _, s in built] == [(1, 0), (2, 0), (2, 1)]
    assert all(s["extent"] == {"xs": [0, 20], "ys": [0, 20]} for _, s in built)
    table = ("table", {"title": "ט", "columns": ["א", "ב"], "rows": [["1", "2"]] * 5})
    assert [len(s["rows"]) for _, s in tutor_live.stages(table)] == [2, 4, 5]
    flow = ("flow", {"title": "ת", "steps": ["א", "ב", "ג", "ד"]})
    assert [len(s["steps"]) for _, s in tutor_live.stages(flow)] == [2, 3, 4]
    assert tutor_live.stages(("table", {"title": "ט", "columns": [], "rows": [["1"]] * 2})) == \
        [("table", {"title": "ט", "columns": [], "rows": [["1"]] * 2})]
    assert tutor.fix_terms("תנועה על הקומה וקומת התמורה", "economics") == "תנועה על העקומה ועקומת התמורה"


def test_next_explanation_is_prepared_ahead_and_not_requested_twice(fresh, monkeypatch):
    ts = day_setup(monkeypatch)
    prompts = script(monkeypatch, ["הסבר ראשון. מה דעתך?"] + ["הסבר נוסף. [סוף]"] * 6)
    tutor_live._openings.clear()
    run(tutor_live.open_day(1))
    t, c = day_token(fresh), fresh["client"]

    def op(name, **extra):
        return c.post("/lesson/day", json={"t": t, "op": name, **extra}).json()
    op("next")                                                       # חימום; ההסבר הבא מוכן ברקע
    assert op("next")["kind"] == "teach"
    first = c.post("/lesson/turn", json={"t": t, "text": ""}).json()
    assert first["text"].startswith("הסבר ראשון")
    opening = [p for p in prompts if "השיעור מתחיל עכשיו" in p and "יחידה 1" in p]
    assert len(opening) == 1                                         # לא התבקש פעמיים


def test_stop_before_starting_does_not_end_the_day_and_agenda_is_shown(fresh, monkeypatch):
    ts = day_setup(monkeypatch)
    run(tutor_live.open_day(1))
    t, c = day_token(fresh), fresh["client"]

    def op(name, **extra):
        return c.post("/lesson/day", json={"t": t, "op": name, **extra}).json()
    j = op("state")
    assert j["between"] and len(j["agenda"]) == 2                    # מפגש לכל קורס, עם השלבים
    assert j["agenda"][0]["title"] == j["next"] and j["agenda"][0]["steps"][0]["label"]
    j = op("stop")                                                   # 'מספיק להיום' לפני שהתחלנו
    assert j.get("between") and not j.get("finished") and j["blocks"] == 2
    assert ts.active_session() is None
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_plan_done")["n"] == 0
    tutor._exec("UPDATE tutor_live SET blocks = 0")                  # קישור שכבר "נסגר" כך: מתאושש
    assert op("state").get("between")


def test_wrong_answer_is_marked_wrong_and_the_tag_is_not_spoken(fresh, monkeypatch):
    prompts = script(monkeypatch, ["הסבר. מה קורה לעקומה?",
                                   "[שגוי]\nזה לא נכון. העקומה זזה ימינה. ומה קורה כשהטכנולוגיה משתפרת?",
                                   "[נכון]\nבדיוק, כי היכולות גדלו. נמשיך."])
    link = tutor_live.create_room(1, "עקומת התמורה", "חומר על עקומת התמורה " * 30, "economics")
    t = link.split("t=")[1]
    c = fresh["client"]
    c.post("/lesson/turn", json={"t": t, "text": ""})
    j = c.post("/lesson/turn", json={"t": t, "text": "היא זזה שמאלה"}).json()
    assert j["verdict"] == "wrong" and "[שגוי]" not in j["text"] and j["text"].startswith("זה לא נכון")
    assert all("שגוי]" not in p for p in j["parts"])
    assert "לעולם אל תאשרי תשובה שגויה" in prompts[-1]
    j = c.post("/lesson/turn", json={"t": t, "text": "היא זזה ימינה"}).json()
    assert j["verdict"] == "right"


def test_speech_parts_ramp_up_and_arabic_is_removed_from_topics(fresh):
    text = " ".join(f"זה משפט מספר {i} בהסבר ארוך על עקומת התמורה במשק סגור." for i in range(60))
    parts = tutor_live.sentences(text)
    assert len(parts[0]) <= tutor_live.FIRST_PART and len(parts[1]) <= tutor_live.SECOND_PART
    assert len(parts[2]) > tutor_live.SECOND_PART
    assert tutor.fix_terms("שינויים על העקומה مقابل שינויים של העקומה", "economics") == \
        "שינויים על העקומה לעומת שינויים של העקומה"


def test_text_is_made_speakable_before_the_voice_engine():
    f = tutor_live.speakable
    assert f('המחיר P עלה ב-20% (מ-1,000 ש"ח ל-1,200 ש"ח), ולכן Q1 ירדה.') == \
        "המחיר פי עלה ב-20 אחוז, מ-1000 שקלים ל-1200 שקלים, ולכן קיו 1 ירדה."
    assert f('התמ"ג = C + I, וכו\'') == "התוצר המקומי הגולמי שווה סי ועוד איי, וכולי"
    assert f("עקומת ההיצע זזה ימינה.") == "עקומת ההיצע זזה ימינה."      # טקסט רגיל לא משתנה
    assert "GDP" in f("ה-GDP עלה")                                      # ראשי תיבות לועזיים נשארים
    assert "audioLen" in tutor_live.PAGE and "isFinite(audioEl.duration)" in tutor_live.PAGE


def test_board_cue_inside_a_sentence_moves_to_its_start_and_stages_come_early():
    M = tutor_live.MARK
    text = ("משפט ראשון על הנושא שלנו היום. עכשיו נסתכל על העקומה " + M + " שיורדת משמאל לימין. משפט שלישי.")
    _, parts, cues = tutor_live.lay_out(text)
    part, at = cues[0]
    start = parts[part].index("עכשיו") / len(parts[part])
    assert abs(at - start) < 0.03                                     # תחילת המשפט, לא אמצעו
    _, parts, cues = tutor_live.lay_out("משפט ראשון על הנושא. " + M + "משפט שני על העקומה. משפט שלישי.")
    assert abs(cues[0][1] - parts[0].index("משפט שני") / len(parts[0])) < 0.03   # סימן בין משפטים נשאר במקומו
    assert tutor_live.STAGE_SPAN <= 0.5 and "BOARD_LEAD" in tutor_live.PAGE


def test_board_is_never_empty_and_there_is_a_pause_button(fresh, monkeypatch):
    long_text = ("כשאנחנו מדברים על שינוי על העקומה, אנחנו מתכוונים למעבר של המשק מנקודה אחת לאחרת. "
                 "היכולות של המשק נקבעות על ידי גורמי הייצור והטכנולוגיה. "
                 "כשהעקומה עצמה לא זזה, היכולות של המשק נשארו ללא שינוי. ") * 2
    calls = []

    async def fake_llm(prompt, max_tokens=4000):
        calls.append(prompt)
        return long_text + "האם זה ברור?" if len(calls) == 1 else None     # המודל לא מחזיר שום המחשה
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    token = tutor_live.create_room(1, "עקומת התמורה", "חומר", "economics").split("t=")[1]
    got = run(tutor_live.turn(token, ""))
    assert got["visual"] and got["visuals"][0]["part"] == 0 and got["visuals"][0]["at"] == 0.0
    assert len(calls) == 3                                            # ההסבר, ושני ניסיונות להמחשה
    kind, spec = tutor_live.key_points("נושא", long_text)
    assert kind == "table" and 2 <= len(spec["rows"]) <= 4 and all(len(r[1]) <= 46 for r in spec["rows"])
    assert 'id="pause"' in tutor_live.PAGE and "togglePause" in tutor_live.PAGE
