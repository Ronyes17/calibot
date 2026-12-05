"""שיעור סוקרטי, אבחון, הסבר חוזר, שיעור שמע וכרטיסיות. בלי רשת."""
import asyncio
import json

import pytest

from app import db, tutor, tutor_rg, tutor_teach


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


def unit(title="יחידה 1 – עקומת התמורה", exam="economics",
         body="עקומת התמורה מתארת את צירופי התפוקה האפשריים. עלות אלטרנטיבית היא הוויתור. "):
    uid, _ = tutor.save_unit(exam, title, "transcript", body * 12)
    return uid


def mcq(uid, correct=1, exam="economics"):
    return tutor._exec(
        "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
        "correct, explanation, verified, created_at) VALUES (?, ?, 'נושא', 'mcq', "
        "'generated', 'שאלה ארוכה מספיק לבדיקה', ?, ?, 'הסבר', 'calc', '2026-12-01')",
        (exam, uid, json.dumps(["1", "2", "3", "4", "5"]), correct))


def script(monkeypatch, replies):
    """מודל מזויף: מחזיר את התשובות לפי הסדר ושומר את הפרומפטים."""
    prompts, queue = [], list(replies)

    async def fake_llm(prompt, max_tokens=4000):
        prompts.append(prompt)
        return queue.pop(0) if queue else None
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    return prompts


def user_says(text):
    """כמו ה-webhook: quick קודם, ואז ההודעה נרשמת בהיסטוריה."""
    reply = run(tutor.quick(1, text))
    db.add_message(1, "user", text)
    return reply


# ---------------------------------------------------------------- שיעור

def test_socratic_lesson_runs_turn_by_turn(fresh, monkeypatch):
    unit()
    prompts = script(monkeypatch, [
        "היום נלמד על עקומת התמורה. היא מראה מה אפשר לייצר. מה קורה כשמייצרים יותר X?",
        "כמעט. מוותרים על Y, זו העלות האלטרנטיבית. אז מהי עלות אלטרנטיבית?",
        "מדויק. לסיכום: שלוש נקודות.\n[סוף]",
    ])
    assert user_says("תלמדי אותי על עקומת התמורה") == ""
    assert fresh[-1][1]["text"].startswith("🎓 היום נלמד")
    assert "חומר הקורס" in prompts[0] and "עלות אלטרנטיבית היא הוויתור" in prompts[0]
    assert tutor_teach._state(1)["topic"] == "עקומת התמורה"

    # תשובה חופשית, גם ארוכה, חוזרת לשיעור ולא לסוכן
    long_answer = "אני חושב שכשמייצרים יותר X אז אפשר לייצר גם יותר Y כי המשק גדל " * 2
    assert user_says(long_answer) == ""
    assert "רון: אני חושב" in prompts[1] and "ניקול: היום נלמד" in prompts[1]
    assert user_says("הוויתור על המוצר האחר") == ""
    assert "סיימנו את השיעור" in fresh[-1][1]["text"] and "[סוף]" not in fresh[-1][1]["text"]
    assert tutor_teach._state(1) is None
    assert user_says("מה שלומך") is None                 # השיעור נגמר: חוזר לסוכן


def test_lesson_does_not_hijack_other_conversation(fresh, monkeypatch):
    unit()
    script(monkeypatch, ["צעד ראשון. שאלה?"])
    user_says("תלמדי אותי על עקומת התמורה")
    db.add_message(1, "assistant", "קבעתי לך פגישה מחר בעשר. לאשר?")
    assert user_says("כן") is None                       # ההודעה האחרונה אינה של השיעור
    # בקשה לעוזרת באמצע שיעור עוברת לסוכן, והשיעור נשאר פתוח
    db.add_message(1, "assistant", "[שיעור] צעד ראשון. שאלה?")
    assert user_says("תקבעי לי פגישה עם דני מחר בעשר בבוקר במשרד") is None
    assert tutor_teach._state(1) is not None
    # ופקודות לימוד רגילות ממשיכות לעבוד באמצע שיעור
    db.add_message(1, "assistant", "[שיעור] צעד ראשון. שאלה?")
    assert "מצב הלימודים" in user_says("מה מצב הלימודים")


def test_lesson_stop_resume_and_missing_topic(fresh, monkeypatch):
    unit()
    script(monkeypatch, ["צעד ראשון. מה דעתך?"])
    assert "לא מצאתי" in user_says("תלמדי אותי על פיזיקה קוונטית")
    assert tutor_teach._state(1) is None
    assert user_says("תלמדי אותי") == ""                  # בלי נושא: היחידה הבאה בקורס
    assert tutor_teach._state(1)["topic"] == "יחידה 1 – עקומת התמורה"
    db.add_message(1, "assistant", "משהו אחר")
    assert user_says("נמשיך בשיעור") == ""
    assert "איפה שעצרנו" in fresh[-1][1]["text"] and "צעד ראשון" in fresh[-1][1]["text"]
    assert "סגרנו" in user_says("מספיק")
    assert tutor_teach._state(1) is None


def test_busy_model_keeps_the_lesson(fresh, monkeypatch):
    unit()
    script(monkeypatch, ["צעד ראשון. שאלה?", None, "ממשיכים. שאלה שנייה?"])
    user_says("תלמדי אותי על עקומת התמורה")
    user_says("תשובה ראשונה")
    assert "עמוס" in fresh[-1][1]["text"]
    assert user_says("תשובה ראשונה") == ""
    assert "ממשיכים" in fresh[-1][1]["text"]


# ---------------------------------------------------------------- הסבר חוזר

def test_explain_back(fresh, monkeypatch):
    unit()
    prompts = script(monkeypatch, ["✔ נכון: ...\n✘ לא מדויק: אין\n➕ חסר: ...\nהבנה: 4\nשאלה?"])
    assert user_says("אני רוצה להסביר את עקומת התמורה") == ""
    assert "הסבר לי את «עקומת התמורה»" in fresh[-1][1]["text"]
    assert user_says("עקומת התמורה מראה כמה אפשר לייצר משני מוצרים עם המשאבים שיש") == ""
    assert "ההסבר של רון:\nעקומת התמורה מראה" in prompts[0]
    assert "הבנה: 4" in fresh[-1][1]["text"]
    assert tutor_teach._state(1) is None


# ---------------------------------------------------------------- אבחון ויומן

def press(data):
    return tutor.handle_callback({"id": "c", "data": data,
                                  "message": {"chat": {"id": 1}, "message_id": 5}})


def test_wrong_answer_offers_diagnosis(fresh, monkeypatch):
    uid = unit(); qid = mcq(uid, correct=1)
    prompts = script(monkeypatch, ["המלכודת: ...\nהכלל: ...\nבפעם הבאה: ..."])
    q = tutor._one("SELECT * FROM tutor_questions WHERE id = ?", (qid,))
    run(tutor.send_question(1, q))
    run(press(f"tq:a:{qid}:3"))
    rows = fresh[-1][1]["reply_markup"]["inline_keyboard"]
    assert rows[0][0]["callback_data"] == f"tq:w:{qid}:3"
    run(press(f"tq:w:{qid}:3"))
    assert "רון בחר: ד. 4" in prompts[0] and "התשובה הנכונה: ב. 2" in prompts[0]
    assert fresh[-1][1]["text"].startswith("🔍 המלכודת")
    # תשובה נכונה: בלי כפתור אבחון
    q2 = tutor._one("SELECT * FROM tutor_questions WHERE id = ?", (mcq(uid, correct=1),))
    run(tutor.send_question(1, q2))
    run(press(f"tq:a:{q2['id']}:1"))
    assert all("tq:w" not in b["callback_data"]
               for row in fresh[-1][1]["reply_markup"]["inline_keyboard"] for b in row)


def test_mistake_journal_and_practice(fresh):
    uid = unit()
    wrong, fixed, right = mcq(uid), mcq(uid), mcq(uid)
    tutor.record_attempt(wrong, 0)
    tutor.record_attempt(fixed, 0); tutor.record_attempt(fixed, 5)
    tutor.record_attempt(right, 5)
    assert user_says("יומן טעויות") == ""
    text = fresh[-1][1]["text"]
    assert "טעויות: 2" in text and "עדיין פתוחות (הניסיון האחרון שגוי): 1" in text
    assert fresh[-1][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "tq:m"
    run(press("tq:m"))
    assert tutor._session(1)["question_id"] == wrong
    tutor.record_attempt(wrong, 5)
    assert "אין טעויות פתוחות" in user_says("תרגול טעויות")


# ---------------------------------------------------------------- שיעור שמע

def test_audio_lesson_sends_audio_or_falls_back_to_text(fresh, monkeypatch):
    unit()
    jobs = []
    monkeypatch.setattr(tutor, "_spawn", lambda coro: jobs.append(coro))
    script(monkeypatch, ["שלום רון. **היום** נדבר על עקומת התמורה.", "תסריט שני."])
    sent_audio = []

    async def fake_synth(text):
        return b"mp3" if "שני" not in text else None

    async def fake_send(chat_id, audio, title):
        sent_audio.append((audio, title))
        return True
    monkeypatch.setattr(tutor_teach, "_synthesize_long", fake_synth)
    monkeypatch.setattr(tutor_teach, "_send_audio", fake_send)

    assert "מכינה שיעור שמע על «עקומת התמורה»" in user_says("שיעור שמע על עקומת התמורה")
    run(jobs.pop())
    assert sent_audio == [(b"mp3", "שיעור שמע: עקומת התמורה")]
    assert "לא מצאתי" in user_says("שיעור שמע על פיזיקה קוונטית")
    # בלי נושא: היחידה הנוכחית. כשההקראה נכשלת — הטקסט נשלח
    assert "מכינה" in user_says("שיעור שמע")
    run(jobs.pop())
    assert "ההקראה לא הצליחה" in fresh[-1][1]["text"] and "תסריט שני" in fresh[-1][1]["text"]


# ---------------------------------------------------------------- כרטיסיות

def test_flashcards_generate_lazily_and_schedule(fresh, monkeypatch):
    uid = unit()
    prompts = script(monkeypatch, [json.dumps([
        {"front": "עלות אלטרנטיבית", "back": "הוויתור על החלופה הטובה ביותר"},
        {"front": "עקומת תמורה", "back": "צירופי התפוקה האפשריים"}], ensure_ascii=False)])
    assert user_says("כרטיסיות") == ""
    assert len(prompts) == 1
    front = fresh[-1][1]
    assert "עלות אלטרנטיבית" in front["text"] and "הוויתור" not in front["text"]
    cid = tutor._one("SELECT id FROM tutor_cards ORDER BY id")["id"]
    run(tutor.handle_callback({"id": "c", "data": f"tc:s:{cid}",
                               "message": {"chat": {"id": 1}, "message_id": 3}}))
    shown = [p for m, p in fresh if m == "editMessageText"][-1]
    assert "הוויתור על החלופה" in shown["text"]
    run(tutor.handle_callback({"id": "c", "data": f"tc:g:{cid}:5",
                               "message": {"chat": {"id": 1}, "message_id": 3}}))
    assert "עקומת תמורה" in fresh[-1][1]["text"]            # הכרטיסייה הבאה
    card = tutor._one("SELECT * FROM tutor_cards WHERE id = ?", (cid,))
    assert card["reps"] == 1 and card["due"] > tutor._today().isoformat()
    run(tutor.handle_callback({"id": "c", "data": f"tc:g:{cid + 1}:0",
                               "message": {"chat": {"id": 1}, "message_id": 4}}))
    assert "סיימנו את הכרטיסיות" in fresh[-1][1]["text"]
    # היחידה סומנה: אין קריאה נוספת למודל, ואין כרטיסיות ליום הזה
    assert "אין כרטיסיות" in user_says("כרטיסיות")
    assert len(prompts) == 1


def test_cards_model_failure_does_not_mark_the_unit(fresh, monkeypatch):
    unit()
    script(monkeypatch, [None])
    assert "אין כרטיסיות" in user_says("כרטיסיות")
    assert not tutor._rows("SELECT * FROM tutor_card_units")


def test_topic_parsing():
    assert tutor_teach._topic_of("תלמדי אותי על עקומת התמורה", tutor_teach.LESSON_RE)[0] \
        == "עקומת התמורה"
    topic, exam = tutor_teach._topic_of("תלמדי אותי כלכלה", tutor_teach.LESSON_RE)
    assert topic == "" and exam["code"] == "economics"
    topic, exam = tutor_teach._topic_of("שיעור שמע על מאזן בחשבונאות", tutor_teach.AUDIO_RE)
    assert topic == "מאזן" and exam["code"] == "accounting"
