"""סדר הלימוד: רשימת הנושאים, הצעת סדר מהמודל, אישור וביטול."""
import asyncio
import json

import pytest

from app import db, tutor, tutor_order, tutor_rg, tutor_sessions as ts


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


TITLES = ["תזוזות חלק א", "שאלה על יתרון יחסי – חלק 1", "שאלה על יתרון יחסי – חלק 2",
          "הסבר חלק ג (יתרון מוחלט ויחסי)", "שאלות מבחינות – שאלה 1"]


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db()
    tutor.init_tables()
    tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    monkeypatch.setattr(ts, "_calendar", lambda: None)
    sent = []

    async def fake_tg(method, payload):
        sent.append(payload)
        return {"ok": True, "result": {"message_id": len(sent)}}
    monkeypatch.setattr(tutor, "_tg", fake_tg)
    tutor._exec("DELETE FROM tutor_units")
    for lesson, names in (("l1", TITLES), ("l2", ["מבוא לעלויות", "עלויות חלק ב", "תרגול"])):
        for title in names:
            url = f"https://site.example/{lesson}/{names.index(title)}"
            tutor.save_unit("economics", title, "transcript", f"תוכן {title} " * 40, url)
            tutor_rg.mark_processing("economics", "video", url, lesson, title)
    urls = [r["url"] for r in tutor._rows("SELECT url FROM tutor_rg_items ORDER BY id")]
    tutor_rg.set_order("economics", [{"url": u, "position": i * 10} for i, u in enumerate(urls)])
    return {"sent": sent, "urls": urls}


def answers(monkeypatch, by_lesson):
    """המודל מחזיר סדר לפי השיעור שנשאל עליו (מזוהה לפי הנושא הראשון)."""
    asked = []

    async def fake_llm(prompt, max_tokens=4000):
        asked.append(prompt)
        key = "l1" if TITLES[0] in prompt else "l2"
        return by_lesson[key]
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    return asked


def order():
    return [u["title"] for u in ts.remaining_units("economics", set())]


def test_topics_listing(fresh):
    assert run(tutor.quick(1, "נושאי הקורס כלכלה")) == ""
    text = fresh["sent"][-1]["text"]
    assert "2 שיעורים, 8 נושאים" in text and "שיעור 2 (3 נושאים) · מתחיל ב: מבוא לעלויות" in text
    assert run(tutor.quick(1, "נושאי הקורס כלכלה שיעור 1")) == ""
    text = fresh["sent"][-1]["text"]
    assert "1. תזוזות חלק א" in text and "5. שאלות מבחינות – שאלה 1" in text
    assert "יש 2 שיעורים" in run(tutor.quick(1, "נושאי הקורס כלכלה שיעור 9"))


def test_review_proposes_and_only_approval_changes_the_order(fresh, monkeypatch):
    asked = answers(monkeypatch, {
        "l1": json.dumps({"order": [1, 4, 2, 3, 5], "why": "ההסבר לפני השאלות עליו"}),
        "l2": json.dumps({"order": [1, 2, 3], "why": ""})})
    before = order()
    assert run(tutor.quick(1, "בדקי את סדר הלימוד בכלכלה")) == ""
    text = fresh["sent"][-1]["text"]
    assert len(asked) == 2 and "מציעה לשנות 1 מתוך 2 שיעורים" in text
    assert "שיעור 1 — ההסבר לפני השאלות עליו" in text
    assert "2. הסבר חלק ג" in text and "4. שאלה על יתרון יחסי – חלק 2" in text
    assert "1. תזוזות" not in text and "שאלות מבחינות" not in text   # רק הקטע שזז
    assert order() == before                                         # עוד לא השתנה כלום
    reply = run(tutor.quick(1, "אשרי את הסדר"))
    assert "3 נושאים זזו" in reply
    assert order() == [TITLES[0], TITLES[3], TITLES[1], TITLES[2], TITLES[4],
                       "מבוא לעלויות", "עלויות חלק ב", "תרגול"]
    # דיווח חוזר של המחשב על סדר הדף לא מחזיר את הסדר הישן
    tutor_rg.set_order("economics", [{"url": u, "position": i * 10}
                                     for i, u in enumerate(fresh["urls"])])
    assert order()[1] == TITLES[3]
    assert "אין הצעת סדר" in run(tutor.quick(1, "אשרי את הסדר"))


def test_bad_or_unchanged_answers_are_ignored_and_cancel_works(fresh, monkeypatch):
    answers(monkeypatch, {"l1": json.dumps({"order": [1, 2, 2, 4, 5]}),      # כפילות
                          "l2": "לא JSON"})
    run(tutor.quick(1, "בדקי את סדר הלימוד"))
    assert "נראה נכון" in fresh["sent"][-1]["text"]
    assert tutor_rg.kv_get(tutor_order.PROPOSAL_KEY) is None
    answers(monkeypatch, {"l1": json.dumps({"order": [5, 4, 3, 2, 1], "why": "x"}),
                          "l2": json.dumps({"order": [1, 2, 3]})})
    before = order()
    run(tutor.quick(1, "בדקי את סדר הנושאים"))
    assert "בוטלה" in run(tutor.quick(1, "בטלי את הסדר"))
    assert order() == before and "אין הצעת סדר" in run(tutor.quick(1, "אשרי את הסדר"))
