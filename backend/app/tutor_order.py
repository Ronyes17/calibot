"""
סדר הלימוד של קורס: מה ניקול מלמדת, ובאיזה סדר.

הנושאים של כל קורס מגיעים מאתר הקורס, לפי הסדר שבו הם רשומים בדף. הסדר
הזה לא תמיד סדר לימוד נכון (הסבר שמופיע אחרי השאלות עליו). כאן:

- 'נושאי הקורס כלכלה' — השיעורים של הקורס; 'נושאי הקורס כלכלה שיעור 2' —
  כל הנושאים של שיעור, בסדר שבו הם יילמדו.
- 'בדקי את סדר הלימוד' — ניקול עוברת על כל שיעור ומציעה סדר לימוד נכון.
  שום דבר לא משתנה עד 'אשרי את הסדר'.

שינוי זז רק בתוך שיעור, ונשמר כמקום ידני (tutor_rg._pin), כך שדיווח חוזר
של המחשב על סדר הדף לא דורס אותו.
"""
import asyncio
import json
import logging
import re
from typing import Optional

from app import tutor, tutor_rg

logger = logging.getLogger(__name__)

PROPOSAL_KEY = "order_proposal"
MAX_MESSAGE = 3500              # הודעת טלגרם אחת
PARALLEL = 4                    # כמה שיעורים נבדקים במקביל
MIN_TOPICS = 3                  # בשיעור קצר מזה אין מה לסדר
TITLE_CHARS = 48                # שם נושא בהודעה
MAX_LINES = 20                  # שורות שינוי בהודעה של קורס אחד

ORDER_PROMPT = (
    "לפניך הנושאים (סרטוני השיעור) של שיעור אחד בקורס הכנה לבחינת רישוי בנושא "
    "{exam}, ממוספרים לפי הסדר שבו הם רשומים באתר הקורס. קבע את סדר הלימוד "
    "הנכון לתלמיד שלא מכיר את החומר.\n"
    "הכללים:\n"
    "- הסבר של נושא בא לפני שאלות, תרגול ופתרונות שנשענים עליו.\n"
    "- הסבר פתיחה או מבוא בא ראשון; 'חלק א' לפני 'חלק ב' לפני 'חלק ג'.\n"
    "- שאלות מבחינות באות אחרי ההסברים והתרגול של אותה יחידה, ולפי המספור שלהן.\n"
    "- שנה רק כשיש סיבה ברורה מהכותרות. כשהסדר הקיים הגיוני, החזר אותו בדיוק "
    "כפי שהוא. אל תמציא נושאים ואל תשמיט.\n"
    "החזר JSON בלבד: {{\"order\": [המספרים בסדר הלימוד], \"why\": \"משפט קצר "
    "שמסביר את השינוי, או מחרוזת ריקה אם לא שינית\"}}\n\n"
    "הנושאים:\n{topics}"
)

REVIEW_RE = r"^(בדקי|תבדקי|סדרי|תסדרי|בדיקת)\s+(את\s+)?(ה)?סדר\s+(ה)?(לימוד|נושאים|קורס|קורסים)"
APPROVE_RE = r"^(אשרי|תאשרי|מאשר|אישור)\s+(את\s+)?(ה)?סדר"
CANCEL_RE = r"^(בטלי|תבטלי|ביטול)\s+(את\s+)?(ה)?(הצעת\s+)?(ה)?סדר"


def lessons(exam: str) -> list[dict]:
    """השיעורים של קורס לפי סדר הלימוד: [{"lesson", "n", "items": [נושאים]}]."""
    groups = {}
    for r in tutor._rows(
            "SELECT * FROM tutor_rg_items WHERE exam = ? AND kind = 'video' "
            "AND state IN ('done', 'processing') "
            "ORDER BY (position IS NULL), position, id", (exam,)):
        groups.setdefault(r["lesson"] or "", []).append(r)
    return [{"lesson": lesson, "n": n, "items": items}
            for n, (lesson, items) in enumerate(groups.items(), 1)]


def _courses(text: str) -> list[dict]:
    """הקורס שנאמר, או כל קורסי היעד שיש להם חומר מהאתר."""
    exam = tutor.resolve_exam(text)
    if exam:
        return [exam]
    from app import tutor_teach
    return [e for e in tutor_teach._targets() if lessons(e["code"])]


async def _send(chat_id: int, text: str) -> None:
    """שולח טקסט ארוך בכמה הודעות, בלי לחתוך באמצע שורה."""
    chunk = ""
    for line in text.split("\n"):
        if chunk and len(chunk) + len(line) + 1 > MAX_MESSAGE:
            await tutor._tg("sendMessage", {"chat_id": chat_id, "text": chunk})
            chunk = ""
        chunk += ("\n" if chunk else "") + line[:MAX_MESSAGE]
    if chunk:
        await tutor._tg("sendMessage", {"chat_id": chat_id, "text": chunk})


# ================================================================ מה נלמד

async def show_topics(chat_id: int, text: str) -> str:
    courses = _courses(text)
    if not courses:
        return "עוד לא נקלט חומר מאתר הקורס."
    m = re.search(r"שיעור\s+(\d+)", text)
    if m and len(courses) == 1:
        got = lessons(courses[0]["code"])
        hit = next((g for g in got if g["n"] == int(m.group(1))), None)
        if not hit:
            return f"בקורס {courses[0]['name']} יש {len(got)} שיעורים."
        lines = [f"📚 {courses[0]['name']} · שיעור {hit['n']}"]
        lines += [f"{i}. {_short(r['title'])}" for i, r in enumerate(hit["items"], 1)]
        await _send(chat_id, "\n".join(lines))
        return ""
    for exam in courses:                              # הודעה אחת לכל קורס: השיעורים בלבד
        lines = [f"📚 {exam['name']}"]
        lines += [f"שיעור {g['n']}: {_short(g['items'][0]['title'])} ({len(g['items'])})"
                  for g in lessons(exam["code"])]
        await _send(chat_id, "\n".join(lines))
    return ""


# ================================================================ בדיקת הסדר

async def _review_lesson(exam: dict, group: dict, gate: asyncio.Semaphore) -> Optional[dict]:
    """הצעה לשיעור אחד, או None כשאין שינוי (או שהתשובה לא תקינה)."""
    items = group["items"]
    if len(items) < MIN_TOPICS:
        return None
    topics = "\n".join(f"{i}. {r['title']}" for i, r in enumerate(items, 1))
    async with gate:
        raw = await tutor._llm(ORDER_PROMPT.format(exam=exam["name"], topics=topics),
                               max_tokens=3000)
    data = tutor._parse_json(raw)
    order = data.get("order") if isinstance(data, dict) else None
    # ההצעה חייבת להיות סידור מחדש של אותם נושאים בדיוק: בלי השמטות ובלי כפילויות
    if not isinstance(order, list) or sorted(order) != list(range(1, len(items) + 1)) \
            or any(isinstance(n, bool) for n in order):
        if raw:
            logger.warning("הצעת סדר לא תקינה לשיעור %s", group["lesson"])
        return None
    if order == list(range(1, len(items) + 1)):
        return None
    return {"lesson": group["lesson"], "n": group["n"],
            "urls": [items[n - 1]["url"] for n in order],
            "titles": [items[n - 1]["title"] for n in order],
            "was": [r["title"] for r in items],
            "why": str(data.get("why") or "")[:300]}


def _short(title: str) -> str:
    title = re.sub(r"\s+", " ", title or "").strip()
    return title if len(title) <= TITLE_CHARS else title[:TITLE_CHARS - 1] + "…"


def _moved(change: dict) -> list[int]:
    """
    המקומות (בסדר החדש) של הנושאים שבאמת זזו: כל מה שמחוץ לרצף הארוך ביותר
    ששמר על הסדר המקורי. כך נושא אחד שעלה למעלה מוצג כנושא אחד, ולא כל מי
    שנדחק בגללו.
    """
    rank = {t: i for i, t in enumerate(change["was"])}
    seq = [rank[t] for t in change["titles"]]
    best, prev = [1] * len(seq), [-1] * len(seq)
    for i in range(len(seq)):
        for k in range(i):
            if seq[k] < seq[i] and best[k] + 1 > best[i]:
                best[i], prev[i] = best[k] + 1, k
    keep, i = set(), max(range(len(seq)), key=lambda n: best[n]) if seq else -1
    while i >= 0:
        keep.add(i)
        i = prev[i]
    return [i for i in range(len(seq)) if i not in keep]


def _describe(change: dict) -> list[str]:
    """שורה לכל נושא שזז: הנושא, ואחרי מה הוא יילמד."""
    now = change["titles"]
    return [f"שיעור {change['n']}: {_short(now[i])} ← "
            + (f"אחרי {_short(now[i - 1])}" if i else "ראשון בשיעור")
            for i in _moved(change)]


async def review(chat_id: int, text: str) -> str:
    courses = _courses(text)
    if not courses:
        return "עוד לא נקלט חומר מאתר הקורס."
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": "בודקת את הסדר…"})
    gate, proposal = asyncio.Semaphore(PARALLEL), {}
    for exam in courses:                              # הודעה קצרה אחת לכל קורס: רק מה שזז
        got = lessons(exam["code"])
        results = await asyncio.gather(*[_review_lesson(exam, g, gate) for g in got],
                                       return_exceptions=True)
        changes = [c for c in results if isinstance(c, dict)]
        if not changes:
            failed = sum(isinstance(c, Exception) for c in results)
            await _send(chat_id, f"⚠️ {exam['name']}: לא נבדק, המודל לא ענה." if failed
                        else f"✅ {exam['name']}: הסדר נכון.")
            continue
        proposal[exam["code"]] = [{"lesson": c["lesson"], "urls": c["urls"]} for c in changes]
        moves = [line for c in changes for line in _describe(c)]
        extra = len(moves) - MAX_LINES
        await _send(chat_id, "\n".join(
            [f"🔀 {exam['name']}"] + moves[:MAX_LINES]
            + ([f"ועוד {extra} נושאים."] if extra > 0 else [])))
    tutor_rg.kv_set(PROPOSAL_KEY, json.dumps(proposal) if proposal else None)
    if proposal:
        return "להחיל: 'אשרי את הסדר'. לוותר: 'בטלי את הסדר'."
    return ""


def approve() -> str:
    raw = tutor_rg.kv_get(PROPOSAL_KEY)
    if not raw:
        return "אין הצעת סדר שמחכה לאישור. 'בדקי את סדר הלימוד' יוצרת אחת."
    moved = 0
    for exam, changes in json.loads(raw).items():
        for change in changes:
            rows = {r["url"]: r for r in tutor._rows(
                "SELECT url, position FROM tutor_rg_items WHERE exam = ? AND lesson = ? "
                "AND kind = 'video'", (exam, change["lesson"]))}
            urls = [u for u in change["urls"] if u in rows]
            # אותם מקומות, בסדר החדש: השיעור נשאר במקומו בקורס
            places = sorted(rows[u]["position"] for u in urls if rows[u]["position"] is not None)
            if len(places) != len(urls):
                continue
            for url, place in zip(urls, places):
                if rows[url]["position"] != place:
                    moved += 1
                tutor_rg._pin(url, place)
    tutor_rg.kv_set(PROPOSAL_KEY, None)
    tutor_rg._replan()
    return (f"הסדר עודכן: {moved} נושאים זזו, והמפגשים נבנו מחדש. "
            "'תוכנית המפגשים' מציגה את הסדר החדש.")


def cancel() -> str:
    had = tutor_rg.kv_get(PROPOSAL_KEY)
    tutor_rg.kv_set(PROPOSAL_KEY, None)
    return "ההצעה בוטלה, והסדר נשאר כפי שהיה." if had else "אין הצעת סדר שמחכה."


async def quick(chat_id: int, t: str) -> Optional[str]:
    if re.search(REVIEW_RE, t):
        return await review(chat_id, t)
    if re.search(APPROVE_RE, t):
        return approve()
    if re.search(CANCEL_RE, t):
        return cancel()
    if re.search(r"^(נושאי|רשימת נושאי|הנושאים של|הנושאים ב|סדר הנושאים)\s", t) \
            and (tutor.resolve_exam(t) or "קורס" in t):
        return await show_topics(chat_id, t)
    return None
