"""בדיקות למורה הפרטי. רצות בלי רשת: המודל, Gemini וטלגרם מוחלפים."""
import asyncio
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app import db, tutor

SAMPLE_PDF = os.getenv("TUTOR_SAMPLE_PDF", "")


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    db.init_db()
    tutor.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    sent = []

    async def fake_tg(method, payload):
        sent.append((method, payload))
        return {"ok": True, "result": {"message_id": len(sent)}}

    monkeypatch.setattr(tutor, "_tg", fake_tg)
    return sent


def run(coro):
    return asyncio.run(coro)


def add_mcq(exam="economics", correct=1, unit_id=1):
    return tutor._exec(
        "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
        "correct, explanation, verified, created_at) VALUES (?, ?, 'עקומת תמורה', 'mcq', "
        "'generated', 'שאלה לדוגמה ארוכה מספיק', ?, ?, 'הסבר', 'calc', '2026-11-30')",
        (exam, unit_id, json.dumps(["1", "2", "3", "4"]), correct))


# ---------------------------------------------------------------- חישוב

def test_safe_eval_arithmetic():
    assert tutor.safe_eval("100*1.05**3") == pytest.approx(115.7625)
    assert tutor.safe_eval("round((16-4)/3, 2)") == 4
    assert tutor.safe_eval("1,000 * 2") == 2000


@pytest.mark.parametrize("expr", ["__import__('os').system('ls')", "open('x')",
                                  "a + 1", "(1).real", "9**9**9", "[1][0]"])
def test_safe_eval_rejects_everything_else(expr):
    with pytest.raises(Exception):
        tutor.safe_eval(expr)


def test_calc_matches():
    assert tutor.calc_matches("100*1.05**3", "115.76 ₪") is True
    assert tutor.calc_matches("100*1.05**3", "110") is False
    assert tutor.calc_matches("2+2", "בין 3 ל-5") is None      # שני מספרים
    assert tutor.calc_matches("2+", "4") is None                # ביטוי פסול
    assert tutor.calc_matches("1250*2", "2,500") is True


# ---------------------------------------------------------------- FSRS

def test_fsrs_grows_with_spacing_and_resets_on_lapse():
    from datetime import date, timedelta
    from app import tutor_fsrs as f
    assert f.interval(10) == 10                       # ב-90% המרווח שווה ליציבות
    assert abs(f.retrievability(10, 10) - 0.9) < 1e-9
    day, row, intervals = date(2026, 12, 1), {}, []
    for _ in range(4):
        row = {**row, **f.schedule(row, 5, day)}
        intervals.append(row["interval_days"])
        day += timedelta(days=row["interval_days"])
    assert intervals[0] == 4 and intervals == sorted(set(intervals))   # 4, ואז גדל
    # הצלחה אחרי המתנה מלאה מחזקת יותר מהצלחה באותו יום
    early = f.review(10, 5, 0, 5)[0]
    on_time = f.review(10, 5, 10, 5)[0]
    late = f.review(10, 5, 30, 5)[0]
    assert early == 10 and on_time > 20 and late > on_time
    assert f.review(10, 5, 10, 3)[0] < on_time       # "בקושי" מחזק פחות
    lapsed = f.schedule(row, 0, day)
    assert lapsed["interval_days"] == 1 and lapsed["reps"] == 0
    assert lapsed["stability"] < row["stability"] and lapsed["difficulty"] > row["difficulty"]
    assert f.schedule({}, 0, day)["interval_days"] == 1


def test_fsrs_takes_over_sm2_state():
    from app import tutor_fsrs as f
    qid = add_mcq()
    tutor._exec("INSERT INTO tutor_reviews (question_id, ease, interval_days, reps, due) "
                "VALUES (?, 2.5, 6, 3, ?)", (qid, tutor._today().isoformat()))
    days = tutor.record_attempt(qid, 5)
    row = tutor._one("SELECT * FROM tutor_reviews WHERE question_id = ?", (qid,))
    assert days > 6 and row["stability"] > 6 and row["last_review"] == tutor._today().isoformat()
    assert f.from_sm2(1.3, 0) == (1.0, 9.0)


def test_review_never_scheduled_past_the_exam():
    qid = add_mcq()
    soon = (tutor._today() + timedelta(days=4)).isoformat()
    tutor._exec("UPDATE tutor_exams SET exam_date = ? WHERE code = 'economics'", (soon,))
    tutor._exec("INSERT INTO tutor_reviews (question_id, ease, interval_days, reps, due) "
                "VALUES (?, 2.6, 20, 5, '2026-01-01')", (qid,))
    assert tutor.record_attempt(qid, 5) == 3


def test_correct_after_hint_is_not_a_clean_pass():
    qid = add_mcq()
    tutor.record_attempt(qid, 5, hints=1)
    assert tutor._one("SELECT grade FROM tutor_attempts")["grade"] == 3


# ---------------------------------------------------------------- קטלוג

def test_catalog_and_aliases():
    codes = [e["code"] for e in tutor.exams()]
    assert len(codes) == 9 and codes[:3] == ["economics", "accounting", "finance"]
    assert tutor.resolve_exam("מיקרו - יח' 1 - עקומת תמורה")["code"] == "economics"
    assert tutor.resolve_exam("לימוד סטטיסטיקה ומימון")["code"] == "finance"
    assert tutor.resolve_exam("חוברת מקצועית א'")["code"] == "professional_a"
    assert tutor.resolve_exam("סתם קובץ") is None
    assert [e["code"] for e in tutor.exams() if e["target"]] == \
        ["economics", "accounting", "finance"]
    assert tutor._one("SELECT status FROM tutor_exams WHERE code='mortgage'")["status"] \
        == "on_hold"


def test_reseeding_keeps_user_changes():
    run(tutor.study_set_exam("כלכלה", date="2027-03-02"))
    tutor.init_tables()
    assert tutor._one("SELECT exam_date FROM tutor_exams WHERE code='economics'") \
        ["exam_date"] == "2027-03-02"


# ---------------------------------------------------------------- PDF

@pytest.mark.skipif(not SAMPLE_PDF or not Path(SAMPLE_PDF).exists(),
                    reason="אין קובץ דוגמה")
def test_scanned_pdf_yields_unique_original_pages():
    text, images = tutor.pdf_pages(Path(SAMPLE_PDF).read_bytes())
    assert text == ""
    assert len(images) == 21          # 22 עמודי PDF, 21 עמודים מקוריים
    assert len({data for data, _ in images}) == 21
    assert all(mime == "image/jpeg" for _, mime in images)


# ---------------------------------------------------------------- קליטה ויצירת שאלות

def test_ingest_booklet_keeps_only_verified_questions(monkeypatch):
    content = ("מיקרו - עקומת תמורה\n" + "שאלת תרגול: במשק שני מוצרים X ו-Y. " * 20)
    generated = [
        {"topic": "עלות אלטרנטיבית", "stem": "כמה עולה לייצר יחידת X במונחי Y?",
         "options": ["2", "4", "8", "16"], "correct": 1, "explanation": "16/4",
         "calc": "16/4"},
        {"topic": "חישוב שגוי", "stem": "שאלה שהחישוב שלה לא תואם לתשובה",
         "options": ["2", "4", "8", "16"], "correct": 0, "explanation": "", "calc": "16/4"},
        {"topic": "מילולית טובה", "stem": "מה קורה לעקומה כששיפור טכנולוגי חל בשני הענפים?",
         "options": ["זזה ימינה", "זזה שמאלה", "לא זזה", "הופכת לקו ישר"], "correct": 0,
         "explanation": "", "calc": None},
        {"topic": "מילולית שנויה במחלוקת", "stem": "שאלה שהפתרון השני לא מסכים איתה",
         "options": ["כן", "לא", "תלוי", "אף תשובה"], "correct": 2, "explanation": "",
         "calc": None},
    ]

    async def fake_llm(prompt, max_tokens=4000):
        if prompt.startswith("זה טקסט של חוברת"):
            return json.dumps([{"topic": "יתרון יחסי", "stem": "טענה. ענה נכון/לא נכון ונמק: ...",
                                "options": None}])
        if prompt.startswith("אתה כותב שאלות"):
            return "```json\n" + json.dumps(generated, ensure_ascii=False) + "\n```"
        if prompt.startswith("פתור את השאלה"):
            return "חישוב...\nתשובה: 1"
        raise AssertionError(prompt[:40])

    monkeypatch.setattr(tutor, "_llm", fake_llm)
    msg = run(tutor.ingest(content.encode(), "מיקרו - יחידה 1.txt"))
    assert "כלכלה" in msg
    qs = tutor._rows("SELECT * FROM tutor_questions ORDER BY id")
    assert [(q["origin"], q["topic"], q["verified"]) for q in qs] == [
        ("generated", "עלות אלטרנטיבית", "calc"),
        ("generated", "מילולית טובה", "second_pass"),
    ]
    # אותו קובץ שוב לא נקלט פעמיים
    assert "כבר קיים" in run(tutor.ingest(content.encode(), "מיקרו - יחידה 1.txt"))
    assert tutor.search_content("עקומת תמורה", "economics")


def test_ingest_scanned_pdf_goes_through_ocr(monkeypatch):
    monkeypatch.setattr(tutor, "pdf_pages", lambda raw: ("", [(b"a", "image/jpeg"),
                                                             (b"b", "image/jpeg")]))

    async def fake_ocr(images):
        return "חשבונאות - מאזן. " + "תרגיל: נתון מאזן בוחן של חברה. " * 10

    async def fake_llm(prompt, max_tokens=4000):
        if prompt.startswith("זה טקסט של חוברת"):
            return json.dumps([{"topic": "מאזן", "stem": "נתון מאזן בוחן. ערוך מאזן.",
                                "options": None}])
        return "[]"

    monkeypatch.setattr(tutor, "ocr_images", fake_ocr)
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    notes = []

    async def notify(m):
        notes.append(m)

    msg = run(tutor.ingest(b"%PDF", "x.pdf", hint="חוברת חשבונאות", notify=notify))
    assert "תרגילים מהחוברת: 1" in msg and "2 עמודים" in notes[0]
    q = tutor._one("SELECT * FROM tutor_questions")
    assert (q["exam"], q["kind"], q["origin"]) == ("accounting", "open", "booklet")


def test_unknown_exam_asks_for_caption(monkeypatch):
    async def fake_llm(prompt, max_tokens=4000):
        return "unknown"
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    msg = run(tutor.ingest(("טקסט כללי " * 30).encode(), "notes.txt"))
    assert "לא זיהיתי" in msg and not tutor._rows("SELECT * FROM tutor_units")


# ---------------------------------------------------------------- תרגול

def test_practice_round_with_buttons(fresh_db):
    sent = fresh_db
    unit_id, _ = tutor.save_unit("economics", "יחידה 1", "text", "תוכן " * 50)
    qid = add_mcq(correct=1, unit_id=unit_id)
    assert run(tutor.study_next("כלכלה")) == tutor.SENT
    method, payload = sent[-1]
    assert method == "sendMessage" and "ב. 2" in payload["text"]
    assert payload["reply_markup"]["inline_keyboard"][0][1]["callback_data"] == f"tq:a:{qid}:1"

    run(tutor.handle_callback({"id": "c", "data": f"tq:a:{qid}:1",
                               "message": {"chat": {"id": 1}, "message_id": 1}}))
    assert "✅" in sent[-1][1]["text"]
    assert tutor._session(1) is None
    review = tutor._one("SELECT * FROM tutor_reviews")
    assert review["reps"] == 1 and review["due"] > tutor._today().isoformat()
    # אין עוד שאלות חדשות, והחזרה רק מחר
    assert "כבר תורגלו" in run(tutor.study_next("כלכלה"))


def test_wrong_letter_by_text_and_requeue(fresh_db):
    sent = fresh_db
    qid = add_mcq(correct=1)
    q = tutor._one("SELECT * FROM tutor_questions WHERE id = ?", (qid,))
    run(tutor.send_question(1, q))
    assert run(tutor.try_text_answer(1, "שלום")) is False
    db.add_message(1, "assistant", "כמה זמן תימשך הפגישה?")
    assert run(tutor.try_text_answer(1, "ד")) is False      # השיחה המשיכה למשהו אחר
    run(tutor.send_question(1, q))
    assert run(tutor.try_text_answer(1, "ד")) is True
    assert "❌" in sent[-1][1]["text"] and "התשובה הנכונה: ב" in sent[-1][1]["text"]
    assert tutor._one("SELECT * FROM tutor_reviews")["lapses"] == 1
    assert run(tutor.try_text_answer(1, "ב")) is False       # אין כבר שאלה פתוחה


def test_due_reviews_come_before_new_questions():
    first, second = add_mcq(), add_mcq()
    tutor._exec("INSERT INTO tutor_reviews (question_id, due) VALUES (?, ?)",
                (second, tutor._today().isoformat()))
    assert tutor.pick_question("economics")["id"] == second
    assert tutor.pick_question("economics", exclude=second)["id"] == first


def test_on_hold_exam_and_missing_material():
    assert "בהמתנה" in run(tutor.study_next("משכנתאות"))
    assert "אין לי עדיין חומר" in run(tutor.study_next("אתיקה"))


# ---------------------------------------------------------------- תרגול יזום

def test_practice_push_rules(fresh_db):
    add_mcq(), add_mcq(), add_mcq()
    now = datetime(2026, 12, 1, 10, 10, tzinfo=tutor.TZ)

    async def ok():
        return True, ""

    async def blocked():
        return False, "שבת"

    async def free(a, b):
        return []

    async def busy(a, b):
        return [{"start": a, "end": b, "summary": "פגישה"}]

    assert run(tutor.practice_push(blocked, free, 1, now)) is False
    assert run(tutor.practice_push(ok, busy, 1, now)) is False
    assert run(tutor.practice_push(ok, free, 1, now.replace(hour=23))) is False
    assert run(tutor.practice_push(ok, free, 1, now)) is True
    # מרווח מינימלי
    assert run(tutor.practice_push(ok, free, 1, now + timedelta(hours=1))) is False
    assert run(tutor.practice_push(ok, free, 1, now + timedelta(hours=4))) is True
    # שתיים בלי מענה -> מניחים לו
    assert run(tutor.practice_push(ok, free, 1, now + timedelta(hours=8))) is False


def test_status_and_brief():
    add_mcq()
    tutor.save_unit("economics", "יחידה 1", "text", "תוכן " * 50)
    text = tutor.status_text()
    assert "🎯 כלכלה" in text and "הערכה" in text and "⏸ ייעוץ משכנתאות" in text
    assert "ממתין לחומר" in text
    assert "כלכלה בעוד" in tutor.brief_line()


def test_agent_stays_quiet_after_sending_a_question(fresh_db):
    unit_id, _ = tutor.save_unit("economics", "יחידה 1", "text", "תוכן " * 50)
    add_mcq(unit_id=unit_id)
    assert run(tutor.study_next("כלכלה")) == tutor.SENT
    assert tutor.consume_question_sent(1) is True
    assert tutor.consume_question_sent(1) is False       # פעם אחת בלבד
    assert "אין לי עדיין חומר" in run(tutor.study_next("אתיקה"))
    assert tutor.consume_question_sent(1) is False       # לא נשלחה שאלה


def test_quick_commands_bypass_the_model(fresh_db, monkeypatch):
    from app import tutor_rg
    tutor_rg.init_tables()

    async def no_llm(*a, **k):
        raise AssertionError("פקודה מהירה לא אמורה לקרוא למודל")
    monkeypatch.setattr(tutor, "_llm", no_llm)

    assert "קליטה מהאתר" in run(tutor.quick(1, "מה מצב הקליטה ?"))
    assert "קליטה מהאתר" in run(tutor.quick(1, "מה מצב קליטת השיעורים"))
    assert "מצב הלימודים" in run(tutor.quick(1, "מה מצב הלימודים?"))
    unit_id, _ = tutor.save_unit("economics", "יחידה 1", "text", "תוכן " * 50)
    add_mcq(unit_id=unit_id)
    assert run(tutor.quick(1, "תני לי שאלה")) == ""          # נשלחה עם כפתורים
    assert fresh_db[-1][0] == "sendMessage"
    assert "אין לי עדיין חומר" in run(tutor.quick(1, "תני לי שאלה בחשבונאות"))
    # לא פקודות לימוד: ממשיכות לסוכן
    assert run(tutor.quick(1, "מה מצב היומן שלי מחר")) is None
    assert run(tutor.quick(1, "תקבעי לי פגישה מחר בעשר")) is None
    assert run(tutor.quick(1, "יש לי שאלה על המשכנתא")) is None


def test_quick_start_and_stop_in_local_mode(monkeypatch):
    from app import tutor_rg
    tutor_rg.init_tables()
    monkeypatch.setattr(tutor_rg, "MODE", "local")
    assert "ביקשתי מהמחשב" in run(tutor.quick(1, "תתחילי לקלוט"))
    assert tutor_rg.local_command() == {"run": True}
    assert "לעצור" in run(tutor.quick(1, "תעצרי לקלוט"))
