"""
תוספות ללימוד סביב תוכנית המפגשים:

- סיכום שבועי: מה נלמד מול התכנון, דיוק לפי קורס, ומה מחכה בשבוע הבא.
- השלמת מפגש שהוחמץ: הצעה ליום השלמה חד-פעמי ביום פנוי.
- דף סיכום לכל שיעור של הקורס, כשכל היחידות שלו נלמדו.
- מצב האזנה: רצף שיעורי שמע על מה שנלמד לאחרונה.
- מצב בחינות העבר שנקלטו.
"""
import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_lesson_sheets (
    exam TEXT NOT NULL, lesson TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (exam, lesson)
);
"""

MAKEUP_DAYS = 6                 # כמה ימים קדימה מחפשים יום השלמה
NO_MAKEUP = {4, 5}              # שישי ושבת לא מוצעים
LISTEN_UNITS = 3                # שיעורי שמע ברצף אחד
SHEET_CHARS = 36000             # חומר לדף סיכום אחד


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)


# ================================================================ סיכום שבועי

def weekly_text(today: Optional[date] = None) -> str:
    from app import tutor_sessions as ts, tutor_teach
    today = today or tutor._today()
    start = today - timedelta(days=6)
    since = datetime.combine(start, datetime.min.time()).replace(tzinfo=tutor.TZ).isoformat()
    rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE day >= ? AND day <= ? "
                       "AND state IN ('done', 'partial', 'missed')",
                       (start.isoformat(), today.isoformat()))
    done = [r for r in rows if r["state"] == "done"]
    partial = [r for r in rows if r["state"] == "partial"]
    missed = [r for r in rows if r["state"] == "missed"]
    minutes = 0
    for r in done + partial:
        try:
            took = (datetime.fromisoformat(r["finished_at"]) -
                    datetime.fromisoformat(r["started_at"])).total_seconds() / 60
            minutes += max(0, min(took, 240))
        except (TypeError, ValueError):
            pass
    units = tutor._one("SELECT COUNT(*) AS n FROM tutor_plan_done WHERE at >= ?", (since,))["n"]
    lines = [f"📊 סיכום שבועי ({start:%d/%m}–{today:%d/%m})", ""]
    planned = len(rows)
    if not planned:
        lines.append("לא היו מפגשים השבוע.")
    else:
        line = f"מפגשים: {len(done)} הושלמו מתוך {planned}"
        if partial:
            line += f" · {len(partial)} נעצרו באמצע"
        if missed:
            line += f" · {len(missed)} הוחמצו"
        lines.append(line)
        lines.append(f"זמן לימוד: {minutes / 60:.1f} שעות · יחידות שנלמדו: {units}")
    lines.append("")
    any_practice = False
    for exam in tutor_teach._targets():
        s = tutor._one(
            "SELECT COUNT(*) AS n, SUM(a.grade >= 3) AS ok FROM tutor_attempts a "
            "JOIN tutor_questions q ON q.id = a.question_id WHERE q.exam = ? AND a.at >= ?",
            (exam["code"], since))
        if not s["n"]:
            continue
        any_practice = True
        line = (f"{ts.SHORT_NAME.get(exam['name'], exam['name'])}: {s['n']} שאלות · "
                f"דיוק {round(100 * (s['ok'] or 0) / s['n'])}%")
        weak = tutor._rows(
            "SELECT u.title, AVG(a.grade >= 3) AS acc, COUNT(*) AS n FROM tutor_attempts a "
            "JOIN tutor_questions q ON q.id = a.question_id JOIN tutor_units u ON u.id = q.unit_id "
            "WHERE q.exam = ? AND a.at >= ? GROUP BY u.id HAVING n >= 3 AND acc < 0.6 "
            "ORDER BY acc LIMIT 2", (exam["code"], since))
        if weak:
            from app import tutor_exam
            line += " · לחזק: " + ", ".join(tutor_exam.short_title(w["title"], 34) for w in weak)
        lines.append(line)
    if not any_practice:
        lines.append("לא נענו שאלות השבוע.")
    ahead = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' AND day > ? "
                        "AND day <= ? ORDER BY day, slot",
                        (today.isoformat(), (today + timedelta(days=7)).isoformat()))
    lines.append("")
    if ahead:
        first = ahead[0]
        lines.append(f"השבוע הבא: {len(ahead)} מפגשים, מתחילים ב{ts._day_label(first['day'])}.")
    for exam in tutor_teach._targets():
        last = tutor._one("SELECT MAX(day) AS d FROM tutor_plan_sessions WHERE exam = ? "
                          "AND state = 'planned' AND kind != 'sim'", (exam["code"],))["d"]
        when = tutor._exam_day(exam)[0]
        if last and when:
            margin = (when - date.fromisoformat(last)).days
            mark = "✅" if margin >= 10 else "⚠️"
            lines.append(f"{ts.SHORT_NAME.get(exam['name'], exam['name'])}: סיום החומר "
                         f"{date.fromisoformat(last):%d/%m/%y} {mark}")
    return "\n".join(lines).strip()


async def weekly_tick(send) -> str:
    """פעם בשבוע (מוצאי שבת): שולח את הסיכום, אם היה לימוד או מפגשים השבוע."""
    from app import tutor_rg
    week = tutor._today().isoformat()
    if tutor_rg.kv_get("weekly_sent") == week:
        return "כבר נשלח"
    if not tutor._one("SELECT 1 AS x FROM tutor_plan_sessions LIMIT 1"):
        return "אין תוכנית"
    tutor_rg.kv_set("weekly_sent", week)
    await send(weekly_text())
    return "נשלח"


# ================================================================ השלמת מפגש שהוחמץ

async def makeup_offer(send_with_button) -> str:
    """
    אחרי הבנייה היומית: אם הוחמצו מפגשים אתמול או שלשום, מציעה יום השלמה חד-פעמי
    ביום שאינו יום לימוד ושהיומן פנוי בו בשעות הלימוד.
    """
    from app import executors, tutor_sessions as ts
    today = tutor._today()
    missed = tutor._rows(
        "SELECT * FROM tutor_plan_sessions WHERE state = 'missed' AND notified != 2 "
        "AND day >= ?", ((today - timedelta(days=2)).isoformat(),))
    if not missed:
        return "אין מה להשלים"
    tutor._exec("UPDATE tutor_plan_sessions SET notified = 2 WHERE state = 'missed'")
    s, extra, blocked = ts.settings(), ts.extra_days(), ts._blocked()
    for k in range(0, MAKEUP_DAYS + 1):
        day = today + timedelta(days=k)
        if day.weekday() in s["days"] or day.weekday() in NO_MAKEUP \
                or day.isoformat() in extra or day.isoformat() in blocked:
            continue
        start = datetime.combine(day, s["start"]).replace(tzinfo=tutor.TZ)
        end = datetime.combine(day, s["end"]).replace(tzinfo=tutor.TZ)
        if start <= tutor._now():
            continue
        try:
            busy = [e for e in await executors.fetch_events(start, end)
                    if e["start"] < end and e["end"] > start]
        except Exception as exc:
            logger.warning("בדיקת היומן ליום השלמה נכשלה: %s", exc)
            busy = []
        if busy:
            continue
        count = "מפגש אחד" if len(missed) == 1 else f"{len(missed)} מפגשים"
        await send_with_button(
            f"📌 הוחמצו {count}. החומר עבר הלאה, וכל התוכנית נדחתה בהתאם.\n"
            f"אפשר להשלים ב{ts._day_label(day.isoformat())}, {s['start']:%H:%M}–{s['end']:%H:%M} "
            "(היומן פנוי).",
            {"inline_keyboard": [
                [{"text": f"✅ להוסיף יום השלמה ב-{day:%d/%m}",
                  "callback_data": f"tp:x:{day:%Y%m%d}"}],
                [{"text": "לא, להשאיר כך", "callback_data": "tp:z:0"}]]})
        return "הוצע יום השלמה"
    return "אין יום פנוי להשלמה"


async def accept_makeup(chat_id: int, stamp: str) -> str:
    from app import tutor_sessions as ts
    try:
        day = datetime.strptime(stamp, "%Y%m%d").date()
    except ValueError:
        return "התאריך לא תקין."
    if day < tutor._today():
        return "היום הזה כבר עבר."
    ts.add_extra_day(day.isoformat())
    notes = await ts.refresh()
    return (f"נוסף יום השלמה ב{ts._day_label(day.isoformat())}. התוכנית עודכנה."
            + "".join("\n• " + n for n in notes))


# ================================================================ דף סיכום לשיעור

SHEET_PROMPT = (
    "את ניקול, מורה פרטית לבחינת רישוי בנושא {exam}. רון סיים ללמוד את «{lesson}». כתבי לו "
    "דף סיכום אחד לחזרה לפני הבחינה, רק ממה שמופיע בחומר שלמטה:\n"
    "1. עיקרי הדברים: 5 עד 10 נקודות קצרות.\n"
    "2. נוסחאות וכללים: כל נוסחה בשורה משלה, עם פירוש קצר של הסימונים.\n"
    "3. טעויות נפוצות ומלכודות בשאלות: 2 עד 4.\n"
    "בלי הקדמה ובלי סיום, בלי סימני Markdown (כוכביות, סולמיות). כותרת לכל חלק בשורה נפרדת.\n\n"
    "החומר:\n{content}"
)


def _lesson_units(exam_code: str) -> dict:
    """שם שיעור -> היחידות שלו, לפי סדר הקורס."""
    from app import tutor_exam
    out: dict = {}
    for uid, label in tutor_exam.lesson_groups(exam_code).items():
        if label.startswith("שיעור "):
            out.setdefault(label, []).append(uid)
    return out


def sheets_due(exam_code: str) -> list[str]:
    """שיעורים שכל היחידות שלהם נלמדו ועוד אין להם דף סיכום."""
    learned = {r["unit_id"] for r in tutor._rows("SELECT unit_id FROM tutor_plan_done")}
    have = {r["lesson"] for r in tutor._rows(
        "SELECT lesson FROM tutor_lesson_sheets WHERE exam = ?", (exam_code,))}
    return [label for label, ids in _lesson_units(exam_code).items()
            if label not in have and ids and all(i in learned for i in ids)]


async def make_sheet(exam: dict, label: str) -> Optional[str]:
    ids = _lesson_units(exam["code"]).get(label) or []
    units = [tutor._one("SELECT * FROM tutor_units WHERE id = ?", (i,)) for i in ids]
    units = [u for u in units if u and u["kind"] != "booklet"] or [u for u in units if u]
    if not units:
        return None
    share = max(1500, SHEET_CHARS // len(units))
    content = "\n\n".join(f"[{u['title']}]\n{u['content'][:share]}" for u in units)
    raw = await tutor._llm(SHEET_PROMPT.format(
        exam=exam["name"], lesson=label, content=tutor.fix_terms(content, exam["code"])),
        max_tokens=3000)
    if not raw:
        return None
    body = tutor.fix_terms(re.sub(r"[*#`]", "", raw).strip(), exam["code"])
    tutor._exec("INSERT OR REPLACE INTO tutor_lesson_sheets (exam, lesson, body, created_at) "
                "VALUES (?, ?, ?, ?)", (exam["code"], label, body, tutor._now().isoformat()))
    return body


async def after_session(chat_id: int, session: dict) -> None:
    """אחרי מפגש שהושלם: אם נסגר בו שיעור שלם של הקורס, שולחת את דף הסיכום שלו."""
    from app import features
    try:
        exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (session["exam"],))
        for label in sheets_due(session["exam"])[:1]:
            body = await make_sheet(exam, label)
            if body:
                await features.send_long(chat_id, f"📄 דף סיכום: {exam['name']} — {label}\n\n{body}")
    except Exception:
        logger.exception("דף סיכום נכשל")


def sheets_list() -> str:
    rows = tutor._rows("SELECT s.exam, s.lesson, e.name FROM tutor_lesson_sheets s "
                       "JOIN tutor_exams e ON e.code = s.exam ORDER BY e.position, s.created_at")
    if not rows:
        return ("עוד אין דפי סיכום. דף נוצר אוטומטית כשמסיימים שיעור שלם של הקורס; "
                "אפשר גם לבקש: 'דף סיכום שיעור 2 בכלכלה'.")
    lines = ["📄 דפי סיכום:"]
    for r in rows:
        lines.append(f"• {r['name']} — {r['lesson']}")
    lines.append("לפתיחה: 'דף סיכום שיעור 2 בכלכלה'.")
    return "\n".join(lines)


async def sheet_request(t: str) -> str:
    from app import tutor_teach
    m = re.search(r"שיעור\s+(\d+)", t)
    exam = tutor.resolve_exam(t)
    if exam is None:
        targets = tutor_teach._targets()
        exam = targets[0] if targets else None
    if not m or exam is None:
        return sheets_list()
    label = next((l for l in _lesson_units(exam["code"])
                  if re.match(rf"שיעור {int(m.group(1))}( |$)", l)), None)
    if label is None:
        return f"לא מצאתי שיעור {m.group(1)} ב{exam['name']}."
    row = tutor._one("SELECT body FROM tutor_lesson_sheets WHERE exam = ? AND lesson = ?",
                     (exam["code"], label))
    body = row["body"] if row else await make_sheet(exam, label)
    if not body:
        return "המודל עמוס כרגע, דף הסיכום לא הוכן. נסה שוב בעוד כמה דקות."
    return f"📄 דף סיכום: {exam['name']} — {label}\n\n{body}"


# ================================================================ מצב האזנה

async def _listen_job(chat_id: int, units: list) -> None:
    from app import tutor_teach
    for u in units:
        await tutor_teach._audio_job(chat_id, u["title"], u["content"][:14000], u["exam"])


def start_listening(chat_id: int, exam: Optional[dict] = None) -> str:
    """רצף שיעורי שמע על היחידות האחרונות שנלמדו, מהישנה לחדשה."""
    where, args = ("AND u.exam = ?", (exam["code"],)) if exam else ("", ())
    units = tutor._rows(
        "SELECT u.* FROM tutor_plan_done d JOIN tutor_units u ON u.id = d.unit_id "
        f"WHERE u.kind != 'booklet' {where} ORDER BY d.at DESC, u.id DESC LIMIT ?",
        (*args, LISTEN_UNITS))
    if not units:
        return "עוד לא נלמדו יחידות במפגשים, אז אין על מה להכין שיעורי שמע."
    units = list(reversed(units))
    tutor._spawn(_listen_job(chat_id, units))
    names = "\n".join(f"• {u['title']}" for u in units)
    return (f"🎧 מצב האזנה: מכינה {len(units)} שיעורי שמע על מה שלמדת לאחרונה. "
            f"הם יגיעו אחד אחרי השני בדקות הקרובות, ואפשר להאזין ברצף:\n{names}")


# ================================================================ בחינות עבר

def past_exams_text() -> str:
    from app import tutor_teach
    lines = ["📝 בחינות עבר של הרשות:"]
    for exam in tutor_teach._targets():
        units = tutor._rows("SELECT id FROM tutor_units WHERE exam = ? AND kind = 'past_exam'",
                            (exam["code"],))
        used = {r["source"] for r in tutor._rows(
            "SELECT source FROM tutor_sims WHERE exam = ?", (exam["code"],))}
        fresh = sum(1 for u in units if f"past_exam:{u['id']}" not in used)
        lines.append(f"• {exam['name']}: {len(units)} נקלטו"
                     + (f", {fresh} עוד לא שימשו לסימולציה" if units else ""))
    lines.append("")
    lines.append("להוספה: שלח לי קישור לקובץ PDF של שאלון מאתר isa.gov.il, או את הקובץ עצמו עם "
                 "הכיתוב 'בחינת עבר בכלכלה'. סימולציה משתמשת קודם בבחינת עבר שעוד לא פתרת.")
    return "\n".join(lines)


# ================================================================ פקודות

WEEKLY_RE = r"^(סיכום שבועי|סיכום השבוע|איך היה השבוע( שלי)?( בלימודים)?)$"
SHEET_RE = r"(דף|דפי) (ה)?סיכום|סיכום (של )?שיעור \d+"
LISTEN_RE = r"^(מצב האזנה|שיעורי שמע (לנסיעה|ברצף)|רצף שיעורי שמע)"
PAST_RE = r"^(בחינות עבר|מבחני עבר|שאלוני עבר)$"


async def quick(chat_id: int, t: str) -> Optional[str]:
    if re.search(WEEKLY_RE, t):
        return weekly_text()
    if re.search(SHEET_RE, t):
        return await sheet_request(t)
    if re.search(LISTEN_RE, t):
        return start_listening(chat_id, tutor.resolve_exam(t))
    if re.search(PAST_RE, t):
        return past_exams_text()
    return None
