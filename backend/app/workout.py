"""
תוכנית אימונים: נקלטת מצילומי מסך של אפליקציית האימונים, ומלווה את האימון.

ניקול לא ממציאה תרגילים ולא משנה עומסים: היא מציגה את מה שנקלט מהצילומים,
מלווה סט אחרי סט ורושמת משקלים, כדי שבפעם הבאה יהיה ברור מאיפה ממשיכים.

קליטה: 'קליטת אימונים' פותחת חלון של רבע שעה שבו כל תמונה נקראת כצילום של
האפליקציה: מסך השבוע (איזה אימון באיזה יום) או מסך של אימון (רשימת תרגילים).
במסך של אימון אין שם, ולכן ניקול שואלת לאיזה אימון הוא שייך.
"""
import base64
import json
import logging
import re
from datetime import timedelta
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS workout_days (
    weekday INTEGER PRIMARY KEY, name TEXT NOT NULL, minutes INTEGER
);
CREATE TABLE IF NOT EXISTS workout_plans (
    name TEXT PRIMARY KEY, exercises TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workout_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, plan TEXT NOT NULL,
    exercise TEXT NOT NULL, set_no INTEGER NOT NULL, reps INTEGER, weight REAL, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workout_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
WINDOW_MIN = 15
DAYS = ["שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון"]      # לפי weekday() של פייתון
EN_DAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4,
           "saturday": 5, "sunday": 6}

INGEST_RE = r"^\s*(קליטת|לקלוט|תקלטי|קלטי)\s+(את\s+)?(ה)?(אימונים|תוכנית האימונים|אימון)"
PLAN_RE = r"^\s*(תוכנית (ה)?אימונים|האימונים שלי|אימוני השבוע)\s*$"
DAY_RE = r"^\s*(מה )?(ה)?אימון (של )?(היום|מחר)\s*$"
START_RE = r"^\s*(התחל|מתחיל|להתחיל|התחילי|תתחילי)\s+(את ה)?אימון"
STOP_RE = r"^\s*(סיים|סיימתי|עצור|עצרי|הפסק|בטל)\s+(את ה)?אימון"
HE_DAYS = {"ראשון": 6, "שני": 0, "שלישי": 1, "רביעי": 2, "חמישי": 3, "שישי": 4, "שבת": 5}
_DAY = "|".join(HE_DAYS)
SET_DAYS_RE = rf"^\s*(?:ימי\s+(?:ה)?אימו(?:ן|נים)|(?:ה)?אימונים\s+בימים)\s*:?\s*((?:(?:ו|,|\s|יום)*(?:{_DAY}))+)\s*$"
ASSIGN_RE = rf"^\s*(?:אימון\s+)?(?:ב)?יום\s+({_DAY})\s*:\s*(.{{2,60}})$"
TIME_RE = (r"^\s*(?:שעת\s+(?:ה)?אימו(?:ן|נים)|(?:ה)?אימו(?:ן|נים))\s+(?:(?:ב)?(?:יום\s+)?(" + _DAY + r")\s+)?"
           r"(?:ב-?|בין\s+|מ-?)?\s*(\d{1,2})(?::(\d{2}))?"
           r"(?:\s*(?:-|–|עד|ל-?)\s*(\d{1,2})(?::(\d{2}))?)?\s*$")
WEIGHT_RE = r"^\s*(\d+(?:\.\d+)?)\s*(ק\"ג|קג|קילו|kg)?\s*$"

READ_PROMPT = (
    "זה צילום מסך מאפליקציית אימוני כושר. קבעי איזה מסך זה והחזירי JSON בלבד.\n"
    "1. מסך של לוח זמנים (ימים, ולכל יום אימון או יום מנוחה):\n"
    '{"type": "schedule", "days": [{"weekday": "Thursday", "name": "Chest & Triceps", '
    '"minutes": 39, "rest": false}, {"weekday": "Friday", "rest": true}]}\n'
    "2. מסך של אימון אחד (רשימת תרגילים ממוספרת עם סטים וחזרות):\n"
    '{"type": "workout", "title": null, "exercises": [{"name": "Bench Press", "full": '
    '"Bench Press", "sets": 3, "reps": 12, "equipment": ["Barbell", "Bench"]}]}\n'
    "3. כל דבר אחר: {\"type\": \"other\"}\n"
    "כללים: העתיקי רק מה שרואים בצילום, בלי להוסיף ובלי לתקן. שורה שחתוכה ולא רואים את השם "
    "או את המספרים שלה: לא כוללים. '3 × 12' הוא 3 סטים של 12 חזרות. שם תרגיל שנחתך בשלוש "
    "נקודות: name הוא השם כפי שמופיע, כולל '…', ו-full הוא השם המלא רק אם הוא ברור מהתמונה "
    "של התרגיל ומהציוד, אחרת null. title הוא שם האימון רק אם הוא כתוב במסך. השמות נשארים "
    "באנגלית כפי שהם."
)


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)


# ---------------------------------------------------------------- מצב

def _get(key: str):
    row = tutor._one("SELECT value FROM workout_state WHERE key = ?", (key,))
    return json.loads(row["value"]) if row else None


def _set(key: str, value) -> None:
    if value is None:
        tutor._exec("DELETE FROM workout_state WHERE key = ?", (key,))
    else:
        tutor._exec("INSERT OR REPLACE INTO workout_state (key, value) VALUES (?, ?)",
                    (key, json.dumps(value, ensure_ascii=False)))


def _window_open() -> bool:
    until = _get("window")
    return bool(until) and until > tutor._now().isoformat()


def _open_window() -> None:
    _set("window", (tutor._now() + timedelta(minutes=WINDOW_MIN)).isoformat())


def plan(name: str) -> Optional[list]:
    row = tutor._one("SELECT exercises FROM workout_plans WHERE name = ?", (name,))
    return json.loads(row["exercises"]) if row else None


def day_plan(weekday: int) -> Optional[dict]:
    return tutor._one("SELECT * FROM workout_days WHERE weekday = ?", (weekday,))


# ---------------------------------------------------------------- שעות ויומן

def set_time(m) -> str:
    day = m.group(1)
    h1, m1 = int(m.group(2)), int(m.group(3) or 0)
    h2, m2 = (int(m.group(4)), int(m.group(5) or 0)) if m.group(4) else (h1 + 1, m1)
    if not (0 <= h1 <= 23 and 0 <= h2 <= 24 and m1 < 60 and m2 < 60) or (h2, m2) <= (h1, m1):
        return "לא הבנתי את השעות. למשל: אימונים בין 19:00 ל-20:00"
    slot = {"start": f"{h1:02d}:{m1:02d}", "end": f"{h2:02d}:{m2:02d}"}
    t = _get("time") or {}
    if day:                                           # שעה אחרת ליום אחד: "אימון שישי בין 16 ל-17"
        t.setdefault("days", {})[str(HE_DAYS[day])] = slot
        if "start" not in t:
            t.update(slot)
        _set("time", t)
        return f"האימון של יום {day} נקבע ל-{slot['start']} עד {slot['end']}."
    t.update(slot)
    _set("time", t)
    return f"האימונים נקבעו ל-{slot['start']} עד {slot['end']}."


def day_time(weekday: int) -> Optional[dict]:
    t = _get("time")
    if not t:
        return None
    return (t.get("days") or {}).get(str(weekday)) or {"start": t["start"], "end": t["end"]}


def _week_order(wd: int) -> int:
    return (wd + 1) % 7                               # מראשון


def set_days(text: str) -> str:
    """'אימונים בימים שני, רביעי ושישי': האימונים שנקלטו עוברים לימים האלה, באותו סדר."""
    new = sorted({HE_DAYS[d] for d in re.findall(_DAY, text)}, key=_week_order)
    rows = sorted(tutor._rows("SELECT * FROM workout_days"), key=lambda r: _week_order(r["weekday"]))
    if not rows:
        return "קודם צריך לקלוט את האימונים מהאפליקציה: 'קליטת אימונים'."
    if len(new) != len(rows):
        return (f"באפליקציה יש {len(rows)} אימונים בשבוע ({', '.join(r['name'] for r in rows)}), "
                f"וביקשת {len(new)} ימים. כתוב לכל יום את האימון שלו, למשל: 'יום שני: {rows[0]['name']}'.")
    tutor._exec("DELETE FROM workout_days")
    for wd, r in zip(new, rows):
        tutor._exec("INSERT INTO workout_days (weekday, name, minutes) VALUES (?, ?, ?)",
                    (wd, r["name"], r["minutes"]))
    _set("custom_days", True)
    return ("ימי האימון עודכנו:\n" + "\n".join(f"• יום {DAYS[wd]}: {r['name']}" for wd, r in zip(new, rows))
            + "\n\nלהחליף אימון של יום: 'יום שני: <שם האימון>'.")


def assign_day(day: str, name: str) -> str:
    known = [r["name"] for r in tutor._rows("SELECT name FROM workout_plans")] + \
            [r["name"] for r in tutor._rows("SELECT name FROM workout_days")]
    name = name.strip()
    if name in ("מנוחה", "יום מנוחה"):
        tutor._exec("DELETE FROM workout_days WHERE weekday = ?", (HE_DAYS[day],))
        _set("custom_days", True)
        return f"יום {day}: מנוחה."
    match = next((k for k in known if k.lower() == name.lower()), None) or \
        next((k for k in known if name.lower() in k.lower()), None)
    if match is None:
        return "לא מצאתי אימון בשם הזה. האימונים שקלטתי: " + (", ".join(dict.fromkeys(known)) or "אין עדיין") + "."
    old = tutor._one("SELECT minutes FROM workout_days WHERE name = ?", (match,))
    tutor._exec("INSERT OR REPLACE INTO workout_days (weekday, name, minutes) VALUES (?, ?, ?)",
                (HE_DAYS[day], match, old["minutes"] if old else None))
    _set("custom_days", True)
    return f"יום {day}: {match}."


def _calendar():
    from app import executors
    return executors._service()


def _write_calendar() -> str:
    """אירוע שבועי חוזר לכל יום אימון, עם תזכורת רבע שעה לפני. מחליף את הקודמים."""
    t = _get("time")
    rows = tutor._rows("SELECT * FROM workout_days ORDER BY weekday")
    if not t or not rows:
        return ""
    try:
        service = _calendar()
        for event_id in _get("events") or []:
            try:
                service.events().delete(calendarId="primary", eventId=event_id).execute()
            except Exception:
                pass                                  # כבר נמחק ביד
        _set("events", [])                            # גם אם הכתיבה תיכשל באמצע, הישנים לא יימחקו שוב
        ids = []
        for r in rows:
            day = tutor._today()
            while day.weekday() != r["weekday"]:
                day += timedelta(days=1)
            ex = plan(r["name"])
            t = day_time(r["weekday"])
            body = {"summary": "🏋️ אימון: " + r["name"],
                    "description": (exercises_text(ex) + "\n\n" if ex else "")
                    + "לליווי: לכתוב לניקול 'התחל אימון'.",
                    "start": {"dateTime": f"{day.isoformat()}T{t['start']}:00", "timeZone": "Asia/Jerusalem"},
                    "end": {"dateTime": f"{day.isoformat()}T{t['end']}:00", "timeZone": "Asia/Jerusalem"},
                    "recurrence": ["RRULE:FREQ=WEEKLY"],
                    "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 15}]}}
            ids.append(service.events().insert(calendarId="primary", body=body).execute()["id"])
            _set("events", ids)
    except Exception as exc:
        logger.warning("כתיבת האימונים ליומן נכשלה: %s", exc)
        return "לא הצלחתי לכתוב את האימונים ליומן. 'סנכרון אימונים' מנסה שוב."
    return f"{len(ids)} אימונים שבועיים נכתבו ליומן, עם תזכורת רבע שעה לפני."


async def sync_calendar() -> str:
    import asyncio
    return await asyncio.to_thread(_write_calendar)


# ---------------------------------------------------------------- קליטה מצילומים

def wants(message: dict) -> bool:
    """תמונה שהיא צילום של אפליקציית האימונים: כיתוב עם 'אימון', או חלון קליטה פתוח."""
    if not message.get("photo"):
        return False
    return "אימון" in (message.get("caption") or "") or _window_open()


def _clean_workout(data: dict) -> list:
    out = []
    for e in data.get("exercises") or []:
        if not isinstance(e, dict):
            continue
        name = str(e.get("name") or "").strip()
        try:
            sets, reps = int(e.get("sets")), int(e.get("reps"))
        except (TypeError, ValueError):
            continue
        if not name or not 1 <= sets <= 20 or not 1 <= reps <= 200:
            continue
        full = str(e.get("full") or "").strip()
        out.append({"name": name[:80], "full": full[:80] if full and full != name else "",
                    "sets": sets, "reps": reps,
                    "equipment": [str(x).strip()[:30] for x in (e.get("equipment") or [])
                                  if str(x).strip()][:4]})
    return out[:20]


def _save_schedule(data: dict) -> str:
    if _get("custom_days"):                           # הימים נקבעו ביד: צילום חדש לא דורס אותם
        return ("את ימי האימון קבעת בעצמך, ולכן הצילום לא שינה אותם. כדי לחזור לימים של "
                "האפליקציה: 'ימי אימון לפי האפליקציה', ואז שלח את הצילום שוב.")
    seen = []
    for d in data.get("days") or []:
        if not isinstance(d, dict):
            continue
        wd = EN_DAYS.get(str(d.get("weekday") or "").strip().lower())
        if wd is None or wd in [s[0] for s in seen]:
            continue
        name = str(d.get("name") or "").strip()[:60]
        if d.get("rest") or not name:
            tutor._exec("DELETE FROM workout_days WHERE weekday = ?", (wd,))
            seen.append((wd, None))
            continue
        try:
            minutes = int(d.get("minutes")) if d.get("minutes") else None
        except (TypeError, ValueError):
            minutes = None
        tutor._exec("INSERT OR REPLACE INTO workout_days (weekday, name, minutes) VALUES (?, ?, ?)",
                    (wd, name, minutes))
        seen.append((wd, name))
    if not seen:
        return "לא הצלחתי לקרוא ימים מהצילום. נסה לצלם שוב את מסך ה-Schedule."
    lines = ["📅 קלטתי את לוח האימונים:"]
    for wd, name in sorted(seen, key=lambda s: (s[0] + 1) % 7):
        lines.append(f"• יום {DAYS[wd]}: {name or 'מנוחה'}")
    missing = _missing()
    if missing:
        lines += ["", "עכשיו שלח צילום של רשימת התרגילים של: " + ", ".join(missing) + "."]
    return "\n".join(lines)


def _missing() -> list:
    names = [r["name"] for r in tutor._rows("SELECT DISTINCT name FROM workout_days ORDER BY weekday")]
    return [n for n in names if plan(n) is None]


def _store_plan(name: str, exercises: list) -> str:
    tutor._exec("INSERT OR REPLACE INTO workout_plans (name, exercises, updated_at) VALUES (?, ?, ?)",
                (name, json.dumps(exercises, ensure_ascii=False), tutor._now().isoformat()))
    text = f"💪 נשמר: {name}\n" + exercises_text(exercises)
    cut = [e["name"] for e in exercises if "…" in e["name"] or e["name"].endswith("...")]
    if cut:
        text += ("\n\nשמות שנחתכו בצילום נשמרו כפי שהופיעו. שם מלא אפשר לתקן: "
                 f"'תרגיל 1 ב{name}: <השם המלא>'.")
    missing = _missing()
    if missing:
        text += "\n\nנשאר לצלם: " + ", ".join(missing) + "."
    return text


async def ingest_photo(chat_id: int, message: dict) -> str:
    """קורא צילום אחד. "" = נשלחה הודעה עם כפתורים."""
    from app import vision
    _open_window()                                    # תמונות נוספות באותה סדרה בלי כיתוב
    raw = await vision._download_photo(message["photo"][-1]["file_id"])
    if not raw:
        return "לא הצלחתי להוריד את התמונה. נסה לשלוח שוב."
    reply = await vision.vertex_call([
        {"text": READ_PROMPT},
        {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(raw).decode("ascii")}}])
    data = tutor._parse_json(reply)
    if not isinstance(data, dict) or data.get("type") not in ("schedule", "workout"):
        return ("לא זיהיתי בצילום לוח אימונים או רשימת תרגילים. צריך צילום של מסך ה-Schedule "
                "או של מסך האימון עם רשימת התרגילים.")
    if data["type"] == "schedule":
        text = _save_schedule(data)
        note = await sync_calendar()
        return text + ("\n\n" + note if note else "")
    exercises = _clean_workout(data)
    if not exercises:
        return "לא הצלחתי לקרוא תרגילים מהצילום. נסה לצלם שוב, כשכל הרשימה נראית."
    title = str(data.get("title") or "").strip()[:60]
    names = [r["name"] for r in tutor._rows("SELECT DISTINCT name FROM workout_days ORDER BY weekday")]
    if title:
        return _store_plan(title, exercises)
    if not names:
        _set("pending", exercises)
        return ("קראתי את התרגילים, אבל במסך הזה אין שם לאימון ועוד לא קלטתי את לוח השבוע. "
                "שלח צילום של מסך ה-Schedule, או כתוב: 'שם האימון: <שם>'.\n\n" + exercises_text(exercises))
    _set("pending", exercises)
    order = _missing() + [n for n in names if n not in _missing()]
    await tutor._tg("sendMessage", {
        "chat_id": chat_id,
        "text": "קראתי את התרגילים:\n" + exercises_text(exercises) + "\n\nלאיזה אימון זה שייך?",
        "reply_markup": {"inline_keyboard": [[{"text": n, "callback_data": f"wk:p:{names.index(n)}"}]
                                             for n in order]}})
    return ""


# ---------------------------------------------------------------- תצוגה

def _show(e: dict) -> str:
    return e["name"] + (f" ({e['full']})" if e.get("full") else "")


def last_weight(exercise: str) -> Optional[float]:
    row = tutor._one("SELECT weight FROM workout_log WHERE exercise = ? AND weight IS NOT NULL "
                     "ORDER BY id DESC LIMIT 1", (exercise,))
    return row["weight"] if row else None


def _kg(w: float) -> str:
    return f"{w:g} ק\"ג"


def exercises_text(exercises: list) -> str:
    lines = []
    for i, e in enumerate(exercises):
        line = f"{i + 1}. {_show(e)}: {e['sets']} × {e['reps']}"
        if e.get("equipment"):
            line += " · " + ", ".join(e["equipment"])
        lines.append(line)
    return "\n".join(lines)


def week_text() -> str:
    rows = {r["weekday"]: r for r in tutor._rows("SELECT * FROM workout_days")}
    if not rows:
        return ("עוד לא קלטתי תוכנית אימונים. כתוב 'קליטת אימונים' ושלח צילומי מסך מהאפליקציה: "
                "מסך ה-Schedule, ואחריו מסך התרגילים של כל אימון.")
    lines = ["🏋️ תוכנית האימונים השבועית", ""]
    for wd in (6, 0, 1, 2, 3, 4, 5):                   # מראשון
        r = rows.get(wd)
        if r is None:
            lines.append(f"יום {DAYS[wd]}: מנוחה")
            continue
        ex = plan(r["name"])
        detail = f"{len(ex)} תרגילים, {sum(e['sets'] for e in ex)} סטים" if ex else "התרגילים עוד לא נקלטו"
        lines.append(f"יום {DAYS[wd]}: {r['name']}" + (f" · {r['minutes']} דק'" if r["minutes"] else "")
                     + f" · {detail}")
    t = _get("time")
    extra = "".join(f", יום {DAYS[int(wd)]} {v['start']}–{v['end']}"
                    for wd, v in ((t or {}).get("days") or {}).items())
    lines += ["", f"שעות האימון: {t['start']}–{t['end']}{extra}." if t
              else "שעת האימון לא נקבעה. למשל: אימונים בין 19:00 ל-20:00",
              "'אימון היום' מציג את התרגילים, 'התחל אימון' מלווה סט אחרי סט."]
    return "\n".join(lines)


def day_text(offset: int = 0) -> str:
    day = tutor._today() + timedelta(days=offset)
    when = "היום" if offset == 0 else "מחר"
    r = day_plan(day.weekday())
    if r is None:
        if not tutor._one("SELECT 1 AS x FROM workout_days LIMIT 1"):
            return week_text()
        return f"{when} יום מנוחה."
    ex = plan(r["name"])
    head = f"🏋️ האימון של {when}: {r['name']}" + (f" · כ-{r['minutes']} דקות" if r["minutes"] else "")
    if not ex:
        return head + "\nאת התרגילים שלו עוד לא קלטתי. שלח צילום של מסך האימון עם הכיתוב 'אימון'."
    lines = [head, ""]
    for i, e in enumerate(ex):
        line = f"{i + 1}. {_show(e)}: {e['sets']} × {e['reps']}"
        w = last_weight(e["name"])
        if w is not None:
            line += f" · בפעם הקודמת {_kg(w)}"
        lines.append(line)
    return "\n".join(lines)


# ---------------------------------------------------------------- ליווי האימון

def _run_message(run: dict) -> tuple[str, dict]:
    ex = plan(run["plan"])
    e = ex[run["i"]]
    text = (f"תרגיל {run['i'] + 1} מתוך {len(ex)}: {_show(e)}\n"
            f"סט {run['set'] + 1} מתוך {e['sets']} · {e['reps']} חזרות")
    if e.get("equipment"):
        text += "\nציוד: " + ", ".join(e["equipment"])
    w = run.get("weight")
    if w is None:
        w = last_weight(e["name"])
        if w is not None:
            text += f"\nבפעם הקודמת: {_kg(w)}"
    else:
        text += f"\nמשקל: {_kg(w)}"
    text += "\n\nאפשר לכתוב את המשקל במספר (למשל 40) לפני שלוחצים."
    key = f"{run['i']}:{run['set']}"
    return text, {"inline_keyboard": [[{"text": "✅ סט בוצע", "callback_data": f"wk:d:{key}"}],
                                      [{"text": "⏭ דלג על התרגיל", "callback_data": f"wk:s:{key}"}]]}


async def start(chat_id: int) -> str:
    r = day_plan(tutor._today().weekday())
    if r is None:
        return "היום יום מנוחה לפי התוכנית." if tutor._one("SELECT 1 AS x FROM workout_days LIMIT 1") \
            else week_text()
    if not plan(r["name"]):
        return f"את התרגילים של {r['name']} עוד לא קלטתי. שלח צילום של מסך האימון עם הכיתוב 'אימון'."
    run = {"plan": r["name"], "i": 0, "set": 0, "weight": None, "done": 0,
           "start": tutor._now().isoformat()}
    _set("run", run)
    text, markup = _run_message(run)
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": f"🏋️ {r['name']}\n\n" + text,
                                    "reply_markup": markup})
    return ""


def _finish(run: dict) -> str:
    _set("run", None)
    ex = plan(run["plan"]) or []
    total = sum(e["sets"] for e in ex)
    return (f"🏁 סיימת את {run['plan']}: {run['done']} סטים מתוך {total}. "
            "המשקלים נשמרו, ובפעם הבאה אראה לך אותם.")


async def _advance(chat_id: int, run: dict, skip: bool) -> None:
    ex = plan(run["plan"])
    e = ex[run["i"]]
    if not skip:
        tutor._exec("INSERT INTO workout_log (day, plan, exercise, set_no, reps, weight, at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (tutor._today().isoformat(), run["plan"], e["name"], run["set"] + 1, e["reps"],
                     run.get("weight"), tutor._now().isoformat()))
        run["done"] += 1
        run["set"] += 1
    if skip or run["set"] >= e["sets"]:
        run.update(i=run["i"] + 1, set=0, weight=None)
    if run["i"] >= len(ex):
        await tutor._tg("sendMessage", {"chat_id": chat_id, "text": _finish(run)})
        return
    _set("run", run)
    text, markup = _run_message(run)
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": text, "reply_markup": markup})


# ---------------------------------------------------------------- פקודות וכפתורים

async def quick(chat_id: int, text: str) -> Optional[str]:
    t = (text or "").strip()
    run = _get("run")
    if run and run["start"] < (tutor._now() - timedelta(hours=3)).isoformat():
        _set("run", None)                             # אימון שנשכח פתוח: לא ממשיך לתפוס מספרים
        run = None
    if run and re.match(WEIGHT_RE, t):
        run["weight"] = float(re.match(WEIGHT_RE, t).group(1))
        _set("run", run)
        return f"רשמתי {_kg(run['weight'])} לתרגיל הזה. לחץ 'סט בוצע' כשסיימת."
    if re.search(INGEST_RE, t):
        _open_window()
        return ("שלח עכשיו צילומי מסך מהאפליקציה, אחד אחד: קודם מסך ה-Schedule, ואחריו מסך "
                f"התרגילים של כל אימון. החלון פתוח ל-{WINDOW_MIN} דקות.")
    if re.match(r"^\s*ימי (ה)?אימון לפי האפליקציה\s*$", t):
        _set("custom_days", None)
        return "בסדר. שלח שוב את צילום מסך ה-Schedule והימים ייקבעו לפיו."
    m = re.match(SET_DAYS_RE, t)
    if m:
        reply = set_days(m.group(1))
        note = await sync_calendar() if _get("custom_days") else ""
        return reply + ("\n" + note if note else "")
    m = re.match(ASSIGN_RE, t)
    if m:
        reply = assign_day(m.group(1), m.group(2))
        note = await sync_calendar()
        return reply + (" " + note if note else "")
    m = re.match(TIME_RE, t)
    if m:
        reply = set_time(m)
        note = await sync_calendar() if _get("time") else ""
        if not note and _get("time") and not tutor._one("SELECT 1 AS x FROM workout_days LIMIT 1"):
            note = "הם ייכנסו ליומן אחרי שאקלוט את לוח האימונים ('קליטת אימונים')."
        return reply + (" " + note if note else "")
    if re.match(r"^\s*סנכרון (ה)?אימונים\s*$", t):
        return await sync_calendar() or "אין מה לסנכרן: חסרים לוח אימונים או שעת אימון."
    if re.search(PLAN_RE, t):
        return week_text()
    m = re.search(DAY_RE, t)
    if m:
        return day_text(1 if m.group(4) == "מחר" else 0)
    if re.search(STOP_RE, t):
        return _finish(run) if run else "אין אימון פתוח."
    if re.search(START_RE, t):
        return await start(chat_id)
    m = re.match(r"^\s*שם האימון\s*:\s*(.{2,60})$", t)
    if m and _get("pending"):
        exercises = _get("pending")
        _set("pending", None)
        return _store_plan(m.group(1).strip(), exercises)
    m = re.match(r"^\s*תרגיל (\d+) ב(.{2,60}?)\s*:\s*(.{2,80})$", t)
    if m:
        ex = plan(m.group(2).strip())
        n = int(m.group(1))
        if not ex or not 1 <= n <= len(ex):
            return "לא מצאתי את האימון או את התרגיל הזה. 'תוכנית אימונים' מציג את השמות."
        ex[n - 1].update(name=m.group(3).strip(), full="")
        tutor._exec("UPDATE workout_plans SET exercises = ? WHERE name = ?",
                    (json.dumps(ex, ensure_ascii=False), m.group(2).strip()))
        return f"עודכן: תרגיל {n} הוא {ex[n - 1]['name']}."
    return None


async def handle_callback(callback: dict) -> None:
    chat_id = callback["message"]["chat"]["id"]
    await tutor._tg("answerCallbackQuery", {"callback_query_id": callback["id"]})
    parts = callback.get("data", "").split(":")
    verb = parts[1] if len(parts) > 1 else ""
    clear = {"chat_id": chat_id, "message_id": callback["message"]["message_id"],
             "reply_markup": {"inline_keyboard": []}}
    if verb == "p" and len(parts) == 3 and parts[2].isdigit():
        exercises = _get("pending")
        names = [r["name"] for r in tutor._rows("SELECT DISTINCT name FROM workout_days ORDER BY weekday")]
        if not exercises or int(parts[2]) >= len(names):
            return
        _set("pending", None)
        await tutor._tg("editMessageReplyMarkup", clear)
        await tutor._tg("sendMessage", {"chat_id": chat_id,
                                        "text": _store_plan(names[int(parts[2])], exercises)})
        await sync_calendar()                         # התרגילים נכנסים לתיאור האירוע
        return
    run = _get("run")
    if verb in ("d", "s") and run and len(parts) == 4 and \
            parts[2] == str(run["i"]) and parts[3] == str(run["set"]):   # לחיצה כפולה או כפתור ישן: לא נספרת
        await tutor._tg("editMessageReplyMarkup", clear)
        await _advance(chat_id, run, skip=verb == "s")
