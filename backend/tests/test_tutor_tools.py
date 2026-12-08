"""כלי הסרגל של אזור הלמידה: מחברת, סימניות, התקדמות, טעויות, מפגשים, נוסחאות, חיפוש, ציור."""
import asyncio
import base64
import json

import pytest

from app import db, tutor, tutor_live, tutor_rg, tutor_sessions as ts, tutor_tools


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db()
    tutor.init_tables()
    tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    monkeypatch.setattr(ts, "_calendar", lambda: None)
    monkeypatch.setenv("PUBLIC_URL", "https://nikol.example")
    monkeypatch.setattr(tutor_live, "PUBLIC_URL", "https://nikol.example", raising=False)
    sent = []

    async def fake_tg(method, payload):
        sent.append(payload)
        return {"ok": True, "result": {"message_id": len(sent)}}
    monkeypatch.setattr(tutor, "_tg", fake_tg)
    tutor._exec("DELETE FROM tutor_units")
    tutor._exec("UPDATE tutor_exams SET target = 1 WHERE code IN ('economics', 'accounting')")
    for exam in ("economics", "accounting"):
        for i in range(2):
            uid, _ = tutor.save_unit(exam, f"יחידה {i + 1} של {exam}", "transcript",
                                     f"עקומת הביקוש יורדת כשהמחיר עולה. תוכן {exam} {i} " * 40,
                                     f"https://site.example/{exam}/{i}")
            tutor._exec(
                "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
                "correct, explanation, verified, created_at) VALUES (?, ?, 'ביקוש', 'mcq', "
                "'generated', ?, ?, 1, 'כי כך', 'calc', 'x')",
                (exam, uid, f"שאלה {exam} {i}", json.dumps(["א", "ב", "ג", "ד"])))
    ts.set_schedule("ימי לימוד ראשון 16:00-20:00")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import routes
    app = FastAPI()
    app.include_router(routes.router)
    return {"sent": sent, "client": TestClient(app)}


def room(fresh, day=False):
    if day:
        run(tutor_live.open_day(1))
        return fresh["sent"][-1]["reply_markup"]["inline_keyboard"][0][0]["url"].split("t=")[1]
    return tutor_live.create_room(1, "ביקוש", "חומר", "economics").split("t=")[1]


def tool(fresh, t, **body):
    return fresh["client"].post("/lesson/tool", json={"t": t, **body}).json()


def test_tool_endpoint_needs_a_valid_room(fresh):
    assert fresh["client"].post("/lesson/tool", json={"t": "nope", "op": "notes"}).status_code == 404
    assert tool(fresh, room(fresh), op="what")["error"] == "choice"


def test_notebook_per_unit_and_summary(fresh, monkeypatch):
    t = room(fresh, day=True)
    fresh["client"].post("/lesson/day", json={"t": t, "op": "next"})   # המפגש נפתח: שלב ההסבר
    j = tool(fresh, t, op="note_add", text="  ביקוש יורד כשהמחיר עולה  ")
    assert j["notes"][0]["text"] == "ביקוש יורד כשהמחיר עולה" and j["unit"] and j["topic"]
    assert tool(fresh, t, op="note_add", text="   ")["error"] == "empty"
    tool(fresh, t, op="note_add", text="אפקט תחלופה ואפקט הכנסה")
    j = tool(fresh, t, op="notes")
    assert len(j["notes"]) == 2 and j["units"][0]["n"] == 2
    j = tool(fresh, t, op="note_del", id=j["notes"][0]["id"])
    assert len(j["notes"]) == 1
    assert tool(fresh, t, op="note_del", id="1 OR 1=1")["notes"]       # מזהה לא תקין: לא מוחק

    async def fake_llm(prompt, max_tokens=4000):
        assert "אפקט תחלופה" in prompt
        return "סיכום: אפקט תחלופה ואפקט הכנסה על אקומת הביקוש."
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    assert tool(fresh, t, op="notes_sum")["summary"].endswith("עקומת הביקוש.")   # עם תיקון מונחים
    tutor._exec("DELETE FROM tutor_notes")
    assert tool(fresh, t, op="notes_sum")["error"] == "empty"


def test_bookmarks_toggle_on_units_and_questions(fresh):
    t = room(fresh, day=True)
    c = fresh["client"]
    c.post("/lesson/day", json={"t": t, "op": "next"})
    marks = tool(fresh, t, op="marks")
    assert marks["unit"] and not marks["unitMarked"] and marks["bookmarks"] == []
    j = tool(fresh, t, op="mark", kind="unit", id=marks["unit"], note="לחזור")
    assert j["marked"] and j["unitMarked"] and j["bookmarks"][0]["kind"] == "unit"
    assert "יחידה 1" in j["bookmarks"][0]["title"]
    j = tool(fresh, t, op="mark", kind="unit", id=marks["unit"])
    assert not j["marked"] and j["bookmarks"] == []
    assert tool(fresh, t, op="mark", kind="unit", id=99999)["error"] == "stale"
    assert tool(fresh, t, op="mark", kind="thing", id=1)["error"] == "choice"
    q = tutor._one("SELECT id FROM tutor_questions LIMIT 1")["id"]
    assert tool(fresh, t, op="mark", kind="question", id=q)["bookmarks"][0]["title"].startswith("שאלה")


def test_progress_mistakes_upcoming_formulas(fresh):
    t = room(fresh, day=True)
    q = tutor._rows("SELECT id FROM tutor_questions WHERE exam = 'economics'")
    tutor.record_attempt(q[0]["id"], 0)
    tutor.record_attempt(q[1]["id"], 5)
    p = tool(fresh, t, op="progress")
    econ = next(e for e in p["exams"] if e["code"] == "economics")
    assert econ["units"] == 2 and econ["seen"] == 2 and econ["accuracy"] == 50 and p["streak"] == 1
    m = tool(fresh, t, op="mistakes", mine=True)
    assert m["total"] == 1 and m["mistakes"][0]["id"] == q[0]["id"] and m["mistakes"][0]["lesson"]
    again = tool(fresh, t, op="mistake_q", id=q[0]["id"])
    assert again["q"]["options"] == ["א", "ב", "ג", "ד"]
    # ואז עונים עליה דרך התרגול הרגיל של הדף
    a = fresh["client"].post("/lesson/day", json={"t": t, "op": "answer", "id": q[0]["id"], "choice": 1}).json()
    assert a["right"] and tool(fresh, t, op="mistakes", mine=True)["total"] == 0
    assert tool(fresh, t, op="mistake_q", id=424242)["error"] == "stale"
    u = tool(fresh, t, op="upcoming")
    assert u["sessions"] and u["sessions"][0]["time"] == "16:00" and "ראשון" in u["schedule"]
    assert {e["name"] for e in u["exams"]} >= {"כלכלה", "חשבונאות"}
    tutor._exec("INSERT INTO tutor_formulas (exam, unit_id, name, formula, use, example, key) "
                "VALUES ('economics', NULL, 'גמישות', 'E = %ΔQ / %ΔP', 'מדידת תגובה', '', 'k1')")
    f = tool(fresh, t, op="formulas", mine=True, q="גמיש")
    assert f["formulas"][0]["name"] == "גמישות" and f["total"] == 1
    assert tool(fresh, t, op="formulas", q="xyz")["formulas"] == []


def test_ask_answers_from_the_material_only(fresh, monkeypatch):
    t = room(fresh)
    prompts = []

    async def fake_llm(prompt, max_tokens=4000):
        prompts.append(prompt)
        return "הביקוש יורד כשהמחיר עולה. מופיע ביחידה 1."
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    j = tool(fresh, t, op="ask", q="למה הביקוש יורד?")
    assert j["answer"].startswith("הביקוש") and j["sources"] and "קטעי החומר" in prompts[0]
    assert tool(fresh, t, op="ask", q="")["error"] == "empty"
    assert tool(fresh, t, op="ask", q="קוונטים")["sources"] == [] and len(prompts) == 1


def test_sketch_is_checked_like_a_handwritten_solution(fresh, monkeypatch):
    from app import vision
    t = room(fresh)
    seen = []

    async def fake_vision(parts, max_tokens=0, timeout=0):
        seen.append(parts)
        return "מה ציירת: עקומת ביקוש. מה נכון: הכיוון. מה לתקן: כלום."
    monkeypatch.setattr(vision, "vertex_call", fake_vision)
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 50).decode()
    j = tool(fresh, t, op="sketch", png="data:image/png;base64," + png, said="ככה אני מבין")
    assert j["feedback"].startswith("מה ציירת") and "ככה אני מבין" in seen[0][0]["text"]
    assert tool(fresh, t, op="sketch", png="data:image/jpeg;base64," + png)["error"] == "choice"
    bad = base64.b64encode(b"GIF89a" + b"\x00" * 50).decode()
    assert tool(fresh, t, op="sketch", png="data:image/png;base64," + bad)["error"] == "choice"
    tutor_tools._draw_log[:] = [tutor._now()] * tutor_tools.DRAW_PER_HOUR
    assert tool(fresh, t, op="sketch", png="data:image/png;base64," + png)["error"] == "limit"
    tutor_tools._draw_log.clear()
