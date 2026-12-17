"""ניסוי קצר: ניקול מול שיעור מוקלט."""
import asyncio
import json
from datetime import timedelta

from app import tutor, tutor_live, tutor_trial as trial
from tests.test_tutor_sessions import fresh   # noqa: F401

run = asyncio.run


def videos(n=6, chars=4000):
    ids = []
    for i in range(n):
        uid, _ = tutor.save_unit("economics", f"שיעור {i + 1}", "transcript",
                                 (f"תוכן {i} " * 2000)[:chars + i * 100], f"https://site.example/v/{i}")
        ids.append(uid)
    return ids


def questions(n=10):
    return json.dumps([{"stem": f"שאלה מספר {k}", "options": ["נכון", "ב", "ג", "ד"], "correct": 0}
                       for k in range(n)], ensure_ascii=False)


def setup(fresh, monkeypatch, reply=None):
    async def llm(prompt, max_tokens=4000):
        return questions() if reply is None else reply
    monkeypatch.setattr(tutor, "_llm", llm)
    monkeypatch.setattr(tutor_live, "_public_url", lambda: "https://nikol.example")
    return fresh


def press(data, message_id=1):
    run(trial.handle_callback({"id": "c", "data": data, "message": {"chat": {"id": 1}, "message_id": message_id}}))


def sent_texts(fx):
    return [p.get("text", "") for m, p in fx["sent"] if m == "sendMessage"]


def study(fx, minutes):
    """עובר על ארבעת השלבים; minutes: כמה דקות לכל שיטה."""
    t = trial._load()
    for i in range(4):
        arm = t["units"][i]["arm"]
        press(f"tx:b:{t['id']}:{i}")
        fx["clock"]["now"] += timedelta(minutes=minutes[arm])
        press(f"tx:e:{t['id']}:{i}")
    return trial._load()


def test_trial_balances_arms_and_keeps_questions_out_of_the_bank(fresh, monkeypatch):
    fx = setup(fresh, monkeypatch)
    videos()
    before = tutor._one("SELECT COUNT(*) AS n FROM tutor_questions")["n"]
    assert run(trial.quick(1, "ניסוי כלכלה")) == ""
    t = trial._load()
    arms = [u["arm"] for u in t["units"]]
    assert arms in (["nikol", "video", "video", "nikol"], ["video", "nikol", "nikol", "video"])
    assert all(len(u["questions"]) == 8 for u in t["units"])
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_questions")["n"] == before
    assert "שלב 1 מתוך 4" in sent_texts(fx)[-1]
    assert "כבר יש ניסוי פתוח" in run(trial.quick(1, "ניסוי"))


def test_full_run_scores_each_arm_and_reports(fresh, monkeypatch):
    fx = setup(fresh, monkeypatch)
    videos()
    run(trial.quick(1, "ניסוי כלכלה"))
    t = study(fx, {"nikol": 12, "video": 10})
    assert t["state"] == "test" and len(t["order"]) == 20
    nikol_link = [x for x in sent_texts(fx) if "https://nikol.example/lesson?t=" in x]
    assert len(nikol_link) == 2                                   # קישור לשיעור רק בשלבי ניקול
    assert any("https://site.example/v/" in x for x in sent_texts(fx))
    for pos in range(20):                                         # נכון ביחידות ניקול, שגוי בווידאו
        t = trial._load()
        k, j = t["order"][pos]
        u = t["units"][k]
        right = u["questions"][j]["correct"]
        press(f"tx:a:{t['id']}:{pos}:{right if u['arm'] == 'nikol' else (right + 1) % 4}")
        press(f"tx:a:{t['id']}:{pos}:{right}")                    # לחיצה כפולה לא נספרת
    t = trial._load()
    assert t["state"] == "done"
    res = t["result"]["arms"]
    assert res["nikol"] == {"ok": 10, "n": 10, "minutes": 24}
    assert res["video"] == {"ok": 0, "n": 10, "minutes": 20}
    text = sent_texts(fx)[-1]
    assert "עם ניקול: 10 מתוך 10 (100%), 24 דקות" in text and "הלמידה איתי הובילה ב-100" in text
    assert "ניסוי מבחן חוזר" in text


def test_small_gap_is_reported_as_noise():
    res = {"arms": {"nikol": {"ok": 7, "n": 10, "minutes": 30}, "video": {"ok": 6, "n": 10, "minutes": 20}}}
    v = trial.verdict(res)
    assert "אין הבדל שאפשר לסמוך עליו" in v and "50% יותר זמן" in v
    res["arms"]["video"]["ok"] = 9
    assert "הצפייה בסרטון הובילה ב-20" in trial.verdict(res)


def test_retest_uses_other_questions(fresh, monkeypatch):
    fx = setup(fresh, monkeypatch)
    videos()
    run(trial.quick(1, "ניסוי כלכלה"))
    study(fx, {"nikol": 10, "video": 10})
    for pos in range(20):
        press(f"tx:a:{trial._load()['id']}:{pos}:0")
    first = {tuple(x) for x in trial._load()["order"]}
    assert run(trial.quick(1, "ניסוי מבחן חוזר")) == ""
    t = trial._load()
    assert t["state"] == "retest" and len(t["order"]) == 12
    assert not first & {tuple(x) for x in t["order"]}
    for pos in range(12):
        press(f"tx:a:{t['id']}:{pos}:0")
    t = trial._load()
    assert t["state"] == "done" and "retest" in t and "result" in t
    assert "מבחן החוזר" in sent_texts(fx)[-1]


def test_refuses_without_enough_videos_or_questions_and_can_cancel(fresh, monkeypatch):
    setup(fresh, monkeypatch)
    videos(n=3)
    assert "אין ב" in run(trial.quick(1, "ניסוי כלכלה"))
    videos(n=6, chars=5000)
    setup(fresh, monkeypatch, reply="לא JSON")
    assert "לא הצלחתי" in run(trial.quick(1, "ניסוי כלכלה"))
    assert trial._load() is None
    setup(fresh, monkeypatch)
    run(trial.quick(1, "ניסוי כלכלה"))
    assert run(trial.quick(1, "ניסוי ביטול")) == "הניסוי בוטל."
    press(f"tx:b:{trial._load()['id']}:0")                         # כפתור של ניסוי שבוטל
    assert trial._load()["units"][0]["start"] is None
    assert run(trial.quick(1, "מה זה ניסויים")) is None


def test_command_is_routed_from_the_main_entry(fresh, monkeypatch):
    setup(fresh, monkeypatch)
    videos()
    assert run(tutor.quick(1, "ניסוי כלכלה")) == ""
    assert trial._load()["state"] == "study"
    assert run(tutor.quick(1, "ניסוי ביטול")) == "הניסוי בוטל."
