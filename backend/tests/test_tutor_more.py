"""הוספת קורס, בדיקת פתרון מצולם, דף נוסחאות וטבלאות. בלי רשת."""
import asyncio
import json

import pytest

from app import db, tutor, tutor_chart, tutor_formulas, tutor_rg, tutor_solve, tutor_teach


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db(); tutor.init_tables(); tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    monkeypatch.setattr(tutor_rg, "COURSES", {"economics": "economics-isa"})
    monkeypatch.setattr(tutor_formulas, "GAP_SEC", 0)
    tutor_formulas._running.clear()
    sent = []

    async def fake_tg(method, payload):
        sent.append((method, payload))
        return {"ok": True, "result": {"message_id": len(sent)}}

    async def fake_long(chat_id, text):
        sent.append(("long", {"chat_id": chat_id, "text": text}))

    async def fake_photo(chat_id, png, caption):
        sent.append(("photo", {"png": png, "text": caption}))
        return True

    monkeypatch.setattr(tutor, "_tg", fake_tg)
    monkeypatch.setattr(tutor_chart, "_send_photo", fake_photo)
    from app import features
    monkeypatch.setattr(features, "send_long", fake_long)
    return sent


def run(c):
    return asyncio.run(c)


def llm(monkeypatch, replies):
    prompts, queue = [], list(replies)

    async def fake(prompt, max_tokens=4000):
        prompts.append(prompt)
        return queue.pop(0) if queue else None
    monkeypatch.setattr(tutor, "_llm", fake)
    return prompts


def unit(title, exam="finance", body="ערך נוכחי הוא הסכום העתידי חלקי אחד ועוד הריבית בחזקת התקופות. "):
    return tutor.save_unit(exam, title, "transcript", body * 10 + title)[0]


# ---------------------------------------------------------------- קורסים

def test_add_list_and_remove_course():
    url = "https://www.regevgutman.co.il/courses/ethics-isa/"
    assert "לאיזו בחינה" in run(tutor.quick(1, f"הוסיפי קורס {url}"))
    assert "הוספתי את הקורס לבחינה דיני ניירות ערך" in run(
        tutor.quick(1, f"הוסיפי קורס {url} אתיקה"))
    assert tutor_rg.courses() == [("economics", "economics-isa"), ("ethics", "ethics-isa")]
    assert "כבר ברשימה" in run(tutor.quick(1, f"הוסיפי קורס {url}lessons/x/ אתיקה"))
    assert "2. דיני ניירות ערך ואתיקה מקצועית — ethics-isa" in run(
        tutor.quick(1, "רשימת הקורסים"))
    # רק האתר שאושר, ורק קישור לדף קורס
    for bad in ("https://evil.example/courses/x/", "http://www.regevgutman.co.il/courses/x/",
                "https://www.regevgutman.co.il/shop/"):
        assert "רק מהאתר של רגב גוטמן" in run(tutor.quick(1, f"הוסיפי קורס {bad} אתיקה"))
    assert "שלח את הקישור" in run(tutor.quick(1, "הוסיפי קורס אתיקה"))
    assert "לא מצאתי" in run(tutor.quick(1, "הסירי קורס כלכלה"))        # קבוע
    assert "הסרתי" in run(tutor.quick(1, "הסירי קורס אתיקה"))
    assert tutor_rg.courses() == [("economics", "economics-isa")]


def test_adding_a_course_activates_an_exam_on_hold():
    assert tutor.resolve_exam("משכנתאות")["status"] == "on_hold"
    run(tutor.quick(1, "הוסיפי קורס https://regevgutman.co.il/courses/mortgage/ משכנתאות"))
    assert tutor.resolve_exam("משכנתאות")["status"] == "active"
    assert tutor_rg.course_slug(
        "https://www.regevgutman.co.il/courses/%D7%90%D7%AA%D7%99%D7%A7%D7%94/") == "אתיקה"


# ---------------------------------------------------------------- פתרון מצולם

def question(kind="open"):
    uid = unit("יחידה 1")
    qid = tutor._exec(
        "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
        "correct, explanation, verified, created_at) VALUES ('finance', ?, 'ערך נוכחי', ?, "
        "'generated', 'מהו הערך הנוכחי של 1,210 בעוד שנתיים בריבית 10%?', ?, ?, "
        "'1210 / 1.1^2 = 1000', 'calc', '2026-12-01')",
        (uid, kind, json.dumps(["900", "1,000", "1,100", "1,210", "1,331"])
         if kind == "mcq" else None, 1 if kind == "mcq" else None))
    return tutor._one("SELECT * FROM tutor_questions WHERE id = ?", (qid,))


PHOTO = {"photo": [{"file_id": "small"}, {"file_id": "big"}]}


def vision_stub(monkeypatch, reply):
    from app import vision
    calls = []

    async def download(file_id):
        calls.append(file_id)
        return b"jpegbytes"

    async def call(parts, **kwargs):
        calls.append(parts)
        return reply
    monkeypatch.setattr(vision, "_download_photo", download)
    monkeypatch.setattr(vision, "vertex_call", call)
    return calls


def test_photo_is_a_solution_only_in_context(fresh):
    assert not tutor_solve.wants(1, PHOTO)                          # סתם תמונה
    assert not tutor_solve.wants(1, {"text": "פתרון"})
    assert tutor_solve.wants(1, {**PHOTO, "caption": "הפתרון שלי"})
    run(tutor.send_question(1, question()))
    assert tutor_solve.wants(1, PHOTO)                              # מיד אחרי שאלה
    assert not tutor_solve.wants(1, {**PHOTO, "caption": "ארוחת צהריים"})
    db.add_message(1, "assistant", "קבעתי לך פגישה")
    assert not tutor_solve.wants(1, PHOTO)                          # השיחה עברה הלאה


def test_checks_open_question_and_records_the_attempt(fresh, monkeypatch):
    q = question()
    run(tutor.send_question(1, q))
    calls = vision_stub(monkeypatch, (
        "מה עשית: היוון.\nהשורה הראשונה שבה זה משתבש: '1210/1.1 = 1100'.\n"
        "למה: הצבה שגויה.\nמכאן ממשיכים כך: לחלק שוב.\n[ציון: חלקי]"))
    run(tutor_solve.check(1, PHOTO))
    assert calls[0] == "big"
    prompt = calls[1][0]["text"]
    assert "מהו הערך הנוכחי" in prompt and "1210 / 1.1^2 = 1000" in prompt
    assert calls[1][1]["inline_data"]["data"]
    text = fresh[-1][1]["text"]
    assert text.startswith("✍️ מה עשית") and "[ציון" not in text and "נרשם" in text
    assert tutor._session(1) is None
    assert tutor._one("SELECT grade FROM tutor_attempts")["grade"] == 3


def test_mcq_stays_open_and_free_photo_reads_the_exercise(fresh, monkeypatch):
    q = question("mcq")
    run(tutor.send_question(1, q))
    calls = vision_stub(monkeypatch, "מה עשית: ...\n[ציון: נכון]")
    run(tutor_solve.check(1, PHOTO))
    assert "התשובה הנכונה: ב. 1,000" in calls[1][0]["text"]
    assert "בחר את התשובה בכפתורים" in fresh[-1][1]["text"]
    assert tutor._session(1) is not None and not tutor._rows("SELECT * FROM tutor_attempts")
    # בלי שאלה פתוחה: התרגיל נקרא מהתמונה
    tutor._close_session(1, q["id"])
    calls.clear()
    run(tutor_solve.check(1, {**PHOTO, "caption": "פתרון לתרגיל 4"}))
    assert "כיתוב התמונה: פתרון לתרגיל 4" in calls[1][0]["text"]
    # כשל של מודל הראייה
    vision_stub(monkeypatch, None)
    run(tutor_solve.check(1, PHOTO))
    assert "נכשלה כרגע" in fresh[-1][1]["text"]


# ---------------------------------------------------------------- נוסחאות

PV = {"name": "ערך נוכחי", "formula": "PV = FV / (1 + r)^n", "use": "לחשב ערך נוכחי של סכום עתידי",
      "example": "1,210 / 1.1^2 = 1,000"}
FV = {"name": "ערך עתידי", "formula": "FV = PV * (1 + r)^n", "use": "לחשב ערך עתידי", "example": ""}


def test_formula_sheet_builds_in_rounds_and_dedupes(fresh, monkeypatch):
    for i in range(3):
        unit(f"יחידה {i + 1}")
    monkeypatch.setattr(tutor_formulas, "UNITS_PER_RUN", 2)
    jobs = []
    monkeypatch.setattr(tutor, "_spawn", lambda coro: jobs.append(coro))
    prompts = llm(monkeypatch, [json.dumps([PV, FV], ensure_ascii=False),
                                json.dumps([PV], ensure_ascii=False), "[]"])
    reply = run(tutor.quick(1, "דף נוסחאות במימון"))
    assert "סורקת 2 יחידות (0 מתוך 3" in reply
    assert "כבר בבנייה" in run(tutor.quick(1, "דף נוסחאות במימון"))
    run(jobs.pop())
    sheet = fresh[-1][1]["text"]
    assert sheet.count("PV = FV / (1 + r)^n") == 1                  # כפילות נשמרה פעם אחת
    assert "מתי: לחשב ערך נוכחי" in sheet and "דוגמה: 1,210" in sheet
    assert "נסרקו 2 מתוך 3 יחידות" in sheet
    run(tutor.quick(1, "דף נוסחאות במימון"))
    run(jobs.pop())
    assert "הדף מלא: 2 נוסחאות מכל 3 היחידות" in fresh[-1][1]["text"]
    assert "הדף מלא" in run(tutor.quick(1, "נוסחאות מימון")) and len(prompts) == 3


def test_formula_practice_uses_formula_cards_only(fresh, monkeypatch):
    assert "עוד אין נוסחאות" in run(tutor.quick(1, "תרגול נוסחאות"))
    uid = unit("יחידה 1")
    tutor._exec("INSERT INTO tutor_cards (exam, unit_id, front, back, due, created_at) "
                "VALUES ('finance', ?, 'מושג', 'הגדרה', ?, ?)",
                (uid, tutor._today().isoformat(), tutor._now().isoformat()))
    llm(monkeypatch, [json.dumps([PV, FV], ensure_ascii=False)])
    run(tutor_formulas._extract(tutor.resolve_exam("מימון"), tutor._one("SELECT * FROM tutor_units")))
    assert run(tutor.quick(1, "תרגול נוסחאות")) == ""
    assert "באיזו נוסחה משתמשים כדי לחשב ערך נוכחי של סכום עתידי?" in fresh[-1][1]["text"]
    cid = tutor._one("SELECT id FROM tutor_cards WHERE kind = 'formula' ORDER BY id")["id"]
    run(tutor.handle_callback({"id": "c", "data": f"tc:g:{cid}:5",
                               "message": {"chat": {"id": 1}, "message_id": 3}}))
    assert "לחשב ערך עתידי" in fresh[-1][1]["text"]                  # הבאה: נוסחה, לא המושג


def test_model_failure_leaves_units_for_the_next_round(fresh, monkeypatch):
    unit("יחידה 1")
    llm(monkeypatch, [None])
    run(tutor_formulas._build(1, tutor.resolve_exam("מימון")))
    assert "המודל עמוס" in fresh[-1][1]["text"]
    assert tutor_formulas.progress("finance") == (0, 1)


# ---------------------------------------------------------------- טבלאות

TABLE = {"title": "מאזן", "columns": ["סעיף", "2026"],
         "rows": [["נכסים שוטפים", ""], ["מזומן", "1,000"], ['סה"כ', "1,000"]],
         "note": "נכסים = התחייבויות + הון."}


def test_table_cleaning_and_rendering():
    assert tutor_chart.clean_table({"rows": []}) is None
    assert tutor_chart.clean_table({"columns": ["א"], "rows": [["רק עמודה"]]}) is None
    spec = tutor_chart.clean_table({"columns": ["סעיף", "חובה", "זכות"],
                                    "rows": [["מלאי", "500"], "זבל", ["", "", ""]]})
    assert spec["rows"] == [["מלאי", "500", ""]]
    png = tutor_chart.render_table(tutor_chart.clean_table(TABLE))
    assert png[:4] == b"\x89PNG" and len(png) > 3000
    assert tutor_chart._font_path().endswith("DejaVuSans.ttf")      # הגופן מגיע עם הקוד


def test_table_command_and_text_fallback(fresh, monkeypatch):
    llm(monkeypatch, [json.dumps(TABLE, ensure_ascii=False)] * 2 + ["לא JSON"])
    assert run(tutor.quick(1, "טבלה של מאזן לדוגמה")) == ""
    kind, payload = fresh[-1]
    assert kind == "photo" and payload["text"].startswith("📊 מאזן")
    assert "דוגמה כללית" in payload["text"]                         # הנושא לא בחומר
    monkeypatch.setattr(tutor_chart, "_font_path", lambda: None)
    assert run(tutor.quick(1, "טבלה של מאזן לדוגמה")) == ""
    assert fresh[-1][0] == "long" and "מזומן | 1,000" in fresh[-1][1]["text"]
    assert "לא הצלחתי" in run(tutor.quick(1, "טבלה של מאזן"))
    assert "טבלה של מה" in run(tutor.quick(1, "טבלה"))


def test_lesson_can_attach_a_table(fresh, monkeypatch):
    unit("יחידה 1 – מאזן", exam="accounting", body="המאזן מציג נכסים מול התחייבויות והון. ")
    llm(monkeypatch, [
        "המאזן מציג נכסים מול מקורות. מה גדול יותר?\n[המחשה] " + json.dumps(TABLE, ensure_ascii=False),
        "נכון. ומה קורה כשקונים מלאי?\n[המחשה] {שבור"])
    assert run(tutor.quick(1, "תלמדי אותי על מאזן")) == ""
    assert [k for k, _ in fresh] == ["long", "photo"]
    assert "[טבלה]" not in fresh[0][1]["text"] and "מה גדול יותר" in fresh[0][1]["text"]
    db.add_message(1, "user", "תלמדי אותי על מאזן")
    assert run(tutor.quick(1, "שווים")) == ""
    assert fresh[-1][0] == "long" and "[טבלה]" not in fresh[-1][1]["text"]
    assert tutor_teach._state(1) is not None


def test_visual_json_anywhere_in_the_reply_is_never_shown_raw():
    table = json.dumps(TABLE, ensure_ascii=False)
    split = tutor_teach._split_visual
    # כמו שקרה בפועל: בלי תג, באמצע התשובה, והשאלה אחרי הטבלה
    text, visual = split(f"הנה טבלה קטנה:\n\n{table}\n\nמהי העלות האלטרנטיבית?")
    assert visual[0] == "table" and visual[1]["rows"][1] == ["מזומן", "1,000"]
    assert text == "הנה טבלה קטנה:\n\nמהי העלות האלטרנטיבית?"
    text, visual = split(f"הסבר.\n[טבלה]\n{table}")
    assert visual and text == "הסבר."
    text, visual = split(f"הסבר. [המחשה] {table} ומה דעתך?")
    assert visual and text == "הסבר.\n\nומה דעתך?"
    text, visual = split('הסבר.\n{"title": "x", "columns": ["a"')                 # קטוע
    assert visual is None and text == "הסבר." and "{" not in text
    text, visual = split('הסבר.\n{"title": "ריק", "rows": []}\nשאלה?')            # לא המחשה
    assert visual is None and text == "הסבר.\n\nשאלה?"
    assert split("טקסט רגיל עם {סוגריים} בלי המחשה") == ("טקסט רגיל עם {סוגריים} בלי המחשה", None)


def test_visual_kinds_chart_table_flow():
    chart = {"type": "chart", "title": "ביקוש", "curves": [{"label": "D", "name": "ביקוש",
                                                           "points": [[0, 10], [10, 0]]}]}
    flow = {"type": "flow", "title": "ריבית", "steps": ["הריבית עולה", "ההלוואות מתייקרות", "הביקוש יורד"]}
    assert tutor_chart.clean_visual(chart)[0] == "chart"
    assert tutor_chart.clean_visual(flow) == ("flow", {"title": "ריבית", "steps": flow["steps"], "note": ""})
    assert tutor_chart.clean_visual({**TABLE, "type": "table"})[0] == "table"
    assert tutor_chart.clean_visual({"steps": ["א", "ב"]})[0] == "flow"          # בלי type
    assert tutor_chart.clean_visual({"type": "chart", **TABLE})[0] == "table"    # סוג שגוי: לפי התוכן
    assert tutor_chart.clean_visual({"type": "flow", "steps": ["רק אחד"]}) is None
    assert tutor_chart.clean_visual("x") is None
    png = tutor_chart.render_flow(tutor_chart.clean_flow(flow))
    assert png[:4] == b"\x89PNG" and len(png) > 3000


def test_lesson_and_diagnosis_send_a_visual(fresh, monkeypatch):
    unit("יחידה 1 – ביקוש", exam="economics", body="עקומת הביקוש יורדת משמאל לימין. ")
    chart = json.dumps({"type": "chart", "title": "עקומת ביקוש", "curves": [
        {"label": "D", "name": "ביקוש", "points": [[0, 10], [10, 0]]}]}, ensure_ascii=False)
    flow = json.dumps({"type": "flow", "title": "המלכודת", "steps": ["מחיר עולה", "כמות יורדת"]},
                      ensure_ascii=False)
    prompts = llm(monkeypatch, [f"הביקוש יורד כשהמחיר עולה. למה?\n[המחשה] {chart}",
                                f"המלכודת: בלבול בין תזוזה לתנועה.\n[המחשה] {flow}"])
    assert run(tutor.quick(1, "תלמדי אותי על ביקוש")) == ""
    assert "לכל הסבר צרפי המחשה חזותית" in prompts[0]
    assert [k for k, _ in fresh] == ["long", "photo"]
    assert fresh[1][1]["text"].startswith("📈 עקומת ביקוש") and "D — ביקוש" in fresh[1][1]["text"]
    q = question("mcq")
    run(tutor_teach.diagnose(1, q, 3))
    assert fresh[-2][1]["text"].startswith("🔍 המלכודת") and "[המחשה]" not in fresh[-2][1]["text"]
    assert fresh[-1][0] == "photo" and fresh[-1][1]["text"] == "🔁 המלכודת"


def test_speech_chunks_and_voice_pipeline(monkeypatch):
    script = ("שלום רון. היום נדבר על ביקוש.\n\n" + "זה משפט ארוך למדי על ביקוש והיצע. " * 30
              + "\n\nזהו, נתראה.")
    chunks = tutor_teach.speech_chunks(script, limit=200)
    assert chunks[0].startswith("שלום רון. היום נדבר על ביקוש.") and chunks[-1].endswith("זהו, נתראה.")
    assert all(len(c) <= 200 for c in chunks) and len(chunks) > 5
    # פסקאות קצרות נארזות לקטע אחד: שיעור של 40 משפטים קצרים אינו 40 קריאות
    short = "\n\n".join(f"משפט קצר מספר {i}." for i in range(40))
    packed = tutor_teach.speech_chunks(short)
    assert len(packed) == 1 and packed[0].count("\n") == 39
    from app import tts
    calls = {"gemini": 0, "edge": 0, "encoded": None}

    async def gemini(text, style=None, timeout=30.0):
        assert style == "" and "הקריאי" not in text       # שום הנחיה לא נשלחת להקראה
        calls["gemini"] += 1
        return b"g" * 10 if calls["gemini"] < 3 else None          # נופל באמצע

    async def edge(text):
        calls["edge"] += 1
        return b"e" * 10

    async def ffmpeg(args, data=None):
        calls["encoded"] = data
        return b"mp3"
    monkeypatch.setattr(tts, "GEMINI_TTS_MODEL", "some-tts-model")
    monkeypatch.setattr(tts, "gemini_pcm", gemini)
    monkeypatch.setattr(tutor_teach, "_edge_pcm", edge)
    monkeypatch.setattr(tutor_teach, "_ffmpeg", ffmpeg)
    monkeypatch.setattr(tutor_teach, "AUDIO_CHUNK", 12)
    assert run(tutor_teach._synthesize_long("פסקה אחת.\n\nפסקה שתיים.\n\nפסקה שלוש.")) == b"mp3"
    # הקול הטבעי נפל בקטע השלישי: כל השיעור מוקרא מחדש בקול אחד, עם הפסקות בין הפסקאות
    assert calls["gemini"] == 3 and calls["edge"] == 3
    assert calls["encoded"].count(b"e" * 10) == 3 and b"g" not in calls["encoded"]
    assert len(calls["encoded"]) == 30 + 2 * 2 * int(24000 * tutor_teach.PAUSE_SEC)
