"""חקיקה מהמקור ושאלות פתוחות עם מחוון. בלי רשת."""
import asyncio
import json

import pytest

from app import db, tutor, tutor_law, tutor_rg, tutor_rubric

LAW = '''{{ח:התחלה}}
{{ח:כותרת|חוק הסדרת העיסוק בייעוץ השקעות, בשיווק השקעות ובניהול תיקי השקעות, התשנ״ה–1995}}
{{ח:פתיח-התחלה}}
{{ח:מאגר|2000451}} {{ח:תיבה|ס״ח תשנ״ה, 416|חוק|https://fs.knesset.gov.il/a.pdf}}
<div class="law-toc-2">{{ח:פנימי|פרק א|פרק א׳: פרשנות}}</div>

{{ח:קטע2|פרק א|פרק א׳: פרשנות}}

{{ח:סעיף|1|הגדרות|תיקון: תשנ״ז־2, תשפ״ו}}
{{ח:ת}} בחוק זה –
{{ח:ת|סוג=הגדרה}} ”הרשות“ – רשות ניירות ערך שהוקמה על פי {{ח:חיצוני|חוק ניירות ערך|חוק ניירות ערך}};
{{ח:ת|סוג=הגדרה}} ”דו״ח מיידי“ – {{ח:הערה|(נמחקה);}}

{{ח:קטע2|פרק ב|פרק ב׳: רישוי}}

{{ח:סעיף|2|חובת רישוי}}
{{ח:תת|(א)}} לא יעסוק אדם בייעוץ השקעות אלא אם כן הוא בעל רישיון לפי {{ח:פנימי|סעיף 7|סעיף 7}}.
{{ח:תת|(ב)}} על אף האמור בסעיף קטן (א), רשאי אדם לייעץ לחמישה לקוחות.
{{ח:תתת|(1)}} ובלבד שאינו עוסק בכך דרך קבע.

{{ח:סעיף|12א|התאמת השירות לצרכי הלקוח}}
{{ח:ת}} בעל רישיון יברר את צרכיו של הלקוח.

{{ח:קטע2|תוספת 1|תוספת ראשונה}}
{{ח:סעיף*|(1)||עוגן=תוספת 1 פרט 1}}
{{ח:ת}} קרן להשקעות משותפות בנאמנות.

{{ח:חתימות|נתקבל בכנסת.}}
* \'\'\'יצחק רבין\'\'\'<br>ראש הממשלה
{{ח:סוף}}
'''
REAL_GENERATE = tutor.generate_questions
PAGE = "חוק הסדרת העיסוק בייעוץ השקעות, בשיווק השקעות ובניהול תיקי השקעות"


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db(); tutor.init_tables(); tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    monkeypatch.setattr(tutor_law, "GAP_SEC", 0)
    sent, state = [], {"text": LAW, "fetched": []}

    async def fake_tg(method, payload):
        sent.append((method, payload))
        return {"ok": True, "result": {"message_id": len(sent)}}

    async def fake_long(chat_id, text):
        sent.append(("long", {"text": text}))

    async def fake_fetch(page):
        state["fetched"].append(page)
        return (state["text"], "") if state["text"] else (None, "לא מצאתי דף")

    async def no_questions(exam, unit, n=0, extra=""):
        state.setdefault("generated", []).append((unit["id"], extra))
        return 0

    monkeypatch.setattr(tutor, "_tg", fake_tg)
    from app import features
    monkeypatch.setattr(features, "send_long", fake_long)
    monkeypatch.setattr(tutor_law, "fetch", fake_fetch)
    monkeypatch.setattr(tutor, "generate_questions", no_questions)

    async def llm_ok(prompt, max_tokens=4000):
        return "כן"
    monkeypatch.setattr(tutor, "_llm", llm_ok)
    jobs = []
    monkeypatch.setattr(tutor, "_spawn", lambda coro: jobs.append(coro))
    return {"sent": sent, "state": state, "jobs": jobs}


def run(c):
    return asyncio.run(c)


def add(fresh, text="הוסיפי חוק הסדרת העיסוק בייעוץ השקעות, בשיווק השקעות ובניהול תיקי השקעות לבחינת אתיקה"):
    reply = run(tutor.quick(1, text))
    while fresh["jobs"]:
        run(fresh["jobs"].pop(0))
    return reply


# ---------------------------------------------------------------- פירוק

def test_parse_sections_chapters_and_schedules():
    title, secs = tutor_law.parse(LAW)
    assert title.startswith("חוק הסדרת העיסוק") and title.endswith("1995")
    assert [s["number"] for s in secs] == ["1", "2", "12א", "תוספת 1"]
    one, two = secs[0], secs[1]
    assert one["heading"] == "הגדרות" and one["chapter"] == "פרק א׳: פרשנות"
    assert one["amended"] == "תשנ״ז־2, תשפ״ו"
    assert "על פי חוק ניירות ערך;" in one["text"] and "{{" not in one["text"]
    assert "(נמחקה);" in one["text"]
    assert two["text"].splitlines() == [
        "  (א) לא יעסוק אדם בייעוץ השקעות אלא אם כן הוא בעל רישיון לפי סעיף 7.",
        "  (ב) על אף האמור בסעיף קטן (א), רשאי אדם לייעץ לחמישה לקוחות.",
        "    (1) ובלבד שאינו עוסק בכך דרך קבע."]
    assert "קרן להשקעות משותפות" in secs[3]["text"] and "יצחק רבין" not in str(secs)


def test_page_reference_only_from_wikisource():
    assert tutor_law.page_of("https://he.wikisource.org/wiki/%D7%97%D7%95%D7%A7_%D7%A0%D7%99%D7%99%D7%A8%D7%95%D7%AA_%D7%A2%D7%A8%D7%9A") \
        == "חוק ניירות ערך"
    assert tutor_law.page_of("חוק ניירות ערך.") == "חוק ניירות ערך"
    assert tutor_law.page_of("https://evil.example/wiki/x") is None
    assert tutor_law.page_of("http://he.wikisource.org/wiki/x") is None
    assert tutor_law.page_url("חוק ניירות ערך").startswith("https://he.wikisource.org/wiki/%D7%97")


# ---------------------------------------------------------------- קליטה

def test_add_law_builds_sections_units_and_asks_for_cited_questions(fresh):
    assert "קולטת את החוק ברקע" in add(fresh)
    assert fresh["state"]["fetched"] == [PAGE]
    text = fresh["sent"][-1][1]["text"]
    assert "4 סעיפים ב-3 יחידות לימוד" in text and "לא פרסום רשמי" in text
    units = tutor._rows("SELECT * FROM tutor_units WHERE kind = 'law' ORDER BY id")
    assert [u["exam"] for u in units] == ["ethics"] * 3
    assert "פרק ב׳: רישוי · סעיפים 2–12א" in units[1]["title"]
    assert "סעיף 12א. התאמת השירות לצרכי הלקוח" in units[1]["content"]
    assert units[0]["source"].startswith("https://he.wikisource.org/wiki/")
    # השאלות מתבקשות עם הוראה לציין סעיף, והיחידות מסומנות
    assert len(fresh["state"]["generated"]) == 3
    assert "ציין את מספר הסעיף" in fresh["state"]["generated"][0][1]
    assert tutor.search_content("רישיון לקוחות", "ethics")
    assert "כבר ברשימת החקיקה" in (add(fresh) and fresh["sent"][-1][1]["text"])


def test_commands_section_list_remove(fresh):
    add(fresh)
    out = run(tutor.quick(1, "סעיף 2 בחוק הייעוץ"))
    assert "סעיף 2. חובת רישוי" in out and "(ב) על אף האמור" in out and "מקור: https://" in out
    assert "תיקונים: תשנ״ז־2" in run(tutor.quick(1, "סעיף 1"))
    assert "אין סעיף 99" in run(tutor.quick(1, "סעיף 99"))
    assert "4 סעיפים" in run(tutor.quick(1, "רשימת החוקים"))
    assert "לא מכירה בחינה" in run(tutor.quick(1, "הוסיפי חוק ניירות ערך לבחינת בישול"))
    assert "כדי להוסיף חוק" in run(tutor.quick(1, "הוסיפי חוק ניירות ערך"))
    assert "הסרתי" in run(tutor.quick(1, "הסירי את החוק"))
    assert not tutor._rows("SELECT * FROM tutor_units WHERE kind = 'law'")
    assert "עוד לא נקלטה" in run(tutor.quick(1, "רשימת החוקים"))


def test_bad_sources(fresh):
    add(fresh, "הוסיפי חוק https://evil.example/wiki/x לבחינת אתיקה")
    assert "רק מספר החוקים הפתוח" in fresh["sent"][-1][1]["text"]
    fresh["state"]["text"] = None
    add(fresh, "הוסיפי חוק שלא קיים לבחינת אתיקה")
    assert "לא מצאתי דף" in fresh["sent"][-1][1]["text"]
    fresh["state"]["text"] = "סתם דף בלי סעיפים"
    add(fresh, "הוסיפי חוק משהו לבחינת אתיקה")
    assert "לא נראה כמו חוק" in fresh["sent"][-1][1]["text"]
    assert not tutor._rows("SELECT * FROM tutor_laws")


# ---------------------------------------------------------------- עדכונים

def test_amended_section_is_updated_flagged_and_questions_retired(fresh):
    add(fresh)
    unit2 = tutor._one("SELECT unit_id FROM tutor_law_sections WHERE number = '2'")["unit_id"]
    qid = tutor._exec(
        "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, "
        "correct, explanation, verified, created_at) VALUES ('ethics', ?, 'רישוי', 'mcq', "
        "'generated', 'לכמה לקוחות מותר לייעץ בלי רישיון?', ?, 1, 'סעיף 2(ב)', 'calc', 'x')",
        (unit2, json.dumps(["3", "5", "7", "10", "12"])))
    tutor.record_attempt(qid, 5)
    notes = []

    async def notify(text):
        notes.append(text)

    assert run(tutor_law.tick(notify, force=True)).startswith("0 חוקים התעדכנו")
    assert not notes

    fresh["state"]["text"] = (LAW.replace("לחמישה לקוחות", "לשלושה לקוחות")
                              .replace("{{ח:סעיף|12א|התאמת השירות לצרכי הלקוח}}\n{{ח:ת}} בעל רישיון יברר את צרכיו של הלקוח.\n", "")
                              + "")
    fresh["state"]["text"] = fresh["state"]["text"].replace(
        "{{ח:קטע2|תוספת 1|", "{{ח:סעיף|13|חובת גילוי}}\n{{ח:ת}} בעל רישיון יגלה ללקוח.\n\n{{ח:קטע2|תוספת 1|")
    assert run(tutor_law.tick(notify, force=True)).startswith("1 חוקים התעדכנו")
    note = notes[0]
    assert "סעיף 2 (חובת רישוי) השתנה ✱ תרגלת אותו" in note
    assert "סעיף 13 (חובת גילוי) נוסף" in note and "סעיף 12א נמחק" in note
    row = tutor._one("SELECT * FROM tutor_law_sections WHERE number = '2'")
    assert "לשלושה לקוחות" in row["text"] and "לחמישה" in row["prev_text"] and row["changed_at"]
    assert "✱ הנוסח השתנה" in run(tutor.quick(1, "סעיף 2"))
    # השאלה הישנה יצאה מהתרגול; היחידה הישנה הוחלפה בחדשה שמחכה לשאלות
    assert tutor._one("SELECT active FROM tutor_questions WHERE id = ?", (qid,))["active"] == 0
    assert row["unit_id"] != unit2
    assert not tutor._one("SELECT 1 AS x FROM tutor_units WHERE id = ?", (unit2,))
    assert not tutor.search_content("לחמישה", "ethics")
    assert tutor.search_content("לשלושה", "ethics")


def test_weekly_check_skips_recently_checked_laws(fresh):
    add(fresh)
    fresh["state"]["fetched"].clear()

    async def notify(text):
        pass
    run(tutor_law.tick(notify))
    assert fresh["state"]["fetched"] == []                 # נבדק היום: לא מושכים שוב
    tutor._exec("UPDATE tutor_laws SET checked_at = '2026-01-01T00:00:00'")
    run(tutor_law.tick(notify))
    assert fresh["state"]["fetched"] == [PAGE]


# ---------------------------------------------------------------- מחוון

def open_question(exam="professional_b", rubric=None):
    uid, _ = tutor.save_unit(exam, "יחידה 1 – התאמת תיק ללקוח", "transcript",
                             "לקוח מבוגר עם צורך בנזילות יקבל תיק סולידי. " * 12)
    qid = tutor._exec(
        "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, explanation, "
        "rubric, created_at) VALUES (?, ?, 'התאמה', 'open', 'generated', "
        "'לקוחה בת 67 עם תיק של 2 מיליון שקל צריכה הכנסה חודשית. המליצו על מבנה תיק ונמקו.', "
        "'תיק סולידי: רוב באג\"ח ממשלתי, מעט מניות, נזילות גבוהה.', ?, 'x')",
        (exam, uid, json.dumps(rubric, ensure_ascii=False) if rubric else None))
    return tutor._one("SELECT * FROM tutor_questions WHERE id = ?", (qid,))


RUBRIC = [{"item": "רמת סיכון נמוכה", "points": 40}, {"item": "נזילות להכנסה חודשית", "points": 30},
          {"item": "פיזור בין אפיקים", "points": 30}]


def script(monkeypatch, replies):
    prompts, queue = [], list(replies)

    async def fake(prompt, max_tokens=4000):
        prompts.append(prompt)
        return queue.pop(0) if queue else None
    monkeypatch.setattr(tutor, "_llm", fake)
    return prompts


def test_rubric_is_normalised():
    assert tutor_rubric.clean_rubric([{"item": "א", "points": 5}]) is None
    r = tutor_rubric.clean_rubric([{"item": "סיכון", "points": 2}, {"item": "נזילות", "points": 1},
                                   {"item": "x", "points": "bad"}, {"item": "פיזור", "points": 1}])
    assert [i["points"] for i in r] == [50, 25, 25]


def test_typed_answer_is_graded_by_rubric(fresh, monkeypatch):
    q = open_question()
    run(tutor.send_question(1, q))
    prompts = script(monkeypatch, [
        json.dumps(RUBRIC, ensure_ascii=False),
        json.dumps({"items": [{"earned": 40, "note": "ציין תיק סולידי"},
                              {"earned": 10, "note": "הזכיר נזילות בלי להסביר"},
                              {"earned": 999, "note": ""}],
                    "missing": "איך נוצרת ההכנסה החודשית", "tip": "לקשור כל המלצה לנתון"},
                   ensure_ascii=False)])
    answer = "הייתי בונה לה תיק סולידי עם רוב אגח ממשלתי ומעט מניות, ושומר על נזילות."
    assert run(tutor.quick(1, answer)) == ""
    text = fresh["sent"][-1][1]["text"]
    assert "📋 ציון: 80/100" in text                        # 40 + 10 + 30 (נחתך לתקרה)
    assert "✔ רמת סיכון נמוכה — 40/40" in text and "◐ נזילות להכנסה חודשית — 10/30" in text
    assert "מה הכי חסר: איך נוצרת ההכנסה" in text and "לא של הרשות" in text
    assert "1. רמת סיכון נמוכה (40 נק')" in prompts[1]
    assert tutor._one("SELECT grade FROM tutor_attempts")["grade"] == 3
    assert tutor._session(1) is None
    assert json.loads(tutor._one("SELECT rubric FROM tutor_questions")["rubric"]) == RUBRIC


def test_not_every_message_after_a_question_is_an_answer(fresh, monkeypatch):
    q = open_question(rubric=RUBRIC)
    run(tutor.send_question(1, q))
    script(monkeypatch, [])
    assert run(tutor.quick(1, "לא יודע")) is None                       # קצר מדי
    assert run(tutor.quick(1, "רגע, מה זה אומר תיק סולידי בעצם, אפשר הסבר?")) is None
    assert run(tutor.quick(1, "תקבעי לי פגישה עם רואה החשבון מחר בעשר בבוקר")) is None
    # המודל לא ענה: לא נרשם כלום, והבדיקה הרגילה דרך הסוכן נשארת אפשרית
    assert run(tutor.quick(1, "תיק סולידי עם אגח ממשלתי ונזילות גבוהה מאוד")) is None
    assert tutor._session(1) is not None and not tutor._rows("SELECT * FROM tutor_attempts")


def test_open_exam_generates_open_questions(fresh, monkeypatch):
    q = open_question()
    unit = tutor._one("SELECT * FROM tutor_units")
    exam = tutor.resolve_exam("מקצועית ב'")
    item = {"topic": "התאמה", "stem": "לקוח בן 30 עם אופק של עשרים שנה מבקש תיק. המליצו ונמקו בקצרה.",
            "answer": "תיק מנייתי ברובו, כי האופק ארוך והיכולת לספוג תנודות גבוהה.",
            "rubric": [{"item": "אופק ארוך", "points": 50}, {"item": "משקל מניות גבוה", "points": 50}]}
    bad = {"stem": "קצר", "answer": "x", "rubric": []}

    async def fake(prompt, max_tokens=4000):
        assert "כל השאלות פתוחות" in prompt
        return json.dumps([item, bad], ensure_ascii=False)
    monkeypatch.setattr(tutor, "_llm", fake)
    assert run(REAL_GENERATE(exam, unit, 4)) == 1
    new = tutor._one("SELECT * FROM tutor_questions WHERE id != ?", (q["id"],))
    assert new["kind"] == "open" and "תיק מנייתי" in new["explanation"]
    assert len(json.loads(new["rubric"])) == 2
