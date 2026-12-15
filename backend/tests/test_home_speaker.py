"""הכרזות ברמקול הביתי: תור, סוכן ביתי, פקודות."""
import asyncio
from datetime import timedelta

from app import home_speaker as hs, tutor, tutor_live
from tests.test_tutor_sessions import fresh   # noqa: F401

run = asyncio.run


def _setup(monkeypatch, fresh):
    monkeypatch.setenv("PUBLIC_URL", "https://nikol.example")
    monkeypatch.setenv("STUDY_UPLOAD_TOKEN", "tok")
    from app import tutor_rg
    monkeypatch.setattr(tutor_rg, "UPLOAD_TOKEN", "tok")
    spoken = []

    async def fake_speak(text):
        spoken.append(text)
        return b"ID3-mp3-" + text.encode()[:10]
    monkeypatch.setattr(tutor_live, "speak", fake_speak)
    return spoken


def test_announcement_reaches_the_home_agent_once(fresh, monkeypatch):
    spoken = _setup(monkeypatch, fresh)
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    assert c.get("/home/next").status_code == 403                      # בלי טוקן
    assert not run(hs.announce("שלום"))                                # המחשב הביתי עוד לא התחבר
    assert c.get("/home/next", headers={"X-Study-Token": "tok"}).json() == {"item": None}
    assert hs.agent_alive() and run(hs.announce("המפגש מתחיל   בעוד רבע שעה"))
    item = c.get("/home/next", headers={"X-Study-Token": "tok"}).json()["item"]
    assert item["text"] == "המפגש מתחיל בעוד רבע שעה"
    assert item["url"].startswith("https://nikol.example/home/audio/") and item["url"].endswith(".mp3")
    audio = c.get(item["url"].replace("https://nikol.example", ""))    # הרמקול מוריד בלי טוקן
    assert audio.status_code == 200 and audio.headers["content-type"] == "audio/mpeg"
    assert c.get("/home/audio/wrong.mp3").status_code == 404
    c.post("/home/done", headers={"X-Study-Token": "tok"}, json={"id": item["id"]})
    assert c.get("/home/next", headers={"X-Study-Token": "tok"}).json() == {"item": None}


def test_stale_announcements_are_dropped_and_switch_works(fresh, monkeypatch):
    _setup(monkeypatch, fresh)
    hs.next_item()                                                     # הסוכן מחובר
    run(hs.announce("ישן"))
    fresh["clock"]["now"] += timedelta(minutes=hs.FRESH_MIN + 1)
    assert hs.next_item() is None                                      # לא מנגנים הכרזה ישנה
    assert "מחובר" in run(tutor.quick(1, "בדיקת רמקול"))
    assert hs.next_item()["text"].startswith("בדיקה")
    assert "כבויות" in run(tutor.quick(1, "כבי רמקול"))
    assert not run(hs.announce("לא אמור להישמע")) and hs.next_item() is None
    assert "מחובר" in run(tutor.quick(1, "הפעילי רמקול"))
    assert run(tutor.quick(1, "תכריזי ברמקול: האוכל מוכן")) == "🔊 נשלח לרמקול."
    fresh["clock"]["now"] += timedelta(minutes=hs.AGENT_ALIVE_MIN + 1)
    assert "לא מחובר" in run(tutor.quick(1, "תכריזי ברמקול: שלום"))
