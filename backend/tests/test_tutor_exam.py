"""סימולציות, תוכנית לימודים ומדד מוכנות. בלי רשת."""
import asyncio
import json
from datetime import timedelta

import pytest

from app import db, tutor, tutor_exam, tutor_rg


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db(); tutor.init_tables(); tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    sent = []

    async def fake_tg(method, payload):
        sent.append((method, payload))
        return {"ok": True, "result": {"message_id": len(sent)}}

    async def fake_long(chat_id, text):
        sent.append(("long", {"chat_id": chat_id, "text": text}))

    monkeypatch.setattr(tutor, "_tg", fake_tg)
    from app import features
    monkeypatch.setattr(features, "send_long", fake_long)
    return sent


def run(c):
    return asyncio.run(c)


def seed(exam="economics", lessons=4, per_lesson=6, correct=1):
    """שיעורים עם יחידה אחת וכמה שאלות בכל אחד. מחזיר את מזהי השאלות."""
    ids = []
    for l in range(lessons):
        url = f"https://x/courses/c/lessons/lesson-{l}/topic/t/"
        unit_id, _ = tutor.save_unit(exam, f"יחידה {l + 1} נושא", "transcript",
                                     f"תוכן שיעור {l} " * 30, source=url)
        tutor._exec("INSERT INTO tutor_rg_items (exam, kind, url, lesson, title, state) "
                    "VALUES (?, 'video', ?, ?, 't', 'done')", (exam, url, f"lesson-{l}"))
        for k in range(per_lesson):
            ids.append(tutor._exec(
                "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, "
                "options, correct, explanation, verified, created_at) VALUES (?, ?, 'נושא', "
                "'mcq', 'generated', ?, ?, ?, 'הסבר', 'calc', '2026-12-01')",
                (exam, unit_id, f"שאלה {l}-{k} ארוכה מספיק",
                 json.dumps(["1", "2", "3", "4", "5"]), correct)))
    return ids


def press(data):
    return tutor.handle_callback({"id": "c", "data": data,
                                  "message": {"chat": {"id": 1}, "message_id": 7}})


# ---------------------------------------------------------------- סימולציה

def test_simulation_full_flow(fresh):
    sent = fresh
    seed(lessons=5, per_lesson=6)
    assert run(tutor_exam.start_sim(1, "כלכלה")) == ""
    sim = tutor_exam.active_sim(1)
    assert sim["total"] == 20
    assert "20 שאלות" in sent[0][1]["text"] and "אין משוב" in sent[0][1]["text"]
    first = sent[1][1]
    assert "שאלה 1/20" in first["text"] and "נותרו 2:" in first["text"]
    assert first["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"ts:a:{sim['id']}:0:0"
    # פיזור על פני השיעורים
    units = {r["unit_id"] for r in tutor._rows(
        "SELECT q.unit_id FROM tutor_sim_items i JOIN tutor_questions q "
        "ON q.id = i.question_id WHERE i.sim_id = ?", (sim["id"],))}
    assert len(units) == 5

    # 14 נכונות, 5 שגויות, אחת מדולגת
    for pos in range(14):
        run(press(f"ts:a:{sim['id']}:{pos}:1"))
    assert "✔️ סימנת: ב" in [p for m, p in sent if m == "editMessageText"][-1]["text"]
    assert "נכון" not in sent[-1][1]["text"]                     # אין משוב באמצע
    for pos in range(14, 19):
        run(press(f"ts:a:{sim['id']}:{pos}:3"))
    run(press(f"ts:s:{sim['id']}:19"))                            # דילוג על האחרונה
    assert tutor_exam.active_sim(1) is not None
    assert "שאלה 20/20" in sent[-1][1]["text"]                    # חוזרת אליה
    run(press(f"ts:f:{sim['id']}"))
    assert "נשארו 1 שאלות" in sent[-1][1]["text"]
    run(press(f"ts:F:{sim['id']}"))

    assert tutor_exam.active_sim(1) is None
    result = sent[-1][1]["text"]
    assert "ציון: 70 (14/20) — עובר ✅" in result
    assert "בלי תשובה: 1" in result and "טעויות (6)" in result and "לפי שיעור" in result
    assert "לא ענית" in result
    # כל 20 נכנסו לחזרה המרווחת, והטעויות חוזרות מחר
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_reviews")["n"] == 20
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_reviews WHERE lapses = 1")["n"] == 6


def test_simulation_prefers_an_unused_official_exam(fresh):
    seed(lessons=3, per_lesson=10)
    unit_id, _ = tutor.save_unit("economics", "בחינת עבר — קיץ", "past_exam", "שאלון " * 80)
    official = [tutor._exec(
        "INSERT INTO tutor_questions (exam, unit_id, kind, origin, stem, options, correct, "
        "verified, created_at) VALUES ('economics', ?, 'mcq', 'past_exam', ?, ?, 0, "
        "'official', '2026-12-01')",
        (unit_id, f"שאלה רשמית {i} ארוכה", json.dumps(["א", "ב", "ג", "ד", "ה"])))
        for i in range(20)]
    run(tutor_exam.start_sim(1, "כלכלה"))
    sim = tutor_exam.active_sim(1)
    assert sim["source"] == f"past_exam:{unit_id}"
    used = [r["question_id"] for r in tutor._rows(
        "SELECT question_id FROM tutor_sim_items WHERE sim_id = ? ORDER BY pos", (sim["id"],))]
    assert used == official
    assert "בחינת עבר רשמית" in fresh[0][1]["text"]
    for pos in range(20):
        run(press(f"ts:a:{sim['id']}:{pos}:0"))
    assert "ציון: 100" in fresh[-1][1]["text"] and "בלי טעויות" in fresh[-1][1]["text"]
    # הבחינה הזאת כבר שימשה: הסימולציה הבאה מהמאגר
    run(tutor_exam.start_sim(1, "כלכלה"))
    assert tutor_exam.active_sim(1)["source"] == "bank"


def test_simulation_expires_and_blocks_pushes(fresh, monkeypatch):
    seed(lessons=2, per_lesson=6)
    run(tutor_exam.start_sim(1, "כלכלה"))
    sim = tutor_exam.active_sim(1)
    assert sim["total"] == 12                                   # מאגר קטן: מבחן קצר יותר
    minutes = (tutor.datetime.fromisoformat(sim["deadline"])
               - tutor.datetime.fromisoformat(sim["started_at"])).total_seconds() / 60
    assert minutes == 90                                        # 150 * 12/20

    async def ok():
        return True, ""

    async def free(a, b):
        return []
    now = tutor._now().replace(hour=10, minute=10)
    assert run(tutor.practice_push(ok, free, 1, now)) is False  # לא מפריעים באמצע מבחן

    tutor._exec("UPDATE tutor_sims SET deadline = ? WHERE id = ?",
                ((tutor._now() - timedelta(minutes=1)).isoformat(), sim["id"]))
    run(press(f"ts:a:{sim['id']}:0:1"))
    assert tutor_exam.active_sim(1) is None
    assert "הזמן נגמר" in fresh[-1][1]["text"]


def test_letter_answers_and_resume(fresh):
    seed(lessons=2, per_lesson=6)
    run(tutor_exam.start_sim(1, "כלכלה"))
    assert run(tutor.try_text_answer(1, "ב")) is True
    sim = tutor_exam.active_sim(1)
    assert tutor._one("SELECT answer FROM tutor_sim_items WHERE sim_id = ? AND pos = 0",
                      (sim["id"],))["answer"] == 1
    assert sim["current_pos"] == 1
    # "סימולציה" שוב ממשיך את הפתוחה ולא פותח חדשה
    assert run(tutor.quick(1, "סימולציה בכלכלה")) == ""
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_sims")["n"] == 1
    assert "ממשיכים" in fresh[-2][1]["text"]


def test_not_enough_questions():
    seed(lessons=1, per_lesson=4)
    assert "לא מספיק" in run(tutor_exam.start_sim(1, "כלכלה"))
    assert "אין עדיין מספיק" in run(tutor_exam.start_sim(1, ""))


# ---------------------------------------------------------------- תוכנית

def test_plan_counts_back_from_the_exam_date():
    ids = seed(lessons=4, per_lesson=25)                         # 100 שאלות
    today = tutor._today()
    tutor._exec("UPDATE tutor_exams SET exam_date = ? WHERE code = 'economics'",
                ((today + timedelta(days=60)).isoformat(),))
    exam = tutor.resolve_exam("כלכלה")
    p = tutor_exam.plan(exam)
    assert (p["days_left"], p["reserve"], p["unseen"], p["per_day"]) == (60, 10, 100, 2)
    assert p["pace"] == 0 and not p["on_track"]
    for qid in ids[:14]:                                         # 14 היום => 2 ביום בשבוע
        tutor.record_attempt(qid, 5)
    p = tutor_exam.plan(exam)
    assert p["unseen"] == 86 and p["new_today"] == 14 and p["on_track"]
    text = tutor_exam.plan_text()
    assert "יעד יומי: 2 שאלות חדשות" in text and "בקצב" in text
    assert "ממתינות לחומר" in text and "חשבונאות" in text
    assert "כיסוי: נגעת ב-1 מתוך 4 יחידות" in text
    assert "יעד היום" in tutor.brief_line()


def test_plan_flags_falling_behind():
    ids = seed(lessons=4, per_lesson=50)                         # 200 שאלות
    tutor._exec("UPDATE tutor_exams SET exam_date = ? WHERE code = 'economics'",
                ((tutor._today() + timedelta(days=20)).isoformat(),))
    tutor.record_attempt(ids[0], 5)
    text = tutor_exam.plan_text()
    assert "מאחור" in text and "⚠️" in text


# ---------------------------------------------------------------- מוכנות

def test_readiness_blends_accuracy_with_guessing_on_unseen():
    ids = seed(lessons=4, per_lesson=10)                         # 40 שאלות
    exam = tutor.resolve_exam("כלכלה")
    assert tutor_exam.readiness(exam)["predicted"] is None
    assert "עוד אין מספיק נתונים" in tutor_exam.readiness_text("כלכלה")
    for i, qid in enumerate(ids[:20]):                           # חצי מהחומר, 80% דיוק
        tutor.record_attempt(qid, 5 if i % 5 else 0)
    r = tutor_exam.readiness(exam)
    assert r["coverage"] == 0.5 and r["accuracy"] == 0.8
    assert r["predicted"] == 50                                  # 0.5*0.8 + 0.5*0.2
    assert r["untouched"] == 2
    text = tutor_exam.readiness_text("כלכלה")
    assert "ציון צפוי: ~50 — עוד לא" in text and "ההערכה גסה" in text


def test_readiness_prefers_simulation_scores(fresh):
    seed(lessons=4, per_lesson=6, correct=2)
    run(tutor_exam.start_sim(1, "כלכלה"))
    sim = tutor_exam.active_sim(1)
    for pos in range(sim["total"]):
        run(press(f"ts:a:{sim['id']}:{pos}:{2 if pos < 16 else 0}"))
    r = tutor_exam.readiness(tutor.resolve_exam("כלכלה"))
    assert r["sim_avg"] == 80 and r["sims"] == 1 and not r["official"]
    assert "ציון צפוי: ~80 — מוכן" in tutor_exam.readiness_text("כלכלה")


# ---------------------------------------------------------------- פקודות וקליטה

def test_quick_commands(monkeypatch):
    seed()
    async def no_llm(*a, **k):
        raise AssertionError("בלי מודל")
    monkeypatch.setattr(tutor, "_llm", no_llm)
    assert "מדד מוכנות" in run(tutor.quick(1, "כמה אני מוכן?"))
    assert "תוכנית הלימודים" in run(tutor.quick(1, "מה היעד להיום"))
    assert "תוכנית הלימודים" in run(tutor.quick(1, "תוכנית לימודים"))
    assert run(tutor.quick(1, "תזכירי לי את התוכנית לסופש")) is None


def test_official_exam_links_are_ingested_without_the_model(monkeypatch):
    spawned = []
    monkeypatch.setattr(tutor, "_spawn", lambda coro: (spawned.append(coro), coro.close()))
    ok = "https://www.new.isa.gov.il/images/x/economics_summer26.pdf"
    msg = run(tutor.quick(1, f"כלכלה {ok}"))
    assert "בחינת העבר" in msg and len(spawned) == 1
    assert run(tutor.quick(1, "https://evil.example/x.pdf")) is None
    assert len(spawned) == 1


def test_uploaded_past_exam_uses_the_answer_key(monkeypatch):
    async def fake_llm(prompt, max_tokens=4000):
        assert prompt.startswith("זה טקסט של שאלון")     # רק חילוץ, בלי יצירת שאלות
        return json.dumps([{"number": 1, "topic": "ביקוש", "stem": "מה יקרה למחיר כאשר...",
                            "options": ["א", "ב", "ג", "ד", "ה"], "correct": 3}])
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    monkeypatch.setattr(tutor, "pdf_pages", lambda raw: ("שאלון בחינה בכלכלה " * 30, []))
    msg = run(tutor.ingest(b"%PDF", "economics_2026.pdf", hint="בחינת עבר כלכלה"))
    assert "נקלטה בחינת עבר, 1 שאלות" in msg
    q = tutor._one("SELECT * FROM tutor_questions WHERE origin = 'past_exam'")
    assert q["correct"] == 3 and q["verified"] == "official"


def test_exam_file_without_caption_is_taken_as_a_past_exam(monkeypatch):
    doc = lambda name, caption=None: {"document": {"file_name": name, "file_id": "f"},
                                      **({"caption": caption} if caption else {})}
    for name in ("EconomicsExamQuestionnaireWinterB26.pdf", "accounting_winter25A.pdf",
                 "statisticsSummerB25.pdf", "economy_2026.pdf", "ACCOUNTING_SUMMER26.pdf"):
        assert tutor.wants(doc(name)), name
    assert tutor.wants(doc("קובץ בלי שם מיוחד.pdf"))                    # כל PDF בלי כיתוב נבדק מבפנים
    assert not tutor.wants(doc("economics.docx"))
    assert not tutor.wants(doc("accounting_winter25A.pdf", "תשמרי את זה במסמכים"))   # כיתוב אחר מנצח

    async def fake_llm(prompt, max_tokens=4000):
        assert prompt.startswith("זה טקסט של שאלון")
        return json.dumps([{"number": 1, "topic": "מאזן", "stem": "מהו ההון העצמי כאשר...",
                            "options": ["א", "ב", "ג", "ד", "ה"], "correct": 0}])
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    monkeypatch.setattr(tutor, "pdf_pages", lambda raw: ("טקסט של בחינה בלי שם הקורס " * 30, []))
    msg = run(tutor.ingest(b"%PDF", "accounting_winter25A.pdf", detect=True))
    assert "חשבונאות: נקלטה בחינת עבר, 1 שאלות" in msg
    assert "כבר קיימת" in run(tutor.ingest(b"%PDF", "accounting_winter25A.pdf", detect=True))


def test_course_comes_from_the_title_inside_the_file(monkeypatch):
    async def fake_llm(prompt, max_tokens=4000):
        return json.dumps([{"number": 1, "topic": "נ", "stem": "מה יקרה לתשואה כאשר...",
                            "options": ["א", "ב", "ג", "ד", "ה"], "correct": 1}])
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    monkeypatch.setattr(tutor, "pdf_pages", lambda raw: (
        "רשות ניירות ערך\nשאלון בחינה בסטטיסטיקה ומימון מועד א חורף 2025\n" + "שאלה על ריבית " * 40, []))
    msg = run(tutor.ingest(b"%PDF", "accounting_misnamed.pdf", detect=True))   # שם הקובץ מטעה, הכותרת קובעת
    assert "סטטיסטיקה ומימון: נקלטה בחינת עבר" in msg
    assert tutor._exam_from_header("שאלון הבחינה בחשבונאות - מועד קיץ")["code"] == "accounting"
    assert tutor._exam_from_header("בחינת רישוי בכלכלה")["code"] == "economics"
    assert tutor._exam_from_header("סתם טקסט בלי כותרת") is None
    # שם הרשות בראש העמוד דומה לשם של קורס אחר: מה שכתוב אחרי 'שאלון בחינה' קובע
    tutor._exec("UPDATE tutor_exams SET aliases = COALESCE(aliases || ',', '') || 'רשות ניירות ערך' "
                "WHERE code = 'accounting'")
    assert tutor._exam_from_header("רשות ניירות ערך\nשאלון בחינה בכלכלה מועד ב")["code"] == "economics"
    # כך נראה שאלון אמיתי של הרשות: הכותרת היא חשבונאות, וההוראות מזכירות בטעות כלכלה
    real = "גירסה 01\nמבחן\nבחשבונאות\nמועד 02/2024\nהמבחן בכלכלה נערך לפי חוק הסדרת העיסוק"
    assert tutor._exam_from_header(real)["code"] == "accounting"


def test_many_exam_files_get_one_opening_reply_and_one_summary(monkeypatch):
    from app import features
    import app.services.telegram as tg
    sent = []

    async def send(chat_id, text):
        sent.append(text)

    async def download(file_id):
        return b"%PDF" + file_id.encode()

    async def ingest(raw, name, hint="", source="upload", notify=None, detect=False):
        assert detect
        await asyncio.sleep(0.01)
        if "bad" in name:
            return "לא הצלחתי לחלץ מהקובץ מספיק טקסט."
        if "dup" in name:
            return "הבחינה הזאת כבר קיימת אצלי."
        course = "כלכלה" if "econ" in name else "חשבונאות"
        return f"📚 {course}: נקלטה בחינת עבר, 20 שאלות עם תשובה מהמפתח. 'סימולציה' תשתמש בה." + \
            (" 2 שאלות דולגו כי לא מצאתי להן תשובה במפתח." if "skip" in name else "")
    monkeypatch.setattr(tg, "send_telegram_message", send)
    monkeypatch.setattr(features, "_tg_download", download)
    monkeypatch.setattr(tutor, "ingest", ingest)
    monkeypatch.setattr(tutor, "BATCH_QUIET", 0.05)
    tutor._batches.clear()
    names = [f"economy_{i}.pdf" for i in range(5)] + ["accounting_skip.pdf", "accounting_1.pdf",
                                                      "exam_dup.pdf", "exam_bad.pdf"]

    async def go():
        await asyncio.gather(*[tutor._ingest_telegram(1, {"document": {"file_name": n, "file_id": n}})
                               for n in names])
        await asyncio.sleep(0.2)
    run(go())
    assert len(sent) == 2, sent                                    # פתיחה אחת וסיכום אחד, לא 9 הודעות
    assert "אפשר לשלוח את כל הקבצים" in sent[0]
    summary = sent[1]
    assert "סיימתי לעבור על 9 קבצים" in summary
    assert "כלכלה: 5 בחינות, 100 שאלות" in summary
    assert "חשבונאות: 2 בחינות, 40 שאלות" in summary and "2 שאלות דולגו" in summary
    assert "1 קבצים כבר היו" in summary and "exam_bad.pdf: לא הצלחתי" in summary
    assert not tutor._batches


def test_bare_pdf_is_judged_by_its_own_title_and_a_new_course_just_works(monkeypatch):
    async def fake_llm(prompt, max_tokens=4000):
        if not prompt.startswith("זה טקסט של שאלון"):
            return "none"                                           # סיווג לפי תוכן: לא יודע
        return json.dumps([{"number": 1, "topic": "נ", "stem": "מהי חובת הגילוי של היועץ כאשר...",
                            "options": ["א", "ב", "ג", "ד", "ה"], "correct": 2}])
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    pages = {}
    monkeypatch.setattr(tutor, "pdf_pages", lambda raw: (pages[raw], []))
    body = "\n".join(f"{i}. שאלה מספר {i} על הנושא" for i in range(1, 21))
    # קורס שלא היה קיים כשהקוד נכתב: מספיק שהוא מוגדר, והכותרת מתאימה לשמו
    tutor._exec("INSERT INTO tutor_exams (code, name, aliases, status, position) "
                "VALUES ('risk', 'ניהול סיכונים', 'סיכונים', 'active', 9)")
    pages[b"1"] = "רשות שוק ההון\nשאלון בחינה בניהול סיכונים - מועד א\n" + body
    assert "ניהול סיכונים: נקלטה בחינת עבר" in run(tutor.ingest(b"1", "scan0042.pdf", detect=True))
    pages[b"2"] = "חוזה שכירות בלתי מוגנת\n" + "הואיל והמשכיר הוא בעל הזכויות בדירה " * 30
    assert "לא מצאתי בקובץ כותרת של שאלון" in run(tutor.ingest(b"2", "economics.pdf", detect=True))
    pages[b"3"] = "שאלון בחינה בקורס שעוד לא הוגדר\n" + body
    msg = run(tutor.ingest(b"3", "x.pdf", detect=True))
    assert "לא זיהיתי לאיזה קורס" in msg and "כלכלה" in msg
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_units WHERE kind = 'past_exam'")["n"] == 1
