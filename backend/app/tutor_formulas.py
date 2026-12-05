"""
דף נוסחאות לכל בחינה.

"דף נוסחאות במימון": עוברים על יחידות הקורס, מחלצים מכל אחת את הנוסחאות
(שם, הנוסחה, מתי משתמשים, דוגמה קצרה), ושולחים דף מסודר לפי שיעורים.
החילוץ נעשה פעם אחת לכל יחידה ונשמר; קורס שלם נבנה בכמה סבבים כדי לא
לשרוף את מכסת המודל.

"תרגול נוסחאות": כל נוסחה היא גם כרטיסייה — "באיזו נוסחה מחשבים X?" —
עם אותה חזרה מרווחת של שאר הכרטיסיות.
"""

import asyncio
import logging
import os
import re
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

UNITS_PER_RUN = int(os.getenv("FORMULA_UNITS_PER_RUN", 20))
GAP_SEC = float(os.getenv("FORMULA_GAP_SEC", 6))
_running: set = set()

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_formulas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exam TEXT NOT NULL, unit_id INTEGER, name TEXT NOT NULL, formula TEXT NOT NULL,
    use TEXT, example TEXT, key TEXT NOT NULL,
    UNIQUE (exam, key)
);
CREATE TABLE IF NOT EXISTS tutor_formula_units (unit_id INTEGER PRIMARY KEY);
"""

PROMPT = (
    "מתוך חומר הלימוד שלמטה (בחינת רישוי בנושא {exam}), חלצי את הנוסחאות שצריך "
    "לדעת לבחינה. לכל נוסחה:\n"
    "name — שם קצר; formula — הנוסחה בכתיב רגיל של שורה אחת (למשל "
    "PV = FV / (1 + r)^n), עם פירוש קצר של כל אות; use — מתי משתמשים בה, במשפט "
    "אחד שמתחיל בפועל (למשל 'לחשב ערך נוכחי של סכום עתידי יחיד'); example — "
    "דוגמה מספרית קצרה עם התוצאה, רק אם היא מופיעה בחומר או נובעת ישירות "
    "מהנוסחה.\n"
    "רק נוסחאות וכללי חישוב שמופיעים בחומר; לא הגדרות מילוליות. אם אין בחומר "
    "נוסחאות — החזירי רשימה ריקה.\n"
    'החזירי JSON בלבד: [{{"name": "...", "formula": "...", "use": "...", '
    '"example": "..."}}]\n\nהחומר:\n{content}'
)


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)
    tutor.add_columns("tutor_cards", {"kind": "TEXT"})


def _key(name: str, formula: str) -> str:
    """מפתח לזיהוי כפילויות: אותה נוסחה שחוזרת בכמה יחידות נשמרת פעם אחת."""
    return re.sub(r"[\s*·×()]", "", formula.split(",")[0].split("כאשר")[0]).lower()[:80] \
        or re.sub(r"\s", "", name)[:80]


async def _extract(exam: dict, unit: dict) -> int:
    """מחלץ נוסחאות מיחידה. -1 = המודל לא ענה (היחידה לא מסומנת כמטופלת)."""
    data = tutor._parse_json(await tutor._llm(PROMPT.format(
        exam=exam["name"], content=unit["content"][:20000]), max_tokens=3000))
    if data is None:
        return -1
    added = 0
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:80]
        formula = str(item.get("formula") or "").strip()[:400]
        use = str(item.get("use") or "").strip()[:200]
        example = str(item.get("example") or "").strip()[:300]
        if len(name) < 2 or len(formula) < 3:
            continue
        with db.get_conn() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO tutor_formulas (exam, unit_id, name, formula, use, "
                "example, key) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (exam["code"], unit["id"], name, formula, use, example, _key(name, formula)))
            if not cur.rowcount:
                continue
            conn.execute(
                "INSERT INTO tutor_cards (exam, unit_id, front, back, due, created_at, kind) "
                "VALUES (?, ?, ?, ?, ?, ?, 'formula')",
                (exam["code"], unit["id"],
                 f"באיזו נוסחה משתמשים כדי {use.rstrip('.')}?" if use
                 else f"מה הנוסחה: {name}?",
                 f"{name}\n{formula}" + (f"\nדוגמה: {example}" if example else ""),
                 tutor._today().isoformat(), tutor._now().isoformat()))
        added += 1
    tutor._exec("INSERT OR IGNORE INTO tutor_formula_units (unit_id) VALUES (?)", (unit["id"],))
    return added


def _pending(code: str) -> list[dict]:
    return tutor._rows(
        "SELECT * FROM tutor_units WHERE exam = ? AND kind != 'past_exam' "
        "AND id NOT IN (SELECT unit_id FROM tutor_formula_units) ORDER BY id", (code,))


def progress(code: str) -> tuple[int, int]:
    """(יחידות שנסרקו, סך היחידות)."""
    total = tutor._one("SELECT COUNT(*) AS n FROM tutor_units WHERE exam = ? "
                       "AND kind != 'past_exam'", (code,))["n"]
    return total - len(_pending(code)), total


def sheet_text(exam: dict) -> str:
    from app import tutor_exam
    rows = tutor._rows("SELECT * FROM tutor_formulas WHERE exam = ? ORDER BY unit_id, id",
                       (exam["code"],))
    done, total = progress(exam["code"])
    head = f"📐 דף נוסחאות — {exam['name']}"
    if not rows:
        return (f"{head}\nעדיין לא נמצאו נוסחאות ({done} מתוך {total} יחידות נסרקו)."
                if total else f"{head}\nאין עדיין חומר לימוד לבחינה הזאת.")
    groups = tutor_exam.lesson_groups(exam["code"])
    lines, current = [head], None
    for r in rows:
        group = groups.get(r["unit_id"], "חומר נוסף")
        if group != current:
            lines += ["", f"— {group} —"]
            current = group
        lines.append(f"• {r['name']}: {r['formula']}")
        if r["use"]:
            lines.append(f"  מתי: {r['use']}")
        if r["example"]:
            lines.append(f"  דוגמה: {r['example']}")
    lines.append("")
    if done < total:
        lines.append(f"נסרקו {done} מתוך {total} יחידות. 'דף נוסחאות' שוב ימשיך מהמקום הזה.")
    else:
        lines.append(f"הדף מלא: {len(rows)} נוסחאות מכל {total} היחידות.")
    lines.append("לתרגול: 'תרגול נוסחאות'.")
    return "\n".join(lines)


async def _build(chat_id: int, exam: dict) -> None:
    from app import features
    try:
        failed = False
        for i, unit in enumerate(_pending(exam["code"])[:UNITS_PER_RUN]):
            if i:
                await asyncio.sleep(GAP_SEC)
            if await _extract(exam, unit) < 0:
                failed = True
                break
        text = sheet_text(exam)
        if failed:
            text += "\n(המודל עמוס כרגע, עצרתי באמצע. נסה שוב בעוד כמה דקות.)"
        await features.send_long(chat_id, text)
    except Exception as exc:
        logger.exception("בניית דף נוסחאות נכשלה")
        await features.send_long(chat_id, f"בניית דף הנוסחאות נכשלה: {exc}")
    finally:
        _running.discard(exam["code"])


def _default_exam() -> Optional[dict]:
    """בלי שם בחינה: בחינת היעד הקרובה שיש לה חומר."""
    from app import tutor_teach
    for e in tutor_teach._targets():
        if progress(e["code"])[1]:
            return e
    return None


async def start_sheet(chat_id: int, exam: Optional[dict] = None) -> str:
    exam = exam or _default_exam()
    if exam is None:
        return "אין עדיין חומר לימוד לבנות ממנו דף נוסחאות."
    done, total = progress(exam["code"])
    if not total:
        return f"אין עדיין חומר לימוד ב{exam['name']}."
    if done >= total:
        return sheet_text(exam)
    if exam["code"] in _running:
        return "הדף כבר בבנייה, הוא יגיע כשהסבב יסתיים."
    _running.add(exam["code"])
    tutor._spawn(_build(chat_id, exam))
    batch = min(UNITS_PER_RUN, total - done)
    return (f"📐 בונה את דף הנוסחאות של {exam['name']}: סורקת {batch} יחידות "
            f"({done} מתוך {total} כבר נסרקו). יגיע בעוד כמה דקות.")


async def practice(chat_id: int, exam: Optional[dict] = None) -> str:
    from app import tutor_teach
    code = exam["code"] if exam else ""
    card = tutor_teach._due_card(code, kind="formula")
    if card is None:
        have = tutor._one("SELECT COUNT(*) AS n FROM tutor_formulas")["n"]
        return ("אין נוסחאות לחזרה היום. 💪" if have
                else "עוד אין נוסחאות. כתוב 'דף נוסחאות' כדי לבנות אותן מהחומר.")
    await tutor_teach._send_card(chat_id, card)
    return ""


async def quick(chat_id: int, t: str) -> Optional[str]:
    if re.search(r"^(תרגול|תרגלי|כרטיסיות) (ה)?נוסחאות", t):
        return await practice(chat_id, tutor.resolve_exam(t))
    if re.search(r"^(דף|רשימת|סיכום) (ה)?נוסחאות|^נוסחאות( |$)", t):
        return await start_sheet(chat_id, tutor.resolve_exam(t))
    return None


async def study_formulas(exam: str = "", practice_now: bool = False) -> str:
    from app import tutor_teach
    e = tutor.resolve_exam(exam) if exam else None
    if practice_now:
        return tutor_teach._quiet(await practice(tutor._owner, e), "כרטיסיית נוסחה נשלחה.")
    return await start_sheet(tutor._owner, e)


READ_EXECUTORS = {"study_formulas": study_formulas}
READ = set(READ_EXECUTORS)

TOOLS = [
    tutor._fn("study_formulas", (
        "דף נוסחאות של בחינה, נבנה מחומר הקורס ('דף נוסחאות במימון'), או תרגול "
        "נוסחאות בכרטיסיות (practice_now=true)."), {
        "exam": tutor._EXAM,
        "practice_now": {"type": "boolean", "description": "true = לתרגל במקום להציג"}}),
]


def register() -> None:
    init_tables()
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)
