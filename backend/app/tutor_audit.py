"""
ביקורת נכונות על מאגר השאלות, מול חומר הקורס.

כל שאלה אמריקאית שנוצרה אוטומטית נבדקת פעם אחת: המודל מקבל את חומר היחידה ואת
השאלה בלי התשובה המסומנת, פותר בעצמו, ובודק שהשאלה נשענת על החומר, שיש לה
תשובה נכונה אחת, ושההסבר תומך בתשובה. שאלה שנכשלת נבדקת פעם שנייה, ואם נכשלה
שוב היא יורדת מהמאגר. הביקורת רצה ברקע, כמה יחידות בכל שעה, לפי סדר הלימוד.
"""
import json
import logging
import re
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_audit (
    question_id INTEGER PRIMARY KEY, verdict TEXT NOT NULL, note TEXT, at TEXT NOT NULL
);
"""

UNITS_PER_RUN = 12
CONTEXT = 24000

AUDIT_PROMPT = (
    "אתה בודק שאלות לבחינת רישוי בנושא {exam}. לפניך חומר הלימוד של היחידה ואחריו שאלות "
    "אמריקאיות שנכתבו עליה. לכל שאלה, בלי להניח שהיא תקינה:\n"
    "1. פתור אותה בעצמך לפי החומר ובחר את מספר התשובה הנכונה.\n"
    "2. grounded: האם השאלה והתשובה נשענות על מה שנלמד בחומר ואינן סותרות אותו.\n"
    "3. single: האם יש בדיוק תשובה נכונה אחת (לא שתיים נכונות, ולא אפס).\n"
    "4. clear: האם השאלה מנוסחת בבירור, בעברית תקינה, ואפשר לענות עליה בלי לראות את החומר.\n"
    "החזר JSON בלבד: רשימה של אובייקטים, אחד לכל שאלה, בסדר שבו הופיעו:\n"
    '[{{"id": <מספר השאלה>, "answer": <מספר התשובה, מ-1>, "grounded": true, "single": true, '
    '"clear": true, "issue": "<אם משהו לא תקין: משפט אחד; אחרת מחרוזת ריקה>"}}]\n\n'
    "חומר היחידה:\n{content}\n\nהשאלות:\n{questions}"
)


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)


def _pending_units(limit: int) -> list[dict]:
    """יחידות עם שאלות שעוד לא נבדקו: קודם מה שנלמד בקרוב, לפי סדר הקורס."""
    return tutor._rows(
        "SELECT u.id, u.exam, u.title, u.content FROM tutor_units u "
        "LEFT JOIN tutor_rg_items i ON i.url = u.source "
        "WHERE EXISTS (SELECT 1 FROM tutor_questions q WHERE q.unit_id = u.id AND q.active = 1 "
        " AND q.kind = 'mcq' AND q.origin = 'generated' "
        " AND NOT EXISTS (SELECT 1 FROM tutor_audit a WHERE a.question_id = q.id)) "
        "ORDER BY EXISTS (SELECT 1 FROM tutor_plan_done d WHERE d.unit_id = u.id), "
        "(i.position IS NULL), i.position, u.id LIMIT ?", (limit,))


async def _check(exam_name: str, unit: dict, questions: list[dict]) -> Optional[dict]:
    """id -> הממצא של המודל לשאלה. None כשהמודל לא זמין."""
    listing = []
    for q in questions:
        options = json.loads(q["options"])
        listing.append(f"שאלה {q['id']}: {q['stem']}\n"
                       + "\n".join(f"  {k + 1}. {o}" for k, o in enumerate(options)))
    raw = await tutor._llm(AUDIT_PROMPT.format(
        exam=exam_name, content=unit["content"][:CONTEXT], questions="\n\n".join(listing)),
        max_tokens=4000)
    data = tutor._parse_json(raw)
    if not isinstance(data, list):
        return None
    out = {}
    for item in data:
        try:
            out[int(item["id"])] = item
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _problem(q: dict, finding: Optional[dict]) -> Optional[str]:
    """מה לא תקין בשאלה לפי הממצא, או None כשהיא עברה."""
    if not finding:
        return "לא נבדקה"
    try:
        answer = int(finding.get("answer")) - 1
    except (TypeError, ValueError):
        return "לא נבדקה"
    issue = str(finding.get("issue") or "").strip()[:200]
    if answer != q["correct"]:
        return f"פתרון עצמאי לפי החומר נתן תשובה {answer + 1}, מסומנת {q['correct'] + 1}. {issue}".strip()
    for key, label in (("grounded", "לא נשענת על החומר"), ("single", "אין תשובה נכונה אחת"),
                       ("clear", "ניסוח לא ברור")):
        if finding.get(key) is False:
            return f"{label}. {issue}".strip()
    return None


async def run(limit: int = UNITS_PER_RUN) -> str:
    checked = removed = 0
    for unit in _pending_units(limit):
        exam = tutor._one("SELECT name FROM tutor_exams WHERE code = ?", (unit["exam"],)) or {}
        questions = tutor._rows(
            "SELECT * FROM tutor_questions q WHERE q.unit_id = ? AND q.active = 1 AND q.kind = 'mcq' "
            "AND q.origin = 'generated' AND NOT EXISTS "
            "(SELECT 1 FROM tutor_audit a WHERE a.question_id = q.id) ORDER BY q.id LIMIT 12",
            (unit["id"],))
        try:
            first = await _check(exam.get("name", ""), unit, questions)
        except Exception as exc:
            logger.warning("ביקורת שאלות ליחידה %s נכשלה: %s", unit["id"], exc)
            first = None
        if first is None:
            break                                     # המודל לא זמין: נמשיך בריצה הבאה
        doubtful = [q for q in questions if _problem(q, first.get(q["id"]))]
        second = {}
        if doubtful:                                  # לא מורידים שאלה על סמך בדיקה אחת
            try:
                second = await _check(exam.get("name", ""), unit, doubtful) or {}
            except Exception:
                second = {}
        now = tutor._now().isoformat()
        for q in questions:
            problem = _problem(q, first.get(q["id"]))
            again = _problem(q, second.get(q["id"])) if problem else None
            if problem and again and "לא נבדקה" not in (problem, again):
                tutor._exec("UPDATE tutor_questions SET active = 0 WHERE id = ?", (q["id"],))
                verdict, note = "removed", again
                removed += 1
            elif problem == "לא נבדקה":
                continue                              # תיבדק בריצה אחרת
            else:
                verdict, note = "ok", ""
            tutor._exec("INSERT OR REPLACE INTO tutor_audit (question_id, verdict, note, at) "
                        "VALUES (?, ?, ?, ?)", (q["id"], verdict, note, now))
            checked += 1
    left = tutor._one(
        "SELECT COUNT(*) AS n FROM tutor_questions q WHERE q.active = 1 AND q.kind = 'mcq' "
        "AND q.origin = 'generated' AND NOT EXISTS "
        "(SELECT 1 FROM tutor_audit a WHERE a.question_id = q.id)")["n"]
    return f"נבדקו {checked}, הורדו {removed}, נשארו {left}"


def status_text() -> str:
    from app import tutor_teach
    lines = ["🔎 ביקורת נכונות של השאלות (מול חומר הקורס):"]
    for exam in tutor_teach._targets():
        s = tutor._one(
            "SELECT SUM(a.verdict = 'ok') AS ok, SUM(a.verdict = 'removed') AS bad, "
            "SUM(a.question_id IS NULL AND q.active = 1) AS left "
            "FROM tutor_questions q LEFT JOIN tutor_audit a ON a.question_id = q.id "
            "WHERE q.exam = ? AND q.kind = 'mcq' AND q.origin = 'generated'", (exam["code"],))
        lines.append(f"• {exam['name']}: {s['ok'] or 0} תקינות, {s['bad'] or 0} הורדו, "
                     f"{s['left'] or 0} ממתינות לבדיקה")
    recent = tutor._rows(
        "SELECT q.stem, a.note FROM tutor_audit a JOIN tutor_questions q ON q.id = a.question_id "
        "WHERE a.verdict = 'removed' ORDER BY a.at DESC LIMIT 3")
    if recent:
        lines.append("")
        lines.append("אחרונות שהורדו:")
        for r in recent:
            lines.append(f"– {r['stem'][:70]}… ({r['note'][:90]})")
    lines.append("")
    lines.append("הבדיקה רצה ברקע כל שעה, לפי סדר הלימוד: מה שנלמד בקרוב נבדק קודם.")
    return "\n".join(lines)


AUDIT_RE = r"^(בדיקת שאלות|ביקורת שאלות|מצב (ה)?ביקורת|איכות (ה)?שאלות)$"


async def quick(chat_id: int, t: str) -> Optional[str]:
    if re.search(AUDIT_RE, t):
        return status_text()
    return None
