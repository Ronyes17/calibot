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
