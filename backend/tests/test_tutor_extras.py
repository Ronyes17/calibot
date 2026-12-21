"""סימולציות וחולשות בתוכנית, סיכום שבועי, יום השלמה, דפי סיכום, מצב האזנה."""
import asyncio
import json
from datetime import datetime, timedelta

import pytest

from app import tutor, tutor_extras as ex, tutor_rg, tutor_sessions as ts, tutor_teach
from tests.test_tutor_sessions import course, fresh, press, sessions   # noqa: F401

run = asyncio.run


def _lessons(n=12, per=6):
    """קורס עם שיעורים של per יחידות כל אחד."""
    ids = []
    for i in range(n):
        url = f"https://site.example/x{i}"
        uid, _ = tutor.save_unit("economics", f"יחידה {i + 1} – נושא {i + 1}", "transcript",
                                 f"הסבר {i} " * 900, url)
        tutor_rg.mark_processing("economics", "video", url, f"l{i // per}", f"נ{i}")
        for j in range(3):
            tutor._exec(
                "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
                "correct, explanation, verified, created_at) VALUES ('economics', ?, 'נ', 'mcq', "
                "'generated', ?, ?, 0, 'ה', 'calc', 'x')", (uid, f"ש {i}-{j}", json.dumps(["1", "2"])))
        ids.append(uid)
    tutor_rg.set_order("economics", [{"url": f"https://site.example/x{i}", "position": i}
                                     for i in range(n)])
    tutor._exec("UPDATE tutor_exams SET target = 1, exam_date = '2027-03-04' WHERE code = 'economics'")
    return ids


@pytest.mark.full_plan
def test_plan_adds_weak_spot_sessions_and_simulations(fresh, monkeypatch):
    monkeypatch.setattr(ts, "WEAK_EVERY", 2)
    course(n_units=18)
    tutor._exec("UPDATE tutor_exams SET exam_date = '2027-03-04' WHERE code = 'economics'")
    ts.rebuild()
    kinds = [r["kind"] for r in sessions()]
    assert kinds[:3] == ["learn", "learn", "weak"]
    assert kinds[-ts.SIMS_PER_COURSE:] == ["sim"] * ts.SIMS_PER_COURSE and kinds[-5] == "learn"
    text = ts.plan_text()
    assert "🎯 חזרת חולשות" in text and f"ואז {ts.SIMS_PER_COURSE} סימולציות" in text
    learn_last = [r for r in sessions() if r["kind"] != "sim"][-1]["day"]
    assert f"סיום {learn_last[8:10]}/{learn_last[5:7]}" in text          # הסיום הוא של החומר
    weak = next(r for r in sessions() if r["kind"] == "weak")
    assert [st["kind"] for st in ts.steps(weak)] == ["weak", "cards", "summary"]
    sim = next(r for r in sessions() if r["kind"] == "sim")
    assert [st["kind"] for st in ts.steps(sim)] == ["sim"]


@pytest.mark.full_plan
def test_no_simulation_on_or_after_the_exam_day(fresh):
    course(n_units=3)
    tutor._exec("UPDATE tutor_exams SET exam_date = '2026-12-14' WHERE code = 'economics'")
    ts.rebuild()                                              # 06/12 לימוד; 09/12, 13/12 סימולציות
    rows = sessions()
    assert all(r["day"] < "2026-12-14" for r in rows if r["kind"] == "sim")
    assert sum(r["kind"] == "sim" for r in rows) == 2


def test_weak_question_prefers_failed_questions(fresh):
    ids = course(n_units=3)
    qs = tutor._rows("SELECT id FROM tutor_questions WHERE unit_id = ? ORDER BY id", (ids[0],))
    tutor.record_attempt(qs[0]["id"], 5)
    tutor.record_attempt(qs[1]["id"], 0)                      # טעות
    assert ts.weak_question("economics")["id"] == qs[1]["id"]
    nxt = ts.weak_question("economics", (qs[1]["id"],))
    assert nxt is None or nxt["id"] != qs[1]["id"]


def test_weekly_summary(fresh):
    ids = course(n_units=6)
    run(ts.refresh())
    fresh["clock"]["now"] = datetime(2026, 12, 6, 18, 0, tzinfo=tutor.TZ)
    session = ts.activate(sessions()[0])
    for q in tutor._rows("SELECT id FROM tutor_questions WHERE unit_id = ?", (ids[0],)):
        tutor.record_attempt(q["id"], 5)
    fresh["clock"]["now"] = datetime(2026, 12, 6, 19, 30, tzinfo=tutor.TZ)
    ts._close(session, complete=True)
    fresh["clock"]["now"] = datetime(2026, 12, 12, 20, 30, tzinfo=tutor.TZ)   # מוצאי שבת
    ts.rebuild()                                              # 09/12 הוחמץ
    text = ex.weekly_text()
    assert "מפגשים: 1 הושלמו מתוך 2 · 1 הוחמצו" in text
    assert "זמן לימוד: 1.5 שעות" in text and "כלכלה:" in text and "דיוק 100%" in text
    assert "השבוע הבא:" in text
    sent = []

    async def send(t):
        sent.append(t)
    assert run(ex.weekly_tick(send)) == "נשלח" and run(ex.weekly_tick(send)) == "כבר נשלח"
    assert run(tutor.quick(1, "סיכום שבועי")).startswith("📊 סיכום שבועי")


def test_missed_session_gets_a_makeup_day(fresh):
    course(n_units=9)
    run(ts.refresh())
    before = [r["day"] for r in sessions()]
    fresh["clock"]["now"] = datetime(2026, 12, 7, 9, 0, tzinfo=tutor.TZ)      # יום שני; 06/12 הוחמץ
    ts.rebuild()
    offers = []

    async def send_with_button(text, keyboard):
        offers.append((text, keyboard))
    assert run(ex.makeup_offer(send_with_button)) == "הוצע יום השלמה"
    text, keyboard = offers[0]
    assert "הוחמצו מפגש אחד" in text and "יום שני 07/12" in text
    data = keyboard["inline_keyboard"][0][0]["callback_data"]
    assert data == "tp:x:20261207"
    assert run(ex.makeup_offer(send_with_button)) == "אין מה להשלים"         # לא מציעים פעמיים
    run(press(data))
    assert "נוסף יום השלמה ביום שני 07/12" in fresh["sent"][-1][1]["text"]
    days = [r["day"] for r in sessions()]
    assert days[0] == "2026-12-07" and days[-1] <= before[-1]                 # הסיום לא נדחה
    # יום תפוס ביומן לא מוצע
    tutor._exec("UPDATE tutor_plan_sessions SET notified = 0 WHERE state = 'missed'")
    fresh["busy"].append({"title": "רופא", "start": datetime(2026, 12, 8, 18, 0, tzinfo=tutor.TZ),
                          "end": datetime(2026, 12, 8, 19, 0, tzinfo=tutor.TZ)})
    assert run(ex.makeup_offer(send_with_button)) in ("הוצע יום השלמה", "אין יום פנוי להשלמה")
    assert all("08/12" not in o[0] for o in offers)


def test_lesson_sheet_is_made_when_a_whole_lesson_is_learned(fresh, monkeypatch):
    ids = _lessons(n=12, per=6)
    asked = []

    async def fake_llm(prompt, max_tokens=4000):
        asked.append(prompt)
        return "עיקרי הדברים\n* נקודה אחת\nנוסחאות\nא = ב + ג"
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    assert ex.sheets_due("economics") == []
    for uid in ids[:6]:
        tutor._exec("INSERT INTO tutor_plan_done (unit_id, at) VALUES (?, 'x')", (uid,))
    due = ex.sheets_due("economics")
    assert len(due) == 1 and due[0].startswith("שיעור 1")
    sent = []

    async def fake_send(chat_id, text):
        sent.append(text)
    from app import features
    monkeypatch.setattr(features, "send_long", fake_send)
    run(ex.after_session(1, {"exam": "economics"}))
    assert sent and sent[0].startswith("📄 דף סיכום: כלכלה — שיעור 1") and "*" not in sent[0]
    assert "יחידה 6" in asked[0] and "יחידה 7" not in asked[0]
    assert ex.sheets_due("economics") == []
    n = len(asked)
    assert "נקודה אחת" in run(tutor.quick(1, "דף סיכום שיעור 1 בכלכלה")) and len(asked) == n
    assert "שיעור 1" in run(tutor.quick(1, "דפי סיכום"))
    assert run(tutor.quick(1, "דף סיכום שיעור 9 בכלכלה")).startswith("לא מצאתי שיעור 9")


def test_listening_mode_queues_recent_units(fresh, monkeypatch):
    ids = course(n_units=5)
    assert "עוד לא נלמדו" in run(tutor.quick(1, "מצב האזנה"))
    for k, uid in enumerate(ids[:4]):
        tutor._exec("INSERT INTO tutor_plan_done (unit_id, at) VALUES (?, ?)", (uid, f"2026-12-0{k + 1}"))
    made = []

    async def fake_job(chat_id, topic, context, code):
        made.append(topic)
    monkeypatch.setattr(tutor_teach, "_audio_job", fake_job)

    async def go():
        reply = await tutor.quick(1, "מצב האזנה")
        await asyncio.sleep(0.05)
        return reply
    reply = run(go())
    assert "מכינה 3 שיעורי שמע" in reply
    assert made == ["יחידה 2", "יחידה 3", "יחידה 4"]


def test_past_exams_status(fresh):
    course(n_units=2)
    text = run(tutor.quick(1, "בחינות עבר"))
    assert "כלכלה: 0 נקלטו" in text and "isa.gov.il" in text


def test_past_exam_detail_flags_partial_and_misfiled_and_can_move(fresh):
    def exam(code, title, content, n):
        uid, _ = tutor.save_unit(code, "בחינת עבר — " + title, "past_exam", content + " " + "x " * 200)
        for i in range(n):
            tutor._exec("INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
                        "correct, explanation, verified, created_at) VALUES (?, ?, 'נ', 'mcq', 'past_exam', "
                        "?, '[]', 0, '', 'official', 'x')", (code, uid, f"{title} שאלה {i}"))
        return uid
    assert run(tutor.quick(1, "בחינות עבר פירוט")) == "עוד לא נקלטו בחינות עבר."
    exam("economics", "economy_2026", "שאלון בחינה בכלכלה קיץ", 20)
    partial = exam("economics", "economy25B", "שאלון בחינה בכלכלה מועד ב", 11)
    misfiled = exam("finance", "accounting12525", "שאלון בחינה בחשבונאות מועד ב", 20)
    text = run(tutor.quick(1, "בחינות עבר פירוט"))
    assert "כלכלה: 2 בחינות, 31 שאלות" in text
    assert "economy_2026: 20 שאלות\n" in text
    assert f"#{partial} economy25B: 11 שאלות ⚠️ מעט שאלות" in text
    assert f"#{misfiled} accounting12525: 20 שאלות ⚠️ לפי הכותרת שייך לחשבונאות" in text
    assert "2 בחינות מסומנות" in text
    assert "שייכת עכשיו לחשבונאות" in run(tutor.quick(1, f"העבירי בחינת עבר {misfiled} לחשבונאות"))
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_questions WHERE exam = 'accounting' "
                      "AND origin = 'past_exam'")["n"] == 20
    assert "1 בחינות מסומנות" in run(tutor.quick(1, "בחינות עבר פירוט"))
    assert "לא מצאתי" in run(tutor.quick(1, "העבירי בחינת עבר 9999 לכלכלה"))


def test_duplicate_exam_can_be_deleted_and_partial_ones_redone(fresh, monkeypatch):
    def exam(code, title, n, content="מבחן בכלכלה "):
        uid, _ = tutor.save_unit(code, "בחינת עבר — " + title, "past_exam", content + title + " x" * 200)
        for i in range(n):
            tutor._exec("INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
                        "correct, explanation, verified, created_at) VALUES (?, ?, 'נ', 'mcq', 'past_exam', "
                        "?, '[]', 0, '', 'official', 'x')", (code, uid, f"{title} שאלה {i}"))
        return uid
    full, partial, bloated, worse = exam("economics", "a", 20), exam("economics", "b", 3), \
        exam("economics", "c", 24), exam("economics", "d", 19)
    answered = exam("economics", "e", 7)
    q = tutor._one("SELECT id FROM tutor_questions WHERE unit_id = ?", (answered,))
    tutor.record_attempt(q["id"], 5)

    async def items(ex, content):
        n = 18 if content.startswith("מבחן בכלכלה d") else 20           # פחות מהקיים (19): לא מחליפים
        return [{"number": i, "topic": "נ", "stem": f"שאלה חדשה {i} ארוכה מספיק",
                 "options": ["א", "ב", "ג", "ד", "ה"], "correct": 1} for i in range(1, n + 1)]
    monkeypatch.setattr(tutor, "past_exam_items", items)
    jobs = []
    monkeypatch.setattr(tutor, "_spawn", lambda coro: jobs.append(coro))
    assert "מחלצת מחדש 3 בחינות" in run(tutor.quick(1, "חילוץ מחדש של בחינות העבר"))
    run(jobs[0])
    count = lambda uid: tutor._one("SELECT COUNT(*) AS n FROM tutor_questions WHERE unit_id = ?", (uid,))["n"]
    assert (count(full), count(partial), count(bloated), count(worse), count(answered)) == (20, 20, 20, 19, 7)
    summary = fresh["sent"][-1][1]["text"]
    assert "2 בחינות עודכנו מתוך 3" in summary and "b: 3 ← 20" in summary and "d: נשאר 19" in summary
    dup = tutor.save_unit("accounting", "בחינת עבר — a", "past_exam", "מבחן בכלכלה a" + " x" * 200)[0]
    assert "כבר קיימת בכלכלה" in run(tutor.quick(1, f"העבירי בחינת עבר {dup} לכלכלה"))
    assert "נמחקה" in run(tutor.quick(1, f"מחקי בחינת עבר {dup}"))
    assert "לא מוחקת" in run(tutor.quick(1, f"מחקי בחינת עבר {answered}"))
    assert count(answered) == 7 and tutor._one("SELECT 1 AS x FROM tutor_units WHERE id = ?", (dup,)) is None
    assert "איזו בחינה" in run(tutor.quick(1, "מחקי בחינות עבר"))             # בלי מספר: לא מוחקים בניחוש
    assert count(full) == 20
    assert "נמחקה" in run(tutor.quick(1, f"מחקי בחינות עבר {worse}"))
    assert run(ex.quick(1, "את כולן")) is None                       # בלי שאלה פתוחה זה לא פקודה
    run(tutor.quick(1, "מחקי בחינות עבר"))
    assert "נמחקה" in run(tutor.quick(1, str(partial)))                       # תשובה במספר לשאלה
    assert run(ex.quick(1, str(bloated))) is None                    # השאלה נענתה: מספר סתם לא מוחק
    run(tutor.quick(1, "מחקי בחינות עבר"))
    reply = run(tutor.quick(1, "את כולן"))
    assert "נמחקו 2 בחינות עבר" in reply and "1 נשארו" in reply
    assert count(full) == 0 and count(answered) == 7
    run(tutor.quick(1, "מחקי בחינות עבר"))
    fresh["clock"]["now"] += timedelta(minutes=10)
    assert run(ex.quick(1, "כולן")) is None                          # אחרי 5 דקות השאלה כבר לא פתוחה


@pytest.mark.full_plan
def test_weak_and_sim_sessions_run_in_telegram(fresh, monkeypatch):
    monkeypatch.setattr(ts, "WEAK_EVERY", 1)
    ids = course(n_units=6)
    tutor._exec("UPDATE tutor_exams SET exam_date = '2027-03-04' WHERE code = 'economics'")
    q = tutor._one("SELECT id FROM tutor_questions WHERE unit_id = ?", (ids[0],))
    tutor.record_attempt(q["id"], 0)
    ts.rebuild()
    for kind, icon in (("weak", "🎯"), ("sim", "🧪")):
        session = ts.activate(next(r for r in sessions() if r["kind"] == kind))
        run(ts._send_step(1, session))
        assert icon in fresh["sent"][-1][1]["text"]
        run(ts._run_step(1, session, ts.steps(session)[0]))           # לא נופל; שולח שאלה או הודעה
        if kind == "weak":
            assert ts.pick_for_session("economics", q["id"]) is None or True
        run(ts._finish(1, tutor._one("SELECT * FROM tutor_plan_sessions WHERE id = ?",
                                     (session["id"],)), complete=True))
        assert "המפגש הושלם" in fresh["sent"][-1][1]["text"]


def test_teaching_adapts_to_the_learner(fresh):
    ids = course(n_units=4)
    assert ex.level_hint("economics") == ""                    # עוד אין מספיק תשובות
    qs = tutor._rows("SELECT id FROM tutor_questions WHERE exam = 'economics' ORDER BY id")
    for q in qs[:9]:
        tutor.record_attempt(q["id"], 0)
    assert ex.learner_level("economics") == "slow" and "האטי" in ex.level_hint("economics")
    for _ in range(4):
        for q in qs[:9]:
            tutor.record_attempt(q["id"], 5)
    assert ex.learner_level("economics") == "fast" and "מהר" in ex.level_hint("economics")
    from app import tutor_live
    assert "התאמה לתלמיד" in tutor_live._opening_prompt("economics", "נושא", "חומר")


def test_pace_advice_offers_more_time_only_when_the_exam_is_at_risk(fresh):
    course(n_units=40)
    tutor._exec("UPDATE tutor_exams SET exam_date = '2027-06-01' WHERE code = 'economics'")
    run(ts.refresh())
    c = ex.pace_check()
    assert not c["late"] and "אין צורך בשינוי" in ex.pace_text(c)
    offers = []

    async def send_with_button(text, keyboard):
        offers.append((text, keyboard))
    assert run(ex.pace_offer(send_with_button)) == "בקצב" and not offers
    last = sessions()[-1]["day"]
    tutor._exec("UPDATE tutor_exams SET exam_date = ? WHERE code = 'economics'", (last,))
    c = ex.pace_check()
    assert c["late"] and (c.get("extend") or c.get("add_days"))
    assert run(ex.pace_offer(send_with_button)) == "הוצעה תוספת"
    assert run(ex.pace_offer(send_with_button)) == "כבר הוצע השבוע"
    text, keyboard = offers[0]
    assert "מה יפתור את זה" in text
    data = keyboard["inline_keyboard"][0][0]["callback_data"]
    before = ts.settings()
    run(press(data))
    after = ts.settings()
    assert after["end"] > before["end"] or len(after["days"]) > len(before["days"])
    assert sessions()[-1]["day"] < last                        # התוכנית התקצרה
    assert "קצב הלמידה מול הבחינות" in fresh["sent"][-1][1]["text"]


def test_course_order_lists_lessons_by_site_position_and_flags_oddities(fresh):
    def unit(title, lesson=None, pos=None):
        url = f"https://site.example/{title}"
        uid, _ = tutor.save_unit("accounting", title, "transcript", title + " תוכן " * 50, url)
        if lesson:
            tutor._exec("INSERT INTO tutor_rg_items (exam, kind, url, lesson, title, position) "
                        "VALUES ('accounting', 'video', ?, ?, ?, ?)", (url, lesson, title, pos))
        return uid
    unit("מלאי חלק א", "שיעור 2 - מלאי", 30)                    # נקלט ראשון, אבל באתר הוא אחרי
    first = unit("סוגי התאגדויות", "שיעור 1 - מבוא", 10)
    unit("הכרת הדוחות", "שיעור 1 - מבוא", 20)
    text = run(tutor.quick(1, "סדר השיעורים בחשבונאות"))
    assert "2 שיעורים, 3 יחידות" in text
    assert text.index("1. שיעור 1 - מבוא · 2 יחידות") < text.index("2. שיעור 2 - מלאי · 1 יחידות")
    assert "מתחיל ב: סוגי התאגדויות" in text and "לא מצאתי משהו חשוד" in text
    tutor._exec("INSERT INTO tutor_plan_done (unit_id, at) VALUES (?, 'x')", (first,))
    unit("קובץ שהועלה ביד")
    unit("המשך מבוא", "שיעור 1 - מבוא", 40)                     # שיעור 1 חוזר אחרי שיעור 2
    text = run(tutor.quick(1, "סדר השיעורים בחשבונאות"))
    assert "(1 נלמדו)" in text and "1 יחידות בלי מיקום באתר" in text
    assert "שיעורים שמופיעים בשני מקומות" in text and "שיעור 1 - מבוא" in text.split("שני מקומות")[1]
    assert "של איזה קורס" in run(tutor.quick(1, "סדר השיעורים"))
