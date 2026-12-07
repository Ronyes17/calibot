"""
מקור חומר למורה: אתר הקורסים של רגב גוטמן (LearnDash + Bunny Stream).

ניקול עוברת בלילה על הקורסים שרון רשום אליהם, שיעור אחרי שיעור:
  סרטון  -> אודיו ברזולוציה הנמוכה ביותר -> תמלול -> יחידת חומר + שאלות
  חוברת תרגילים (דפדוף) -> תמונות העמודים -> OCR -> יחידת חומר + תרגילים

נעשה באישור בכתב של בעל האתר (1.12.2026), בתנאים שלו ושלנו:
- רק עם החשבון האישי של רון. אין סיסמה בשרת: רון מתחבר בדפדפן בעצמו
  (ההתחברות מוגנת ב-reCAPTCHA ואנחנו לא עוקפים אותה) ומוסר את עוגיית
  ההתחברות בפקודה /rgcookie. כשהיא פגה — ניקול מבקשת חדשה.
- בלי עומס: בקשה אחת בכל פעם, השהיה בין בקשות, סרטון אחד בכל ריצה,
  תקרה יומית, רק בשעות הלילה, ועצירה מיידית ב-403/429.
- רק חוברות התרגילים. חוברות הפתרונות מסומנות "לצפייה באתר בלבד"
  והאישור לא כולל אותן — לא מורידים אותן.
- סרטון עם DRM לא מורידים. התמלולים נשארים במסד המקומי בלבד.

env (ברירות מחדל בסוגריים):
  RG_ENABLED (1)   RG_HOURS (00:30-06:30)   RG_MAX_PER_DAY (20)
  RG_DELAY_SEC (8)   RG_QUESTIONS_PER_VIDEO (4)
  RG_COURSES (economics=economics-isa,accounting=full-accounting-isa-2,
              finance=full-finance-isa)
"""

import asyncio
import html as html_lib
import json
import logging
import os
import re
import shutil
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urljoin, urlparse

from app import db, tutor

logger = logging.getLogger(__name__)

BASE = os.getenv("RG_BASE", "https://www.regevgutman.co.il").rstrip("/")
ENABLED = os.getenv("RG_ENABLED", "1") != "0"
MODE = os.getenv("RG_MODE", "server")          # server = השרת פונה לאתר; local = המחשב פונה
UPLOAD_TOKEN = os.getenv("STUDY_UPLOAD_TOKEN", "")
LOCAL_HOURS = os.getenv("RG_LOCAL_HOURS", "19:00-02:00")
HOURS = os.getenv("RG_HOURS", "00:30-06:30")
MAX_PER_DAY = int(os.getenv("RG_MAX_PER_DAY", 20))
DELAY = float(os.getenv("RG_DELAY_SEC", 8))
QUESTIONS_PER_VIDEO = int(os.getenv("RG_QUESTIONS_PER_VIDEO", 4))
# כתיבת שאלות בזמן הקליטה צורכת פי כמה יותר מכסה מהתמלול עצמו. כברירת מחדל
# הקליטה רק מתמללת, והשאלות נכתבות אחר כך בקצב קבוע (fill_questions), קודם
# ליחידות של המפגשים הקרובים.
QUESTIONS_AT_INGEST = os.getenv("RG_QUESTIONS_AT_INGEST", "0") == "1"
FILL_PER_DAY = int(os.getenv("RG_FILL_PER_DAY", 30))          # יחידות ביום
FILL_PER_RUN = int(os.getenv("RG_FILL_PER_RUN", 5))
FILL_GAP = float(os.getenv("RG_FILL_GAP_SEC", 15))
QUOTA_RESET_HOUR = int(os.getenv("RG_QUOTA_RESET_HOUR", 10))  # מתי המכסה היומית מתחדשת
# בחבילה בתשלום אין מכסה יומית, אז אין מה לשמור לשיעור: RG_RESERVE_FOR_LESSON=0
RESERVE_FOR_LESSON = os.getenv("RG_RESERVE_FOR_LESSON", "1") != "0"
COURSES = dict(
    pair.split("=", 1) for pair in os.getenv(
        "RG_COURSES",
        "economics=economics-isa,accounting=full-accounting-isa-2,finance=full-finance-isa",
    ).split(",") if "=" in pair
)
MAX_BOOKLET_PAGES = 120
MAX_UPLOAD_FILES = 150                  # עמודי חוברת, או קובץ שמע אחד
MAX_UPLOAD_BYTES = int(os.getenv("STUDY_MAX_UPLOAD_MB", 300)) * 1024 * 1024
USER_AGENT = "NikolStudyBot/1.0 (personal study assistant; approved by site owner)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_rg_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exam TEXT NOT NULL, kind TEXT NOT NULL,         -- video | booklet
    url TEXT NOT NULL UNIQUE, lesson TEXT, title TEXT, position INTEGER,
    state TEXT NOT NULL DEFAULT 'new',              -- new | done | failed | skipped
    attempts INTEGER NOT NULL DEFAULT 0, note TEXT, done_at TEXT
);
CREATE TABLE IF NOT EXISTS tutor_kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS tutor_rg_qtried (unit_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS tutor_rg_courses (
    slug TEXT PRIMARY KEY, exam TEXT NOT NULL, added_at TEXT NOT NULL
);
"""


class Blocked(Exception):
    """האתר ביקש לעצור (403/429/אתגר). לא מנסים שוב עד שרון מאשר."""


class SessionExpired(Exception):
    pass


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)
    try:
        intro_first()
    except Exception as exc:                          # סדר הקורס הוא שיפור, לא תנאי לעלייה
        logger.warning("סידור הסברי הפתיחה נכשל: %s", exc)


def courses() -> list[tuple[str, str]]:
    """(בחינה, מזהה הקורס באתר) לפי סדר הקליטה: הקבועים, ואז מה שרון הוסיף."""
    out = list(COURSES.items())
    for r in tutor._rows("SELECT exam, slug FROM tutor_rg_courses ORDER BY added_at, slug"):
        if (r["exam"], r["slug"]) not in out:
            out.append((r["exam"], r["slug"]))
    return out


def course_slug(url: str) -> Optional[str]:
    """מזהה הקורס מתוך קישור לדף קורס באתר. None = לא קישור כזה."""
    parsed = urlparse(url.strip())
    if parsed.scheme != "https" or parsed.hostname not in (
            "regevgutman.co.il", "www.regevgutman.co.il"):
        return None
    m = re.match(r"^/courses/([\w\u0590-\u05FF\-]{1,120})(/|$)", unquote(parsed.path))
    return m.group(1) if m else None


def site_url(url: str) -> bool:
    """כתובת https באתר הקורסים (דף נושא או חוברת) — מה שהמחשב הביתי מעלה."""
    parsed = urlparse(url.strip())
    return parsed.scheme == "https" and parsed.hostname in (
        "regevgutman.co.il", "www.regevgutman.co.il")


def add_course(url: str, exam: Optional[dict]) -> str:
    slug = course_slug(url)
    if not slug:
        return ("אני יודעת לקלוט קורסים רק מהאתר של רגב גוטמן, מקישור לדף הקורס "
                "(regevgutman.co.il/courses/...). אתר אחר צריך התאמה של הקליטה.")
    if exam is None:
        names = ", ".join(e["name"] for e in tutor.exams())
        return ("לאיזו בחינה הקורס שייך? כתוב שוב עם שם הבחינה בסוף, למשל: "
                f"'הוסיפי קורס {url} אתיקה'.\nהבחינות: {names}")
    known = dict((s, e) for e, s in courses())
    if slug in known:
        return f"הקורס הזה כבר ברשימה (שייך ל{_exam_name(known[slug])})."
    tutor._exec("INSERT INTO tutor_rg_courses (slug, exam, added_at) VALUES (?, ?, ?)",
                (slug, exam["code"], tutor._now().isoformat()))
    if exam["status"] != "active":
        tutor._exec("UPDATE tutor_exams SET status = 'active' WHERE code = ?", (exam["code"],))
    return (f"הוספתי את הקורס לבחינה {exam['name']}. הוא ייקלט אחרי הקורסים שכבר "
            "ברשימה, לפי הסדר. הקליטה עצמה רצה מהמחשב שלך, עם ההתחברות שלך לאתר, "
            "אז הקורס חייב להיות פתוח בחשבון שלך.")


def remove_course(text: str) -> str:
    added = tutor._rows("SELECT exam, slug FROM tutor_rg_courses")
    slug = course_slug(next(iter(re.findall(r"https://\S+", text)), ""))
    exam = tutor.resolve_exam(re.sub(r"https://\S+", " ", text))
    hit = [r for r in added if r["slug"] == slug or (exam and r["exam"] == exam["code"])]
    if not hit:
        return ("לא מצאתי קורס כזה בין אלה שהוספת. את שלושת הקורסים הקבועים "
                "(כלכלה, חשבונאות, סטטיסטיקה ומימון) אי אפשר להסיר מכאן.")
    for r in hit:
        tutor._exec("DELETE FROM tutor_rg_courses WHERE slug = ?", (r["slug"],))
    return ("הסרתי מרשימת הקליטה: " + ", ".join(r["slug"] for r in hit)
            + ". מה שכבר נקלט נשאר בחומר.")


def courses_text() -> str:
    lines = ["📚 הקורסים ברשימת הקליטה, לפי הסדר:"]
    for i, (exam, slug) in enumerate(courses(), 1):
        lines.append(f"{i}. {_exam_name(exam)} — {slug}")
    lines.append("להוספה: 'הוסיפי קורס <קישור לדף הקורס> <שם הבחינה>'.")
    return "\n".join(lines)


def _exam_name(code: str) -> str:
    row = tutor._one("SELECT name FROM tutor_exams WHERE code = ?", (code,))
    return row["name"] if row else code


def kv_get(key: str) -> Optional[str]:
    row = tutor._one("SELECT value FROM tutor_kv WHERE key = ?", (key,))
    return row["value"] if row else None


def kv_set(key: str, value: Optional[str]) -> None:
    with db.get_conn() as conn:
        if value is None:
            conn.execute("DELETE FROM tutor_kv WHERE key = ?", (key,))
        else:
            conn.execute("INSERT OR REPLACE INTO tutor_kv (key, value) VALUES (?, ?)",
                         (key, value))


# ================================================================ פענוח דפים

def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def parse_outline(page: str, slug: str) -> list[dict]:
    """רשימת הנושאים של קורס מדף הקורס, לפי סדר ההופעה."""
    prefix = f"/courses/{slug}/lessons/"
    items, seen, samples, again = [], {}, set(), set()
    for n, m in enumerate(re.finditer(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S)):
        href = m.group(1).split("#")[0]
        path = unquote(urlparse(href).path)
        if prefix in path and "/topic/" not in path and "לדוגמה" in _clean(m.group(2)):
            samples.add(path.split(prefix, 1)[1].strip("/"))
        if prefix not in path or "/topic/" not in path:
            continue
        url = urljoin(BASE + "/", href)
        if url in seen:
            # שיעור הדוגמה מופיע בראש הדף ואולי שוב במקומו האמיתי בקורס: המקום
            # האמיתי הוא זה שקובע את הסדר.
            if seen[url]["lesson"] in samples:
                seen[url]["at"] = n
                again.add(seen[url]["lesson"])
            continue
        title = re.sub(r"\s*אורך\s*:?\s*[\d:]+\s*$", "", _clean(m.group(2)))
        if not title:
            continue
        item = {"url": url, "title": title[:200], "at": n,
                "lesson": path.split(prefix, 1)[1].split("/", 1)[0]}
        seen[url] = item
        items.append(item)
    # שיעור הדוגמה החינמי מוצג בראש הדף, לפני שיעור 1. לומדים לפי סדר
    # הקורס: אם הוא מופיע שוב בהמשך הדף הוא עובר לשם, ואחרת לסוף (sort יציב:
    # שאר הסדר נשמר).
    items.sort(key=lambda i: i["at"])
    items.sort(key=lambda i: i["lesson"] in samples and i["lesson"] not in again)
    return [{k: v for k, v in i.items() if k != "at"} for i in items]


def is_logged_in(page: str) -> bool:
    body = re.search(r"<body[^>]*class=\"([^\"]*)\"", page)
    return bool(body and "logged-in" in body.group(1).split())


def find_video(page: str) -> Optional[tuple[str, str]]:
    """(library, video_id) של נגן Bunny Stream בדף, אם יש."""
    m = re.search(r"iframe\.mediadelivery\.net/embed/(\d+)/([0-9a-f-]{36})", page)
    return (m.group(1), m.group(2)) if m else None


def find_questions_booklet(page: str) -> Optional[str]:
    """כתובת חוברת התרגילים. חוברת הפתרונות (answers) לעולם לא מוחזרת."""
    # בדפי השיעור הכתובת יחסית (/wp-content/...) ונכתבת מתוך JavaScript;
    # בשיעור הדוגמה היא מלאה. מקבלים את שתיהן ומשלימים לכתובת מלאה.
    for m in re.finditer(
            r'(?:https?://[^"\'\s]+)?/wp-content/themes/flipbook/[^"\'\s]+?\.html', page):
        url = urljoin(BASE + "/", m.group(0))
        if "/questions/" in url and "/answers/" not in url:
            return url
    return None


def embed_info(embed_page: str) -> dict:
    drm = bool(re.search(r"Drm\s*=\s*true", embed_page, re.I))
    m = re.search(r"https://[\w.-]+\.b-cdn\.net/[0-9a-f-]{36}/playlist\.m3u8", embed_page)
    return {"drm": drm, "playlist": m.group(0) if m else None}


def lowest_variant(master: str, master_url: str) -> str:
    """הגרסה עם קצב הנתונים הנמוך ביותר מתוך master playlist."""
    best, best_bw = None, None
    lines = master.splitlines()
    for i, line in enumerate(lines):
        m = re.search(r"#EXT-X-STREAM-INF:.*?BANDWIDTH=(\d+)", line)
        if not m:
            continue
        uri = next((x.strip() for x in lines[i + 1:] if x.strip() and not x.startswith("#")),
                   None)
        if uri and (best_bw is None or int(m.group(1)) < best_bw):
            best, best_bw = uri, int(m.group(1))
    return urljoin(master_url, best) if best else master_url


# ================================================================ רשת

async def _get(url: str, cookie: bool = False, binary: bool = False):
    """בקשה אחת, עם השהיה אחריה. 403/429 = עוצרים הכול."""
    import httpx
    headers = {"User-Agent": USER_AGENT}
    if cookie:
        if urlparse(url).netloc != urlparse(BASE).netloc:
            raise ValueError("העוגייה נשלחת רק לאתר הקורס")
        value = kv_get("rg_cookie")
        if not value:
            raise SessionExpired()
        headers["Cookie"] = value
    if "b-cdn.net" in url or "mediadelivery.net" in url:
        headers["Referer"] = "https://iframe.mediadelivery.net/"
    async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
        resp = await client.get(url, headers=headers)
    await asyncio.sleep(DELAY)
    if resp.status_code in (403, 429, 503) or "cf-mitigated" in resp.headers:
        raise Blocked(f"{resp.status_code} מ-{urlparse(url).netloc}")
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.content if binary else resp.text


def _download_audio(playlist: str, out: Path) -> None:
    """HLS -> mp3 מונו 16kHz. ffmpeg מוריד מקטע אחרי מקטע, חיבור אחד."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg לא מותקן")
    import subprocess
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-user_agent", USER_AGENT,
         "-headers", "Referer: https://iframe.mediadelivery.net/\r\n",
         "-i", playlist, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(out)],
        check=True, timeout=1800)


# ================================================================ עבודה

async def sync_outline(exam: str, slug: str = "") -> int:
    """מעדכן את רשימת הנושאים של קורס. הדף ציבורי — לא צריך התחברות."""
    slug = slug or dict(courses()).get(exam)
    if not slug:
        return 0
    page = await _get(f"{BASE}/courses/{slug}/")
    if not page:
        return 0
    added = 0
    with db.get_conn() as conn:
        for pos, item in enumerate(parse_outline(page, slug)):
            known = conn.execute("SELECT 1 FROM tutor_rg_items WHERE url = ?",
                                 (item["url"],)).fetchone()
            conn.execute(
                "INSERT INTO tutor_rg_items (exam, kind, url, lesson, title, position) "
                "VALUES (?, 'video', ?, ?, ?, ?) "
                "ON CONFLICT(url) DO UPDATE SET position = excluded.position",
                (exam, item["url"], item["lesson"], item["title"], pos))
            added += 0 if known else 1
    return added


def _next_item() -> Optional[dict]:
    exams = {e["code"]: e for e in tutor.exams(only_active=True)}
    order = sorted(
        (e for e in exams.values() if e["code"] in {c for c, _ in courses()}),
        key=lambda e: (not e["target"], tutor._exam_day(e)[0] or datetime.max.date(),
                       e["position"]))
    for e in order:
        row = tutor._one(
            "SELECT * FROM tutor_rg_items WHERE exam = ? AND state = 'new' "
            "ORDER BY (kind != 'booklet'), position, id LIMIT 1", (e["code"],))
        if row:
            return row
    return None


def _finish(item_id: int, state: str, note: str = "") -> None:
    tutor._exec(
        "UPDATE tutor_rg_items SET state = ?, note = ?, done_at = ?, "
        "attempts = attempts + 1 WHERE id = ?",
        (state, note[:300], tutor._now().isoformat(), item_id))


async def _process_booklet(item: dict) -> str:
    base = item["url"].rsplit("/", 1)[0] + "/files/mobile/"
    images = []
    for n in range(1, MAX_BOOKLET_PAGES + 1):
        data = await _get(f"{base}{n}.jpg", cookie=True, binary=True)
        if not data:
            break
        images.append((data, "image/jpeg"))
    if not images:
        return "אין עמודים"
    text = await tutor.ocr_images(images)
    exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (item["exam"],))
    unit_id, is_new = tutor.save_unit(item["exam"], item["title"], "booklet", text,
                                      source=item["url"])
    if is_new:
        unit = tutor._one("SELECT * FROM tutor_units WHERE id = ?", (unit_id,))
        await tutor.extract_booklet_questions(exam, unit_id, text)
        await tutor.generate_questions(exam, unit)
    return f"{len(images)} עמודים"


async def _process_video(item: dict) -> str:
    page = await _get(item["url"], cookie=True)
    if page is None:
        return "skipped:הדף לא קיים"
    if not is_logged_in(page):
        raise SessionExpired()

    # חוברת התרגילים של השיעור נרשמת כפריט נפרד, פעם אחת
    booklet = find_questions_booklet(page)
    if booklet:
        tutor._exec(
            "INSERT OR IGNORE INTO tutor_rg_items (exam, kind, url, lesson, title, position) "
            "VALUES (?, 'booklet', ?, ?, ?, ?)",
            (item["exam"], booklet, item["lesson"],
             f"חוברת תרגילים — {item['lesson']}", item["position"]))

    video = find_video(page)
    if not video:
        return "skipped:אין סרטון בדף"
    embed = await _get(f"https://iframe.mediadelivery.net/embed/{video[0]}/{video[1]}")
    info = embed_info(embed or "")
    if info["drm"]:
        return "skipped:הסרטון מוגן ב-DRM"
    if not info["playlist"]:
        return "skipped:לא נמצא playlist"
    master = await _get(info["playlist"])
    variant = lowest_variant(master or "", info["playlist"])

    with tempfile.TemporaryDirectory() as tmp:
        audio = Path(tmp) / "lesson.mp3"
        await asyncio.to_thread(_download_audio, variant, audio)
        text = await tutor.transcribe_audio(audio.read_bytes())
    if len(text.strip()) < 100:
        return "failed:תמלול ריק"
    exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (item["exam"],))
    unit_id, is_new = tutor.save_unit(item["exam"], item["title"], "transcript", text,
                                      source=item["url"])
    if is_new and QUESTIONS_PER_VIDEO > 0 and QUESTIONS_AT_INGEST:
        unit = tutor._one("SELECT * FROM tutor_units WHERE id = ?", (unit_id,))
        await tutor.generate_questions(exam, unit, QUESTIONS_PER_VIDEO)
    return f"{len(text)} תווים"


def _in_window(now: datetime) -> bool:
    start, end = (tuple(map(int, p.split(":"))) for p in HOURS.split("-"))
    t = (now.hour, now.minute)
    return start <= t <= end if start <= end else (t >= start or t <= end)


async def tick(notify, now: Optional[datetime] = None, force: bool = False) -> str:
    """
    ריצה אחת = פריט אחד לכל היותר. נקראת מהמתזמן כל רבע שעה.
    notify(text) שולח הודעה לרון — רק כשצריך ממנו משהו.
    """
    now = now or tutor._now()
    if not ENABLED:
        return "כבוי"
    if MODE == "local":
        return "מצב מקומי — הקליטה רצה מהמחשב"
    if kv_get("rg_paused"):
        return "מושהה: " + kv_get("rg_paused")
    if not force and not _in_window(now):
        return "מחוץ לשעות"
    if not kv_get("rg_cookie"):
        return "אין התחברות"
    today = now.date().isoformat()
    done_today = tutor._one(
        "SELECT COUNT(*) AS n FROM tutor_rg_items WHERE kind = 'video' AND done_at >= ? "
        "AND state = 'done'", (today,))["n"]
    if done_today >= MAX_PER_DAY:
        return "הגענו לתקרה היומית"

    item = None
    try:
        if kv_get("rg_synced") != today:
            for exam, slug in courses():
                await sync_outline(exam, slug)
            kv_set("rg_synced", today)
        item = _next_item()
        if item is None:
            return "אין מה להוריד"
        result = await (_process_booklet(item) if item["kind"] == "booklet"
                        else _process_video(item))
    except SessionExpired:
        kv_set("rg_cookie", None)
        await notify(
            "📚 ההתחברות לאתר הקורסים פגה, אז הפסקתי לקלוט שיעורים. התחבר לאתר "
            "בדפדפן ושלח לי עוגייה חדשה בפקודה /rgcookie (ההסבר ב-/rghelp).")
        return "ההתחברות פגה"
    except Blocked as exc:
        kv_set("rg_paused", f"האתר חסם ({exc})")
        await notify(
            f"📚 אתר הקורסים החזיר חסימה ({exc}), אז עצרתי לגמרי את קליטת השיעורים "
            "כדי לא להעמיס עליו. כשתרצה לחדש: 'תמשיכי לקלוט שיעורים'.")
        return "נחסם"
    except Exception as exc:
        logger.exception("קליטת פריט נכשלה")
        if item:
            gave_up = item["attempts"] + 1 >= 3
            tutor._exec("UPDATE tutor_rg_items SET attempts = attempts + 1, note = ?, "
                        "state = ? WHERE id = ?",
                        (str(exc)[:300], "failed" if gave_up else "new", item["id"]))
        return f"שגיאה: {exc}"

    state, note = "done", result
    for prefix in ("skipped", "failed"):
        if result.startswith(prefix + ":"):
            state, note = prefix, result[len(prefix) + 1:]
    _finish(item["id"], state, note)
    return f"{state}: {item['title']}"


# ================================================================ עיבוד מ-bytes (מצב מקומי)

async def _register_done(exam, kind, url, lesson, title):
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO tutor_rg_items (exam, kind, url, lesson, title, state, done_at) "
            "VALUES (?, ?, ?, ?, ?, 'done', ?) "
            "ON CONFLICT(url) DO UPDATE SET state='done', done_at=excluded.done_at",
            (exam, kind, url, lesson, title, tutor._now().isoformat()))


class QuotaExhausted(Exception):
    """שירותי התמלול/הקריאה לא זמינים כרגע (מכסה). הפריט חוזר לתור ולא נכשל."""


MAX_QUEUE = int(os.getenv("RG_MAX_QUEUE", 6))        # כמה פריטים המחשב רשאי להעלות מראש
PAUSE_DEFAULT_MIN = 45                                # כשלא ידוע מתי המכסה מתחדשת
_pause_notified = ""


def reserve_until() -> Optional[datetime]:
    """
    ביום לימוד, מהרגע שהמכסה היומית מתחדשת ועד סוף המפגש, הקליטה לא רצה:
    אחרת היא שורפת את המכסה לפני השיעור, וניקול נשארת בלי מודל ללמד.
    """
    if not RESERVE_FOR_LESSON:
        return None
    from app import tutor_sessions
    try:
        s = tutor_sessions.settings()
    except Exception:
        return None
    now = tutor._now()
    if now.weekday() not in s["days"]:
        return None
    end = now.replace(hour=s["end"].hour, minute=s["end"].minute, second=0, microsecond=0)
    start = now.replace(hour=QUOTA_RESET_HOUR, minute=0, second=0, microsecond=0)
    return end + timedelta(minutes=5) if start <= now < end else None


def pause_reason() -> str:
    """למה הקליטה מושהה כרגע ("" = לא מושהה)."""
    raw = kv_get("rg_quota_until")
    if raw and datetime.fromisoformat(raw) > tutor._now():
        return "המכסה היומית של שירות התמלול נגמרה"
    if reserve_until():
        return "המכסה נשמרת לשיעור של היום"
    return ""


def pause_until() -> Optional[datetime]:
    """עד מתי העיבוד בשרת מושהה: מכסה שנגמרה, או שמירת המכסה לשיעור."""
    raw = kv_get("rg_quota_until")
    quota = datetime.fromisoformat(raw) if raw else None
    if quota and quota <= tutor._now():
        quota = None
    candidates = [d for d in (quota, reserve_until()) if d]
    return max(candidates) if candidates else None


def _pause(seconds: float) -> datetime:
    until = tutor._now() + timedelta(seconds=max(seconds, PAUSE_DEFAULT_MIN * 60))
    current = pause_until()
    if current is None or until > current:
        kv_set("rg_quota_until", until.isoformat())
    return pause_until()


def units_without_questions() -> list[dict]:
    """
    יחידות שנקלטו ועוד אין להן שאלות, לפי סדר הדחיפות: קודם אלה שבמפגשים
    המתוכננים הקרובים, אחר כך לפי סדר הקורס.
    """
    rows = tutor._rows(
        "SELECT u.* FROM tutor_units u WHERE u.kind = 'transcript' "
        "AND NOT EXISTS (SELECT 1 FROM tutor_questions q WHERE q.unit_id = u.id) "
        "AND u.id NOT IN (SELECT unit_id FROM tutor_rg_qtried) ORDER BY u.id")
    if not rows:
        return []
    order = {}
    for i, sess in enumerate(tutor._rows(
            "SELECT units FROM tutor_plan_sessions WHERE state IN ('planned', 'active') "
            "ORDER BY day, id")):
        for uid in json.loads(sess["units"]):
            order.setdefault(uid, i)
    return sorted(rows, key=lambda u: (order.get(u["id"], 10 ** 6), u["id"]))


async def fill_questions() -> str:
    """
    כותב שאלות ליחידות שנקלטו בלעדיהן, כמה בכל ריצה ועד תקרה יומית. לא רץ
    כשהמכסה נגמרה או כשהיא שמורה לשיעור.
    """
    from app import vision
    if pause_until():
        return "מושהה"
    today = tutor._today().isoformat()
    used = int((kv_get("rg_fill_count") or "0") if kv_get("rg_fill_day") == today else 0)
    done = 0
    for i, unit in enumerate(units_without_questions()[:FILL_PER_RUN]):
        if used + done >= FILL_PER_DAY:
            break
        if i:
            await asyncio.sleep(FILL_GAP)
        exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (unit["exam"],))
        try:
            n = await tutor.generate_questions(exam, unit, QUESTIONS_PER_VIDEO)
        except Exception as exc:
            logger.warning("כתיבת שאלות ליחידה %s נכשלה: %s", unit["id"], exc)
            break
        if n == 0 and (vision.quota_blocked()
                       or not await tutor._llm("ענה במילה אחת: כן", max_tokens=16)):
            break                                     # המודל לא זמין: ננסה בריצה הבאה
        tutor._exec("INSERT OR IGNORE INTO tutor_rg_qtried (unit_id) VALUES (?)", (unit["id"],))
        done += 1
    kv_set("rg_fill_day", today)
    kv_set("rg_fill_count", str(used + done))
    return f"נכתבו שאלות ל-{done} יחידות ({used + done}/{FILL_PER_DAY} היום)"


def services_problem() -> str:
    """
    בעיית הגדרה שגורמת לקליטה לרוץ רק על הגיבוי. כשמפתח Groq חסר, כל התמלול
    וכל השאלות נופלים על Gemini החינמי, והמכסה היומית נגמרת אחרי עשרות
    סרטונים במקום מאות.
    """
    # רק כשהשרת מוגדר לעבוד עם Groq. שרת שמוגדר בכוונה על Gemini בלבד
    # (LLM_MODEL=gemini/...) לא צריך את המפתח הזה.
    model = os.getenv("LLM_MODEL", "groq/openai/gpt-oss-120b")
    if model.startswith("groq/") and not os.getenv("GROQ_API_KEY"):
        return ("המודל הראשי מוגדר ל-Groq אבל המפתח שלו חסר בשרת (GROQ_API_KEY בקובץ "
                "‎.env), אז הכול רץ על מודל הגיבוי.")
    return ""


def queued() -> int:
    return tutor._one("SELECT COUNT(*) AS n FROM tutor_rg_items "
                      "WHERE state = 'processing'")["n"]


def _transcript_ok(text: str) -> bool:
    """תמלול שלם: מספיק טקסט, ואף מקטע לא נפל (מקטע חסר = יחידה עם חור באמצע)."""
    return len(text.strip()) >= 100 and "לא תומלל]" not in text


async def ingest_video_bytes(exam_code, url, lesson, title, audio):
    from app import vision
    exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (exam_code,))
    if not exam:
        return f"בחינה לא מוכרת: {exam_code}"
    text = await tutor.transcribe_audio(audio)
    if not _transcript_ok(text):
        if vision.quota_blocked():
            raise QuotaExhausted("תמלול")              # המכסה נגמרה: לא אשמת הקובץ
        if "לא תומלל]" in text:
            # חלק מהמקטעים לא תומללו: לא שומרים יחידה עם חור. ניסיון חוזר, עד 3.
            raise RuntimeError("תמלול חלקי")
        return "תמלול ריק"
    unit_id, is_new = tutor.save_unit(exam_code, title, "transcript", text, source=url)
    if is_new and QUESTIONS_PER_VIDEO > 0 and QUESTIONS_AT_INGEST:
        unit = tutor._one("SELECT * FROM tutor_units WHERE id = ?", (unit_id,))
        await tutor.generate_questions(exam, unit, QUESTIONS_PER_VIDEO)
    await _register_done(exam_code, "video", url, lesson, title)
    return f"{len(text)} תווים"


async def ingest_booklet_bytes(exam_code, url, lesson, title, images):
    exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (exam_code,))
    if not exam:
        return f"בחינה לא מוכרת: {exam_code}"
    from app import vision
    text = await tutor.ocr_images([(d, "image/jpeg") for d in images])
    if len(text.strip()) < 50:
        if vision.quota_blocked():
            raise QuotaExhausted("קריאת חוברת")
        return "החוברת לא נקראה"
    unit_id, is_new = tutor.save_unit(exam_code, title, "booklet", text, source=url)
    if is_new:
        unit = tutor._one("SELECT * FROM tutor_units WHERE id = ?", (unit_id,))
        await tutor.extract_booklet_questions(exam, unit_id, text)
        await tutor.generate_questions(exam, unit)
    await _register_done(exam_code, "booklet", url, lesson, title)
    return f"{len(images)} עמודים"


MAX_ORDER = 5000


def set_order(exam: str, entries: list) -> int:
    """
    סדר הקורס כפי שהוא באתר: המחשב שולח לכל פריט את המקום שלו. הקליטה עצמה
    לא נעשית לפי הסדר (ניסיונות חוזרים, שיעור הדוגמה), ובלי זה מפגשי הלימוד
    היו מסודרים לפי סדר הקליטה. מחזיר כמה פריטים שינו מקום.
    """
    changed, pinned = 0, _pins()
    with db.get_conn() as conn:
        for e in entries[:MAX_ORDER]:
            url, pos = e.get("url"), e.get("position")
            if not isinstance(url, str) or isinstance(pos, bool) \
                    or not isinstance(pos, (int, float)) or url in pinned:
                continue                              # מקום שנקבע ידנית לא נדרס
            changed += conn.execute(
                "UPDATE tutor_rg_items SET position = ? WHERE url = ? AND exam = ? "
                "AND (position IS NULL OR position != ?)", (pos, url[:500], exam, pos)).rowcount
    changed += intro_first()
    if changed:
        _replan()
    return changed


def _replan() -> None:
    try:
        from app import tutor_sessions
        tutor_sessions.rebuild()                      # המפגשים נבנים מחדש לפי סדר הקורס
    except Exception as exc:
        logger.warning("בניית המפגשים מחדש אחרי עדכון הסדר נכשלה: %s", exc)


def _pins() -> dict:
    """מקומות שנקבעו שלא לפי דף הקורס (הסבר פתיחה, 'הזיזי את…'): כתובת -> מקום."""
    try:
        return json.loads(kv_get("order_pins") or "{}")
    except ValueError:
        return {}


def _pin(url: str, position: float) -> None:
    pins = _pins()
    pins[url] = position
    kv_set("order_pins", json.dumps(pins))
    tutor._exec("UPDATE tutor_rg_items SET position = ? WHERE url = ?", (position, url))


INTRO_RE = r"הסבר התחלתי|הסבר ראשוני|מבוא|הקדמה|פתיחה לנושא"


def intro_first() -> int:
    """
    בדף הקורס הסבר הפתיחה של שיעור מופיע לפעמים אחרי החלק הראשון שלו
    ("חלק א", ואז "הסבר התחלתי"). כשנושא כזה נמצא בין שלושת הראשונים בשיעור
    ואינו הראשון, הוא עובר לראש השיעור. מחזיר כמה נושאים זזו.
    """
    moved, pinned = 0, _pins()
    lessons = {}
    for r in tutor._rows("SELECT * FROM tutor_rg_items WHERE kind = 'video' "
                         "AND position IS NOT NULL ORDER BY exam, position, id"):
        lessons.setdefault((r["exam"], r["lesson"]), []).append(r)
    for rows in lessons.values():
        for r in rows[1:3]:
            if re.search(INTRO_RE, r["title"] or "") and r["url"] not in pinned \
                    and not re.search(INTRO_RE, rows[0]["title"] or ""):
                _pin(r["url"], rows[0]["position"] - 5)
                moved += 1
                break
    return moved


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text or "")).strip()


MOVE_RE = r"^\s*(הזיזי|תזיזי|העבירי|תעבירי)\s+את\s+(.+?)\s+(לפני|אחרי)\s+(.+?)\s*$"


def move_topic(text: str) -> Optional[str]:
    """'הזיזי את <נושא> לפני <נושא>': שינוי ידני של סדר הלימוד. None = לא הפקודה הזאת."""
    m = re.search(MOVE_RE, text)
    if not m:
        return None
    rows = tutor._rows("SELECT * FROM tutor_rg_items WHERE kind = 'video' "
                       "AND position IS NOT NULL ORDER BY exam, position, id")

    def find(words: str):
        want = _plain(words)
        hits = [r for r in rows if want and want in _plain(r["title"])]
        exact = [r for r in hits if _plain(r["title"]) == want]
        return exact or hits

    found = []
    for words in (m.group(2), m.group(4)):
        hits = find(words)
        if not hits:
            return (f"לא מצאתי נושא שמכיל '{words.strip()}'. כתוב חלק מהשם כפי שהוא "
                    "מופיע בתוכנית המפגשים.")
        if len(hits) > 1:
            names = "\n".join("• " + h["title"] for h in hits[:8])
            return f"'{words.strip()}' מתאים לכמה נושאים. כתוב שם מדויק יותר:\n{names}"
        found.append(hits[0])
    item, target = found
    if item["url"] == target["url"]:
        return "זה אותו נושא."
    if item["exam"] != target["exam"]:
        return "שני הנושאים בקורסים שונים. אפשר להזיז נושא רק בתוך הקורס שלו."
    same = [r for r in rows if r["exam"] == target["exam"] and r["url"] != item["url"]]
    at = next(i for i, r in enumerate(same) if r["url"] == target["url"])
    before = m.group(3) == "לפני"
    lo = same[at - 1]["position"] if before and at > 0 else \
        target["position"] - 10 if before else target["position"]
    hi = target["position"] if before else \
        same[at + 1]["position"] if at + 1 < len(same) else target["position"] + 10
    _pin(item["url"], (lo + hi) / 2)                  # באמצע, בין שני השכנים
    _replan()
    return (f"הזזתי: '{item['title']}' יילמד {m.group(3)} '{target['title']}'. "
            "המפגשים נבנו מחדש; 'תוכנית המפגשים' מציגה את הסדר.")


def done_urls():
    """כתובות שהמחשב לא צריך להביא שוב: נקלטו, או בעיבוד כרגע."""
    return [r["url"] for r in tutor._rows(
        "SELECT url FROM tutor_rg_items WHERE state IN ('done', 'processing')")]


def mark_processing(exam, kind, url, lesson, title):
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO tutor_rg_items (exam, kind, url, lesson, title, state) "
            "VALUES (?, ?, ?, ?, ?, 'processing') "
            "ON CONFLICT(url) DO UPDATE SET state = 'processing'",
            (exam, kind, url, lesson, title))


INGEST_GAP = float(os.getenv("RG_INGEST_GAP_SEC", 20))
_ingest_lock: Optional[asyncio.Lock] = None


async def _ingest_job(exam, kind, url, lesson, title, blobs):
    try:
        if kind == "video":
            result = await ingest_video_bytes(exam, url, lesson, title, blobs[0])
        else:
            result = await ingest_booklet_bytes(exam, url, lesson, title, blobs)
        row = tutor._one("SELECT state FROM tutor_rg_items WHERE url = ?", (url,))
        if row and row["state"] != "done":      # למשל "תמלול ריק"
            tutor._exec("UPDATE tutor_rg_items SET state = 'failed', note = ? "
                        "WHERE url = ?", (str(result)[:300], url))
        logger.info("קליטה מהמחשב: %s — %s", title, result)
    except QuotaExhausted as exc:
        from app import vision
        until = _pause(vision.quota_blocked())
        tutor._exec("UPDATE tutor_rg_items SET state = 'new', note = ? WHERE url = ?",
                    (f"ממתין למכסה ({exc})", url))
        logger.warning("מכסה נגמרה (%s). העיבוד מושהה עד %s", exc, until)
        await _notify_pause(until)
    except Exception as exc:
        logger.exception("עיבוד העלאה מהמחשב נכשל")
        # חוזר לתור: המחשב יביא אותו שוב בריצה הבאה (עד 3 ניסיונות)
        tutor._exec(
            "UPDATE tutor_rg_items SET attempts = attempts + 1, note = ?, "
            "state = CASE WHEN attempts + 1 >= 3 THEN 'failed' ELSE 'new' END "
            "WHERE url = ?", (str(exc)[:300], url))


async def _notify_pause(until: datetime) -> None:
    """הודעה אחת לרון על כל השהיה, לא על כל פריט."""
    global _pause_notified
    stamp = until.strftime("%Y-%m-%d %H")
    if _pause_notified == stamp or not tutor._owner:
        return
    _pause_notified = stamp
    try:
        from app import features
        await features.send_long(tutor._owner, (
            "📥 הקליטה הושהתה: המכסה היומית של שירות התמלול נגמרה. היא תמשיך לבד "
            f"ב-{until:%H:%M} ({until:%d/%m}). מה שהועלה ולא עובד חזר לתור, ושום דבר "
            "לא אבד."))
    except Exception:
        logger.exception("הודעת השהיה נכשלה")


async def _queued_ingest(exam, kind, url, lesson, title, paths):
    """
    עיבוד אחד בכל פעם, עם הפסקה בין פריטים. המחשב מעלה מהר יותר ממה
    שהמודלים מרשים; בלי תור, העיבוד צורך את כל המכסה וניקול מפסיקה לענות.
    הקבצים מחכים בדיסק ולא בזיכרון.
    """
    global _ingest_lock
    if _ingest_lock is None:
        _ingest_lock = asyncio.Lock()
    async with _ingest_lock:
        waited = False
        try:
            if pause_until():
                # המכסה נגמרה: לא מנסים (כל ניסיון מחכה דקות ונכשל). הפריט חוזר
                # לתור והמחשב יעלה אותו שוב כשהשירות יחזור.
                tutor._exec("UPDATE tutor_rg_items SET state = 'new' WHERE url = ? "
                            "AND state = 'processing'", (url,))
                return
            waited = True
            blobs = [Path(p).read_bytes() for p in paths]
            await _ingest_job(exam, kind, url, lesson, title, blobs)
        except OSError as exc:                        # הקובץ הזמני נעלם
            logger.warning("קובץ העלאה חסר (%s): %s", title, exc)
            tutor._exec("UPDATE tutor_rg_items SET state = 'new' WHERE url = ? "
                        "AND state = 'processing'", (url,))
        finally:
            for p in paths:
                try:
                    Path(p).unlink()
                except OSError:
                    pass
            if waited:
                await asyncio.sleep(INGEST_GAP)


def spawn_ingest(exam, kind, url, lesson, title, blobs):
    spool = Path(tempfile.gettempdir()) / "nikol-ingest"
    spool.mkdir(exist_ok=True)
    paths = []
    for blob in blobs:
        fd, name = tempfile.mkstemp(dir=spool, suffix=".bin")
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        paths.append(name)
    tutor._spawn(_queued_ingest(exam, kind, url, lesson, title, paths))


def local_command() -> dict:
    """מה המחשב צריך לעשות עכשיו. בקשה תקפה 12 שעות."""
    raw = kv_get("rg_local_request")
    run = False
    if raw:
        try:
            run = tutor._now() - datetime.fromisoformat(raw) < timedelta(hours=12)
        except ValueError:
            run = False
        if not run:
            kv_set("rg_local_request", None)
    return {"run": run}


def local_finished() -> None:
    kv_set("rg_local_request", None)


def reset_stuck():
    """בעלייה: פריט שנשאר 'processing' מהפעלה קודמת חוזר לתור."""
    tutor._exec("UPDATE tutor_rg_items SET state = 'new' WHERE state = 'processing'")


# ================================================================ מול רון

HELP = (
    "כדי שאוכל לקלוט את השיעורים מהאתר של רגב גוטמן אני צריכה את עוגיית "
    "ההתחברות שלך (בלי סיסמה):\n"
    "1. התחבר לאתר ב-Chrome במחשב.\n"
    "2. F12 ← לשונית Application ← Cookies ← www.regevgutman.co.il\n"
    "3. מצא את השורה ששמה מתחיל ב-wordpress_logged_in_ והעתק את השם ואת הערך.\n"
    "4. שלח לי: /rgcookie שם=ערך\n"
    "ההודעה תימחק מהצ'אט מיד אחרי שאשמור. העוגייה תקפה בערך שבועיים; כשתפוג "
    "אבקש חדשה."
)


def set_cookie(raw: str) -> str:
    value = raw.strip().strip('"')
    if "wordpress_logged_in_" not in value or "=" not in value:
        return ("זו לא נראית עוגיית התחברות. צריך את העוגייה ששמה מתחיל "
                "ב-wordpress_logged_in_, בצורה שם=ערך. /rghelp להסבר.")
    kv_set("rg_cookie", value)
    kv_set("rg_paused", None)
    return ("נשמר. אתחיל לקלוט שיעורים בלילה, בקצב איטי. "
            "'מה מצב קליטת השיעורים' יראה לך את ההתקדמות.")


def status_text() -> str:
    lines = ["📥 קליטה מהאתר של רגב גוטמן"]
    if not ENABLED:
        lines.append("כבויה (RG_ENABLED=0)")
    elif MODE == "local":
        # במצב מקומי השרת לא פונה לאתר, אז השהיה ישנה של השרת לא רלוונטית
        lines.append(f"רצה מהמחשב שלך, בשעות {LOCAL_HOURS}")
        if local_command()["run"]:
            lines.append("ביקשת קליטה עכשיו — המחשב קולט ברצף (אם הוא דלוק)")
        problem = services_problem()
        if problem:
            lines.append("⚠️ " + problem)
        working = queued()
        paused = pause_until()
        if paused:
            lines.append(f"⏸ מושהית: {pause_reason()}. תמשיך לבד "
                         f"ב-{paused:%H:%M} ({paused:%d/%m}).")
        waiting = len(units_without_questions())
        if waiting:
            lines.append(f"יחידות שעוד אין להן שאלות תרגול: {waiting} "
                         f"(נכתבות עד {FILL_PER_DAY} ביום, קודם למפגשים הקרובים)")
        if working:
            lines.append(f"בעיבוד כרגע בשרת: {working}")
    elif kv_get("rg_paused"):
        lines.append("מושהית — " + kv_get("rg_paused"))
    elif not kv_get("rg_cookie"):
        lines.append("ממתינה להתחברות — /rghelp")
    else:
        lines.append(f"פעילה, בשעות {HOURS}, עד {MAX_PER_DAY} סרטונים בלילה")
    for exam in dict.fromkeys(c for c, _ in courses()):
        e = tutor._one("SELECT name FROM tutor_exams WHERE code = ?", (exam,))
        rows = {r["state"]: r["n"] for r in tutor._rows(
            "SELECT state, COUNT(*) AS n FROM tutor_rg_items WHERE exam = ? AND "
            "kind = 'video' GROUP BY state", (exam,))}
        total = sum(rows.values())
        if not total:
            lines.append(f"{e['name'] if e else exam}: עוד לא נסרק")
            continue
        books = tutor._one(
            "SELECT COUNT(*) AS n FROM tutor_rg_items WHERE exam = ? AND kind = 'booklet' "
            "AND state = 'done'", (exam,))["n"]
        if MODE == "local":
            line = f"{e['name'] if e else exam}: {rows.get('done', 0)} סרטונים נקלטו, {books} חוברות"
            if rows.get("processing"):
                line += f", {rows['processing']} בתור לעיבוד"
        else:
            line = f"{e['name'] if e else exam}: {rows.get('done', 0)}/{total} סרטונים, {books} חוברות"
        extra = rows.get("skipped", 0) + rows.get("failed", 0)
        if extra:
            line += f" ({extra} דולגו או נכשלו)"
        lines.append(line)
    return "\n".join(lines)


async def study_source(action: str = "status") -> str:
    """מצב קליטת השיעורים מהאתר, השהיה, חידוש."""
    if action == "clear_pause":
        # אחרי שהבעיה נפתרה (מפתח שחזר, חיוב שהופעל) אין סיבה לחכות עד מחר
        global _pause_notified
        kv_set("rg_quota_until", None)
        _pause_notified = ""
        try:
            from app import vision
            vision.quota_until = 0.0
        except Exception:
            pass
        return "שחררתי את ההשהיה. " + status_text()
    if MODE == "local" and action in ("run_now", "resume"):
        # השרת חסום מול האתר; מבקשים מהמחשב הביתי להתחיל. הוא בודק כל שתי דקות.
        kv_set("rg_local_request", tutor._now().isoformat())
        return ("ביקשתי מהמחשב שלך להתחיל לקלוט. אם הוא דלוק, זה יתחיל תוך "
                "שתי דקות וימשיך עד התקרה היומית או עד שתגיד 'תעצרי לקלוט'. "
                "העבר לרון את ההודעה הזאת כלשונה.")
    if MODE == "local" and action == "pause":
        kv_set("rg_local_request", None)
        return "ביקשתי מהמחשב לעצור. הוא יסיים את הפריט הנוכחי ויעצור."
    if action == "pause":
        kv_set("rg_paused", "לבקשתך")
        return "השהיתי את קליטת השיעורים."
    if action == "resume":
        kv_set("rg_paused", None)
        return "חידשתי. " + status_text()
    if action == "run_now":
        # פריט אחד עכשיו, מחוץ לשעות הלילה. שאר המגבלות (תקרה, השהיה, חסימה) בתוקף.
        from app.services.telegram import send_telegram_message

        async def job():
            async def notify(text):
                await send_telegram_message(tutor._owner, text)
            result = await tick(notify, force=True)
            await send_telegram_message(tutor._owner, f"📥 קליטה עכשיו — {result}")

        tutor._spawn(job())
        return ("התחלתי לקלוט פריט אחד מהאתר ברקע. זה לוקח כמה דקות (הורדה ותמלול); "
                "הודעה תגיע כשזה מסתיים.")
    if action == "retry_failed":
        tutor._exec("UPDATE tutor_rg_items SET state = 'new', attempts = 0 "
                    "WHERE state = 'failed'")
        return "הפריטים שנכשלו חזרו לתור."
    return status_text()


TOOLS = [tutor._fn("study_source", (
    "קליטת השיעורים והחוברות מאתר הקורסים (רגב גוטמן): מצב ההתקדמות, השהיה, "
    "חידוש, ניסיון חוזר לפריטים שנכשלו, או קליטה של פריט אחד מיד."), {
    "action": {"type": "string",
               "enum": ["status", "pause", "resume", "retry_failed", "run_now"],
               "description": ("run_now = להתחיל לקלוט עכשיו ('תתחילי לקלוט', "
                               "'תקלטי שיעורים'); pause = לעצור ('תעצרי לקלוט')")},
})]
READ_EXECUTORS = {"study_source": study_source}
READ = set(READ_EXECUTORS)


def register() -> None:
    init_tables()
    reset_stuck()
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)
