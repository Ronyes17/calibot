"""בדיקות למקור רגב גוטמן ולבחינות עבר. בלי רשת."""
import asyncio
import json
import re
from datetime import datetime

import pytest

from app import db, tutor, tutor_rg

COOKIE = "wordpress_logged_in_abc=ron%7C123%7Cxyz"
TOPIC = "https://www.regevgutman.co.il/courses/economics-isa/lessons/economics-isa-1/topic/t1/"
BOOK = ("https://www.regevgutman.co.il/wp-content/themes/flipbook/lesson-1/"
        "questions/FlipBook/questions.html")
ANSWERS = BOOK.replace("/questions/", "/answers/").replace("questions.html", "answers.html")

COURSE_PAGE = '''
<a href="/courses/economics-isa/lessons/economics-isa-1/">גשו לשיעור</a>
<a class="x" href="https://www.regevgutman.co.il/courses/economics-isa/lessons/economics-isa-1/topic/t1/">
  <span>יחידה 1 &#8211; עקומת תמורה</span> <span>אורך: 00:15:24</span></a>
<a href="/courses/economics-isa/lessons/economics-isa-1/topic/t2/">שאלת תרגול 1</a>
<a href="/courses/economics-isa/lessons/economics-isa-1/topic/t1/">יחידה 1 שוב</a>
<a href="/courses/other/lessons/x/topic/y/">קורס אחר</a>
'''
TOPIC_PAGE = f'''<body class="rtl logged-in single">
<iframe src="https://iframe.mediadelivery.net/embed/660752/6476fc26-b83b-4e74-acb0-09d09f292449?autoplay=false"></iframe>
<iframe src="{ANSWERS}"></iframe><iframe src="{BOOK}"></iframe></body>'''
EMBED = ('var isDrm = false; var useFairplay = false; licenseUrl: "/WidevineLicense/1/2" '
         'src="https://vz-969d48de-bd0.b-cdn.net/6476fc26-b83b-4e74-acb0-09d09f292449/playlist.m3u8"')
MASTER = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=1400000,RESOLUTION=1280x720
720p/video.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=300000,RESOLUTION=426x240
240p/video.m3u8
"""


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db()
    tutor.init_tables()
    tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    monkeypatch.setattr(tutor_rg, "DELAY", 0)
    monkeypatch.setattr(tutor_rg, "COURSES", {"economics": "economics-isa"})


def run(coro):
    return asyncio.run(coro)


NIGHT = datetime(2026, 12, 2, 2, 0, tzinfo=tutor.TZ)


def wire(monkeypatch, pages, transcript="תמלול של שיעור על עקומת תמורה. " * 10):
    fetched, notes = [], []

    async def fake_get(url, cookie=False, binary=False):
        fetched.append((url, cookie))
        value = pages.get(url)
        if isinstance(value, Exception):
            raise value
        return value

    async def fake_transcribe(raw):
        return transcript

    async def fake_llm(prompt, max_tokens=4000):
        return "[]"

    async def notify(text):
        notes.append(text)

    monkeypatch.setattr(tutor_rg, "_get", fake_get)
    monkeypatch.setattr(tutor_rg, "_download_audio",
                        lambda playlist, out: out.write_bytes(b"mp3:" + playlist.encode()))
    monkeypatch.setattr(tutor, "transcribe_audio", fake_transcribe)
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    return fetched, notes, notify


# ---------------------------------------------------------------- פענוח

def test_parse_outline_orders_dedupes_and_scopes():
    items = tutor_rg.parse_outline(COURSE_PAGE, "economics-isa")
    assert [i["title"] for i in items] == ["יחידה 1 – עקומת תמורה", "שאלת תרגול 1"]
    assert items[0]["lesson"] == "economics-isa-1" and items[0]["url"] == TOPIC


def test_page_parsers():
    assert tutor_rg.is_logged_in(TOPIC_PAGE)
    assert not tutor_rg.is_logged_in('<body class="rtl single">')
    assert tutor_rg.find_video(TOPIC_PAGE) == (
        "660752", "6476fc26-b83b-4e74-acb0-09d09f292449")
    assert tutor_rg.find_questions_booklet(TOPIC_PAGE) == BOOK
    assert tutor_rg.find_questions_booklet(f'<iframe src="{ANSWERS}">') is None
    info = tutor_rg.embed_info(EMBED)
    assert info["drm"] is False and info["playlist"].endswith("/playlist.m3u8")
    assert tutor_rg.embed_info("var isDrm = true;")["drm"] is True
    assert tutor_rg.lowest_variant(MASTER, "https://cdn/x/playlist.m3u8") == \
        "https://cdn/x/240p/video.m3u8"


def test_cookie_only_goes_to_the_course_site():
    tutor_rg.kv_set("rg_cookie", COOKIE)
    with pytest.raises(ValueError):
        run(tutor_rg._get("https://evil.example/x", cookie=True))


def test_set_cookie_validates():
    assert "לא נראית" in tutor_rg.set_cookie("הסיסמה שלי")
    assert "נשמר" in tutor_rg.set_cookie(f' "{COOKIE}" ')
    assert tutor_rg.kv_get("rg_cookie") == COOKIE


# ---------------------------------------------------------------- ריצה

def test_tick_gates(monkeypatch):
    fetched, notes, notify = wire(monkeypatch, {})
    assert run(tutor_rg.tick(notify, NIGHT)) == "אין התחברות"
    tutor_rg.kv_set("rg_cookie", COOKIE)
    assert run(tutor_rg.tick(notify, NIGHT.replace(hour=14))) == "מחוץ לשעות"
    tutor_rg.kv_set("rg_paused", "לבקשתך")
    assert run(tutor_rg.tick(notify, NIGHT)).startswith("מושהה")
    assert fetched == []


def test_video_then_booklet_never_answers(monkeypatch):
    base = BOOK.rsplit("/", 1)[0] + "/files/mobile/"
    pages = {
        "https://www.regevgutman.co.il/courses/economics-isa/": COURSE_PAGE,
        TOPIC: TOPIC_PAGE,
        "https://iframe.mediadelivery.net/embed/660752/6476fc26-b83b-4e74-acb0-09d09f292449": EMBED,
        "https://vz-969d48de-bd0.b-cdn.net/6476fc26-b83b-4e74-acb0-09d09f292449/playlist.m3u8": MASTER,
        base + "1.jpg": b"p1", base + "2.jpg": b"p2",
    }
    fetched, notes, notify = wire(monkeypatch, pages)

    async def fake_ocr(images):
        return "חוברת תרגילים. " * 20 + str(len(images))

    monkeypatch.setattr(tutor, "ocr_images", fake_ocr)
    tutor_rg.kv_set("rg_cookie", COOKIE)

    assert run(tutor_rg.tick(notify, NIGHT)) == "done: יחידה 1 – עקומת תמורה"
    unit = tutor._one("SELECT * FROM tutor_units")
    assert (unit["exam"], unit["kind"], unit["source"]) == ("economics", "transcript", TOPIC)
    # הדף של הנושא נמשך עם העוגייה; ה-CDN בלי
    assert (TOPIC, True) in fetched
    assert all(not c for u, c in fetched if "b-cdn" in u or "mediadelivery" in u)

    # החוברת נרשמה ומקבלת עדיפות בריצה הבאה
    assert run(tutor_rg.tick(notify, NIGHT)).startswith("done: חוברת תרגילים")
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_units WHERE kind='booklet'")["n"] == 1
    assert not any("/answers/" in u for u, _ in fetched)
    assert notes == []
    assert "1/2 סרטונים, 1 חוברות" in tutor_rg.status_text()


def test_daily_cap(monkeypatch):
    fetched, notes, notify = wire(monkeypatch, {})
    tutor_rg.kv_set("rg_cookie", COOKIE)
    monkeypatch.setattr(tutor_rg, "MAX_PER_DAY", 1)
    tutor._exec("INSERT INTO tutor_rg_items (exam, kind, url, state, done_at) "
                "VALUES ('economics', 'video', 'u', 'done', ?)", (NIGHT.isoformat(),))
    assert run(tutor_rg.tick(notify, NIGHT)) == "הגענו לתקרה היומית"


def test_expired_session_clears_cookie_and_asks(monkeypatch):
    pages = {"https://www.regevgutman.co.il/courses/economics-isa/": COURSE_PAGE,
             TOPIC: '<body class="rtl single">לא רשום</body>'}
    fetched, notes, notify = wire(monkeypatch, pages)
    tutor_rg.kv_set("rg_cookie", COOKIE)
    assert run(tutor_rg.tick(notify, NIGHT)) == "ההתחברות פגה"
    assert tutor_rg.kv_get("rg_cookie") is None and "/rgcookie" in notes[0]
    assert tutor._one("SELECT state FROM tutor_rg_items WHERE url = ?", (TOPIC,))["state"] == "new"


def test_block_pauses_everything(monkeypatch):
    pages = {"https://www.regevgutman.co.il/courses/economics-isa/": COURSE_PAGE,
             TOPIC: tutor_rg.Blocked("429")}
    fetched, notes, notify = wire(monkeypatch, pages)
    tutor_rg.kv_set("rg_cookie", COOKIE)
    assert run(tutor_rg.tick(notify, NIGHT)) == "נחסם"
    n = len(fetched)
    assert run(tutor_rg.tick(notify, NIGHT)).startswith("מושהה")
    assert len(fetched) == n and len(notes) == 1
    assert "חידשתי" in run(tutor_rg.study_source("resume"))


def test_drm_video_is_skipped(monkeypatch):
    pages = {
        "https://www.regevgutman.co.il/courses/economics-isa/": COURSE_PAGE,
        TOPIC: TOPIC_PAGE.replace(f'<iframe src="{BOOK}"></iframe>', ""),
        "https://iframe.mediadelivery.net/embed/660752/6476fc26-b83b-4e74-acb0-09d09f292449":
            "var isDrm = true;",
    }
    fetched, notes, notify = wire(monkeypatch, pages)
    tutor_rg.kv_set("rg_cookie", COOKIE)
    assert run(tutor_rg.tick(notify, NIGHT)).startswith("skipped")
    assert not tutor._rows("SELECT * FROM tutor_units")


# ---------------------------------------------------------------- בחינות עבר

def test_past_exam_uses_official_key_only(monkeypatch):
    async def fake_llm(prompt, max_tokens=4000):
        assert "מפתח התשובות" in prompt
        return json.dumps([
            {"number": 1, "topic": "ביקוש", "stem": "מה יקרה למחיר שיווי המשקל כאשר...",
             "options": ["יעלה", "ירד", "לא ישתנה", "לא ניתן לדעת", "אף תשובה"], "correct": 0},
            {"number": 2, "topic": "היצע", "stem": "שאלה שאין לה תשובה במפתח הרשמי",
             "options": ["א", "ב", "ג", "ד", "ה"], "correct": None},
        ])
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    exam = tutor.resolve_exam("כלכלה")
    unit_id, _ = tutor.save_unit("economics", "בחינת עבר", "past_exam", "שאלון " * 100)
    assert run(tutor.extract_past_exam(exam, unit_id, "שאלון " * 100)) == (1, 1)
    q = tutor._one("SELECT * FROM tutor_questions")
    assert (q["origin"], q["verified"], q["correct"]) == ("past_exam", "official", 0)
    assert "מבחינת עבר של הרשות" in tutor._question_text(q)


def test_url_ingest_is_limited_to_the_official_bank():
    assert "רק מהמאגר הרשמי" in run(tutor.study_add_url("https://example.com/a.pdf", "כלכלה"))
    assert "רק מהמאגר הרשמי" in run(tutor.study_add_url("http://www.isa.gov.il/a.pdf", "כלכלה"))
    assert "רק מהמאגר הרשמי" in run(
        tutor.study_add_url("https://isa.gov.il.evil.com/a.pdf", "כלכלה"))


def test_isa_exams_get_five_options():
    assert tutor.option_count(tutor.resolve_exam("חשבונאות")) == 5
    assert tutor.option_count(tutor.resolve_exam("משכנתאות")) == 4


def test_run_now_ignores_the_window_but_not_the_pause(monkeypatch):
    fetched, notes, notify = wire(monkeypatch, {
        "https://www.regevgutman.co.il/courses/economics-isa/": COURSE_PAGE,
        TOPIC: TOPIC_PAGE.replace(f'<iframe src="{BOOK}"></iframe>', ""),
        "https://iframe.mediadelivery.net/embed/660752/6476fc26-b83b-4e74-acb0-09d09f292449": EMBED,
        "https://vz-969d48de-bd0.b-cdn.net/6476fc26-b83b-4e74-acb0-09d09f292449/playlist.m3u8": MASTER,
    })
    tutor_rg.kv_set("rg_cookie", COOKIE)
    noon = NIGHT.replace(hour=12)
    assert run(tutor_rg.tick(notify, noon)) == "מחוץ לשעות"
    assert run(tutor_rg.tick(notify, noon, force=True)).startswith("done")
    tutor_rg.kv_set("rg_paused", "לבקשתך")
    assert run(tutor_rg.tick(notify, noon, force=True)).startswith("מושהה")


def test_free_sample_lesson_goes_last():
    page = '''
    <a href="/courses/economics-isa/lessons/economics-isa-10/">צפיה בשיעור לדוגמה &gt;</a>
    <a href="/courses/economics-isa/lessons/economics-isa-10/topic/s1/">תחרות משוכללת</a>
    <a href="/courses/economics-isa/lessons/economics-isa-1/">גשו לשיעור</a>
    <a href="/courses/economics-isa/lessons/economics-isa-1/topic/a/">עקומת תמורה</a>
    <a href="/courses/economics-isa/lessons/economics-isa-2/topic/b/">עלויות</a>
    '''
    assert [i["title"] for i in tutor_rg.parse_outline(page, "economics-isa")] == \
        ["עקומת תמורה", "עלויות", "תחרות משוכללת"]


def test_relative_booklet_path_inside_javascript():
    # כך זה נראה בדף שיעור אמיתי של משתמש מחובר (קטע מהאבחון)
    page = ('if (theQuestionsURL == null){ document.write(\'<iframe class="flipbookFrame questions" '
            'name="questions-lesson-id-100369" src="/wp-content/themes/flipbook/lesson-id-100369/'
            'questions/FlipBook/questions.html" frameborder="0"></iframe>\'); } '
            'document.write(\'<iframe class="flipbookFrame answers" src="/wp-content/themes/'
            'flipbook/lesson-id-100369/answers/FlipBook/answers.html"></iframe>\');')
    assert tutor_rg.find_questions_booklet(page) == (
        "https://www.regevgutman.co.il/wp-content/themes/flipbook/lesson-id-100369/"
        "questions/FlipBook/questions.html")
    only_answers = page.split("document.write('<iframe class=\"flipbookFrame answers\"")[1]
    assert tutor_rg.find_questions_booklet("x" + only_answers) is None


def test_sample_lesson_goes_to_its_real_place_when_listed_again():
    def link(lesson, topic, label=""):
        return (f'<a href="/courses/c/lessons/{lesson}/topic/{topic}/">{label or topic}</a>')
    head = '<a href="/courses/c/lessons/l2/">שיעור לדוגמה</a>'
    page = head + link("l2", "b1") + link("l1", "a1") + link("l2", "b1") + link("l3", "c1")
    assert [i["title"] for i in tutor_rg.parse_outline(page, "c")] == ["a1", "b1", "c1"]
    once = head + link("l2", "b1") + link("l1", "a1") + link("l3", "c1")
    assert [i["title"] for i in tutor_rg.parse_outline(once, "c")] == ["a1", "c1", "b1"]


def test_past_exam_is_read_by_question_number_with_retries(monkeypatch):
    calls = []

    def q(n, correct=0, stem=None):
        return {"number": n, "topic": "נ", "stem": stem or f"נוסח מלא של שאלה מספר {n} בבחינה",
                "options": ["א", "ב", "ג", "ד", "ה"], "correct": correct}

    async def fake_llm(prompt, max_tokens=4000):
        lo = int(re.search(r"שאלות מספר (\d+) עד", prompt).group(1))
        calls.append(lo)
        assert "תשובות נכונות: 1 א" in prompt.split("השאלון:")[0]          # המפתח כולו, לא רק סוף הקובץ
        if lo == 1:
            return json.dumps([q(1), q(2), q(2, stem="אותה שאלה שוב בניסוח קצת אחר"), q(3), q(4), q(5), q(9)])
        if lo == 6:
            return None if calls.count(6) < 3 else json.dumps([q(n) for n in range(6, 11)])
        if lo == 11:
            return "לא JSON" if calls.count(11) < 2 else json.dumps([q(n, None if n == 13 else 2) for n in range(11, 16)])
        if lo in (19, 20):                                             # שאלה שחסרה מתבקשת לבדה
            return json.dumps(q(19, 4)) if lo == 19 else "[]"
        return json.dumps([q(16), q(17), q("שאלה 18"), {"number": 19, "stem": "קצר", "options": []}])
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    monkeypatch.setattr(tutor, "PAST_EXAM_WAITS", (0, 0))
    exam = tutor.resolve_exam("כלכלה")
    content = "מבחן בכלכלה " + "שאלה ארוכה " * 3000 + "תשובות נכונות: 1 א 2 ב " + "שורה במפתח " * 300
    items = run(tutor.past_exam_items(exam, content))
    assert [i["number"] for i in items] == list(range(1, 20))          # כל מספר פעם אחת; 9 מחוץ לטווח לא נכנס פעמיים
    # קריאה שנכשלה חוזרת; אין 21-25 כשהמפתח נגמר ב-20; 19 ו-20 שחסרו מתבקשות אחת-אחת
    assert calls == [1, 6, 6, 6, 11, 11, 16, 19, 20]
    unit_id, _ = tutor.save_unit("economics", "בחינת עבר ב", "past_exam", content)
    assert tutor.save_past_exam(exam, unit_id, items) == (18, 1)       # שאלה 13 בלי תשובה במפתח
