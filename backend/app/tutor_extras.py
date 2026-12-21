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
    try:
        c = pace_check()
        if c["late"]:
            lines += ["", "⚠️ בקצב הנוכחי לא נשאר זמן לחזרות לפני הבחינה. כתוב 'קצב למידה' להצעה."]
    except Exception:
        logger.exception("בדיקת קצב נכשלה")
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
    lines.append("להוספה: שלח לי את קובצי ה-PDF של השאלונים, או קישור אליהם באתר isa.gov.il. "
                 "סימולציה משתמשת קודם בבחינת עבר שעוד לא פתרת. 'בחינות עבר פירוט' מציג כל "
                 "בחינה וכמה שאלות נקלטו ממנה.")
    return "\n".join(lines)


def course_order_text(exam: dict) -> str:
    """
    סדר הלימוד של קורס כפי שהוא שמור אצלי: השיעורים לפי המיקום שלהם באתר הקורס,
    עם שם השיעור מהאתר וכמה יחידות יש בו. לבדיקה מול רשימת השיעורים באתר.
    """
    rows = tutor._rows(
        "SELECT u.id, u.title, i.lesson, i.position, "
        "EXISTS (SELECT 1 FROM tutor_plan_done d WHERE d.unit_id = u.id) AS done "
        "FROM tutor_units u LEFT JOIN tutor_rg_items i ON i.url = u.source "
        "WHERE u.exam = ? AND u.kind != 'past_exam' "
        "ORDER BY (i.position IS NULL), i.position, u.id", (exam["code"],))
    if not rows:
        return f"אין עדיין חומר ב{exam['name']}."
    lessons, loose = [], []
    for r in rows:
        if r["position"] is None or not r["lesson"]:
            loose.append(r)
        elif lessons and lessons[-1]["name"] == r["lesson"]:
            lessons[-1]["units"].append(r)
        else:
            lessons.append({"name": r["lesson"], "units": [r]})
    lines = [f"📚 סדר הלימוד ב{exam['name']}: {len(lessons)} שיעורים, {len(rows)} יחידות", ""]
    seen, split = set(), []
    for n, les in enumerate(lessons, 1):
        done = sum(1 for u in les["units"] if u["done"])
        mark = " ✅" if done == len(les["units"]) else (f" ({done} נלמדו)" if done else "")
        lines.append(f"{n}. {les['name'][:60]} · {len(les['units'])} יחידות{mark}")
        lines.append(f"    מתחיל ב: {les['units'][0]['title'][:50]}")
        if les["name"] in seen:
            split.append(les["name"][:40])               # אותו שיעור מופיע בשני מקומות: סדר חשוד
        seen.add(les["name"])
    if loose:
        lines += ["", f"⚠️ {len(loose)} יחידות בלי מיקום באתר (נלמדות בסוף), למשל: "
                  + ", ".join(u["title"][:30] for u in loose[:3])]
    if split:
        lines += ["", "⚠️ שיעורים שמופיעים בשני מקומות שונים בסדר: " + ", ".join(dict.fromkeys(split))]
    if not loose and not split:
        lines += ["", "לא מצאתי משהו חשוד בסדר. השווה את הרשימה לרשימת השיעורים באתר הקורס."]
    return "\n".join(lines)


FEW_QUESTIONS = 18               # בבחינת יסוד יש 20 שאלות; פחות מזה כנראה חילוץ חלקי


def past_exams_detail() -> str:
    """כל בחינה שנקלטה, כמה שאלות יש ממנה, ומה נראה חשוד: חילוץ חלקי או קורס לא נכון."""
    lines, flagged = ["📝 בחינות העבר שנקלטו:"], 0
    for exam in tutor.exams():
        units = tutor._rows(
            "SELECT u.id, u.title, u.content, (SELECT COUNT(*) FROM tutor_questions q "
            "WHERE q.unit_id = u.id AND q.origin = 'past_exam') AS n FROM tutor_units u "
            "WHERE u.exam = ? AND u.kind = 'past_exam' ORDER BY u.title", (exam["code"],))
        if not units:
            continue
        total = sum(u["n"] for u in units)
        lines += ["", f"{exam['name']}: {len(units)} בחינות, {total} שאלות"]
        for u in units:
            notes = []
            if u["n"] < FEW_QUESTIONS:
                notes.append("מעט שאלות")
            other = tutor._exam_from_header(u["content"])
            if other and other["code"] != exam["code"]:
                notes.append(f"לפי הכותרת שייך ל{other['name']}")
            flagged += bool(notes)
            title = u["title"].replace("בחינת עבר — ", "")[:40]
            lines.append(f"• #{u['id']} {title}: {u['n']} שאלות" + (" ⚠️ " + ", ".join(notes) if notes else ""))
    if len(lines) == 1:
        return "עוד לא נקלטו בחינות עבר."
    lines += ["", f"{flagged} בחינות מסומנות ב-⚠️." if flagged else "לא מצאתי משהו חשוד.",
              "'חילוץ מחדש של בחינות העבר' מתקן בחינות שאין בהן 20 שאלות.",
              "להעביר בחינה לקורס אחר: 'העבירי בחינת עבר 123 לכלכלה'. למחוק כפילות: "
              "'מחקי בחינת עבר 123'."]
    return "\n".join(lines)


def _has_attempts(unit_id: int) -> bool:
    return tutor._one("SELECT 1 AS x FROM tutor_attempts a JOIN tutor_questions q "
                      "ON q.id = a.question_id WHERE q.unit_id = ? LIMIT 1", (unit_id,)) is not None


def delete_all_past_exams() -> str:
    """מוחק את כל בחינות העבר שעוד לא נענו מהן שאלות, כדי לקלוט אותן מחדש נקי."""
    units = tutor._rows("SELECT id FROM tutor_units WHERE kind = 'past_exam'")
    kept = 0
    for u in units:
        if _has_attempts(u["id"]):
            kept += 1
            continue
        tutor._exec("DELETE FROM tutor_questions WHERE unit_id = ?", (u["id"],))
        tutor._exec("DELETE FROM tutor_units WHERE id = ?", (u["id"],))
    if not units:
        return "אין בחינות עבר למחוק."
    return (f"נמחקו {len(units) - kept} בחינות עבר והשאלות שלהן."
            + (f" {kept} נשארו, כי כבר ענית על שאלות מהן." if kept else "")
            + " אפשר לשלוח את הקבצים מחדש.")


def delete_past_exam(text: str) -> str:
    if not re.search(r"\d", text):
        if re.search(r"(^|\s)(את )?כל(\s|$)", text):
            return delete_all_past_exams()
        from app import tutor_rg
        tutor_rg.kv_set("delete_exam_asked", tutor._now().isoformat())   # התשובה הבאה היא המשך
        return ("איזו בחינה? למחיקת אחת כתוב את המספר שלה (מופיע ב'בחינות עבר פירוט'), "
                "למחיקת כולן כתוב 'כולן'.")
    m = re.search(r"(\d+)", text)
    unit = tutor._one("SELECT * FROM tutor_units WHERE id = ? AND kind = 'past_exam'",
                      (int(m.group(1)),)) if m else None
    if unit is None:
        return "לא מצאתי בחינת עבר עם המספר הזה. המספרים מופיעים ב'בחינות עבר פירוט'."
    if _has_attempts(unit["id"]):
        return "כבר ענית על שאלות מהבחינה הזאת, ולכן אני לא מוחקת אותה."
    tutor._exec("DELETE FROM tutor_questions WHERE unit_id = ?", (unit["id"],))
    tutor._exec("DELETE FROM tutor_units WHERE id = ?", (unit["id"],))
    return f"נמחקה: {unit['title']} (והשאלות שלה)."


REDO_MIN = 18                    # חילוץ חדש מחליף את הישן רק אם יצא שלם יותר, או כמעט מלא


REDO_PARALLEL = 3                # בחינות במקביל
REDO_REPORT = 5                  # הודעת התקדמות כל כמה בחינות


async def _redo_one(u: dict) -> tuple[bool, str]:
    exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (u["exam"],))
    title = u["title"].replace("בחינת עבר — ", "")[:40]
    try:
        items = await tutor.past_exam_items(exam, u["content"])
    except Exception:
        logger.exception("חילוץ מחדש נכשל")
        items = []
    good = [i for i in items if i["correct"] is not None]
    # למה חסר: שאלה שנמצאה אבל אין לה תשובה במפתח (למשל בוטלה) היא חוסר נכון;
    # שאלה שלא נמצאה בכלל היא חוסר של החילוץ
    no_key = [str(i["number"]) for i in items if i["correct"] is None]
    have = {i["number"] for i in items}
    lost = [str(n) for n in range(1, 21) if n not in have] if items else []
    why = "; ".join(x for x in (
        ("בלי תשובה במפתח: " + ", ".join(no_key)) if no_key else "",
        ("לא נמצאו: " + ", ".join(lost)) if lost else "") if x)
    why = f" ({why})" if why else ""
    # מחליפים רק כשהחדש שלם יותר; פחות שאלות מתקבל רק כשבישן היו כפילויות (יותר מ-20)
    improved = len(good) > u["n"] or (u["n"] > 20 and REDO_MIN <= len(good) <= 20)
    if not improved:
        return False, f"• {title}: נשאר {u['n']}, החילוץ החדש נתן {len(good)}{why}"
    tutor._exec("DELETE FROM tutor_questions WHERE unit_id = ? AND origin = 'past_exam'", (u["id"],))
    tutor.save_past_exam(exam, u["id"], items)
    return True, f"• {title}: {u['n']} ← {len(good)} שאלות{why}"


async def _redo_job(chat_id: int, units: list) -> None:
    """חילוץ מחדש של בחינות שנקלטו חלקית, מהטקסט שכבר שמור: כמה במקביל, עם דיווח בדרך."""
    import asyncio
    gate, results, done = asyncio.Semaphore(REDO_PARALLEL), {}, [0]

    async def run(k: int, u: dict) -> None:
        async with gate:
            results[k] = await _redo_one(u)
        done[0] += 1
        if done[0] % REDO_REPORT == 0 and done[0] < len(units):
            await tutor._tg("sendMessage", {"chat_id": chat_id,
                                            "text": f"חילוץ מחדש: {done[0]} מתוך {len(units)} בחינות…"})
    await asyncio.gather(*[run(k, u) for k, u in enumerate(units)])
    better = sum(1 for ok, _ in results.values() if ok)
    lines = [results[k][1] for k in sorted(results)]
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": (
        f"📝 חילוץ מחדש: {better} בחינות עודכנו מתוך {len(units)}.\n" + "\n".join(lines)
        + "\n\n'בחינות עבר פירוט' מציג את המצב המלא.")[:4000]})


def redo_past_exams(chat_id: int) -> str:
    units = [u for u in tutor._rows(
        "SELECT u.id, u.exam, u.title, u.content, (SELECT COUNT(*) FROM tutor_questions q "
        "WHERE q.unit_id = u.id AND q.origin = 'past_exam') AS n FROM tutor_units u "
        "WHERE u.kind = 'past_exam' ORDER BY u.id") if u["n"] != 20 and not _has_attempts(u["id"])]
    if not units:
        return "אין מה לחלץ מחדש: בכל בחינות העבר יש בדיוק 20 שאלות."
    tutor._spawn(_redo_job(chat_id, units))
    minutes = max(2, round(len(units) * 1.2 / REDO_PARALLEL) + 1)
    return (f"מחלצת מחדש {len(units)} בחינות שיש בהן יותר או פחות מ-20 שאלות. זה ייקח בערך "
            f"{minutes} דקות; אעדכן בדרך ואשלח סיכום בסוף.")


def move_past_exam(text: str) -> str:
    m = re.search(r"(\d+)", text)
    exam = tutor.resolve_exam(re.sub(r"\d+", " ", text))
    unit = tutor._one("SELECT * FROM tutor_units WHERE id = ? AND kind = 'past_exam'",
                      (int(m.group(1)),)) if m else None
    if unit is None or exam is None:
        return "לא מצאתי. הניסוח: 'העבירי בחינת עבר 123 לכלכלה' (המספר מופיע ב'בחינות עבר פירוט')."
    if unit["exam"] == exam["code"]:
        return f"הבחינה הזאת כבר ב{exam['name']}."
    if tutor._one("SELECT 1 AS x FROM tutor_units WHERE exam = ? AND content_hash = ?",
                  (exam["code"], unit["content_hash"])):
        return (f"אותה בחינה כבר קיימת ב{exam['name']}. אם זו כפילות, אפשר למחוק את זו: "
                f"'מחקי בחינת עבר {unit['id']}'.")
    tutor._exec("UPDATE tutor_units SET exam = ? WHERE id = ?", (exam["code"], unit["id"]))
    tutor._exec("UPDATE tutor_questions SET exam = ? WHERE unit_id = ?", (exam["code"], unit["id"]))
    return f"הועבר: {unit['title']} שייכת עכשיו ל{exam['name']}."


# ================================================================ התאמה לקצב הלמידה

LEVEL_ATTEMPTS = 30             # על כמה תשובות אחרונות בקורס נמדדת הרמה
MAX_EXTRA_MIN = 120             # כמה אפשר להציע להאריך יום לימוד


def learner_level(exam_code: Optional[str]) -> str:
    """slow / normal / fast לפי הדיוק בתשובות האחרונות בקורס (לפחות 8)."""
    if not exam_code:
        return "normal"
    rows = tutor._rows(
        "SELECT a.grade FROM tutor_attempts a JOIN tutor_questions q ON q.id = a.question_id "
        "WHERE q.exam = ? ORDER BY a.id DESC LIMIT ?", (exam_code, LEVEL_ATTEMPTS))
    if len(rows) < 8:
        return "normal"
    acc = sum(1 for r in rows if r["grade"] >= 3) / len(rows)
    return "slow" if acc < 0.6 else "fast" if acc >= 0.85 else "normal"


def level_hint(exam_code: Optional[str]) -> str:
    """שורה להנחיית ההסבר החי: איך ללמד את התלמיד הזה, לפי ההישגים שלו בקורס."""
    level = learner_level(exam_code)
    if level == "slow":
        return (" התאמה לתלמיד: בתרגול האחרון בקורס הזה הוא טעה הרבה. האטי: צעד אחד בכל תור, "
                "דוגמה מספרית לכל רעיון, ושאלת בדיקה קצרה לפני שממשיכים. מותר להוסיף תור או שניים.")
    if level == "fast":
        return (" התאמה לתלמיד: בתרגול האחרון בקורס הזה הוא ענה נכון כמעט על הכול. התקדמי מהר "
                "יותר: בלי לחזור על מה שברור, ועם שאלות חשיבה ומלכודות של בחינה במקום שאלות שינון.")
    return ""


def pace_check() -> dict:
    """
    האם התוכנית מספיקה עד הבחינות, וכמה צריך להוסיף אם לא. לכל קורס: כמה ימי לימוד
    הוא עוד צריך בקצב הנוכחי מול כמה ימי לימוד יש עד הבחינה פחות ימי החזרה.
    """
    from app import tutor_exam, tutor_sessions as ts, tutor_teach
    s, today = ts.settings(), tutor._today()
    worst, courses = 0.0, []
    for exam in tutor_teach._targets():
        when = tutor._exam_day(exam)[0]
        rows = tutor._rows("SELECT day FROM tutor_plan_sessions WHERE exam = ? AND kind != 'sim' "
                           "AND state = 'planned' ORDER BY day", (exam["code"],))
        if not when or not rows:
            continue
        need = len({r["day"] for r in rows})
        deadline = when - timedelta(days=tutor_exam.RESERVE_DAYS)
        have = sum(1 for k in range((deadline - today).days + 1)
                   if (today + timedelta(days=k)).weekday() in s["days"])
        last = date.fromisoformat(rows[-1]["day"])
        courses.append({"name": ts.SHORT_NAME.get(exam["name"], exam["name"]), "last": last,
                        "margin": (when - last).days, "need": need, "have": have})
        worst = max(worst, need / max(1, have))
    out = {"courses": courses, "ratio": round(worst, 2), "late": worst > 1.0,
           "factor": ts.pace()[0], "measured": ts.pace()[1]}
    if out["late"]:
        net = sum(s["nets"])
        extra = int(-(-(worst - 1) * net // 15) * 15)             # עיגול למעלה ל-15 דק'
        if 0 < extra <= MAX_EXTRA_MIN:
            end = (datetime.combine(today, s["end"]) + timedelta(minutes=extra)).time()
            out["extend"] = {"minutes": extra, "end": f"{end:%H:%M}"}
        more_days = -(-len(s["days"]) * (worst - 1) // 1)
        free = [d for d in (6, 0, 1, 2, 3) if d not in s["days"]]  # ראשון עד חמישי
        if 0 < more_days <= len(free):
            out["add_days"] = free[:int(more_days)]
    return out


WEEKDAYS = {6: "ראשון", 0: "שני", 1: "שלישי", 2: "רביעי", 3: "חמישי", 4: "שישי", 5: "שבת"}


def pace_text(check: Optional[dict] = None) -> str:
    c = check or pace_check()
    if not c["courses"]:
        return "אין עדיין תוכנית מפגשים עם תאריך בחינה, אז אין מול מה למדוד קצב."
    lines = ["⏱ קצב הלמידה מול הבחינות", ""]
    for x in c["courses"]:
        mark = "✅" if x["need"] <= x["have"] else "⚠️"
        lines.append(f"{x['name']}: סיום {x['last']:%d/%m/%y}, {x['margin']} ימים לפני הבחינה {mark}")
    lines.append("")
    if c["measured"]:
        diff = round((c["factor"] - 1) * 100)
        lines.append(f"הקצב שלך ב-{c['measured']} המפגשים האחרונים: "
                     + ("כמו ההערכה." if not diff else
                        f"{'מהיר' if diff < 0 else 'איטי'} ב-{abs(diff)}% מההערכה. התוכנית כבר מותאמת לזה."))
    else:
        lines.append("אחרי 3 מפגשים שתסיים, התוכנית תתחיל להתאים את עצמה לקצב שלך בפועל.")
    if not c["late"]:
        lines.append("בקצב הנוכחי מספיקים את כל החומר עם זמן לחזרות וסימולציות. אין צורך בשינוי.")
        return "\n".join(lines)
    lines.append("בקצב הנוכחי לא נשאר מספיק זמן לחזרות לפני הבחינה. מה יפתור את זה:")
    if c.get("extend"):
        lines.append(f"• להאריך כל יום לימוד ב-{c['extend']['minutes']} דקות (עד {c['extend']['end']})")
    if c.get("add_days"):
        lines.append("• להוסיף יום לימוד: " + ", ".join(WEEKDAYS[d] for d in c["add_days"]))
    if not c.get("extend") and not c.get("add_days"):
        lines.append("• צריך גם יום נוסף וגם ימים ארוכים יותר; כתוב לי את השעות שאתה יכול ואבנה מחדש.")
    return "\n".join(lines)


def _advice_buttons(c: dict) -> list:
    rows = []
    if c.get("extend"):
        rows.append([{"text": f"⏰ להאריך כל יום ב-{c['extend']['minutes']} דק'",
                      "callback_data": f"tp:h:{c['extend']['minutes']}"}])
    if c.get("add_days"):
        days = "".join(str(d) for d in c["add_days"])
        rows.append([{"text": "📅 להוסיף יום: " + ", ".join(WEEKDAYS[d] for d in c["add_days"]),
                      "callback_data": f"tp:j:{days}"}])
    rows.append([{"text": "להשאיר כך", "callback_data": "tp:z:0"}])
    return rows


async def pace_offer(send_with_button) -> str:
    """פעם בשבוע לכל היותר: אם התוכנית לא מספיקה עד הבחינות, מציעה תוספת בלחיצה."""
    from app import tutor_rg
    c = pace_check()
    if not c["late"]:
        return "בקצב"
    week = f"{tutor._today().isocalendar()[0]}-{tutor._today().isocalendar()[1]}"
    if tutor_rg.kv_get("pace_offered") == week:
        return "כבר הוצע השבוע"
    tutor_rg.kv_set("pace_offered", week)
    await send_with_button(pace_text(c), {"inline_keyboard": _advice_buttons(c)})
    return "הוצעה תוספת"


async def apply_advice(verb: str, value: str) -> str:
    """h = להאריך את יום הלימוד ב-value דקות; j = להוסיף את ימי השבוע שב-value."""
    from app import tutor_rg, tutor_sessions as ts
    s = ts.settings()
    if verb == "h":
        if not value.isdigit() or not 0 < int(value) <= MAX_EXTRA_MIN:
            return "הערך לא תקין."
        end = (datetime.combine(tutor._today(), s["end"]) + timedelta(minutes=int(value)))
        if end.date() != tutor._today():
            return "אי אפשר להאריך מעבר לחצות. עדיף להוסיף יום לימוד."
        tutor_rg.kv_set("plan_end", f"{end:%H:%M}")
        done = f"יום הלימוד הוארך עד {end:%H:%M}."
    else:
        add = [int(ch) for ch in value if ch.isdigit() and int(ch) in WEEKDAYS]
        if not add:
            return "הערך לא תקין."
        tutor_rg.kv_set("plan_days", ",".join(str(d) for d in sorted(set(s["days"]) | set(add))))
        done = "נוסף יום לימוד: " + ", ".join(WEEKDAYS[d] for d in add) + "."
    notes = await ts.refresh()
    return done + "\n\n" + pace_text() + "".join("\n• " + n for n in notes)


# ================================================================ פקודות

WEEKLY_RE = r"^(סיכום שבועי|סיכום השבוע|איך היה השבוע( שלי)?( בלימודים)?)$"
SHEET_RE = r"(דף|דפי) (ה)?סיכום|סיכום (של )?שיעור \d+"
LISTEN_RE = r"^(מצב האזנה|שיעורי שמע (לנסיעה|ברצף)|רצף שיעורי שמע)"
PAST_RE = r"^(בחינות עבר|מבחני עבר|שאלוני עבר)$"
PACE_RE = (r"^(קצב (ה)?למידה|מה הקצב שלי|(האם )?אני (עומד )?בקצב|(האם )?(אני )?(אספיק|מספיק) "
           r"(עד|את|לפני) ה?(בחינ|מבח)\S*|צריך (להוסיף|יותר) שעות)\??$")


async def quick(chat_id: int, t: str) -> Optional[str]:
    if re.search(WEEKLY_RE, t):
        return weekly_text()
    if re.search(SHEET_RE, t):
        return await sheet_request(t)
    if re.search(LISTEN_RE, t):
        return start_listening(chat_id, tutor.resolve_exam(t))
    if re.search(r"^סדר (ה)?(שיעורים|לימוד|קורס|יחידות)", t):
        exam = tutor.resolve_exam(t)
        if exam is None:
            return "של איזה קורס? למשל: סדר השיעורים בחשבונאות"
        return course_order_text(exam)
    if re.search(r"^(בחינות עבר|מבחני עבר|שאלוני עבר) (פירוט|מפורט)$", t):
        return past_exams_detail()
    from app import tutor_rg
    asked = tutor_rg.kv_get("delete_exam_asked")
    if asked:                                         # תשובה קצרה לשאלה 'איזו בחינה?'
        tutor_rg.kv_set("delete_exam_asked", "")
        recent = (tutor._now() - datetime.fromisoformat(asked)).total_seconds() < 300
        if recent and re.search(r"^(את )?(כולן|כולם|הכל|הכול|כל הבחינות)$", t):
            return delete_all_past_exams()
        if recent and re.search(r"^(מספר |את )?#?\d+$", t):
            return delete_past_exam(t)
    if re.search(r"^(מחקי|תמחקי|למחוק|מחק|תמחק) (את )?(כל )?(ה)?(בחינת|בחינות|מבחן|מבחני) (ה)?עבר", t):
        return delete_past_exam(t)
    if re.search(r"^(חילוץ מחדש|חלצי מחדש|לחלץ מחדש)( של| את)? ?(ה)?(בחינות|מבחני) (ה)?עבר", t):
        return redo_past_exams(chat_id)
    if re.search(r"^(העבירי|תעבירי|להעביר) (את )?(בחינת|מבחן) (ה)?עבר", t):
        return move_past_exam(t)
    if re.search(PAST_RE, t):
        return past_exams_text()
    if re.search(PACE_RE, t):
        c = pace_check()
        if c["late"]:
            await tutor._tg("sendMessage", {"chat_id": chat_id, "text": pace_text(c),
                                            "reply_markup": {"inline_keyboard": _advice_buttons(c)}})
            return ""
        return pace_text(c)
    return None
