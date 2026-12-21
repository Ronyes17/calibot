import re
"""מפגשי לימוד: תכנון, יומן, מערך מודרך, דחייה. בלי רשת."""
import asyncio
import json
from datetime import date, datetime

import pytest

from app import db, executors, tutor, tutor_rg, tutor_sessions as ts, tutor_teach


class FakeCalendar:
    """מחקה את ה-API של גוגל: events().insert/patch/delete(...).execute()."""
    def __init__(self):
        self.events, self.n = {}, 0

    def events_api(self):
        return self

    def insert(self, calendarId, body):
        self.n += 1
        eid = f"ev{self.n}"
        self.events[eid] = body
        return _Exec({"id": eid})

    def patch(self, calendarId, eventId, body):
        self.events[eventId] = body
        return _Exec({"id": eventId})

    def delete(self, calendarId, eventId):
        self.events.pop(eventId, None)
        return _Exec({})


class _Exec:
    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


class _Service:
    def __init__(self, cal):
        self.cal = cal

    def events(self):
        return self.cal


NOW = datetime(2026, 12, 5, 15, 0, tzinfo=tutor.TZ)          # שבת


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db(); tutor.init_tables(); tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    clock = {"now": NOW}
    monkeypatch.setattr(tutor, "_now", lambda: clock["now"])
    monkeypatch.setattr(tutor, "_today", lambda: clock["now"].date())
    ts._orphans.clear()
    sent, cal, busy = [], FakeCalendar(), []

    async def fake_tg(method, payload):
        sent.append((method, payload))
        return {"ok": True, "result": {"message_id": len(sent)}}

    async def fake_events(start, end):
        return [e for e in busy if e["start"] < end and e["end"] > start]

    async def fake_llm(prompt, max_tokens=4000):
        return "הסבר קצר. מה דעתך?"

    monkeypatch.setattr(tutor, "_tg", fake_tg)
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    monkeypatch.setattr(ts, "_calendar", lambda: _Service(cal))
    monkeypatch.setattr(executors, "fetch_events", fake_events)
    from app import features

    async def fake_long(chat_id, text):
        sent.append(("long", {"text": text}))
    monkeypatch.setattr(features, "send_long", fake_long)
    return {"sent": sent, "cal": cal, "busy": busy, "clock": clock}


def run(c):
    return asyncio.run(c)


def course(n_units=6, questions=20, exam="economics"):
    """קורס קטן: כל יחידה ~3 דק' הסבר + 20 שאלות = 33 דקות; שלוש נכנסות למפגש."""
    ids = []
    for i in range(n_units):
        uid, _ = tutor.save_unit(exam, f"יחידה {i + 1}", "transcript", f"תוכן {i} " * 60)
        for j in range(questions):
            tutor._exec(
                "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
                "correct, explanation, verified, created_at) VALUES (?, ?, 'נ', 'mcq', "
                "'generated', ?, ?, 0, 'ה', 'calc', 'x')",
                (exam, uid, f"שאלה {i}-{j} ארוכה מספיק", json.dumps(["1", "2", "3", "4", "5"])))
        ids.append(uid)
    return ids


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


def sessions(state="planned"):
    return tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = ? ORDER BY day, id",
                       (state,))


def press(data, mid=1):
    return tutor.handle_callback({"id": "c", "data": data,
                                  "message": {"chat": {"id": 1}, "message_id": mid}})


# ---------------------------------------------------------------- תכנון

def test_default_schedule_and_change():
    s = ts.settings()
    assert s["days"] == [6, 2] and f"{s['start']:%H:%M}-{s['end']:%H:%M}" == "18:00-20:30"
    assert s["break"] == 15 and s["net"] == 150 - 15 - ts.WARMUP_MIN - ts.WRAPUP_MIN
    assert ts.settings_text() == "ימי ראשון ורביעי, 18:00–20:30, הפסקה של 15 דק' באמצע"
    assert "עודכן: ימי שני וחמישי, 19:00–21:00, הפסקה של 10" in ts.set_schedule(
        "ימי לימוד שני וחמישי 19:00-21:00 הפסקה 10")
    assert "לפחות 45 דקות" in ts.set_schedule("ימי לימוד 20:00-20:15")
    assert "מה לשנות" in ts.set_schedule("ימי לימוד")


def test_plan_fills_sessions_by_real_time_on_study_days(fresh):
    ids = course()
    assert ts.rebuild() == 2
    a, b = sessions()
    assert (a["day"], b["day"]) == ("2026-12-06", "2026-12-09")      # ראשון, רביעי
    assert json.loads(a["units"]) == ids[:3] and json.loads(b["units"]) == ids[3:]
    assert a["minutes"] == 108 <= ts.settings()["net"]
    text = ts.plan_text()
    assert "ראשון 06/12\n18:00 · כלכלה · " in text and " · 150 דק'" in text
    assert "כלכלה: 2 מפגשים · סיום 09/12/26 ✅" in text
    assert len(text.splitlines()) < 12                                  # הודעה קצרה
    # יחידה שכל השאלות שלה תורגלו בחופשי עדיין נלמדת במפגש, רק בלי שלב תרגול
    for q in tutor._rows("SELECT id FROM tutor_questions WHERE unit_id = ?", (ids[0],)):
        tutor.record_attempt(q["id"], 5)
    ts.rebuild()
    first = sessions()[0]
    assert json.loads(first["units"])[0] == ids[0]
    kinds = [(st["kind"], st.get("unit")) for st in ts.steps(first)]
    assert ("teach", ids[0]) in kinds and ("practice", ids[0]) not in kinds
    # חוברת שכל התרגילים שלה נפתרו לא מתוכננת שוב
    bid, _ = tutor.save_unit("economics", "חוברת תרגילים", "booklet", "תרגילים " * 50)
    tutor._exec("INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
                "correct, explanation, verified, created_at) VALUES ('economics', ?, 'נ', 'mcq', "
                "'booklet', 'ש', ?, 0, 'ה', 'calc', 'x')", (bid, json.dumps(["1", "2", "3", "4"])))
    tutor.record_attempt(tutor._one("SELECT MAX(id) AS i FROM tutor_questions")["i"], 5)
    ts.rebuild()
    assert bid not in {u for r in sessions() for u in json.loads(r["units"])}


def test_warns_when_the_course_ends_after_the_exam(fresh):
    course(n_units=9)
    tutor._exec("UPDATE tutor_exams SET exam_date = '2026-12-08' WHERE code = 'economics'")
    ts.rebuild()
    assert "אחרי הבחינה" in ts.plan_text() and "עוד יום לימוד" in ts.plan_text()


# ---------------------------------------------------------------- יומן

def test_calendar_gets_the_next_sessions_and_skips_busy_slots(fresh):
    course(n_units=18)                                               # 6 מפגשים
    notes = run(ts.refresh())
    assert notes == [] and len(fresh["cal"].events) == ts.CALENDAR_AHEAD
    first = fresh["cal"].events["ev1"]
    assert first["summary"].startswith("📚 לימודים: כלכלה")
    assert first["start"]["dateTime"] == "2026-12-06T18:00:00"
    assert first["end"]["dateTime"] == "2026-12-06T20:30:00" and first["colorId"] == "3"
    assert "הסבר: יחידה 1" in first["description"] and "הפסקה של 15 דקות" in first["description"]
    run(ts.refresh())
    assert fresh["cal"].n == 4                                       # בלי כפילויות
    # אירוע אחר נכנס לחלון של ראשון: המפגש נדחה, והיומן מתעדכן
    fresh["busy"].append({"id": "x", "summary": "ארוחת משפחה", "colorId": "",
                          "start": datetime(2026, 12, 6, 19, 0, tzinfo=tutor.TZ),
                          "end": datetime(2026, 12, 6, 21, 0, tzinfo=tutor.TZ)})
    notes = run(ts.refresh())
    assert "ארוחת משפחה" in notes[0] and "נדחה" in notes[0]
    assert sessions()[0]["day"] == "2026-12-09"
    days = sorted(e["start"]["dateTime"][:10] for e in fresh["cal"].events.values())
    assert days == ["2026-12-09", "2026-12-13", "2026-12-16", "2026-12-20"]
    # אירוע לימודים של רון עצמו באותו חלון לא חוסם
    fresh["busy"].append({"id": "y", "summary": "לימודים", "colorId": "3",
                          "start": datetime(2026, 12, 9, 18, 0, tzinfo=tutor.TZ),
                          "end": datetime(2026, 12, 9, 20, 0, tzinfo=tutor.TZ)})
    assert run(ts.refresh()) == [] and sessions()[0]["day"] == "2026-12-09"


def test_without_calendar_the_plan_still_works(fresh, monkeypatch):
    course()
    monkeypatch.setattr(ts, "_calendar", lambda: None)
    text = run(tutor.quick(1, "תוכנית המפגשים"))
    assert "היומן לא מחובר" in text and "ראשון 06/12" in text


# ---------------------------------------------------------------- מפגש מודרך

def test_guided_session_runs_step_by_step(fresh):
    ids = course()
    due_review()
    run(ts.refresh())
    fresh["clock"]["now"] = datetime(2026, 12, 6, 18, 0, tzinfo=tutor.TZ)
    assert run(tutor.quick(1, "מתחילים")) == ""
    session = ts.active_session()
    plan = ts.steps(session)
    assert [st["kind"] for st in plan] == [
        "review", "teach", "practice", "teach", "practice", "break", "teach", "practice",
        "cards", "summary"]
    sid = session["id"]
    assert "שלב 1 מתוך 10 · 🔁 חימום" in fresh["sent"][-1][1]["text"]

    run(press(f"tp:n:{sid}:0"))                                      # הלאה: הסבר ליחידה 1
    assert "🎓 הסבר: יחידה 1" in fresh["sent"][-1][1]["text"]
    run(press(f"tp:g:{sid}:1"))                                      # התחל: שיעור על היחידה
    assert fresh["sent"][-1][1]["text"].startswith("🎓 הסבר קצר")
    assert tutor_teach._state(1)["topic"] == "יחידה 1"

    run(press(f"tp:n:{sid}:1"))
    assert tutor_teach._state(1) is None                             # השיעור נסגר במעבר
    run(press(f"tp:g:{sid}:2"))                                      # תרגול על יחידה 1
    q = tutor._one("SELECT * FROM tutor_questions WHERE id = ?",
                   (tutor._session(1)["question_id"],))
    assert q["unit_id"] == ids[0]
    # "שאלה נוספת" נשארת באותה יחידה
    tutor.record_attempt(q["id"], 5)
    assert tutor.pick_question("economics", exclude=q["id"])["unit_id"] == ids[0]

    # לחיצה כפולה על הודעה ישנה לא מקפיצה שלב
    run(press(f"tp:n:{sid}:1"))
    assert ts.active_session()["step"] == 2
    # השאלות של יחידה 1 נענו באמצע המפגש: השלבים לא זזים
    for row in tutor._rows("SELECT id FROM tutor_questions WHERE unit_id = ?", (ids[0],)):
        tutor.record_attempt(row["id"], 5)
    assert len(ts.steps(ts.active_session())) == 10

    for i in range(2, 9):
        run(press(f"tp:n:{sid}:{i}"))
    assert "🏁 סיכום המפגש" in fresh["sent"][-1][1]["text"]
    run(press(f"tp:n:{sid}:9"))
    done = fresh["sent"][-1][1]["text"]
    assert "המפגש הושלם" in done and "3 יחידות" in done and "המפגש הבא: יום רביעי 09/12" in done
    assert sessions("done")[0]["id"] == sid and ts.active_session() is None
    assert {r["unit_id"] for r in tutor._rows("SELECT * FROM tutor_plan_done")} == set(ids[:3])
    assert json.loads(sessions()[0]["units"]) == ids[3:]


def test_stopping_early_returns_the_rest_to_the_queue(fresh):
    ids = course()
    run(ts.refresh())
    fresh["clock"]["now"] = datetime(2026, 12, 6, 18, 0, tzinfo=tutor.TZ)
    run(tutor.quick(1, "מתחילים"))
    sid = ts.active_session()["id"]
    for i in range(3):                                               # חימום + יחידה 1
        run(press(f"tp:n:{sid}:{i}"))
    run(press(f"tp:e:{sid}"))
    assert "עצרנו כאן" in fresh["sent"][-1][1]["text"]
    assert [r["unit_id"] for r in tutor._rows("SELECT * FROM tutor_plan_done")] == [ids[0]]
    # היום כבר היה מפגש: הבא ברביעי, עם מה שנשאר
    nxt = sessions()[0]
    assert nxt["day"] == "2026-12-09" and json.loads(nxt["units"])[0] == ids[1]
    assert "כבר לא פעיל" in (run(press(f"tp:n:{sid}:3")) or fresh["sent"][-1][1]["text"])


def test_missed_session_moves_forward_and_skip_command(fresh):
    ids = course()
    run(ts.refresh())
    fresh["clock"]["now"] = datetime(2026, 12, 7, 9, 0, tzinfo=tutor.TZ)   # ראשון עבר
    run(ts.refresh())
    assert len(sessions("missed")) == 1
    first = sessions()[0]
    assert first["day"] == "2026-12-09" and json.loads(first["units"]) == ids[:3]
    reply = run(tutor.quick(1, "דלגי על המפגש"))
    assert "דילגתי על המפגש של יום רביעי 09/12" in reply and "יום ראשון 13/12" in reply
    assert sessions()[0]["day"] == "2026-12-13"
    assert all(e["start"]["dateTime"][:10] != "2026-12-09" for e in fresh["cal"].events.values())


def test_reminder_before_the_session(fresh):
    course()
    run(ts.refresh())
    got = []

    async def send(text, keyboard):
        got.append((text, keyboard))
    fresh["clock"]["now"] = datetime(2026, 12, 6, 17, 30, tzinfo=tutor.TZ)
    assert run(ts.tick(send)) == "עוד לא הזמן"
    fresh["clock"]["now"] = datetime(2026, 12, 6, 17, 50, tzinfo=tutor.TZ)
    assert run(ts.tick(send)) == "נשלחה התראה"
    assert "מפגש לימוד ב-18:00" in got[0][0]
    keys = got[0][1]["inline_keyboard"]
    assert keys[0][0]["callback_data"].startswith("tp:d:")           # אזור הלמידה
    assert keys[1][0]["callback_data"].startswith("tp:s:")
    assert run(ts.tick(send)) == "אין התראה" and len(got) == 1
    run(press(keys[1][0]["callback_data"]))
    assert ts.active_session() is not None


def test_a_unit_bigger_than_a_session_is_spread_over_several(fresh):
    uid, _ = tutor.save_unit("economics", "חוברת תרגילים 1", "booklet", "תרגילים " * 50)
    for j in range(40):                                              # 40 × 5 דק' = 200 דק'
        tutor._exec("INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, "
                    "created_at) VALUES ('economics', ?, 'נ', 'open', 'booklet', ?, 'x')",
                    (uid, f"תרגיל פתוח מספר {j} מהחוברת"))
    net = ts.settings()["net"]
    run(ts.refresh())
    only = sessions()[0]
    assert only["minutes"] == net
    step = [st for st in ts.steps(only) if st["kind"] == "practice"][0]
    assert step["label"].startswith(f"תרגול: {net // 5} שאלות") and step["minutes"] == 5 * (net // 5)
    fresh["clock"]["now"] = datetime(2026, 12, 6, 18, 0, tzinfo=tutor.TZ)
    run(tutor.quick(1, "מתחילים"))
    sid = ts.active_session()["id"]
    for q in tutor._rows("SELECT id FROM tutor_questions LIMIT 23"):
        tutor.record_attempt(q["id"], 5)
    for i in range(len(ts.steps(ts.active_session()))):
        run(press(f"tp:n:{sid}:{i}"))
    assert not tutor._rows("SELECT * FROM tutor_plan_done")          # עוד נשארו תרגילים
    nxt = sessions()[0]
    assert json.loads(nxt["units"]) == [uid] and nxt["minutes"] == 17 * 5


def test_plan_request_in_free_wording_and_per_course(fresh):
    course(n_units=24)                                               # 8 מפגשים בכלכלה
    course(n_units=3, exam="accounting")
    for text in ("תציגי לי את תוכנית המפגשים לקורס כלכלה", "מה רשימת השיעורים שבנית בכלכלה?",
                 "תראי לי את המפגשים שתכננת לכלכלה"):
        out = run(tutor.quick(1, text))
        assert out.startswith("🗓 תוכנית הלימודים — כלכלה"), text
        assert out.count(" דק'") == 8 and "חשבונאות" not in out
    out = run(tutor.quick(1, "תוכנית המפגשים"))
    assert "ועוד 5 מפגשים" in out and "חשבונאות: מפגש אחד" in out
    assert tutor_teach._state(1) is None                             # לא נפתח שיעור
    assert not ts.is_plan_request("תלמדי אותי על עקומת התמורה")


def test_schedule_change_in_free_wording(fresh):
    cases = {
        "אני רוצה לשנות את אורך השיעור לשעה וחצי": "ימי ראשון ורביעי, 18:00–19:30",
        "תשני את המפגשים לשעתיים וחצי": "18:00–20:30",
        "אני רוצה ללמוד בימים ראשון, שלישי וחמישי מ-19:00 עד 21:00": "ימי ראשון ושלישי וחמישי, 19:00–21:00",
        "תקצרי את המפגש ל-90 דקות בלי הפסקה": "19:00–20:30",
        "תשני את שעת הלימוד לשעה 17:30": "17:30–19:00",
    }
    for text, expected in cases.items():
        assert ts.is_schedule_request(text), text
        assert expected in ts.set_schedule(text), (text, ts.set_schedule(text))
    assert ts.settings()["break"] == 0
    # תדירות בלי ימים: לא מנחשים
    out = ts.set_schedule("אני רוצה לשנות את תדירות המפגשים לארבע פעמים בשבוע")
    assert "באילו ימים" in out and ts.settings()["days"] == [6, 1, 3]
    assert "מה לשנות" in ts.set_schedule("אני רוצה לשנות את אורך השיעור")
    assert "אחרי חצות" in ts.set_schedule("מפגש של 5 שעות בשעה 21:00")
    for text in ("תקבעי לי שיעור נהיגה ביום שלישי ב-17:00", "תוסיפי לי לימודים מחר ב-18:00",
                 "תקבעי פגישה עם דני ביום רביעי בשעה 10:00",
                 "תלמדי אותי על עקומת התמורה", "מה זה עלות אלטרנטיבית", "תני לי שאלה",
                 "כמה שעות לוקח ללמוד את הקורס", "שיעור שמע על ביקוש"):
        assert not ts.is_schedule_request(text), text


def test_schedule_change_wins_over_an_open_lesson(fresh):
    course()
    run(tutor_teach.start_lesson(1, "יחידה 1", None))
    assert tutor.last_assistant(1).startswith("[שיעור]")             # שיעור פתוח
    out = run(tutor.quick(1, "אני רוצה לשנות את אורך השיעור לשעה וחצי ואת התדירות לשלוש פעמים בשבוע"))
    assert out.startswith("עודכן: ימי ראשון ורביעי, 18:00–19:30")
    assert "לגבי 3 מפגשים בשבוע: באילו ימים?" in out and "🗓 תוכנית הלימודים" in out


# ---------------------------------------------------------------- יום מחולק בין קורסים

def split_day():
    course(n_units=6, exam="economics")
    course(n_units=6, exam="accounting")
    course(n_units=3, exam="finance")
    reply = ts.set_schedule("כל יום לימוד יארך 4 שעות מ-16:00, שעתיים כלכלה ושעתיים חשבונאות")
    assert reply.startswith("עודכן")
    return reply


def test_a_study_day_split_between_two_courses(fresh):
    reply = split_day()
    s = ts.settings()
    assert s["split"] == 2 and f"{s['start']:%H:%M}-{s['end']:%H:%M}" == "16:00-20:00"
    assert s["block"] == 112 and s["inner"] == 0 and "2 קורסים בכל יום" in reply
    run(ts.refresh())
    rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                       "ORDER BY day, slot")
    first = [r for r in rows if r["day"] == rows[0]["day"]]
    assert [(r["slot"], r["exam"]) for r in first] == [(0, "economics"), (1, "accounting")]
    assert ts.slot_window(datetime(2026, 12, 6).date(), 1)[0].strftime("%H:%M") == "18:07"
    # כשכלכלה נגמרת, חשבונאות עולה לחלק הראשון ומימון נכנס לשני; בסוף קורס אחד ממלא את היום
    order = {}
    for r in rows:
        order.setdefault(r["day"], []).append(r["exam"])
    days = list(order.values())
    assert days[0] == ["economics", "accounting"]
    assert ["accounting", "finance"] in days or ["finance", "finance"] in days
    assert all(len(d) <= 2 for d in days)
    assert not any(st["kind"] == "break" for st in ts.steps(first[0]))   # ההפסקה בין הקורסים
    text = ts.plan_text()
    assert "16:00 · כלכלה · " in text and "· 112 דק'" in text and "18:07 · חשבונאות · " in text
    events = sorted(e["start"]["dateTime"] for e in fresh["cal"].events.values())
    assert events[0][11:16] == "16:00" and events[1][11:16] == "18:07" and len(events) == 8


def test_split_day_free_wording_and_back_to_one_course(fresh):
    course()
    assert ts.is_schedule_request("כל יום לימוד יארך 4 שעות שעתיים כלכלה ושעתיים חשבונאות")
    assert not ts.is_schedule_request("כמה זמן לוקח ללמוד חשבונאות")
    assert ts._split_request("שני קורסים בכל מפגש") == 2
    assert ts._split_request("ימי לימוד ראשון ורביעי") is None
    ts.set_schedule("ימי לימוד ראשון ורביעי 16:00-20:00, שני קורסים בכל יום")
    assert ts.settings()["split"] == 2 and ts.settings()["days"] == [6, 2]   # "שני" אינו יום
    assert "קצר מדי" in ts.set_schedule("מפגש של שעה וחצי, שני קורסים בכל יום") \
        or ts.settings()["split"] == 2
    ts.set_schedule("קורס אחד בכל מפגש")
    assert ts.settings()["split"] == 1 and ts.settings()["inner"] == 15


def test_after_the_first_course_the_second_one_is_next_today(fresh):
    split_day()
    fresh["clock"]["now"] = datetime(2026, 12, 6, 16, 0, tzinfo=tutor.TZ)
    run(ts.start_session(1))
    session = ts.active_session()
    assert session["exam"] == "economics" and session["slot"] == 0
    fresh["sent"].clear()
    text = run(ts._finish(1, session, complete=True))
    assert "הפסקה של 15 דקות" in text and "חשבונאות" in text
    nxt = ts.next_planned()
    assert nxt["day"] == "2026-12-06" and nxt["exam"] == "accounting" and nxt["slot"] == 1


def test_first_session_goes_straight_to_teaching(fresh):
    course()
    run(ts.refresh())
    fresh["clock"]["now"] = datetime(2026, 12, 6, 18, 0, tzinfo=tutor.TZ)
    run(ts.start_session(1))
    assert ts.steps(ts.active_session())[0]["kind"] == "teach"       # אין עדיין על מה לחזור


def test_sessions_follow_the_course_order_not_the_ingest_order(fresh):
    from app import tutor_rg
    # נקלט בסדר הפוך: היחידה האחרונה בקורס נקלטה ראשונה
    for i in (3, 2, 1):
        url = f"https://site.example/t{i}"
        uid, _ = tutor.save_unit("economics", f"נושא {i}", "transcript", f"תוכן {i} " * 60, url)
        tutor_rg.mark_processing("economics", "video", url, f"l{i}", f"נושא {i}")
    assert [u["title"] for u in ts.remaining_units("economics", set())] == \
        ["נושא 3", "נושא 2", "נושא 1"]
    changed = tutor_rg.set_order("economics", [
        {"url": f"https://site.example/t{i}", "position": i * 10} for i in (1, 2, 3)]
        + [{"url": "https://site.example/unknown", "position": 5}, {"url": 7, "position": 1}])
    assert changed == 3
    assert [u["title"] for u in ts.remaining_units("economics", set())] == \
        ["נושא 1", "נושא 2", "נושא 3"]
    assert tutor_rg.set_order("economics", [{"url": "https://site.example/t1", "position": 10}]) == 0


def site_course():
    """שיעור כפי שהוא רשום בדף הקורס: הסבר הפתיחה שני, ו'חלק ג' אחרי השאלות עליו."""
    from app import tutor_rg
    titles = ["יחידה 1 – תזוזות חלק א", "יחידה 1 – עקומת תמורה הסבר התחלתי",
              "שאלה על יתרון יחסי (פורמט א) – חלק 1", "שאלה על יתרון יחסי (פורמט א) – חלק 2",
              "יחידה 1 הסבר חלק ג (יתרון מוחלט ויחסי)"]
    for i, title in enumerate(titles):
        url = f"https://site.example/t{i}"
        tutor.save_unit("economics", title, "transcript", f"תוכן {i} " * 60, url)
        tutor_rg.mark_processing("economics", "video", url, "l1", title)
    order = [{"url": f"https://site.example/t{i}", "position": i * 10} for i in range(5)]
    tutor_rg.set_order("economics", order)
    return tutor_rg, order


def titles():
    return [u["title"].split("– ")[-1] if "פורמט" in u["title"] else u["title"]
            for u in ts.remaining_units("economics", set())]


def test_intro_goes_first_and_topics_can_be_moved_by_hand(fresh):
    rg, order = site_course()
    assert titles()[0] == "יחידה 1 – עקומת תמורה הסבר התחלתי"        # הסבר הפתיחה עלה לראש
    assert titles()[1] == "יחידה 1 – תזוזות חלק א"
    reply = run(tutor.quick(1, "הזיזי את הסבר חלק ג לפני פורמט א) – חלק 1"))
    assert reply.startswith("הזזתי") and titles() == [
        "יחידה 1 – עקומת תמורה הסבר התחלתי", "יחידה 1 – תזוזות חלק א",
        "יחידה 1 הסבר חלק ג (יתרון מוחלט ויחסי)", "חלק 1", "חלק 2"]
    assert rg.set_order("economics", order) == 0                     # דיווח חוזר לא דורס את השינויים
    assert titles()[0].endswith("הסבר התחלתי") and titles()[2].startswith("יחידה 1 הסבר חלק ג")
    assert "מתאים לכמה נושאים" in run(tutor.quick(1, "הזיזי את פורמט א אחרי תזוזות"))
    assert "לא מצאתי" in run(tutor.quick(1, "הזיזי את מונופול לפני תזוזות"))
    run(tutor.quick(1, "העבירי את תזוזות חלק א אחרי חלק 2"))
    assert titles()[-1] == "יחידה 1 – תזוזות חלק א"


def test_a_video_ingested_twice_is_taught_once(fresh):
    rg, _ = site_course()
    tutor.save_unit("economics", "שאלה על יתרון יחסי (פורמט א) – חלק 2", "transcript",
                    "תמלול שני של אותו סרטון " * 40, "https://site.example/t3")
    got = [u["title"] for u in ts.remaining_units("economics", set())]
    assert got.count("שאלה על יתרון יחסי (פורמט א) – חלק 2") == 1 and len(got) == 5


def test_questions_about_the_plan_size_are_answered_from_the_plan(fresh):
    course(n_units=6)
    run(ts.refresh())
    for text in ("כמה מפגשים יש לכל קורס", "כמה שעות צריך לכלכלה", "מתי אסיים את הקורס",
                 "האם אספיק לסיים עד הבחינה", "במצב כזה כמה מפגשים היו לכל קורס",
                 "כמה סהכ מפגשים יהיה לנו וכמה שבועות נלמד ?", "כמה סה\"כ שעות לימוד יהיו",
                 "מתי נסיים את התוכנית"):
        assert ts.is_plan_request(text), text
    assert not ts.is_plan_request("כמה זה 5 כפול 4")
    text = ts.plan_text()
    assert re.search(r"כלכלה: \d+ מפגשים · סיום \d\d/\d\d/\d\d", text)
    assert re.search(r"סה\"כ: \d+ מפגשים · כ-\d+ שעות לימוד · \d+ שבועות \(\d\d/\d\d/\d\d–", text)


def test_day_split_by_stated_times_or_equally(fresh):
    course(n_units=6, exam="economics")
    course(n_units=6, exam="accounting")
    course(n_units=4, exam="finance")
    # זמנים לכל קורס: היום מתחלק לפי היחס ביניהם, בסדר הקורסים
    reply = ts.set_schedule("ימי לימוד ראשון ושלישי 16:00-20:00, שעתיים כלכלה, שעה חשבונאות ושעה מימון")
    s = ts.settings()
    assert s["split"] == 3 and s["weighted"] and s["blocks"] == [106, 52, 52]   # 210 דק' נטו ביחס 2:1:1
    assert "כלכלה 106 דק'" in reply and "חשבונאות 52 דק'" in reply
    assert ts.slot_window(datetime(2026, 12, 6).date(), 2)[0].strftime("%H:%M") == "19:08"
    assert ts.slot_window(datetime(2026, 12, 6).date(), 2)[1].strftime("%H:%M") == "20:00"
    # שעות שבועיות: אותו יחס
    ts.set_schedule("6 שעות שבועיות כלכלה, 5 חשבונאות ו-5 מימון")
    s = ts.settings()
    assert s["blocks"] == [80, 65, 65] and s["split"] == 3 and f"{s['end']:%H:%M}" == "20:00"
    # זמנים בלי שעות ליום: אורך היום הוא הסכום
    ts.set_schedule("שעה וחצי כלכלה ושעה חשבונאות")
    s = ts.settings()
    assert f"{s['start']:%H:%M}-{s['end']:%H:%M}" == "16:00-18:45" and s["blocks"] == [90, 60]
    # המפגשים נבנים לפי החלק של כל קורס
    run(ts.refresh())
    rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' ORDER BY day, slot")
    first = [r for r in rows if r["day"] == rows[0]["day"]]
    assert [r["exam"] for r in first] == ["economics", "accounting"]
    assert first[0]["minutes"] <= s["nets"][0] and first[1]["minutes"] <= s["nets"][1] < s["nets"][0]
    # בלי זמנים: חלוקה שווה
    ts.set_schedule("16:00-20:00, שלושה קורסים בכל יום, חלוקה שווה")
    s = ts.settings()
    assert s["split"] == 3 and not s["weighted"] and len(set(s["blocks"])) == 1
    assert ts.is_schedule_request("6 שעות שבועיות כלכלה, 5 חשבונאות ו-5 מימון")
    assert ts.is_schedule_request("חלוקה שווה בין הקורסים")
    assert not ts.is_schedule_request("מה ההבדל בין כלכלה לחשבונאות")


def test_free_practice_and_next_unit_follow_the_course_and_the_lessons(fresh):
    """תרגול חופשי: קודם יחידות שכבר נלמדו במפגש, ואז לפי סדר הקורס; לא לפי סדר הקליטה."""
    from app import tutor_rg
    for i in (3, 2, 1):                                   # נקלט בסדר הפוך
        url = f"https://site.example/t{i}"
        uid, _ = tutor.save_unit("economics", f"נושא {i}", "transcript", f"תוכן {i} " * 60, url)
        tutor_rg.mark_processing("economics", "video", url, f"l{i}", f"נושא {i}")
        tutor._exec(
            "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
            "correct, explanation, verified, created_at) VALUES ('economics', ?, 'נ', 'mcq', "
            "'generated', ?, ?, 0, 'ה', 'calc', 'x')", (uid, f"שאלה על נושא {i}", json.dumps(["1", "2"])))
    tutor_rg.set_order("economics", [
        {"url": f"https://site.example/t{i}", "position": i * 10} for i in (1, 2, 3)])
    unit = lambda q: tutor._one("SELECT title FROM tutor_units WHERE id = ?", (q["unit_id"],))["title"]
    assert unit(tutor.pick_question("economics")) == "נושא 1"          # סדר הקורס, לא הקליטה
    assert tutor_teach._next_unit("economics")["title"] == "נושא 1"
    # נושא 2 נלמד במפגש: התרגול החופשי נשאר עליו ולא מקדים את נושא 1
    uid2 = tutor._one("SELECT id FROM tutor_units WHERE title = 'נושא 2'")["id"]
    tutor._exec("INSERT INTO tutor_plan_done (unit_id, at) VALUES (?, 'x')", (uid2,))
    assert unit(tutor.pick_question("economics")) == "נושא 2"
    assert tutor_teach._next_unit("economics")["title"] == "נושא 1"   # הבא שעוד לא נלמד


def test_weighted_day_keeps_sessions_inside_their_slot_when_a_course_ends(fresh):
    """חלוקה 2:1:1 וכלכלה נגמרה: חשבונאות עוברת גם לחלקים הקצרים, והמפגשים נבנים לפי הקצר."""
    course(n_units=8, exam="accounting")
    course(n_units=8, exam="finance")
    ts.set_schedule("16:00-20:00, שעתיים כלכלה, שעה חשבונאות ושעה מימון")
    s = ts.settings()
    assert s["weighted"] and s["blocks"][0] > s["blocks"][1]
    ts.rebuild()
    rows = sessions()
    for r in rows:                                        # מפגש בחלק 0 (הארוך) של חשבונאות: לא ארוך מהחלק הקצר
        assert r["minutes"] <= s["nets"][1] + 1, (r["slot"], r["minutes"])
    first = [r for r in rows if r["day"] == rows[0]["day"]]
    assert [r["exam"] for r in first] == ["accounting", "finance", "accounting"]


def test_old_question_plan_and_brief_defer_to_the_sessions(fresh):
    """כשיש מפגשים, 'תוכנית הלימודים' והבריף מדברים על המפגשים ולא על יעד שאלות יומי."""
    from app import tutor_exam
    course(n_units=6)
    tutor._exec("UPDATE tutor_exams SET target = 1, exam_date = '2027-03-08' WHERE code = 'economics'")
    assert "יעד יומי" in tutor_exam.plan_text()                      # עוד אין מפגשים
    run(ts.refresh())
    text = tutor_exam.plan_text()
    assert "🗓 תוכנית הלימודים" in text and "יעד יומי" not in text
    assert run(tutor.quick(1, "מה התוכנית לימודים שלי?")).startswith("🗓 תוכנית הלימודים")
    fresh["clock"]["now"] = datetime(2026, 12, 6, 9, 0, tzinfo=tutor.TZ)   # יום ראשון, יום לימוד
    ts.rebuild()
    assert tutor_exam.today_target_line().startswith("היום מפגש ב-18:00")
    assert "מפגשים: נלמדו 0 מתוך 6 יחידות, נשארו" in tutor.status_text()


def test_cards_step_makes_cards_from_the_sessions_units_first(fresh, monkeypatch):
    ids = course(n_units=6)
    made = []

    async def fake_generate(exam, unit):
        made.append(unit["id"]); return 1
    monkeypatch.setattr(tutor_teach, "_generate_cards", fake_generate)
    run(tutor_teach._more_cards("economics", units=[ids[4], ids[3]]))
    assert sorted(made) == sorted([ids[3], ids[4]])          # לא היחידות הראשונות בקורס


def test_session_titles_name_their_own_topic_and_lessons_start_fresh(fresh):
    """שיעור שנפרש על כמה מפגשים: כל מפגש עם הנושא שלו; מפגש כמעט מלא לא פותח שיעור חדש."""
    from app import tutor_exam, tutor_rg
    for i in range(12):
        url = f"https://site.example/u{i}"
        lesson = "l1" if i < 9 else "l2"
        tutor.save_unit("economics", f"יחידה {i + 1} – נושא מספר {i + 1} של הקורס", "transcript",
                        "הסבר " * 1200, url)
        tutor_rg.mark_processing("economics", "video", url, lesson, f"נושא {i}")
    tutor_rg.set_order("economics", [{"url": f"https://site.example/u{i}", "position": i}
                                     for i in range(12)])
    ts.rebuild()
    rows = sessions()
    titles = [r["title"] for r in rows]
    assert len(set(titles)) == len(titles), titles             # לא אותה כותרת שוב ושוב
    assert titles[0].startswith("כלכלה — שיעור 1 · נושא מספר 1")
    groups = tutor_exam.lesson_groups("economics")
    for r in rows:                                             # כל מפגש בתוך שיעור אחד
        assert len({groups[u] for u in json.loads(r["units"])}) == 1, r["title"]
    assert tutor_exam.short_title("שיעור 2 · סדרות תשלומים – מעע\"ס (FVF) וערך עתידי", 34) == \
        "שיעור 2 · סדרות תשלומים – מעע\"ס"



def test_plan_shows_lesson_number_and_part(fresh):
    from app import tutor_rg
    for i in range(10):
        url = f"https://site.example/p{i}"
        tutor.save_unit("economics", f"יחידה {i + 1} – נושא {i + 1}", "transcript", f"הסבר {i} " * 4000, url)
        tutor_rg.mark_processing("economics", "video", url, "l1" if i < 8 else "l2", f"נ{i}")
    tutor_rg.set_order("economics", [{"url": f"https://site.example/p{i}", "position": i}
                                     for i in range(10)])
    ts.rebuild()
    text = ts.plan_text(exam=tutor._one("SELECT * FROM tutor_exams WHERE code = 'economics'"))
    assert re.search(r"· שיעור 1 \(חלק 1/\d\) · \d+ דק'", text), text
    assert "שיעור 1 (חלק 2/2) + שיעור 2" in text
    # מפגש שנפתח ונעצר בלי שנלמד בו דבר: היחידות שלו חזרו לתור, והוא לא מזיז את המספור
    first = ts.next_planned()
    tutor._exec("UPDATE tutor_plan_sessions SET state = 'partial', finished_at = 'x' WHERE id = ?",
                (first["id"],))
    ts.rebuild()
    again = ts.plan_text(exam=tutor._one("SELECT * FROM tutor_exams WHERE code = 'economics'"))
    numbers = re.findall(r"שיעור 1 \(חלק (\d)/(\d)\)", again)
    assert numbers[0][0] == "1" and numbers[0][1] == re.search(r"חלק 1/(\d)", text).group(1), again


@pytest.mark.real_sizes
def test_unit_time_estimate_follows_the_video_and_caps_practice(fresh):
    unit = {"kind": "transcript", "chars": 9000}            # סרטון של כ-12 דק'
    assert ts._unit_cost(unit, 4, 0) == 13                    # 9 הסבר + 4 תרגול
    assert ts._unit_cost(unit, 20, 0) == 9 + ts.PRACTICE_CAP  # שאר השאלות בתרגול המרווח
    assert ts._unit_cost({"kind": "transcript", "chars": 1500}, 2, 0) == 6   # סרטון קצר: לא 6 דק' הסבר מינימום
    assert ts._unit_cost({"kind": "booklet", "chars": 500}, 0, 6) == 30      # תרגילי חוברת כמו שהם


@pytest.mark.real_sizes
def test_plan_adapts_to_the_real_pace(fresh):
    course(n_units=60)
    assert ts.pace() == (1.0, 0)
    ts.rebuild()
    before = len(sessions())
    for i in range(4):                                        # כל מפגש לקח חצי מהמתוכנן
        tutor._exec("INSERT INTO tutor_plan_sessions (exam, day, units, minutes, state, started_at, "
                    "finished_at) VALUES ('economics', '2026-12-01', '[]', 100, 'done', ?, ?)",
                    (f"2026-12-0{i + 1}T18:00:00", f"2026-12-0{i + 1}T18:55:00"))
    factor, n = ts.pace()
    assert n == 4 and factor == ts.PACE_MIN                  # 55/117 → לא פחות מהרצפה
    ts.rebuild()
    assert len(sessions()) < before


def test_day_range_in_schedule(fresh):
    ts.set_schedule("ראשון עד חמישי 16:00-20:00")
    assert ts.settings()["days"] == [6, 0, 1, 2, 3]
    ts.set_schedule("ימי לימוד שלישי-חמישי")
    assert ts.settings()["days"] == [1, 2, 3]
    ts.set_schedule("ראשון ורביעי 16:00 עד 20:00")                    # "עד" של שעות אינו טווח ימים
    assert ts.settings()["days"] == [6, 2]


@pytest.mark.real_sizes
def test_sessions_never_overrun_their_slot_and_big_units_take_several(fresh):
    ids = course(n_units=14)
    uid, _ = tutor.save_unit("economics", "חוברת תרגילים גדולה", "booklet", "תרגילים " * 50)
    for j in range(40):                                              # 200 דק' של תרגילים
        tutor._exec("INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, "
                    "created_at) VALUES ('economics', ?, 'נ', 'open', 'booklet', ?, 'x')",
                    (uid, f"תרגיל {j}"))
    course(n_units=6, exam="accounting")
    ts.set_schedule("ראשון ורביעי 16:00-18:30, שני קורסים בכל יום")
    ts.rebuild()
    rows = sessions()
    for r in rows:
        start, end = ts.slot_window(datetime.fromisoformat(r["day"]).date(), r["slot"])
        total = sum(st["minutes"] for st in ts.steps(r))
        assert total <= (end - start).seconds // 60, (r["title"], total)
    holding = [r for r in rows if uid in json.loads(r["units"])]
    assert len(holding) >= 4                                        # 200 דק' לא נספרות כמפגש אחד


def test_late_start_still_opens_the_first_course(fresh):
    """יום שמתחיל באיחור: החלק של כלכלה כבר עבר, אבל היום עדיין נפתח בכלכלה."""
    for code in ("economics", "accounting", "finance"):
        course(n_units=8, exam=code)
    ts.set_schedule("ימי לימוד ראשון עד חמישי 09:00-13:00, כלכלה 80 דקות, חשבונאות 65 דקות, מימון 65 דקות")
    fresh["clock"]["now"] = datetime(2026, 12, 21, 11, 0, tzinfo=tutor.TZ)   # שני, אחרי החלק הראשון
    ts.rebuild()
    by_clock = ts.next_planned()
    assert (by_clock["day"], by_clock["exam"]) == ("2026-12-21", "accounting")   # לפי השעון: חשבונאות
    first = ts.next_in_order()
    assert first["exam"] == "economics"                                      # לפי סדר הקורסים: כלכלה
    ts.activate(first)
    assert ts.active_session()["exam"] == "economics"
    assert ts.next_in_order()["exam"] == "accounting"                        # אחריה חשבונאות, ואז מימון
    assert ts.next_in_order(["economics", "accounting"])["exam"] == "finance"
    assert ts.next_in_order(["economics", "accounting", "finance"]) is not None   # הכול נלמד: פשוט הבא בתור
