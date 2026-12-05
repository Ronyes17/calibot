"""
שאלות פתוחות עם מחוון.

בבחינה מקצועית ב' כל השאלות פתוחות, והציון ניתן לפי רכיבי התשובה ולא
לפי נכון/לא נכון. לכן:

- לכל שאלה פתוחה נבנה פעם אחת מחוון: שלושה עד שישה רכיבים שהתשובה
  צריכה לכלול, עם ניקוד שמסתכם ל-100.
- תשובה של רון נבדקת רכיב-רכיב: כמה נקודות קיבל על כל אחד ולמה, מה חסר,
  וציון כולל. 85 ומעלה נחשב "נכון", 50 ומעלה "חלקי" — לצורך תזמון החזרה.
- בבחינה שהמבנה שלה פתוח נכתבות שאלות פתוחות (עם תשובה לדוגמה ומחוון)
  במקום אמריקאיות. "שאלה פתוחה" נותן אחת בכל בחינה.

המחוון והבדיקה הם של ניקול, לא של הרשות; הם נשענים על חומר הקורס.
"""

import json
import logging
import re
from datetime import datetime, timedelta
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

OPEN_EXAMS = {"professional_b"}         # בחינות שכל השאלות בהן פתוחות
PASS, PARTIAL = 85, 50
MIN_ANSWER = 25                         # תשובה קצרה מזה היא כנראה לא תשובה
# פנייה לניקול ולא תשובה לשאלה: בלי זה "תני לי רמז בבקשה על השאלה הזאת" נבדק
# כתשובה ונרשם ככישלון
NOT_ANSWER = re.compile(
    r"^\s*(תני|תן|תביאי|תסבירי|תסביר|הסבירי|תראי|תציגי|תעזרי|אפשר|אני לא (יודע|מבין|בטוח)|"
    r"לא (יודע|מבין|הבנתי|ברור)|מה זה|מה ה|למה|איך|רמז|פתרון|דלגי|תדלגי|נעבור|שאלה (אחרת|נוספת)|"
    r"רגע|שנייה|עזבי|לא משנה|מספיק|סיימנו|תודה)")

RUBRIC_PROMPT = (
    "בנה מחוון לבדיקת תשובה לשאלה פתוחה מבחינת רישוי בנושא {exam}. המחוון הוא "
    "רשימה של 3 עד 6 רכיבים שתשובה מלאה חייבת לכלול — קביעה, נימוק, חישוב או "
    "יישום על נתוני השאלה — ולכל רכיב ניקוד. סך הניקוד 100. רכיב הוא דבר שאפשר "
    "לבדוק אם הוא מופיע בתשובה, לא 'הבנה כללית'.\n"
    'החזר JSON בלבד: [{{"item": "מה צריך להופיע", "points": 30}}]\n\n'
    "השאלה:\n{q}\n\nתשובה לדוגמה:\n{solution}"
)

GRADE_PROMPT = (
    "אתה בודק תשובה לשאלה פתוחה מבחינת רישוי בנושא {exam}, לפי מחוון. לכל רכיב "
    "קבע כמה נקודות התשובה קיבלה (0 עד הניקוד של הרכיב) ונמק במשפט קצר. תן "
    "נקודות רק על מה שכתוב בתשובה במפורש; ניסוח אחר של רעיון נכון מקבל את "
    "הנקודות. אל תחמיא סתם.\n"
    'החזר JSON בלבד: {{"items": [{{"earned": 20, "note": "נימוק קצר"}}], '
    '"missing": "הדבר הכי חשוב שחסר, או ריק", "tip": "עצה אחת לפעם הבאה"}}\n'
    "items באותו סדר ובאותו אורך כמו המחוון.\n\n"
    "השאלה:\n{q}\n\nתשובה לדוגמה:\n{solution}\n\nהמחוון:\n{rubric}\n\n"
    "התשובה של רון:\n{answer}"
)

GENERATE_PROMPT = (
    "אתה כותב שאלות תרגול לבחינת הרישוי של {body} בנושא {exam}. בבחינה הזאת כל "
    "השאלות פתוחות. לפי חומר הלימוד שלמטה כתוב {n} שאלות פתוחות בעברית, ברמת "
    "הבחינה: תיאור מקרה קצר (לקוח, תיק, אירוע בשוק) ואחריו דרישה ברורה — להמליץ "
    "ולנמק, לנתח, או לקבוע אם טענה נכונה ולהסביר. כל שאלה עומדת בפני עצמה "
    "ומתבססת רק על מה שמופיע בחומר.\n{avoid}"
    "החזר JSON בלבד — רשימה של אובייקטים:\n"
    '{{"topic": "נושא קצר", "stem": "השאלה", "answer": "תשובה לדוגמה, 4-8 שורות", '
    '"rubric": [{{"item": "רכיב שחייב להופיע", "points": 30}}]}}\n'
    "במחוון 3 עד 6 רכיבים שסכומם 100.\n\nחומר הלימוד:\n"
)


def init_tables() -> None:
    tutor.add_columns("tutor_questions", {"rubric": "TEXT"})


def is_open_exam(code: str) -> bool:
    return code in OPEN_EXAMS


# ================================================================ מחוון

def clean_rubric(data) -> Optional[list]:
    """רשימת רכיבים תקינה שסכומה 100, או None."""
    items = []
    for it in data if isinstance(data, list) else []:
        if not isinstance(it, dict):
            continue
        name = str(it.get("item") or "").strip()[:200]
        try:
            points = float(it.get("points"))
        except (TypeError, ValueError):
            continue
        if len(name) >= 3 and points > 0:
            items.append({"item": name, "points": points})
    items = items[:6]
    total = sum(i["points"] for i in items)
    if len(items) < 2 or total <= 0:
        return None
    for i in items:                                   # מנרמלים ל-100
        i["points"] = round(i["points"] * 100 / total)
    items[0]["points"] += 100 - sum(i["points"] for i in items)
    return items


async def rubric_for(q: dict, solution: str) -> Optional[list]:
    """המחוון של השאלה; נבנה פעם אחת ונשמר."""
    if q.get("rubric"):
        saved = clean_rubric(tutor._parse_json(q["rubric"]))
        if saved:
            return saved
    from app import tutor_teach
    rubric = clean_rubric(tutor._parse_json(await tutor._llm(RUBRIC_PROMPT.format(
        exam=tutor_teach._exam_name(q["exam"]), q=q["stem"], solution=solution[:5000]),
        max_tokens=1500)))
    if rubric:
        tutor._exec("UPDATE tutor_questions SET rubric = ? WHERE id = ?",
                    (json.dumps(rubric, ensure_ascii=False), q["id"]))
    return rubric


def _mark(earned: float, points: float) -> str:
    return "✔" if earned >= points * 0.85 else "◐" if earned >= points * 0.3 else "✘"


async def grade(q: dict, answer: str) -> Optional[dict]:
    """
    בודק תשובה לפי מחוון. מחזיר {"score", "grade", "text"}, או None כשאי אפשר
    (אין פתרון, המודל לא ענה) — ואז הבדיקה הרגילה ממשיכה.
    """
    from app import tutor_teach
    solution = await tutor._solution(q)
    if not solution:
        return None
    rubric = await rubric_for(q, solution)
    if not rubric:
        return None
    listing = "\n".join(f"{i + 1}. {r['item']} ({r['points']} נק')"
                        for i, r in enumerate(rubric))
    data = tutor._parse_json(await tutor._llm(GRADE_PROMPT.format(
        exam=tutor_teach._exam_name(q["exam"]), q=q["stem"], solution=solution[:5000],
        rubric=listing, answer=answer[:6000]), max_tokens=2500))
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != len(rubric):
        return None
    lines, score = [], 0
    for r, got in zip(rubric, items):
        try:
            earned = float((got or {}).get("earned") or 0)
        except (TypeError, ValueError, AttributeError):
            earned = 0
        earned = round(min(max(earned, 0), r["points"]))
        score += earned
        note = str((got or {}).get("note") or "").strip() if isinstance(got, dict) else ""
        lines.append(f"{_mark(earned, r['points'])} {r['item']} — {earned}/{r['points']}"
                     + (f"\n   {note}" if note else ""))
    text = [f"📋 ציון: {score}/100", *lines]
    if str(data.get("missing") or "").strip():
        text += ["", "מה הכי חסר: " + str(data["missing"]).strip()]
    if str(data.get("tip") or "").strip():
        text.append("לפעם הבאה: " + str(data["tip"]).strip())
    return {"score": score, "grade": 5 if score >= PASS else 3 if score >= PARTIAL else 0,
            "text": "\n".join(text)}


# ================================================================ תשובה בכתב

def _open_session(chat_id: int) -> Optional[tuple[dict, dict]]:
    """(session, שאלה) כשרון עונה עכשיו על שאלה פתוחה."""
    sess = tutor._session(chat_id)
    if not sess:
        return None
    if tutor._now() - datetime.fromisoformat(sess["asked_at"]) > timedelta(hours=6):
        return None
    if not tutor.last_assistant(chat_id).startswith("[שאלת תרגול]"):
        return None
    q = tutor._one("SELECT * FROM tutor_questions WHERE id = ?", (sess["question_id"],))
    return (sess, q) if q and q["kind"] == "open" else None


async def try_answer(chat_id: int, text: str) -> Optional[str]:
    """
    טקסט חופשי מיד אחרי שאלה פתוחה = תשובה: נבדק כאן בלי הסוכן. None = לא
    תשובה (קצר מדי, שאלה, או בקשה לעוזרת).
    """
    from app import tutor_teach
    t = text.strip()
    if len(t) < MIN_ANSWER or t.endswith("?") or tutor_teach.ESCAPE.match(t) \
            or NOT_ANSWER.match(t):
        return None
    found = _open_session(chat_id)
    if not found:
        return None
    sess, q = found
    result = await grade(q, t)
    if result is None:
        return None                                   # הבדיקה הרגילה דרך הסוכן
    days = tutor.record_attempt(q["id"], result["grade"], sess["hints"], sess["pushed"])
    tutor._close_session(chat_id, q["id"])
    reply = (result["text"] + f"\n\n(המחוון והבדיקה הם שלי, לא של הרשות. "
             f"התרגיל יחזור {tutor._when(days)}.)")
    db.add_message(chat_id, "assistant", reply[:1500])
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": reply[:4000],
                                    "reply_markup": tutor._next_keyboard(q["exam"])})
    return ""


# ================================================================ יצירת שאלות פתוחות

async def generate_open(exam: dict, unit: dict, n: int = 2) -> int:
    existing = tutor._rows(
        "SELECT stem FROM tutor_questions WHERE unit_id = ? AND kind = 'open'", (unit["id"],))
    avoid = ""
    if existing:
        avoid = ("אל תחזור על שאלות שכבר קיימות:\n"
                 + "\n".join(f"- {q['stem'][:120]}" for q in existing[-20:]) + "\n")
    data = tutor._parse_json(await tutor._llm(
        GENERATE_PROMPT.format(body=exam["body"], exam=exam["name"], n=n, avoid=avoid)
        + unit["content"][:40_000], max_tokens=6000))
    saved = 0
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        stem = str(item.get("stem") or "").strip()
        answer = str(item.get("answer") or "").strip()
        rubric = clean_rubric(item.get("rubric"))
        if len(stem) < 40 or len(answer) < 40 or not rubric:
            continue
        tutor._exec(
            "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, "
            "explanation, rubric, created_at) VALUES (?, ?, ?, 'open', 'generated', ?, ?, ?, ?)",
            (exam["code"], unit["id"], str(item.get("topic") or "")[:80], stem, answer,
             json.dumps(rubric, ensure_ascii=False), tutor._now().isoformat()))
        saved += 1
    return saved


async def send_open(chat_id: int, exam: Optional[dict] = None) -> str:
    """שאלה פתוחה לתרגול: קיימת שעוד לא נענתה, אחרת נכתבת מהיחידה הנוכחית."""
    from app import tutor_teach
    codes = [exam["code"]] if exam else [e["code"] for e in tutor_teach._targets()]

    def unseen():
        for code in codes:
            q = tutor._one(
                "SELECT q.* FROM tutor_questions q LEFT JOIN tutor_reviews r "
                "ON r.question_id = q.id WHERE q.active = 1 AND q.kind = 'open' "
                "AND q.exam = ? AND r.question_id IS NULL ORDER BY "
                "(q.origin != 'generated'), q.id DESC LIMIT 1", (code,))
            if q:
                return q
        return None

    q = unseen() if exam and is_open_exam(exam["code"]) else None
    if q is None:
        unit = tutor_teach._current_unit(codes[0] if exam else "")
        if unit is None:
            return "אין עדיין חומר לימוד לכתוב ממנו שאלה פתוחה."
        row = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (unit["exam"],))
        if not await generate_open(row, unit, 2):
            q = unseen()
            if q is None:
                return "לא הצלחתי לכתוב שאלה פתוחה כרגע. נסה שוב בעוד דקה."
        else:
            codes = [unit["exam"]]
            q = unseen()
    if q is None:
        return "לא מצאתי שאלה פתוחה לתרגול."
    await tutor.send_question(chat_id, q)
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": (
        "ענה בכתב, כמה שורות כמו בבחינה. אבדוק לפי מחוון ואחזיר ציון מפורט.")})
    return ""


async def quick(chat_id: int, t: str) -> Optional[str]:
    if re.search(r"^(תני לי |תן לי |עוד )?שאלה פתוחה|^שאלות פתוחות|^תרגול פתוח", t):
        return await send_open(chat_id, tutor.resolve_exam(t))
    return None


def register() -> None:
    init_tables()
