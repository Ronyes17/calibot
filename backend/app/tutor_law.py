"""
חקיקה מהמקור: חוקים ותקנות לבחינות שהחומר שלהן הוא החוק עצמו (דיני
ניירות ערך ואתיקה, מקצועית א', הבחינות הפנסיוניות).

"הוסיפי חוק ניירות ערך לבחינת אתיקה": הנוסח המלא והמעודכן נקלט מ"ספר
החוקים הפתוח" בוויקיטקסט (he.wikisource.org) — נוסח משולב שמתעדכן אחרי
כל תיקון, ברישיון חופשי. זה לא פרסום רשמי של המדינה; הנוסח המחייב הוא
ברשומות, וכל סעיף כאן מפנה לדף המקור כדי שאפשר יהיה לבדוק.

החוק מפורק לסעיפים. מהסעיפים נבנות יחידות לימוד לפי פרקים (כך השיעורים,
החיפוש והכרטיסיות עובדים עליהן כמו על כל חומר), ושאלות התרגול שנוצרות
מהן מציינות את מספר הסעיף.

פעם בשבוע הנוסח נבדק שוב. סעיף שהשתנה מתעדכן, השאלות שנכתבו לפי הנוסח
הישן יוצאות מהתרגול ונכתבות מחדש, ורון מקבל הודעה — עם סימון של סעיפים
שכבר תרגל.

בקשה אחת לכל חוק, עם User-Agent מזהה, כדי לא להעמיס על ויקיטקסט.
"""

import asyncio
import hashlib
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import quote, unquote, urlparse

import httpx

from app import db, tutor

logger = logging.getLogger(__name__)

HOST = "he.wikisource.org"
USER_AGENT = "NikolStudyBot/1.0 (personal study assistant; one request per law per week)"
UNIT_CHARS = 7000                       # גודל יחידת לימוד (כמה סעיפים יחד)
UNITS_PER_RUN = int(os.getenv("LAW_UNITS_PER_RUN", 10))
QUESTIONS_PER_UNIT = int(os.getenv("LAW_QUESTIONS_PER_UNIT", 3))
GAP_SEC = float(os.getenv("LAW_GAP_SEC", 20))
CHECK_DAYS = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_laws (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exam TEXT NOT NULL, page TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
    added_at TEXT NOT NULL, checked_at TEXT
);
CREATE TABLE IF NOT EXISTS tutor_law_sections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    law_id INTEGER NOT NULL, number TEXT NOT NULL, heading TEXT, chapter TEXT,
    amended TEXT, text TEXT NOT NULL, hash TEXT NOT NULL, position INTEGER NOT NULL,
    unit_id INTEGER, changed_at TEXT, prev_text TEXT,
    UNIQUE (law_id, number)
);
CREATE TABLE IF NOT EXISTS tutor_law_units (
    unit_id INTEGER PRIMARY KEY, law_id INTEGER NOT NULL,
    questions_tried INTEGER NOT NULL DEFAULT 0
);
"""

CITE = ("זו חקיקה. כל שאלה בודקת הוראה אחת מהנוסח, ובהסבר (explanation) ציין את "
        "מספר הסעיף שעליו היא נשענת, למשל 'סעיף 12(א)'. אל תשאל על מספרי סעיפים "
        "עצמם ואל תשאל על הוראות שנמחקו.\n")


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)


# ================================================================ פירוק הנוסח

_INLINE = re.compile(r"\{\{ח:(חיצוני|פנימי|הערה)\|([^{}]*)\}\}")
_LINE = re.compile(r"^\{\{ח:(סעיף\*?|קטע\d|ת+)((?:\|[^{}]*)*)\}\}\s*(.*)$")


def _inline(text: str) -> str:
    """מנקה תבניות בתוך שורה: קישורים הופכים לטקסט שלהם."""
    text = text.replace("{{=}}", "=")
    for _ in range(6):
        new = _INLINE.sub(lambda m: m.group(2).split("|")[-1], text)
        if new == text:
            break
        text = new
    text = re.sub(r"\{\{[^{}|]*\|?([^{}]*)\}\}", lambda m: m.group(1).split("|")[-1], text)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text).replace("'''", "").replace("''", "")
    return re.sub(r"[ \t]+", " ", text).strip()


def parse(wikitext: str) -> tuple[str, list[dict]]:
    """
    (שם החוק, סעיפים). כל סעיף: number, heading, chapter, amended, text.
    תוספות נשמרות כסעיף אחד כל אחת ("תוספת 1").
    """
    m = re.search(r"\{\{ח:כותרת\|([^{}]*)\}\}", wikitext)
    title = _inline(m.group(1)) if m else ""
    sections, chapter, current = [], "", None

    def start(number: str, heading: str, amended: str = "") -> dict:
        number = number.strip() or f"—{len(sections) + 1}"
        if any(s["number"] == number for s in sections):
            number = f"{number} ({len(sections) + 1})"
        section = {"number": number, "heading": heading.strip(), "chapter": chapter,
                   "amended": amended.strip(), "lines": []}
        sections.append(section)
        return section

    for raw in wikitext.splitlines():
        line = raw.strip()
        if line.startswith(("{{ח:חתימות", "{{ח:סוגר", "{{ח:סוף")):
            if sections:
                break
            continue
        for _ in range(6):                           # תבניות פנימיות לפני פירוק השורה
            new = _INLINE.sub(lambda m: m.group(2).split("|")[-1], line)
            if new == line:
                break
            line = new
        m = _LINE.match(line)
        if not m:
            continue                                 # פתיח, תוכן עניינים, שורות ריקות
        kind, rest = m.group(1), _inline(m.group(3))
        args = [a for a in m.group(2).split("|")[1:]]
        positional = [a.strip() for a in args if "=" not in a]
        if kind.startswith("קטע"):
            anchor, name = (positional + ["", ""])[:2]
            if kind == "קטע2" or not chapter:
                chapter = _inline(name or anchor)
            if anchor.startswith("תוספת"):
                current = start(anchor, _inline(name))
            continue
        if kind == "סעיף":
            number, heading, amended = (positional + ["", "", ""])[:3]
            current = start(number, _inline(heading),
                            re.sub(r"^תיקון:\s*", "", _inline(amended)))
            if rest:
                current["lines"].append(rest)
            continue
        if current is None:
            continue
        if kind == "סעיף*":                           # פרט בתוספת או תת-סעיף ממוספר
            number, heading = (positional + ["", ""])[:2]
            current["lines"].append(" ".join(x for x in (number, _inline(heading), rest) if x))
            continue
        marker = positional[0] if positional else ""
        depth = len(kind) - 1                        # ת / תת / תתת
        current["lines"].append("  " * depth + " ".join(x for x in (marker, rest) if x))
    out = []
    for s in sections:
        text = "\n".join(l for l in s.pop("lines") if l.strip())
        if text or s["heading"]:
            out.append({**s, "text": text})
    return title, out


def _hash(section: dict) -> str:
    body = re.sub(r"\s+", " ", f"{section['heading']}|{section['text']}")
    return hashlib.sha1(body.encode("utf-8")).hexdigest()


def _render(section: dict) -> str:
    head = f"סעיף {section['number']}" if not section["number"].startswith("תוספת") \
        else section["number"]
    return (f"{head}. {section['heading']}".rstrip(". ") + "\n" + section["text"]).strip()


# ================================================================ מקור

def page_of(ref: str) -> Optional[str]:
    """שם הדף בוויקיטקסט מתוך קישור או שם של חוק. None = קישור לאתר אחר."""
    ref = ref.strip()
    if re.match(r"https?://", ref):
        parsed = urlparse(ref)
        if parsed.scheme != "https" or parsed.hostname != HOST:
            return None
        if parsed.path.startswith("/wiki/"):
            return unquote(parsed.path[len("/wiki/"):]).replace("_", " ").strip() or None
        m = re.search(r"[?&]title=([^&]+)", parsed.query or "")
        return unquote(m.group(1)).replace("_", " ").strip() if m else None
    return re.sub(r"\s+", " ", ref).strip(" .,:\"'") or None


def page_url(page: str) -> str:
    return f"https://{HOST}/wiki/" + quote(page.replace(" ", "_"))


async def fetch(page: str, hops: int = 0) -> tuple[Optional[str], str]:
    """(נוסח גולמי, שגיאה). נוסח None = לא הושג."""
    url = f"https://{HOST}/w/index.php"
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True,
                                     headers={"User-Agent": USER_AGENT}) as client:
            resp = await client.get(url, params={"title": page.replace(" ", "_"),
                                                 "action": "raw"})
    except Exception as exc:
        return None, f"לא הצלחתי להגיע לוויקיטקסט ({exc})."
    if resp.status_code == 404:
        return None, (f"לא מצאתי בספר החוקים הפתוח דף בשם '{page}'. בדוק את השם המדויק, "
                      "או שלח קישור לדף מ-he.wikisource.org.")
    if resp.status_code != 200:
        return None, f"ויקיטקסט החזיר שגיאה ({resp.status_code}). נסה שוב מאוחר יותר."
    m = re.match(r"\s*#(?:הפניה|REDIRECT)\s*\[\[([^\]|#]+)", resp.text)
    if m and m.group(1).strip() != page:
        if hops >= 3:
            return None, "הדף מפנה לדף אחר שוב ושוב. שלח קישור ישיר לדף החוק."
        return await fetch(m.group(1).strip(), hops + 1)
    return resp.text, ""


# ================================================================ שמירה ויחידות

def _groups(sections: list[dict]) -> list[list[dict]]:
    """מקבץ סעיפים רצופים מאותו פרק ליחידות לימוד בגודל סביר."""
    groups, size = [], 0
    for s in sections:
        length = len(_render(s))
        if not groups or s["chapter"] != groups[-1][0]["chapter"] \
                or size + length > UNIT_CHARS:
            groups.append([])
            size = 0
        groups[-1].append(s)
        size += length
    return groups


def _unit_title(law_title: str, group: list[dict]) -> str:
    short = re.sub(r",?\s*התש.*$", "", law_title)[:60]
    first, last = group[0]["number"], group[-1]["number"]
    span = f"סעיף {first}" if first == last else f"סעיפים {first}–{last}"
    chapter = group[0]["chapter"]
    return f"{short} · {chapter[:50] + ' · ' if chapter else ''}{span}"


def _build_units(law: dict) -> int:
    """בונה מחדש את יחידות הלימוד של חוק. מחזיר כמה יחידות חדשות או שהשתנו."""
    rows = tutor._rows("SELECT * FROM tutor_law_sections WHERE law_id = ? ORDER BY position",
                       (law["id"],))
    old_units = {r["unit_id"] for r in tutor._rows(
        "SELECT unit_id FROM tutor_law_units WHERE law_id = ?", (law["id"],))}
    keep, changed = set(), 0
    for group in _groups(rows):
        content = "\n\n".join(_render(s) for s in group)
        unit_id, is_new = tutor.save_unit(law["exam"], _unit_title(law["title"], group),
                                          "law", content, source=page_url(law["page"]))
        keep.add(unit_id)
        changed += int(is_new)
        tutor._exec("INSERT OR IGNORE INTO tutor_law_units (unit_id, law_id) VALUES (?, ?)",
                    (unit_id, law["id"]))
        tutor._exec(
            f"UPDATE tutor_law_sections SET unit_id = ? WHERE id IN "
            f"({', '.join('?' * len(group))})", (unit_id, *[s["id"] for s in group]))
    for unit_id in old_units - keep:                 # יחידה שהנוסח שלה הוחלף
        _retire_unit(unit_id)
    return changed


def _retire_unit(unit_id: int) -> None:
    """יחידה עם נוסח ישן: השאלות שנכתבו לפיה יוצאות מהתרגול, והיא נמחקת מהחיפוש."""
    with db.get_conn() as conn:
        conn.execute("UPDATE tutor_questions SET active = 0 WHERE unit_id = ?", (unit_id,))
        conn.execute("DELETE FROM tutor_fts WHERE unit_id = ?", (unit_id,))
        conn.execute("DELETE FROM tutor_units WHERE id = ?", (unit_id,))
        conn.execute("DELETE FROM tutor_law_units WHERE unit_id = ?", (unit_id,))
        conn.execute("DELETE FROM tutor_cards WHERE unit_id = ?", (unit_id,))
        conn.execute("DELETE FROM tutor_card_units WHERE unit_id = ?", (unit_id,))


def _store(law: dict, sections: list[dict]) -> dict:
    """מעדכן את הסעיפים. מחזיר {"new": [...], "changed": [...], "removed": [...]}."""
    now = tutor._now().isoformat()
    old = {r["number"]: r for r in tutor._rows(
        "SELECT * FROM tutor_law_sections WHERE law_id = ?", (law["id"],))}
    diff = {"new": [], "changed": [], "removed": []}
    with db.get_conn() as conn:
        for pos, s in enumerate(sections):
            digest = _hash(s)
            before = old.pop(s["number"], None)
            if before is None:
                conn.execute(
                    "INSERT INTO tutor_law_sections (law_id, number, heading, chapter, "
                    "amended, text, hash, position) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (law["id"], s["number"], s["heading"], s["chapter"], s["amended"],
                     s["text"], digest, pos))
                diff["new"].append(s)
            elif before["hash"] != digest:
                conn.execute(
                    "UPDATE tutor_law_sections SET heading = ?, chapter = ?, amended = ?, "
                    "text = ?, hash = ?, position = ?, changed_at = ?, prev_text = ? "
                    "WHERE id = ?",
                    (s["heading"], s["chapter"], s["amended"], s["text"], digest, pos, now,
                     before["text"], before["id"]))
                diff["changed"].append({**s, "unit_id": before["unit_id"]})
            else:
                conn.execute("UPDATE tutor_law_sections SET position = ?, chapter = ? "
                             "WHERE id = ?", (pos, s["chapter"], before["id"]))
        for gone in old.values():
            conn.execute("DELETE FROM tutor_law_sections WHERE id = ?", (gone["id"],))
            diff["removed"].append(gone)
        conn.execute("UPDATE tutor_laws SET checked_at = ? WHERE id = ?", (now, law["id"]))
    return diff


# ================================================================ הוספה ועדכון

async def add_law(chat_id: int, ref: str, exam: dict) -> None:
    from app import features
    try:
        page = page_of(ref)
        if page is None:
            await features.send_long(chat_id, (
                "חקיקה אני קולטת רק מספר החוקים הפתוח בוויקיטקסט (he.wikisource.org). "
                "שלח קישור לדף החוק שם, או את שם החוק המדויק."))
            return
        raw, err = await fetch(page)
        if raw is None:
            await features.send_long(chat_id, err)
            return
        title, sections = parse(raw)
        if len(sections) < 2:
            await features.send_long(chat_id, (
                f"הדף '{page}' לא נראה כמו חוק בספר החוקים הפתוח (לא מצאתי בו סעיפים)."))
            return
        known = tutor._one("SELECT * FROM tutor_laws WHERE page = ?", (page,))
        if known:
            await features.send_long(chat_id, f"'{known['title']}' כבר ברשימת החקיקה.")
            return
        law_id = tutor._exec(
            "INSERT INTO tutor_laws (exam, page, title, added_at) VALUES (?, ?, ?, ?)",
            (exam["code"], page, title or page, tutor._now().isoformat()))
        law = tutor._one("SELECT * FROM tutor_laws WHERE id = ?", (law_id,))
        _store(law, sections)
        units = _build_units(law)
        if exam["status"] != "active":
            tutor._exec("UPDATE tutor_exams SET status = 'active' WHERE code = ?",
                        (exam["code"],))
        await features.send_long(chat_id, (
            f"📜 נקלט: {law['title']}\n{len(sections)} סעיפים ב-{units} יחידות לימוד, "
            f"לבחינה {exam['name']}.\nהמקור: ספר החוקים הפתוח (ויקיטקסט) — נוסח משולב "
            "מעודכן, לא פרסום רשמי. אבדוק פעם בשבוע אם סעיף השתנה.\n"
            "שאלות תרגול נכתבות ברקע, כמה יחידות בכל פעם. אפשר כבר: "
            "'סעיף 1 ב" + (title or page)[:30] + "', או 'תלמדי אותי' על נושא מהחוק."))
        await make_questions(law_id=law_id)
    except Exception as exc:
        logger.exception("קליטת חוק נכשלה")
        await features.send_long(chat_id, f"קליטת החוק נכשלה: {exc}")


async def make_questions(law_id: Optional[int] = None, limit: int = 0) -> int:
    """כותב שאלות ליחידות חקיקה שעוד אין להן. מחזיר כמה שאלות נשמרו."""
    where = "AND lu.law_id = ?" if law_id else ""
    units = tutor._rows(
        "SELECT u.*, lu.law_id FROM tutor_law_units lu JOIN tutor_units u ON u.id = lu.unit_id "
        f"WHERE lu.questions_tried = 0 {where} ORDER BY u.id LIMIT ?",
        (*([law_id] if law_id else []), limit or UNITS_PER_RUN))
    saved = 0
    for i, unit in enumerate(units):
        if i:
            await asyncio.sleep(GAP_SEC)
        exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (unit["exam"],))
        try:
            n = await tutor.generate_questions(exam, unit, QUESTIONS_PER_UNIT, extra=CITE)
        except Exception as exc:
            logger.warning("שאלות ליחידת חקיקה %s נכשלו: %s", unit["id"], exc)
            break
        if n == 0 and not await tutor._llm("ענה במילה אחת: כן", max_tokens=16):
            break                                    # המודל לא זמין: ננסה בסבב הבא
        tutor._exec("UPDATE tutor_law_units SET questions_tried = 1 WHERE unit_id = ?",
                    (unit["id"],))
        saved += n
    return saved


def _studied(unit_id: Optional[int]) -> bool:
    if not unit_id:
        return False
    return bool(tutor._one(
        "SELECT 1 AS x FROM tutor_attempts a JOIN tutor_questions q ON q.id = a.question_id "
        "WHERE q.unit_id = ? LIMIT 1", (unit_id,)))


async def check_law(law: dict) -> str:
    """בודק אם הנוסח השתנה. מחזיר טקסט להודעה, או "" כשאין שינוי."""
    raw, err = await fetch(law["page"])
    if raw is None:
        logger.warning("בדיקת עדכון ל-%s נכשלה: %s", law["title"], err)
        return ""
    _, sections = parse(raw)
    if len(sections) < 2:
        return ""
    # לפני העדכון: אילו מהסעיפים שעומדים להשתנות רון כבר תרגל
    diff = _store(law, sections)
    if not any(diff.values()):
        return ""
    studied = {s["number"] for s in diff["changed"] if _studied(s.get("unit_id"))}
    _build_units(law)
    lines = [f"📜 עדכון חקיקה — {law['title']}"]
    for s in diff["changed"][:12]:
        mark = " ✱ תרגלת אותו" if s["number"] in studied else ""
        lines.append(f"• סעיף {s['number']} ({s['heading'] or 'ללא כותרת'}) השתנה{mark}")
    for s in diff["new"][:8]:
        lines.append(f"• סעיף {s['number']} ({s['heading'] or 'ללא כותרת'}) נוסף")
    for s in diff["removed"][:8]:
        lines.append(f"• סעיף {s['number']} נמחק")
    extra = sum(len(v) for v in diff.values()) - (len(lines) - 1)
    if extra > 0:
        lines.append(f"ועוד {extra} שינויים.")
    lines.append("השאלות שנכתבו לפי הנוסח הישן הוצאו מהתרגול וייכתבו מחדש. "
                 "לנוסח החדש: 'סעיף <מספר> ב<שם החוק>'.")
    return "\n".join(lines)


async def tick(notify, force: bool = False) -> str:
    """
    פעם ביום: שאלות ליחידות חקיקה שעוד אין להן, ובדיקת עדכונים לחוקים
    שלא נבדקו שבוע. force = לבדוק את כולם עכשיו.
    """
    laws = tutor._rows("SELECT * FROM tutor_laws ORDER BY id")
    if not laws:
        return "אין חקיקה ברשימה"
    cutoff = (tutor._now() - timedelta(days=CHECK_DAYS)).isoformat()
    updates = 0
    for law in laws:
        if not force and (law["checked_at"] or "") > cutoff:
            continue
        text = await check_law(law)
        if text:
            updates += 1
            await notify(text)
        await asyncio.sleep(0 if force else 5)
    saved = await make_questions()
    return f"{updates} חוקים התעדכנו, {saved} שאלות חדשות"


# ================================================================ פקודות

def _find_law(text: str) -> Optional[dict]:
    laws = tutor._rows("SELECT * FROM tutor_laws ORDER BY id")
    if len(laws) == 1:
        return laws[0]
    words = [w for w in re.findall(r"[א-ת]{3,}", text) if w not in ("סעיף", "בחוק", "חוק")]
    best, score = None, 0
    for law in laws:
        hits = sum(1 for w in words if w in law["title"])
        if hits > score:
            best, score = law, hits
    return best


def section_text(number: str, text: str) -> str:
    law = _find_law(text)
    if law is None:
        return ("לא ברור באיזה חוק. כתוב למשל 'סעיף 12 בחוק ניירות ערך'. "
                "'רשימת החוקים' מציג את מה שנקלט.")
    row = tutor._one("SELECT * FROM tutor_law_sections WHERE law_id = ? AND number = ?",
                     (law["id"], number))
    if not row:
        return f"אין סעיף {number} ב{law['title']}."
    lines = [f"📜 {law['title']}", _render(row)]
    if row["amended"]:
        lines.append(f"(תיקונים: {row['amended']})")
    if row["changed_at"]:
        lines.append(f"✱ הנוסח השתנה אצלי ב-{row['changed_at'][:10]}.")
    lines.append("מקור: " + page_url(law["page"]))
    return "\n".join(lines)


def laws_text() -> str:
    laws = tutor._rows("SELECT * FROM tutor_laws ORDER BY exam, id")
    if not laws:
        return ("עוד לא נקלטה חקיקה. להוספה: 'הוסיפי חוק <שם החוק או קישור מוויקיטקסט> "
                "לבחינת <בחינה>'.")
    from app import tutor_teach
    lines = ["📜 החקיקה שנקלטה:"]
    for law in laws:
        n = tutor._one("SELECT COUNT(*) AS n FROM tutor_law_sections WHERE law_id = ?",
                       (law["id"],))["n"]
        lines.append(f"• {law['title']} — {n} סעיפים, {tutor_teach._exam_name(law['exam'])}, "
                     f"נבדק {(law['checked_at'] or law['added_at'])[:10]}")
    return "\n".join(lines)


def remove_law(text: str) -> str:
    law = _find_law(text)
    if law is None:
        return "לא מצאתי חוק כזה ברשימה. 'רשימת החוקים' מציג את מה שנקלט."
    for r in tutor._rows("SELECT unit_id FROM tutor_law_units WHERE law_id = ?", (law["id"],)):
        _retire_unit(r["unit_id"])
    tutor._exec("DELETE FROM tutor_law_sections WHERE law_id = ?", (law["id"],))
    tutor._exec("DELETE FROM tutor_laws WHERE id = ?", (law["id"],))
    return f"הסרתי את {law['title']}, כולל השאלות שנכתבו ממנו."


ADD_RE = re.compile(
    r"^\s*(?:הוסיפי|תוסיפי|קלטי|תקלטי)\s+(?:את\s+)?(?:ה?חוק:?\s+|(?=תקנות|פקודת|כללי|חוק))"
    r"(.+?)\s+(?:לבחינת|לבחינה|למבחן|עבור)\s+(.+)$", re.S)


async def quick(chat_id: int, text: str) -> Optional[str]:
    """text = ההודעה כפי שנכתבה (כולל קישור). None = לא פקודת חקיקה."""
    m = ADD_RE.match(text.strip())
    if m:
        ref = m.group(1).strip()
        url = re.search(r"https?://\S+", ref)
        if not url and not ref.startswith(("חוק", "תקנות", "פקודת", "כללי")):
            ref = "חוק " + ref
        exam = tutor.resolve_exam(m.group(2))
        if exam is None:
            return f"לא מכירה בחינה בשם '{m.group(2).strip()}'."
        tutor._spawn(add_law(chat_id, url.group(0).rstrip(").,") if url else ref, exam))
        return "📜 קולטת את החוק ברקע. הודעה תגיע כשזה מוכן."
    t = re.sub(r"[?!.,״\"']", "", text).strip()
    if re.match(r"^(הוסיפי|תוסיפי)\s+(את\s+)?ה?חוק\b", t):
        return ("כדי להוסיף חוק: 'הוסיפי חוק <שם החוק או קישור מוויקיטקסט> לבחינת "
                "<בחינה>'. למשל: 'הוסיפי חוק ניירות ערך לבחינת אתיקה'.")
    if re.match(r"^(רשימת ה?(חוקים|חקיקה)|החוקים שלי|אילו חוקים|איזה חוקים)", t):
        return laws_text()
    if re.match(r"^(הסירי|תסירי|מחקי|תמחקי)\s+(את\s+)?ה?חוק\b", t):
        return remove_law(t)
    if re.match(r"^(בדקי|תבדקי)\s+(עדכוני|עדכונים ב|שינויים ב)\s*חקיקה", t):
        async def job():
            from app import features
            async def notify(msg):
                await features.send_long(chat_id, msg)
            result = await tick(notify, force=True)
            await features.send_long(chat_id, f"📜 בדיקת חקיקה: {result}.")
        tutor._spawn(job())
        return "בודקת את כל החוקים מול המקור. הודעה תגיע בסיום."
    m = re.match(r"^סעיף\s+(\d+[א-ת]?\d*)\s*(.*)$", t)
    if m and tutor._one("SELECT 1 AS x FROM tutor_laws LIMIT 1"):
        return section_text(m.group(1), m.group(2))
    return None


def register() -> None:
    init_tables()
