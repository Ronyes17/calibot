"""
הוראה: שיעור סוקרטי, אבחון טעויות, הסבר חוזר, שיעורי שמע וכרטיסיות.

שיעור — "תלמדי אותי X": ניקול מסבירה צעד קטן לפי חומר הקורס, שואלת שאלה
אחת, ומתקדמת רק כשרון ענה נכון. כל תשובה חופשית של רון בזמן שיעור
חוזרת לכאן ולא לסוכן הכללי.

אבחון — אחרי תשובה שגויה יש כפתור "למה טעיתי?": איזו טעות חשיבה מובילה
בדרך כלל לתשובה שנבחרה, ומה הכלל שמתקן אותה. "יומן טעויות" מרכז את
הטעויות של השבוע ומאפשר לתרגל אותן.

הסבר חוזר — רון מסביר נושא בקול או בכתב, וניקול בודקת מול החומר מה נכון,
מה לא מדויק ומה חסר.

שיעור שמע — סיכום מדובר של כמה דקות על נושא או על היחידה הנוכחית.

כרטיסיות — מושגים ונוסחאות לחזרה מהירה, נוצרות מהחומר לפי דרישה.

כל ההסברים נשענים על החומר שנקלט; כשהנושא לא בחומר, ניקול אומרת זאת.
"""

import asyncio
import json
import logging
import os
import random
import re
import shutil
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

STATE_MINUTES = 45              # שיעור שלא נגעו בו — כבר לא "פעיל"
LESSON_TAG, EXPLAIN_TAG = "[שיעור]", "[הסבר חוזר]"
STOP = re.compile(r"^(מספיק|סיימנו|עצרי|עצור|די|נעצור|נפסיק|תודה,? ?(מספיק|די)?)\s*$")
# בקשות לעוזרת האישית באמצע שיעור לא נבלעות כתשובה לשיעור
ESCAPE = re.compile(r"^(/|תקבעי|תזכירי|תוסיפי|תשלחי|תמחקי|תבטלי|תזיזי|תרשמי|תחפשי|"
                    r"מה יש לי|מה ביומן|מה בלוז|מה המשימות)")
CARDS_PER_UNIT = 6
BUSY = "המודל עמוס כרגע. נסה שוב בעוד דקה — השיעור נשמר."

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_teach (
    chat_id INTEGER PRIMARY KEY, mode TEXT NOT NULL,      -- lesson | explain
    exam TEXT, topic TEXT, context TEXT, history TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tutor_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exam TEXT NOT NULL, unit_id INTEGER, front TEXT NOT NULL, back TEXT NOT NULL,
    ease REAL NOT NULL DEFAULT 2.5, interval_days INTEGER NOT NULL DEFAULT 0,
    reps INTEGER NOT NULL DEFAULT 0, due TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tutor_card_units (unit_id INTEGER PRIMARY KEY);
"""


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)
    tutor.add_columns("tutor_cards", {**tutor.FSRS_COLUMNS, "kind": "TEXT"})


# ================================================================ הקשר מהחומר

def _targets() -> list[dict]:
    exams = [e for e in tutor.exams(only_active=True) if e["target"]] \
        or tutor.exams(only_active=True)
    return sorted(exams, key=lambda e: (tutor._exam_day(e)[0] or date.max, e["position"]))


def _current_unit(exam_code: str = "") -> Optional[dict]:
    """
    היחידה שרון נמצא בה: זו של המפגש של היום (אם היה), אחרת של התרגול האחרון,
    אחרת הראשונה שעוד לא נלמדה.
    """
    where = "AND q.exam = ?" if exam_code else ""
    args = (exam_code,) if exam_code else ()
    session = tutor._one(
        "SELECT * FROM tutor_plan_sessions WHERE day = ? AND state IN ('active', 'done', 'partial') "
        f"{'AND exam = ?' if exam_code else ''} ORDER BY finished_at DESC, slot DESC LIMIT 1",
        (tutor._today().isoformat(), *args))
    if session:
        ids = json.loads(session["units"])
        unit = tutor._one(f"SELECT * FROM tutor_units WHERE id IN ({','.join('?' * len(ids))}) "
                          "ORDER BY id LIMIT 1", tuple(ids)) if ids else None
        if unit:
            return unit
    last = tutor._one(
        "SELECT u.* FROM tutor_attempts a JOIN tutor_questions q ON q.id = a.question_id "
        f"JOIN tutor_units u ON u.id = q.unit_id WHERE u.kind != 'past_exam' {where} "
        "ORDER BY a.id DESC LIMIT 1", args)
    return last or _next_unit(exam_code)


def _next_unit(exam_code: str = "") -> Optional[dict]:
    """היחידה הבאה שעוד לא נלמדה במפגש, לפי סדר הקורס (כמו בתוכנית המפגשים)."""
    from app import tutor_sessions
    codes = [exam_code] if exam_code else [e["code"] for e in _targets()]
    for code in codes:
        remaining = tutor_sessions.remaining_units(code, set())
        if remaining:
            return tutor._one("SELECT * FROM tutor_units WHERE id = ?", (remaining[0]["id"],))
    return None


def _topic_of(text: str, trigger: str) -> tuple[str, Optional[dict]]:
    """(נושא, בחינה) מתוך "תלמדי אותי על X בכלכלה"."""
    rest = re.sub(trigger, "", text, count=1).strip()
    exam = tutor.resolve_exam(rest)
    if exam:
        names = sorted([exam["name"]] + (exam["aliases"] or "").split(","), key=len,
                       reverse=True)
        for name in names:
            name = name.strip()
            if name:
                rest = re.sub(rf"(^|\s)ב?{re.escape(name)}(\s|$)", " ", rest)
    rest = re.sub(r"^\s*(על|את|ב-?|לגבי|בנושא)\s+", "", rest.strip())
    return rest.strip(" -–:"), exam


def _context(topic: str, exam: Optional[dict]) -> tuple[str, str, Optional[str]]:
    """(נושא, קטעים מהחומר, קוד בחינה). קטעים ריקים = הנושא לא בחומר."""
    code = exam["code"] if exam else ""
    if topic:
        hits = tutor.search_content(topic, code, limit=5)
        text = "\n\n---\n".join(f"[{h['title']}]\n{h['content'][:1800]}" for h in hits)
        return topic, text, (hits[0]["exam"] if hits else code or None)
    unit = _next_unit(code) or _current_unit(code)
    if not unit:
        return "", "", None
    return unit["title"], f"[{unit['title']}]\n{unit['content'][:9000]}", unit["exam"]


def _exam_name(code: Optional[str]) -> str:
    row = tutor._one("SELECT name FROM tutor_exams WHERE code = ?", (code,)) if code else None
    return row["name"] if row else "בחינות הרישוי"


# ================================================================ מצב

def _state(chat_id: int) -> Optional[dict]:
    row = tutor._one("SELECT * FROM tutor_teach WHERE chat_id = ?", (chat_id,))
    if not row:
        return None
    if tutor._now() - datetime.fromisoformat(row["updated_at"]) > timedelta(
            minutes=STATE_MINUTES):
        return None
    return row


def _save(chat_id, mode, exam, topic, context, history) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO tutor_teach (chat_id, mode, exam, topic, context, "
            "history, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (chat_id, mode, exam, topic, context,
             json.dumps(history, ensure_ascii=False), tutor._now().isoformat()))


def _clear(chat_id: int) -> None:
    tutor._exec("DELETE FROM tutor_teach WHERE chat_id = ?", (chat_id,))


async def _say(chat_id: int, text: str, tag: str = "", keyboard: Optional[dict] = None):
    from app import features
    db.add_message(chat_id, "assistant", (f"{tag} " if tag else "") + text[:1200])
    if keyboard:
        await tutor._tg("sendMessage", {"chat_id": chat_id, "text": text[:4000],
                                        "reply_markup": keyboard})
    else:
        await features.send_long(chat_id, text)


# ================================================================ שיעור סוקרטי

LESSON_PROMPT = (
    "את ניקול, מורה פרטית. רון לומד לבחינת הרישוי בנושא {exam}. נושא השיעור: {topic}.\n"
    "את מלמדת בשיטה סוקרטית, בעברית פשוטה, בלי Markdown ובלי כותרות. בכל תור:\n"
    "1. אם רון ענה — התייחסי בקצרה: מה נכון בתשובה שלו, ואם טעה, מה הבלבול.\n"
    "2. הסבירי את הצעד הבא בעד ארבעה משפטים, עם דוגמה מספרית קטנה כשזה עוזר.\n"
    "3. סיימי בשאלה אחת קצרה שבודקת הבנה ולא שינון.\n"
    "אם רון טעה או כתב שלא הבין — אל תתקדמי: הסבירי את אותו צעד בדרך אחרת ושאלי "
    "שוב. היצמדי לחומר הקורס שלמטה; אל תמציאי נתונים, נוסחאות או כללים שלא מופיעים "
    "בו. אחרי חמישה-שישה צעדים, או כשהנושא כוסה, סכמי בשלוש נקודות קצרות וכתבי "
    "בשורה האחרונה בדיוק: [סוף]\n"
    "{visual}\n\n"
    "חומר הקורס:\n{context}\n\nהשיחה עד כה:\n{dialogue}\n\nהתור שלך:"
)


# שלושת סוגי ההמחשה והמבנה של כל אחד: משותף לשיעור בטלגרם וללוח של השיעור החי
VISUAL_TYPES = (
    "עקומות — קשר בין שני גדלים (ביקוש והיצע, עקומת תמורה, עלויות, ערך לאורך זמן): "
    '{"type": "chart", "title": "...", "x": {"label": "Q", "name": "כמות"}, '
    '"y": {"label": "P", "name": "מחיר"}, "numbers": false, "curves": [{"label": "D", '
    '"name": "ביקוש", "points": [[0, 10], [10, 0]], "dashed": false}], "marks": '
    '[{"x": 5, "y": 5, "label": "E", "name": "שיווי משקל"}]}\n'
    "label הוא סימון קצר באותיות לטיניות, name השם בעברית; קו ישר שתי נקודות, קו "
    "עקום 10 עד 15 נקודות מחושבות; מצב קודם של עקומה שזזה: dashed=true; "
    "numbers=true רק בדוגמה מספרית.\n"
    "טבלה — מספרים, דוח, פקודת יומן, או השוואה בין מושגים: "
    '{"type": "table", "title": "...", "columns": ["..."], "rows": [["...", "..."]]}\n'
    "מספרים כמחרוזות, והסכומים חייבים להסתכם נכון.\n"
    "זרימה — תהליך או שרשרת של סיבה ותוצאה, שלושה עד שישה שלבים קצרים: "
    '{"type": "flow", "title": "...", "steps": ["הריבית עולה", "ההלוואות מתייקרות", '
    '"הביקוש יורד"]}\n'
)

VISUAL_RULES = (
    "לכל הסבר צרפי המחשה חזותית אחת שמראה בדיוק את מה שהסברת, עם אותם מספרים. "
    "כתבי אותה בשורה נפרדת בסוף התשובה, אחרי הכול: [המחשה] ואחריה JSON מאחד "
    "משלושת הסוגים:\n"
    + VISUAL_TYPES +
    "בחרי בסוג שמתאים לתוכן. ותרי על ההמחשה רק כשאין מה להראות (למשל משוב של "
    "משפט אחד על תשובה)."
)


def _dialogue(history: list) -> str:
    if not history:
        return "(השיעור מתחיל עכשיו. פתחי במשפט אחד על מה נלמד, ואז הצעד הראשון.)"
    return "\n".join(("ניקול: " if h["r"] == "t" else "רון: ") + h["x"]
                     for h in history[-10:])


def _json_span(text: str, start: int) -> Optional[tuple[int, int]]:
    """הגבולות של אובייקט ה-JSON שמתחיל ב-{ הראשון אחרי start (סוגריים מאוזנים)."""
    i = text.find("{", start)
    if i < 0:
        return None
    depth, in_str, esc = 0, False, False
    for j in range(i, len(text)):
        ch = text[j]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i, j + 1
    return None


_VISUAL_TAGS = ("[המחשה]", "[טבלה]", "[תרשים]", "[זרימה]")


def _split_visual(reply: str) -> tuple[str, Optional[tuple[str, dict]]]:
    """
    מוציא מהתשובה את ההמחשה שהמודל צירף, בכל מקום שבו היא מופיעה: אחרי תג,
    או כאובייקט JSON חשוף באמצע הטקסט. מחזיר (טקסט נקי, (סוג, מפרט) או None).
    JSON שאינו המחשה תקינה נמחק ולא מוצג לרון.
    """
    from app import tutor_chart

    def strip_tags(text: str) -> str:
        for tag in _VISUAL_TAGS:
            text = text.replace(tag, "")
        return re.sub(r"\n{3,}", "\n\n", text).strip()

    tags = [(reply.find(t), t) for t in _VISUAL_TAGS if t in reply]
    tag_at, tag = min(tags) if tags else (-1, "")
    probe = tag_at if tag_at >= 0 else None
    if probe is None:
        m = re.search(r'\{\s*"(type|title|columns|rows|curves|steps)"', reply)
        probe = m.start() if m else None
    if probe is None:
        return reply.strip(), None
    span = _json_span(reply, probe)
    if span is None or (tag_at >= 0 and reply[tag_at + len(tag):span[0]].strip()):
        # תג בלי JSON צמוד, או JSON קטוע: מורידים את התג ואת השארית השבורה
        cut = reply[:probe] if span is None and "{" in reply[probe:] else reply
        return strip_tags(cut), None
    data = tutor._parse_json(reply[span[0]:span[1]])
    before = reply[:tag_at if tag_at >= 0 else span[0]].rstrip()
    after = reply[span[1]:].strip()
    text = strip_tags(before + ("\n\n" + after if after else ""))
    return text, tutor_chart.clean_visual(data)


async def _send_visual(chat_id: int, visual: Optional[tuple[str, dict]]) -> None:
    """ההמחשה נשלחת אחרי הטקסט, כתמונה. כשל בציור לא עוצר את השיעור."""
    if not visual:
        return
    from app import tutor_chart
    try:
        await tutor_chart.send_visual(chat_id, *visual)
    except Exception:
        logger.exception("שליחת המחשה נכשלה")


async def _lesson_turn(chat_id: int, state: dict, student: Optional[str]) -> None:
    history = json.loads(state["history"] or "[]")
    if student:
        history.append({"r": "s", "x": student[:1500]})
    reply = await tutor._llm(LESSON_PROMPT.format(
        exam=_exam_name(state["exam"]), topic=state["topic"],
        context=(state["context"] or "")[:12000], dialogue=_dialogue(history),
        visual=VISUAL_RULES), max_tokens=3000)
    if not reply:
        _save(chat_id, "lesson", state["exam"], state["topic"], state["context"], history)
        await _say(chat_id, BUSY, LESSON_TAG)
        return
    done = "[סוף]" in reply
    reply, visual = _split_visual(reply.replace("[סוף]", ""))
    history.append({"r": "t", "x": reply})
    if done:
        _clear(chat_id)
        await _say(chat_id, "🎓 " + reply + "\n\nסיימנו את השיעור. לתרגול: 'תני לי שאלה'.")
        await _send_visual(chat_id, visual)
    else:
        _save(chat_id, "lesson", state["exam"], state["topic"], state["context"], history)
        first = len(history) == 1
        await _say(chat_id, "🎓 " + reply
                   + ("\n\n(ענה בחופשיות, בכתב או בקול. לעצירה: 'מספיק'.)" if first else ""),
                   LESSON_TAG)
        await _send_visual(chat_id, visual)


async def start_lesson(chat_id: int, topic: str = "", exam: Optional[dict] = None) -> str:
    """מתחיל שיעור. מחזיר "" כשנשלחה הודעה, אחרת הסבר למה לא."""
    topic, context, code = _context(topic, exam)
    if not context:
        if topic:
            return (f"לא מצאתי את '{topic}' בחומר שנקלט, אז אין לי על מה לבסס שיעור. "
                    "נסה ניסוח אחר, או 'תלמדי אותי' בלי נושא כדי להמשיך לפי סדר הקורס.")
        return "אין עדיין חומר לימוד ללמד ממנו."
    state = {"exam": code, "topic": topic, "context": context, "history": "[]"}
    await _lesson_turn(chat_id, state, None)
    return ""


async def start_lesson_unit(chat_id: int, unit: dict) -> str:
    """שיעור על יחידה מסוימת (שלב "הסבר" במפגש לימוד)."""
    state = {"exam": unit["exam"], "topic": unit["title"],
             "context": f"[{unit['title']}]\n{unit['content'][:12000]}", "history": "[]"}
    await _lesson_turn(chat_id, state, None)
    return ""


async def resume_lesson(chat_id: int) -> str:
    state = _state(chat_id)
    if not state or state["mode"] != "lesson":
        return "אין שיעור פתוח. 'תלמדי אותי <נושא>' מתחיל חדש."
    history = json.loads(state["history"] or "[]")
    last = next((h["x"] for h in reversed(history) if h["r"] == "t"), None)
    if not last:
        await _lesson_turn(chat_id, state, None)
        return ""
    _save(chat_id, "lesson", state["exam"], state["topic"], state["context"], history)
    await _say(chat_id, "🎓 ממשיכים. איפה שעצרנו:\n\n" + last, LESSON_TAG)
    return ""


# ================================================================ הסבר חוזר

EXPLAIN_PROMPT = (
    "רון לומד לבחינת הרישוי בנושא {exam}, והסביר במילים שלו את הנושא: {topic}.\n"
    "בדקי את ההסבר שלו מול חומר הקורס בלבד. כתבי בעברית פשוטה, בלי Markdown, קצר:\n"
    "✔ נכון: מה הוא הסביר נכון (שורה-שתיים)\n"
    "✘ לא מדויק: טעויות או אי-דיוקים, ומה הנכון (אם אין — כתבי 'אין')\n"
    "➕ חסר: נקודות מרכזיות מהחומר שלא הזכיר (אם אין — 'אין')\n"
    "הבנה: מספר מ-1 עד 5\n"
    "ובסוף שאלת המשך אחת שמעמיקה את מה שהיה חלש. אל תחמיאי סתם, ואל תוסיפי "
    "מידע שלא מופיע בחומר.\n\nחומר הקורס:\n{context}\n\nההסבר של רון:\n{answer}"
)


async def start_explain(chat_id: int, topic: str = "", exam: Optional[dict] = None) -> str:
    code = exam["code"] if exam else ""
    if not topic:
        unit = _current_unit(code)
        if not unit:
            return "על איזה נושא? כתוב למשל: 'אני אסביר את עקומת התמורה'."
        topic, context, code = unit["title"], f"[{unit['title']}]\n{unit['content'][:9000]}", \
            unit["exam"]
    else:
        topic, context, code = _context(topic, exam)
        if not context:
            return f"לא מצאתי את '{topic}' בחומר שנקלט, אז אין לי מול מה לבדוק."
    _save(chat_id, "explain", code, topic, context, [])
    await _say(chat_id, (
        f"🎤 קדימה: הסבר לי את «{topic}» כאילו אני לא מכירה את הנושא. אפשר בקול "
        "(עד 5 דקות) או בכתב. אבדוק מול חומר הקורס מה נכון, מה לא מדויק ומה חסר."),
        EXPLAIN_TAG)
    return ""


async def _check_explanation(chat_id: int, state: dict, answer: str) -> None:
    reply = await tutor._llm(EXPLAIN_PROMPT.format(
        exam=_exam_name(state["exam"]), topic=state["topic"],
        context=(state["context"] or "")[:12000], answer=answer[:6000]), max_tokens=2500)
    if not reply:
        await _say(chat_id, "המודל עמוס כרגע. שלח את ההסבר שוב בעוד דקה.", EXPLAIN_TAG)
        return
    _clear(chat_id)
    await _say(chat_id, f"🎤 {state['topic']}\n\n{reply}")


async def intercept(chat_id: int, text: str) -> Optional[str]:
    """
    תשובה חופשית של רון באמצע שיעור או הסבר חוזר. None = לא שלנו.
    תנאי: יש מצב פעיל, וההודעה האחרונה בשיחה היא של השיעור.
    """
    state = _state(chat_id)
    if not state:
        return None
    if not tutor.last_assistant(chat_id).startswith((LESSON_TAG, EXPLAIN_TAG)):
        return None
    if ESCAPE.match(text.strip()):
        return None                      # השיעור נשאר פתוח: 'נמשיך בשיעור' חוזר אליו
    if STOP.match(text.strip()):
        _clear(chat_id)
        return "סגרנו. אפשר להמשיך מתי שתרצה: 'תלמדי אותי <נושא>'."
    if state["mode"] == "lesson":
        await _lesson_turn(chat_id, state, text)
    else:
        await _check_explanation(chat_id, state, text)
    return ""


# ================================================================ אבחון טעויות

DIAGNOSE_PROMPT = (
    "רון ענה לא נכון על שאלה מבחינת הרישוי בנושא {exam}. הסבירי לו, בעברית פשוטה "
    "ובלי Markdown, בשלושה חלקים קצרים:\n"
    "המלכודת: איזו טעות חשיבה מובילה בדרך כלל לבחירה בתשובה שהוא בחר.\n"
    "הכלל: העיקרון שמכריע את השאלה, במשפט אחד.\n"
    "בפעם הבאה: איך לזהות שאלה מהסוג הזה ומה לבדוק קודם.\n"
    "אל תמציאי נתונים. אם אי אפשר לדעת למה בחר כך — אמרי מה ההבדל המכריע בין "
    "התשובה שלו לנכונה.\n{visual}\n\nהשאלה:\n{stem}\n\nהתשובות:\n{options}\n\n"
    "רון בחר: {chosen}\nהתשובה הנכונה: {correct}\nההסבר הקיים: {explanation}"
)


async def diagnose(chat_id: int, q: dict, choice: int) -> None:
    options = json.loads(q["options"])
    if not 0 <= choice < len(options):
        return
    listing = "\n".join(f"{tutor.LETTERS[i]}. {o}" for i, o in enumerate(options))
    reply = await tutor._llm(DIAGNOSE_PROMPT.format(
        exam=_exam_name(q["exam"]), stem=q["stem"], options=listing,
        chosen=f"{tutor.LETTERS[choice]}. {options[choice]}",
        correct=f"{tutor.LETTERS[q['correct']]}. {options[q['correct']]}",
        explanation=q.get("explanation") or "אין", visual=VISUAL_RULES), max_tokens=2500)
    if not reply:
        await _say(chat_id, "המודל עמוס כרגע. נסה שוב בעוד דקה.")
        return
    reply, visual = _split_visual(reply)
    await _say(chat_id, "🔍 " + reply + "\n\nאם חשבת אחרת, כתוב לי איך הגעת לתשובה.")
    await _send_visual(chat_id, visual)


def _open_mistakes(exam_code: str = "") -> list[dict]:
    """שאלות שהניסיון האחרון עליהן היה שגוי."""
    where = "AND q.exam = ?" if exam_code else ""
    return tutor._rows(
        "SELECT q.* FROM tutor_questions q JOIN tutor_attempts a ON a.question_id = q.id "
        "WHERE q.active = 1 AND a.id = (SELECT MAX(id) FROM tutor_attempts "
        f"WHERE question_id = q.id) AND a.grade < 3 {where} ORDER BY a.id DESC",
        (exam_code,) if exam_code else ())


async def mistakes(chat_id: int, days: int = 7) -> str:
    """יומן הטעויות של השבוע, עם כפתור לתרגול."""
    from app import tutor_exam
    since = (tutor._today() - timedelta(days=days)).isoformat()
    rows = tutor._rows(
        "SELECT q.exam, q.unit_id, q.id FROM tutor_attempts a JOIN tutor_questions q "
        "ON q.id = a.question_id WHERE a.grade < 3 AND a.at >= ?", (since,))
    still = _open_mistakes()
    if not rows and not still:
        return f"אין טעויות ב-{days} הימים האחרונים. 💪"
    lines = [f"📒 יומן טעויות — {days} ימים אחרונים", f"טעויות: {len(rows)}"]
    per: dict = {}
    for exam in {r["exam"] for r in rows}:
        groups = tutor_exam.lesson_groups(exam)
        for r in (x for x in rows if x["exam"] == exam):
            key = (_exam_name(exam), groups.get(r["unit_id"], "חומר נוסף"))
            per[key] = per.get(key, 0) + 1
    for (exam_name, lesson), n in sorted(per.items(), key=lambda kv: -kv[1])[:6]:
        lines.append(f"  {exam_name} · {lesson}: {n}")
    repeat = tutor._one("SELECT COUNT(*) AS n FROM tutor_reviews WHERE lapses >= 2")["n"]
    if repeat:
        lines.append(f"שאלות שטעית בהן יותר מפעם אחת: {repeat}")
    lines.append(f"עדיין פתוחות (הניסיון האחרון שגוי): {len(still)}")
    keyboard = ({"inline_keyboard": [[{"text": "🔁 תרגול טעויות", "callback_data": "tq:m"}]]}
                if still else None)
    await _say(chat_id, "\n".join(lines), keyboard=keyboard)
    return ""


async def practice_mistake(chat_id: int) -> str:
    pool = [q for q in _open_mistakes() if q["kind"] == "mcq"] or _open_mistakes()
    if not pool:
        return "אין טעויות פתוחות לתרגל. 💪"
    await tutor.send_question(chat_id, random.choice(pool[:15]))
    return ""


# ================================================================ שיעור שמע

AUDIO_PROMPT = (
    "כתבי תסריט לשיעור שמע של כחמש דקות (בערך 600 מילים), לרון שלומד לבחינת "
    "הרישוי בנושא {exam}. הנושא: {topic}.\n"
    "זה לא טקסט לקריאה אלא דיבור: כתבי בדיוק כמו שמורה פרטית טובה מדברת עם תלמיד "
    "אחד שיושב מולה. כלומר:\n"
    "- פני לרון בגוף שני ובשמו מדי פעם. שאלי אותו שאלות ('אז מה קורה כשהמחיר "
    "עולה?') ועני עליהן אחרי רגע.\n"
    "- שפה יומיומית: 'בוא נראה', 'תחשוב על זה ככה', 'שים לב', 'עכשיו החלק החשוב'. "
    "בלי 'ראשית', 'שנית', 'לסיכום', 'כפי שצוין' ובלי ניסוחים של ספר לימוד.\n"
    "- משפטים קצרים, ומדי פעם משפט של שלוש-ארבע מילים. פסיקים במקומות שבהם "
    "נושמים. כל רעיון בפסקה משלו, ושורה ריקה בין פסקאות.\n"
    "- דוגמה אחת מהחיים (מכולת, משכורת, משכנתה), עם מספרים עגולים.\n"
    "- חזרי על הרעיון המרכזי במילים אחרות לפני שממשיכים הלאה.\n"
    "- הכול במילים: מספרים, אחוזים, סימנים ונוסחאות ('מחיר כפול כמות', 'עשרה "
    "אחוזים'). בלי ראשי תיבות, בלי סוגריים, בלי רשימות ובלי Markdown.\n"
    "- סיימי בשתיים-שלוש נקודות שכדאי שיישארו לו בראש, ומשפט פרידה קצר.\n"
    "היצמדי לחומר הקורס שלמטה ואל תוסיפי מידע שלא מופיע בו.\n\n"
    "חומר הקורס:\n{context}"
)

# הקראה: קטעים קצרים נשמעים טבעיים יותר מטקסט ארוך אחד, ויש הפסקה בין פסקאות
AUDIO_CHUNK = 900
PAUSE_SEC = 0.3
EDGE_RATE = os.getenv("TTS_LESSON_RATE", "-7%")       # קצת יותר לאט מברירת המחדל
# הנחיית סגנון בתוך הטקסט מוקראת בקול בדגמי ההקראה החדשים, אז כברירת מחדל
# אין הנחיה: הטון בא מהתסריט עצמו, שנכתב כדיבור. אפשר להגדיר ב-.env למודל
# שמכבד הנחיות כאלה.
LESSON_STYLE = os.getenv("TTS_GEMINI_LESSON_STYLE", "")
SAMPLE_RATE = 24000


def speech_chunks(script: str, limit: int = 0) -> list[str]:
    """
    מחלק תסריט לקטעי הקראה. פסקאות רצופות נארזות יחד עד לאורך הקטע, כי כל
    קטע הוא קריאה נפרדת למנוע הקול ויש שתיקה בתפר: קטע לכל משפט נשמע מקוטע.
    פסקה ארוכה מהגבול נחתכת בין משפטים.
    """
    limit = limit or AUDIO_CHUNK
    pieces = []
    for para in re.split(r"\n\s*\n", script):
        para = re.sub(r"\s+", " ", para).strip()
        if not para:
            continue
        if len(para) <= limit:
            pieces.append(para)
            continue
        current = ""
        for sentence in re.split(r"(?<=[.!?])\s+", para):
            if current and len(current) + len(sentence) + 1 > limit:
                pieces.append(current)
                current = sentence
            else:
                current = f"{current} {sentence}".strip()
        if current:
            pieces.append(current)
    chunks = []
    for piece in pieces:
        if chunks and len(chunks[-1]) + len(piece) + 1 <= limit:
            chunks[-1] += "\n" + piece              # שורה חדשה: נשימה קצרה, לא תפר
        else:
            chunks.append(piece)
    return chunks


async def _ffmpeg(args: list, data: Optional[bytes] = None) -> Optional[bytes]:
    from app import tts
    if not tts._FFMPEG:
        return None
    proc = await asyncio.create_subprocess_exec(
        tts._FFMPEG, "-hide_banner", "-loglevel", "error", *args,
        stdin=asyncio.subprocess.PIPE if data is not None else None,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate(data)
    return out if proc.returncode == 0 and out else None


def _communicate(text: str):
    """edge-tts בקצב רגוע; גרסה ישנה בלי פרמטר הקצב מקבלת את ברירת המחדל."""
    import edge_tts
    from app import tts
    try:
        return edge_tts.Communicate(text, tts.VOICE, rate=EDGE_RATE)
    except (TypeError, ValueError):
        return edge_tts.Communicate(text, tts.VOICE)


async def _edge_pcm(text: str) -> Optional[bytes]:
    """קטע אחד בקול של edge-tts, כ-PCM. None בכשל."""
    try:
        import edge_tts
    except ImportError:
        return None
    from app import tts
    tmp = Path(tempfile.mkdtemp())
    try:
        mp3 = tmp / "part.mp3"
        await _communicate(text).save(str(mp3))
        return await _ffmpeg(["-i", str(mp3), "-f", "s16le", "-ar", str(SAMPLE_RATE),
                              "-ac", "1", "pipe:1"])
    except Exception as exc:
        logger.warning("הקראת קטע נכשלה: %s", exc)
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def _voice_parts(chunks: list[str], engine) -> Optional[list[bytes]]:
    parts = []
    for chunk in chunks:
        pcm = await engine(chunk)
        if not pcm:
            return None                 # קול אחד לכל השיעור: לא מערבבים מנועים
        parts.append(pcm)
    return parts


async def _synthesize_long(text: str) -> Optional[bytes]:
    """
    תסריט -> mp3. כל פסקה מוקראת בנפרד ויש הפסקה קצרה ביניהן. קודם Gemini TTS
    (קול טבעי, כשהוא מוגדר בשרת), אחרת edge-tts. None כשאין הקראה.
    """
    from app import tts
    chunks = speech_chunks(text)
    if not chunks:
        return None

    async def gemini(chunk):
        return await tts.gemini_pcm(chunk, style=LESSON_STYLE, timeout=120.0)

    parts = None
    if tts.GEMINI_TTS_MODEL:
        parts = await _voice_parts(chunks, gemini)
    if parts is None:
        parts = await _voice_parts(chunks, _edge_pcm)
    if parts:
        silence = b"\x00\x00" * int(SAMPLE_RATE * PAUSE_SEC)
        mp3 = await _ffmpeg(["-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1",
                             "-i", "pipe:0", "-c:a", "libmp3lame", "-b:a", "64k",
                             "-f", "mp3", "pipe:1"], silence.join(parts))
        if mp3:
            return mp3
    # בלי ffmpeg (או כשההמרה נכשלה): הקראה אחת רצופה, כמו קודם
    try:
        import edge_tts
        tmp = Path(tempfile.mkdtemp())
        try:
            out = tmp / "lesson.mp3"
            await _communicate("\n\n".join(chunks)).save(str(out))
            return out.read_bytes()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as exc:
        logger.warning("סינתזת שיעור שמע נכשלה: %s", exc)
        return None


async def _send_audio(chat_id: int, audio: bytes, title: str) -> bool:
    import httpx
    from app.services import telegram as tg
    try:
        async with httpx.AsyncClient(timeout=180.0) as client:
            resp = await client.post(
                f"{tg.TELEGRAM_API_BASE}/sendAudio",
                data={"chat_id": str(chat_id), "title": title[:60],
                      "performer": "ניקול", "caption": f"🎧 {title}"[:1024]},
                files={"audio": ("lesson.mp3", audio, "audio/mpeg")})
        return bool(resp.json().get("ok"))
    except Exception as exc:
        logger.warning("שליחת שיעור שמע נכשלה: %s", exc)
        return False


async def _audio_job(chat_id: int, topic: str, context: str, code: Optional[str]) -> None:
    from app import features
    try:
        script = await tutor._llm(AUDIO_PROMPT.format(
            exam=_exam_name(code), topic=topic, context=context[:14000]), max_tokens=4000)
        if not script:
            await features.send_long(chat_id, "המודל עמוס כרגע — שיעור השמע לא הוכן. "
                                              "נסה שוב בעוד כמה דקות.")
            return
        script = re.sub(r"[*_#`>\[\]()]", "", script).strip()
        audio = await _synthesize_long(script)
        if audio and await _send_audio(chat_id, audio, f"שיעור שמע: {topic}"):
            return
        await features.send_long(chat_id, (
            f"🎧 שיעור שמע: {topic}\n(ההקראה לא הצליחה, אז הנה הטקסט)\n\n{script}"))
    except Exception as exc:
        logger.exception("שיעור שמע נכשל")
        await features.send_long(chat_id, f"שיעור השמע נכשל: {exc}")


async def start_audio(chat_id: int, topic: str = "", exam: Optional[dict] = None) -> str:
    code = exam["code"] if exam else ""
    if topic:
        topic, context, code = _context(topic, exam)
    else:
        unit = _current_unit(code)
        topic, context, code = ((unit["title"], unit["content"][:14000], unit["exam"])
                                if unit else ("", "", None))
    if not context:
        return ("לא מצאתי את הנושא בחומר שנקלט." if topic
                else "אין עדיין חומר להכין ממנו שיעור שמע.")
    tutor._spawn(_audio_job(chat_id, topic, context, code))
    return f"🎧 מכינה שיעור שמע על «{topic}». יגיע בעוד דקה-שתיים."


# ================================================================ כרטיסיות

CARDS_PROMPT = (
    "מתוך חומר הלימוד שלמטה (בחינת רישוי בנושא {exam}), חלצי עד {n} כרטיסיות לחזרה "
    "מהירה: מושגי מפתח, נוסחאות וכללים שחייבים לזכור. צד קדמי — המושג או שאלה קצרה; "
    "צד אחורי — ההגדרה, הנוסחה או הכלל, עד שלוש שורות. רק מה שמופיע בחומר. אם אין "
    "בחומר מושגים כאלה (למשל פתרון של תרגיל בודד) החזירי רשימה ריקה.\n"
    'החזירי JSON בלבד: [{{"front": "...", "back": "..."}}]\n\nהחומר:\n{content}'
)


async def _generate_cards(exam: dict, unit: dict) -> int:
    data = tutor._parse_json(await tutor._llm(CARDS_PROMPT.format(
        exam=exam["name"], n=CARDS_PER_UNIT, content=unit["content"][:20000]),
        max_tokens=3000))
    if data is None:
        return -1                       # המודל לא ענה: לא מסמנים את היחידה כמטופלת
    count = 0
    for item in data if isinstance(data, list) else []:
        front = str((item or {}).get("front") or "").strip()
        back = str((item or {}).get("back") or "").strip()
        if len(front) < 2 or len(back) < 2:
            continue
        tutor._exec(
            "INSERT INTO tutor_cards (exam, unit_id, front, back, due, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (exam["code"], unit["id"], front[:300], back[:900],
             tutor._today().isoformat(), tutor._now().isoformat()))
        count += 1
    tutor._exec("INSERT OR IGNORE INTO tutor_card_units (unit_id) VALUES (?)", (unit["id"],))
    return count


def _due_card(exam_code: str = "", exclude: int = -1, kind: str = "",
              units: Optional[list] = None) -> Optional[dict]:
    """kind='formula' = רק כרטיסיות נוסחה; ריק = הכול. units = היחידות של המפגש, קודם."""
    where = ("AND exam = ? " if exam_code else "") + ("AND kind = ? " if kind else "")
    first = (f"(unit_id IN ({','.join('?' * len(units))})) DESC, " if units else "")
    return tutor._one(
        f"SELECT * FROM tutor_cards WHERE due <= ? AND id != ? {where}"
        f"ORDER BY {first}due, reps, id LIMIT 1",
        (tutor._today().isoformat(), exclude, *([exam_code] if exam_code else []),
         *([kind] if kind else []), *(units or [])))


async def _more_cards(exam_code: str = "", units: Optional[list] = None) -> bool:
    """
    יוצר כרטיסיות מעד שתי יחידות שעוד לא טופלו: קודם היחידות של המפגש (units),
    אחר כך מה שכבר נלמד במפגשים, ואז לפי סדר הקורס.
    """
    codes = [exam_code] if exam_code else [e["code"] for e in _targets()]
    made = False
    mine = f"(u.id IN ({','.join('?' * len(units))})) DESC, " if units else ""
    for code in codes:
        exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (code,))
        units_rows = tutor._rows(
            "SELECT u.*, EXISTS (SELECT 1 FROM tutor_plan_done d WHERE d.unit_id = u.id) "
            "OR EXISTS (SELECT 1 FROM tutor_questions q JOIN tutor_reviews r "
            "ON r.question_id = q.id WHERE q.unit_id = u.id) AS practiced "
            "FROM tutor_units u LEFT JOIN tutor_rg_items i ON i.url = u.source "
            "WHERE u.exam = ? AND u.kind != 'past_exam' "
            "AND u.id NOT IN (SELECT unit_id FROM tutor_card_units) "
            f"ORDER BY {mine}practiced DESC, (i.position IS NULL), i.position, u.id LIMIT 2",
            (*(units or []), code))
        units = None                                  # רק לקורס של המפגש
        for unit in units_rows:
            n = await _generate_cards(exam, unit)
            if n < 0:
                return made
            made = made or n > 0
        if made:
            return True
    return made


async def _send_card(chat_id: int, card: dict) -> None:
    await tutor._tg("sendMessage", {
        "chat_id": chat_id,
        "text": f"🃏 {_exam_name(card['exam'])}\n\n{card['front']}",
        "reply_markup": {"inline_keyboard": [[
            {"text": "הצג תשובה", "callback_data": f"tc:s:{card['id']}"}]]}})


async def start_cards(chat_id: int, exam: Optional[dict] = None,
                      units: Optional[list] = None) -> str:
    code = exam["code"] if exam else ""
    card = _due_card(code, units=units)
    if card is None:
        await _more_cards(code, units)
        card = _due_card(code, units=units)
    if card is None:
        return "אין כרטיסיות לחזרה כרגע, ולא הצלחתי להכין חדשות מהחומר."
    await _send_card(chat_id, card)
    return ""


def grade_card(card: dict, grade: int) -> int:
    """רושם תשובה על כרטיסייה וקובע מתי היא תחזור. מחזיר בעוד כמה ימים."""
    from app import tutor_fsrs
    new = tutor_fsrs.schedule(card, grade, tutor._today())
    tutor._exec(
        "UPDATE tutor_cards SET interval_days = ?, reps = ?, due = ?, stability = ?, "
        "difficulty = ?, last_review = ? WHERE id = ?",
        (new["interval_days"], new["reps"],
         (tutor._today() + timedelta(days=new["interval_days"])).isoformat(),
         new["stability"], new["difficulty"], new["last_review"], card["id"]))
    return new["interval_days"]


async def handle_card_callback(callback: dict) -> None:
    chat_id = callback["message"]["chat"]["id"]
    message_id = callback["message"]["message_id"]
    await tutor._tg("answerCallbackQuery", {"callback_query_id": callback["id"]})
    parts = callback.get("data", "").split(":")
    verb = parts[1] if len(parts) > 1 else ""
    card = tutor._one("SELECT * FROM tutor_cards WHERE id = ?",
                      (int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else -1,))
    if card is None:
        return
    if verb == "s":
        cid = card["id"]
        await tutor._tg("editMessageText", {
            "chat_id": chat_id, "message_id": message_id,
            "text": f"🃏 {_exam_name(card['exam'])}\n\n{card['front']}\n\n— — —\n{card['back']}",
            "reply_markup": {"inline_keyboard": [[
                {"text": "✅ ידעתי", "callback_data": f"tc:g:{cid}:5"},
                {"text": "🤔 בערך", "callback_data": f"tc:g:{cid}:3"},
                {"text": "❌ לא", "callback_data": f"tc:g:{cid}:0"}]]}})
    elif verb == "g":
        grade_card(card, int(parts[3]))
        await tutor._tg("editMessageReplyMarkup", {
            "chat_id": chat_id, "message_id": message_id,
            "reply_markup": {"inline_keyboard": []}})
        nxt = _due_card(card["exam"], exclude=card["id"],
                        kind="formula" if card.get("kind") == "formula" else "")
        if nxt:
            await _send_card(chat_id, nxt)
        else:
            await tutor._tg("sendMessage", {"chat_id": chat_id, "text": (
                "סיימנו את הכרטיסיות לעכשיו. 'כרטיסיות' יכין חדשות מהיחידות הבאות.")})


# ================================================================ פקודות וכלים

LESSON_RE = r"^(תלמדי אותי|למדי אותי|בואי נלמד|שיעור (על|ב-?))\s*"
AUDIO_RE = r"^(שיעור שמע|סיכום קולי|פודקאסט|תקריאי לי (סיכום|שיעור))\s*"
EXPLAIN_RE = (r"^(אני (רוצה )?(אסביר|להסביר)( לך)?|בואי אסביר( לך)?|הסבר חוזר|"
              r"תבדקי את ההסבר שלי)\s*")


async def quick(chat_id: int, t: str) -> Optional[str]:
    """פקודות בלי הסוכן. t בלי סימני פיסוק. None = לא פקודה שלנו."""
    if re.search(AUDIO_RE, t):
        return await start_audio(chat_id, *_topic_of(t, AUDIO_RE))
    if re.search(r"^(נמשיך|להמשיך|תמשיכי) (ב|את ה)?שיעור", t):
        return await resume_lesson(chat_id)
    if re.search(LESSON_RE, t):
        return await start_lesson(chat_id, *_topic_of(t, LESSON_RE))
    if re.search(EXPLAIN_RE, t):
        return await start_explain(chat_id, *_topic_of(t, EXPLAIN_RE))
    if re.search(r"^(כרטיסיות|כרטיסים|פלאשקארד)", t):
        return await start_cards(chat_id, tutor.resolve_exam(t))
    if re.search(r"^תרגול טעויות", t):
        return await practice_mistake(chat_id)
    if re.search(r"^(יומן טעויות|הטעויות שלי|מה הטעויות)", t):
        return await mistakes(chat_id)
    return None


def _quiet(result: str, sent: str) -> str:
    """לסוכן: כשההודעה כבר נשלחה לרון, לא להוסיף אחריה טקסט."""
    if result == "":
        tutor._question_sent.add(tutor._owner)
        return sent + " ההודעה כבר נשלחה לרון; אל תוסיף דבר."
    return result


async def study_teach(topic: str = "", exam: str = "") -> str:
    e = tutor.resolve_exam(exam) if exam else None
    return _quiet(await start_lesson(tutor._owner, topic, e), "השיעור התחיל.")


async def study_explain_back(topic: str = "", exam: str = "") -> str:
    e = tutor.resolve_exam(exam) if exam else None
    return _quiet(await start_explain(tutor._owner, topic, e), "ביקשתי מרון להסביר.")


async def study_audio(topic: str = "", exam: str = "") -> str:
    e = tutor.resolve_exam(exam) if exam else None
    return await start_audio(tutor._owner, topic, e)


async def study_cards(exam: str = "") -> str:
    e = tutor.resolve_exam(exam) if exam else None
    return _quiet(await start_cards(tutor._owner, e), "כרטיסייה נשלחה.")


async def study_mistakes() -> str:
    return _quiet(await mistakes(tutor._owner), "יומן הטעויות נשלח.")


READ_EXECUTORS = {
    "study_teach": study_teach,
    "study_explain_back": study_explain_back,
    "study_audio": study_audio,
    "study_cards": study_cards,
    "study_mistakes": study_mistakes,
}
READ = set(READ_EXECUTORS)

_TOPIC = {"type": "string", "description": "הנושא. ריק = היחידה שרון נמצא בה"}

TOOLS = [
    tutor._fn("study_teach", (
        "מתחיל שיעור סוקרטי על נושא מהבחינות: הסבר בצעדים קטנים עם שאלה אחרי כל "
        "צעד. 'תלמדי אותי מאקרו', 'אני לא מבין גמישות, תלמדי אותי'. השיעור נשלח "
        "לבד, והתשובות של רון בהמשך מטופלות אוטומטית."), {
        "topic": _TOPIC, "exam": tutor._EXAM}),
    tutor._fn("study_explain_back", (
        "רון מסביר נושא במילים שלו (בקול או בכתב) וניקול בודקת מול החומר. "
        "'אני רוצה להסביר לך את X', 'תבדקי אם הבנתי'."), {
        "topic": _TOPIC, "exam": tutor._EXAM}),
    tutor._fn("study_audio", (
        "מכין שיעור שמע של כמה דקות על נושא, להאזנה. 'שיעור שמע על X', "
        "'תכיני לי משהו לשמוע בנסיעה'. רץ ברקע."), {
        "topic": _TOPIC, "exam": tutor._EXAM}),
    tutor._fn("study_cards", (
        "כרטיסיות לחזרה מהירה על מושגים ונוסחאות. 'כרטיסיות', 'חזרה מהירה'."), {
        "exam": tutor._EXAM}),
    tutor._fn("study_mistakes", "יומן הטעויות של השבוע, עם אפשרות לתרגל אותן."),
]


def register() -> None:
    init_tables()
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)
