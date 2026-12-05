"""בדיקות אבטחה ועמידות: וובהוק, נקודות הקצה של הקליטה, הורדות, מחשבון, חיפוש."""
import asyncio
import json
import os

import pytest

os.environ.setdefault("TELEGRAM_API_TOKEN", "test-token")
os.environ.setdefault("GROQ_API_KEY", "x")

from fastapi import FastAPI                                          # noqa: E402
from fastapi.testclient import TestClient                            # noqa: E402

from app import db, policy, tutor, tutor_rg, tutor_rubric            # noqa: E402
from app.api import routes                                           # noqa: E402

TOPIC = "https://www.regevgutman.co.il/courses/economics-isa/lessons/l1/topic/t/"


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db(); tutor.init_tables(); tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    monkeypatch.setattr(tutor_rg, "UPLOAD_TOKEN", "study-secret")
    monkeypatch.setattr(routes, "_webhook_secret", "")
    spawned = []
    monkeypatch.setattr(tutor_rg, "spawn_ingest", lambda *a: spawned.append(a))
    app = FastAPI()
    app.include_router(routes.router)
    return {"client": TestClient(app), "spawned": spawned}


# ---------------------------------------------------------------- וובהוק

def test_webhook_rejects_updates_that_do_not_come_from_telegram(fresh, monkeypatch):
    client = fresh["client"]
    monkeypatch.setattr(policy, "ALLOWED_CHAT_IDS", {1})
    secret = routes.webhook_secret("123:abc")
    assert len(secret) == 64 and secret == routes.webhook_secret("123:abc")
    assert secret != routes.webhook_secret("123:abd")
    routes.expect_webhook_secret(secret)
    forged = {"update_id": 9001, "callback_query": {"id": "c", "data": "tq:x",
                                                    "message": {"chat": {"id": 1},
                                                                "message_id": 1}}}
    handled = []

    async def fake_callback(cb):
        handled.append(cb)
    monkeypatch.setattr(tutor, "handle_callback", fake_callback)
    assert client.post("/webhook", json=forged).status_code == 403
    assert client.post("/webhook", json=forged, headers={
        "X-Telegram-Bot-Api-Secret-Token": "wrong"}).status_code == 403
    assert handled == []
    ok = client.post("/webhook", json=forged,
                     headers={"X-Telegram-Bot-Api-Secret-Token": secret})
    assert ok.status_code == 200 and len(handled) == 1
    # אפשר לכבות את האכיפה אם משהו בדרך מסיר את הכותרת
    monkeypatch.setenv("WEBHOOK_SECRET_ENFORCE", "0")
    routes.expect_webhook_secret(secret)
    assert client.post("/webhook", json={"update_id": 9002}).status_code == 200


# ---------------------------------------------------------------- נקודות הקצה של הקליטה

def test_study_endpoints_need_the_token(fresh):
    client = fresh["client"]
    for path in ("/study/rg/done", "/study/rg/command"):
        assert client.get(path).status_code == 403
        assert client.get(path, params={"token": "nope"}).status_code == 403
        assert client.get(path, headers={"X-Study-Token": "study-secret"}).status_code == 200
        assert client.get(path, params={"token": "study-secret"}).status_code == 200   # רץ ישן
    assert client.post("/study/rg/upload", data={"exam": "economics", "kind": "video",
                                                 "url": TOPIC}).status_code == 403


def test_upload_validates_what_it_stores(fresh, monkeypatch):
    client, headers = fresh["client"], {"X-Study-Token": "study-secret"}
    good = {"exam": "economics", "kind": "video", "url": TOPIC, "lesson": "l1", "title": "ש"}
    audio = {"files": ("a.mp3", b"x" * 100, "audio/mpeg")}

    def post(**changes):
        return client.post("/study/rg/upload", headers=headers, data={**good, **changes},
                           files=audio).status_code
    assert post() == 200 and len(fresh["spawned"]) == 1
    assert post(exam="no-such-exam") == 400
    assert post(kind="exe") == 400
    assert post(url="https://evil.example/courses/x/") == 400
    assert post(url="http://www.regevgutman.co.il/courses/x/") == 400
    assert post(url="file:///etc/passwd") == 400
    # חוברת מועלית עם כתובת של דף באתר שאינו דף קורס
    assert post(kind="booklet", url="https://www.regevgutman.co.il/wp-content/themes/"
                                    "flipbook/lesson-id-3/questions/FlipBook/questions.html") == 200
    monkeypatch.setattr(tutor_rg, "MAX_UPLOAD_BYTES", 50)
    assert post() == 413
    assert len(fresh["spawned"]) == 2


def test_course_slug_is_strict():
    slug = tutor_rg.course_slug
    assert slug("https://www.regevgutman.co.il/courses/economics-isa/") == "economics-isa"
    assert slug("https://www.regevgutman.co.il/courses/economics-isa/lessons/x/") == "economics-isa"
    for bad in ("https://www.regevgutman.co.il/courses/../wp-admin/",
                "https://www.regevgutman.co.il/courses/a b/",
                "https://www.regevgutman.co.il.evil.example/courses/x/"):
        assert slug(bad) is None, bad
    # ניסיון להבריח נתיב בקידוד: נשמר רק המזהה הנקי
    assert slug("https://www.regevgutman.co.il/courses/x%2F..%2Fy/") == "x"


# ---------------------------------------------------------------- הורדה מהמאגר הרשמי

class _Resp:
    def __init__(self, status, body=b"", location="", url=""):
        import httpx
        self.status_code, self._body = status, body
        self.headers = {"location": location} if location else {}
        self.url = httpx.URL(url)

    async def aiter_bytes(self):
        for i in range(0, len(self._body), 1000):
            yield self._body[i:i + 1000]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _client(pages, seen):
    class Client:
        def __init__(self, **kwargs):
            assert kwargs.get("follow_redirects") is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, method, url):
            seen.append(url)
            status, body, location = pages[url]
            return _Resp(status, body, location, url)
    return Client


def test_official_download_never_follows_a_redirect_off_site(monkeypatch):
    import httpx
    seen = []
    pages = {
        "https://www.isa.gov.il/a.pdf": (302, b"", "/files/b.pdf"),
        "https://www.isa.gov.il/files/b.pdf": (200, b"%PDF-1.7 ok", ""),
        "https://www.isa.gov.il/evil.pdf": (302, b"", "http://169.254.169.254/latest/meta-data"),
        "https://www.isa.gov.il/big.pdf": (200, b"%PDF" + b"x" * (tutor.MAX_FILE_BYTES + 5), ""),
    }
    monkeypatch.setattr(httpx, "AsyncClient", _client(pages, seen))
    assert asyncio.run(tutor._download_official("https://www.isa.gov.il/a.pdf")) == \
        ("ok", b"%PDF-1.7 ok")
    status, body = asyncio.run(tutor._download_official("https://www.isa.gov.il/evil.pdf"))
    assert "מחוץ למאגר הרשמי" in status and body == b""
    assert "http://169.254.169.254/latest/meta-data" not in seen
    assert asyncio.run(tutor._download_official("https://www.isa.gov.il/big.pdf"))[0] == "too_big"
    assert asyncio.run(tutor._download_official("https://evil.example/x.pdf"))[0] != "ok"
    assert seen.count("https://evil.example/x.pdf") == 0


# ---------------------------------------------------------------- מחשבון וחיפוש

def test_calculator_cannot_be_used_to_hang_the_server():
    import time
    assert tutor.safe_eval("100*1.05**3") == pytest.approx(115.7625)
    assert tutor.safe_eval("pow(2, 10)") == 1024
    start = time.time()
    for expr in ("((9**200)**200)**200", "pow(pow(pow(9, 200), 200), 200)", "9**9**9",
                 "10**201", "(-8)**0.5", "0**-1", "__import__('os').system('id')",
                 "(1).__class__", "[1]*10**9", "'a'*10**9", "lambda: 1"):
        with pytest.raises(Exception):
            tutor.safe_eval(expr)
    assert time.time() - start < 1
    assert tutor.calc_matches("((9**200)**200)**200", "5") is None


def test_search_survives_punctuation_and_operator_words():
    tutor.save_unit("economics", "יחידה 1", "transcript",
                    "עקומת הביקוש יורדת. NOT a drill, AND more. עלות אלטרנטיבית 10% " * 5)
    for query in ("מה זה ביקוש?", "ביקוש, היצע.", "ביקוש AND NOT היצע", "NEAR(ביקוש)",
                  'ביקוש" OR 1=1 --', "עלות אלטרנטיבית (10%)", "ביקוש*", "{ביקוש}", "^ביקוש:"):
        assert tutor.search_content(query, "economics"), query
    assert tutor.search_content("???") == [] and tutor.search_content("") == []
    # אות שימוש והטיה: "ביקוש" מוצא את "הביקוש", ו"לעקומה" את "עקומת"
    assert tutor.search_content("ביקוש", "economics")
    assert tutor.search_content("לעקומ", "economics")
    assert not tutor.search_content("פיזיקה קוונטית", "economics")


# ---------------------------------------------------------------- שאלה פתוחה

def test_a_request_after_an_open_question_is_not_graded_as_an_answer(monkeypatch):
    sent = []

    async def fake_tg(method, payload):
        sent.append(payload)
        return {"ok": True, "result": {"message_id": 1}}

    async def boom(prompt, max_tokens=4000):
        raise AssertionError("בקשה אינה תשובה: אין מה לבדוק")
    monkeypatch.setattr(tutor, "_tg", fake_tg)
    monkeypatch.setattr(tutor, "_llm", boom)
    uid, _ = tutor.save_unit("economics", "יחידה 1", "transcript", "תוכן " * 60)
    qid = tutor._exec(
        "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, explanation, "
        "created_at) VALUES ('economics', ?, 'נ', 'open', 'booklet', "
        "'הסבירו מהי עלות אלטרנטיבית ותנו דוגמה מספרית קצרה.', 'פתרון', 'x')", (uid,))
    asyncio.run(tutor.send_question(1, tutor._one(
        "SELECT * FROM tutor_questions WHERE id = ?", (qid,))))
    for text in ("תני לי רמז בבקשה על השאלה הזאת", "אני לא מבין מה שואלים כאן בכלל",
                 "תסבירי לי קודם מה זה עלות אלטרנטיבית", "אפשר לדלג על השאלה הזאת בבקשה",
                 "לא יודע את התשובה לשאלה הזאת עכשיו"):
        assert asyncio.run(tutor_rubric.try_answer(1, text)) is None, text
    assert not tutor._rows("SELECT * FROM tutor_attempts") and tutor._session(1) is not None


def test_broken_button_data_does_not_raise(monkeypatch):
    async def fake_tg(method, payload):
        return {"ok": True, "result": {"message_id": 1}}
    monkeypatch.setattr(tutor, "_tg", fake_tg)
    for data in ("tq:a", "tq:a:abc:xyz", "tq:w:1", "tc:g:1", "tc:g:x:y", "tp:n", "tp:g:x:y",
                 "ts:a:1", "tq:", "tq:zzz:1:2:3"):
        asyncio.run(tutor.handle_callback({"id": "c", "data": data,
                                           "message": {"chat": {"id": 1}, "message_id": 1}}))
