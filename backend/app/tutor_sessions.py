"""
מפגשי לימוד: מערכי שיעור קבועים ביומן.

החומר שנקלט מחולק למפגשים לפי הימים והשעות שרון קבע (ברירת מחדל: ראשון
ורביעי 18:00–20:30, עם הפסקה של רבע שעה באמצע). כל מפגש הוא מערך שיעור:
חימום של חזרות, ואז יחידה אחרי יחידה — הסבר ומיד תרגול על אותה יחידה —
הפסקה באמצע, כרטיסיות וסיכום.

הקצב ריאלי ולא נמתח עד הבחינה: מפגש מתמלא לפי הזמן שכל יחידה באמת לוקחת,
והתוכנית מראה מתי כל קורס יסתיים. אם זה אחרי הבחינה — היא אומרת זאת.

המפגשים הקרובים נכתבים ליומן גוגל (לא כל התוכנית, כדי שהיומן לא יתמלא
באירועים שעוד ישתנו). מפגש שפוספס או שהופסק באמצע לא "אובד": התוכנית
נבנית מחדש מהיחידות שנשארו, והכול זז קדימה.

"מתחילים" פותח את המפגש ומוביל שלב אחרי שלב.
"""

import asyncio
import json
import logging
import re
from datetime import date, datetime, time, timedelta
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

DAY_NAMES = {"ראשון": 6, "שני": 0, "שלישי": 1, "רביעי": 2, "חמישי": 3, "שישי": 4, "שבת": 5}
DAY_LABEL = {v: k for k, v in DAY_NAMES.items()}
DEFAULTS = {"days": "6,2", "start": "18:00", "end": "20:30", "break": "15"}
WARMUP_MIN = 10                 # חזרות בתחילת מפגש
WRAPUP_MIN = 10                 # כרטיסיות וסיכום
MCQ_MIN, OPEN_MIN = 1.5, 5.0    # דקות לשאלה
CALENDAR_AHEAD = 4              # כמה מפגשים קרובים נכתבים ליומן
MAX_SESSIONS = 400
COLOR_STUDY = "3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_plan_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exam TEXT NOT NULL, day TEXT NOT NULL, units TEXT NOT NULL, minutes INTEGER NOT NULL,
    title TEXT, state TEXT NOT NULL DEFAULT 'planned',  -- planned|active|done|partial|missed
    event_id TEXT, event_sig TEXT, step INTEGER NOT NULL DEFAULT 0, cur_unit INTEGER,
    notified INTEGER NOT NULL DEFAULT 0, started_at TEXT, finished_at TEXT,
    plan TEXT                                           -- שלבי המפגש, נקבעים בפתיחה
);
CREATE TABLE IF NOT EXISTS tutor_plan_done (unit_id INTEGER PRIMARY KEY, at TEXT NOT NULL);
"""


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)


# ================================================================ הגדרות

def _kv(key: str) -> str:
    from app import tutor_rg
    return tutor_rg.kv_get("plan_" + key) or DEFAULTS[key]


def settings() -> dict:
    days = [int(d) for d in _kv("days").split(",") if d.strip().isdigit()] or [6, 2]
    start, end = (time.fromisoformat(_kv(k)) for k in ("start", "end"))
    span = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    pause = int(_kv("break"))
    return {"days": days, "start": start, "end": end, "break": pause,
            "net": max(30, span - pause - WARMUP_MIN - WRAPUP_MIN)}


def settings_text() -> str:
    s = settings()
    days = " ו".join(DAY_LABEL[d] for d in s["days"])
    pause = f", הפסקה של {s['break']} דק' באמצע" if s["break"] else ""
    return f"ימי {days}, {s['start']:%H:%M}–{s['end']:%H:%M}{pause}"


NUMBER_WORDS = {"אחת": 1, "אחד": 1, "פעם": 1, "שתיים": 2, "שתי": 2, "שני": 2, "פעמיים": 2,
                "שלוש": 3, "שלושה": 3, "ארבע": 4, "ארבעה": 4, "חמש": 5, "חמישה": 5,
                "שש": 6, "שישה": 6, "שבע": 7}


def _duration_minutes(text: str) -> Optional[int]:
    """אורך מפגש מתוך ניסוח חופשי: 'שעה וחצי', 'שעתיים', '3 שעות', '90 דקות'."""
    text = re.sub(r"הפסקה\s*(?:של\s*)?\d+\s*(דקות|דק)?", " ", text)   # ההפסקה אינה אורך המפגש
    m = re.search(r"(\d{2,3})\s*דק", text)
    if m:
        return int(m.group(1))
    half = 30 if re.search(r"(שעה|שעתיים|שעות)\s+וחצי", text) else 0
    quarter = 15 if re.search(r"(שעה|שעתיים|שעות)\s+ורבע", text) else 0
    m = re.search(r"(\d+(?:\.\d+)?)\s*שעות", text)
    if m:
        return round(float(m.group(1)) * 60) + half + quarter
    m = re.search(r"(שלוש|ארבע|חמש)\s+שעות", text)
    if m:
        return NUMBER_WORDS[m.group(1)] * 60 + half + quarter
    if "שעתיים" in text:
        return 120 + half + quarter
    if re.search(r"(^|\s)(של |ל|ב)?שעה(\s+(?!\d)|$)", text):
        return 60 + half + quarter
    return None


def _weekly(text: str) -> Optional[int]:
    """'שלוש פעמים בשבוע', 'פעמיים בשבוע', 'פעם בשבוע', '3 מפגשים בשבוע'."""
    m = re.search(r"(\d|[א-ת]+)\s+(?:פעמים|מפגשים|שיעורים|ימים)\s+בשבוע", text)
    if m:
        word = m.group(1)
        if word.isdigit():
            return int(word)
        return NUMBER_WORDS.get(word) or NUMBER_WORDS.get(word.lstrip("ל"))   # "לשלוש"
    m = re.search(r"(פעמיים|פעם)\s+בשבוע", text)
    return NUMBER_WORDS[m.group(1)] if m else None


def set_schedule(text: str) -> str:
    """
    שינוי ימים, שעות, אורך מפגש והפסקה מתוך ניסוח חופשי. מה שלא הוזכר נשאר
    כמו שהוא. תדירות בלי ימים מפורשים לא מנוחשת: שואלים באילו ימים.
    """
    from app import tutor_rg
    current = settings()
    days = [DAY_NAMES[n] for n in DAY_NAMES
            if re.search(rf"(^|[\s,ובל]){n}($|[\s,])", text)]
    days = list(dict.fromkeys(days))
    m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(?:-|–|עד)\s*(\d{1,2})(?::(\d{2}))?", text)
    start_only = None if m else (
        re.search(r"(?:מהשעה|בשעה|משעה|לשעה)\s*(\d{1,2})(?::(\d{2}))?", text)
        or re.search(r"(?:^|\s)(?:מ|ב|ל)-?(\d{1,2}):(\d{2})", text))
    pause = re.search(r"הפסקה\s*(?:של\s*)?(\d{1,3})", text)
    no_pause = bool(re.search(r"(בלי|ללא) הפסקה", text))
    duration = None if m else _duration_minutes(text)
    weekly = _weekly(text)
    if not (days or m or start_only or pause or no_pause or duration or weekly):
        return ("מה לשנות? אפשר ימים, שעות, אורך מפגש והפסקה. למשל:\n"
                "'ימי לימוד ראשון, שלישי וחמישי 18:00-20:00 הפסקה 10'\n"
                "'מפגש של שעה וחצי'\n"
                f"כרגע: {settings_text()}.")
    start, end = current["start"], current["end"]
    if m:
        start = time(int(m.group(1)) % 24, int(m.group(2) or 0))
        end = time(int(m.group(3)) % 24, int(m.group(4) or 0))
    else:
        length = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
        if start_only:
            start = time(int(start_only.group(1)) % 24, int(start_only.group(2) or 0))
        if duration:
            length = duration
        total = start.hour * 60 + start.minute + length
        if total >= 24 * 60:
            return "המפגש הזה נגמר אחרי חצות. בחר שעת התחלה מוקדמת יותר או מפגש קצר יותר."
        end = time(total // 60, total % 60)
    if (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute) < 45:
        return "מפגש צריך להיות לפחות 45 דקות, ושעת הסיום אחרי שעת ההתחלה."
    ask = ""
    if weekly and not days:
        if weekly == len(current["days"]):
            pass
        else:
            ask = (f"\nלגבי {weekly} מפגשים בשבוע: באילו ימים? כתוב למשל 'ימי לימוד ראשון, "
                   "שלישי וחמישי'. עד אז הימים נשארים כמו שהם.")
    elif weekly and days and weekly != len(days):
        ask = f"\n(ביקשת {weekly} מפגשים בשבוע וציינת {len(days)} ימים; קבעתי לפי הימים.)"
    tutor_rg.kv_set("plan_start", f"{start:%H:%M}")
    tutor_rg.kv_set("plan_end", f"{end:%H:%M}")
    if days:
        tutor_rg.kv_set("plan_days", ",".join(str(d) for d in days))
    if no_pause:
        tutor_rg.kv_set("plan_break", "0")
    elif pause:
        tutor_rg.kv_set("plan_break", str(min(int(pause.group(1)), 60)))
    changed = (days or m or start_only or pause or no_pause or duration)
    return ("עודכן: " if changed else "לא שיניתי עדיין: ") + settings_text() + "." + ask


SCHEDULE_RE = (r"(לשנות|תשני|שני את|לעדכן|תעדכני|עדכני|להאריך|לקצר|תאריכי|תקצרי|להוסיף|"
               r"תוסיפי|הוסיפי|להוריד|תורידי|אורך|תדירות|בשבוע|במקום|רוצה ללמוד)")
# רק המפגשים הקבועים: "שיעור נהיגה ביום שלישי" הוא אירוע ביומן, לא שינוי של התוכנית
SCHEDULE_TOPIC = r"(מפגש|לימוד|ללמוד|אורך (ה)?שיעור|(ה)?שיעורים|תדירות)"
ONE_TIME = r"(^|\s)(מחר|מחרתיים|היום|הערב|השבוע|בשבוע הבא)(\s|$)|\d{1,2}[./]\d{1,2}"


def is_schedule_request(t: str) -> bool:
    """בקשה לשנות את זמני המפגשים, בניסוח חופשי — לא שאלה על חומר הלימוד."""
    if re.search(r"^(ימי|שעות|זמני) (ה)?לימוד", t):
        return True
    if not (re.search(SCHEDULE_RE, t) and re.search(SCHEDULE_TOPIC, t)):
        return False
    if re.search(ONE_TIME, t):
        return False                                  # אירוע חד-פעמי: עניין של היומן
    return bool(re.search(r"אורך|תדירות|בשבוע|שעה|שעתיים|שעות|דקות|\d{1,2}:\d{2}|הפסקה", t)
                or any(re.search(rf"(^|[\s,ובל]){n}($|[\s,])", t) for n in DAY_NAMES))


def _blocked() -> set:
    from app import tutor_rg
    today = tutor._today().isoformat()
    return {d for d in (tutor_rg.kv_get("plan_blocked") or "").split(",") if d >= today}


def _block(day: str) -> None:
    from app import tutor_rg
    tutor_rg.kv_set("plan_blocked", ",".join(sorted(_blocked() | {day})))


# ================================================================ בניית התוכנית

def _unit_cost(unit: dict, mcq: int, opened: int) -> int:
    teach = 0 if unit["kind"] == "booklet" else min(12, max(3, len(unit["content"]) / 900))
    return max(3, round(teach + mcq * MCQ_MIN + opened * OPEN_MIN))


def remaining_units(code: str, skip: set) -> list[dict]:
    """יחידות שעוד לא נלמדו, לפי סדר הקורס, עם הערכת זמן לכל אחת."""
    rows = tutor._rows(
        "SELECT u.id, u.exam, u.title, u.kind, u.content, "
        "(SELECT COUNT(*) FROM tutor_questions q WHERE q.unit_id = u.id AND q.active = 1) AS total, "
        "(SELECT COUNT(*) FROM tutor_questions q LEFT JOIN tutor_reviews r "
        " ON r.question_id = q.id WHERE q.unit_id = u.id AND q.active = 1 "
        " AND q.kind = 'mcq' AND r.question_id IS NULL) AS mcq, "
        "(SELECT COUNT(*) FROM tutor_questions q LEFT JOIN tutor_reviews r "
        " ON r.question_id = q.id WHERE q.unit_id = u.id AND q.active = 1 "
        " AND q.kind = 'open' AND r.question_id IS NULL) AS opened, "
        "EXISTS (SELECT 1 FROM tutor_plan_done d WHERE d.unit_id = u.id) AS done "
        "FROM tutor_units u WHERE u.exam = ? AND u.kind != 'past_exam' ORDER BY u.id", (code,))
    out, net = [], settings()["net"]
    for u in rows:
        if u["done"] or u["id"] in skip:
            continue
        if u["total"] and not (u["mcq"] or u["opened"]):
            continue                                  # כל השאלות כבר תורגלו
        cost = _unit_cost(u, u["mcq"], u["opened"])
        # יחידה גדולה ממפגש שלם (חוברת עם עשרות תרגילים) נפרסת על כמה מפגשים:
        # בכל מפגש עובדים עליה כמה שנכנס, והיא נשארת בתור עד שהשאלות נגמרות.
        out.append({"id": u["id"], "exam": u["exam"], "title": u["title"], "kind": u["kind"],
                    "mcq": u["mcq"], "opened": u["opened"], "minutes": min(cost, net),
                    "big": cost > net})
    return out


def _slots(first: date, include_today: bool):
    s, blocked = settings(), _blocked()
    day = first if include_today else first + timedelta(days=1)
    while True:
        if day.weekday() in s["days"] and day.isoformat() not in blocked:
            yield day
        day += timedelta(days=1)


def _title(exam_name: str, unit_ids: list, groups: dict) -> str:
    labels = list(dict.fromkeys(groups.get(u, "חומר נוסף") for u in unit_ids))
    nums = [int(m.group(1)) for m in (re.match(r"שיעור (\d+)", l) for l in labels) if m]
    if nums and len(nums) == len(labels):
        span = f"שיעור {nums[0]}" if len(nums) == 1 else f"שיעורים {nums[0]}–{nums[-1]}"
        topic = labels[0].split(" · ", 1)[-1] if len(nums) == 1 else ""
        return f"{exam_name} — {span}" + (f" · {topic}" if topic else "")
    return f"{exam_name} — {labels[0]}" + (" ועוד" if len(labels) > 1 else "")


def rebuild() -> int:
    """
    בונה מחדש את המפגשים העתידיים מהיחידות שנשארו. מפגשים שהושלמו נשארים;
    מפגש שהתאריך שלו עבר מסומן כ"פוספס" והחומר שלו חוזר לתור. מחזיר כמה
    מפגשים מתוכננים.
    """
    from app import tutor_exam, tutor_teach
    today, now = tutor._today(), tutor._now()
    s = settings()
    tutor._exec("UPDATE tutor_plan_sessions SET state = 'missed' "
                "WHERE state = 'planned' AND day < ?", (today.isoformat(),))
    for stale in tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'active' "
                             "AND day < ?", (today.isoformat(),)):
        _close(stale, complete=False)                 # מפגש שננטש באמצע
    active = tutor._one("SELECT * FROM tutor_plan_sessions WHERE state = 'active'")
    old = {r["day"]: r for r in tutor._rows(
        "SELECT * FROM tutor_plan_sessions WHERE state = 'planned'")}
    skip = set(json.loads(active["units"])) if active else set()
    ended_today = bool(tutor._one(
        "SELECT 1 AS x FROM tutor_plan_sessions WHERE day = ? AND state IN "
        "('done', 'partial', 'active')", (today.isoformat(),)))
    include_today = (not ended_today
                     and now.time() < (datetime.combine(today, s["start"])
                                       + timedelta(minutes=45)).time())
    slots = _slots(today, include_today)
    planned = []
    for exam in tutor_teach._targets():
        groups = tutor_exam.lesson_groups(exam["code"])
        bucket, used = [], 0
        for unit in remaining_units(exam["code"], skip) + [None]:
            if unit is None or (bucket and used + unit["minutes"] > s["net"]):
                if bucket:
                    planned.append({"exam": exam["code"], "units": [u["id"] for u in bucket],
                                    "minutes": used,
                                    "title": _title(exam["name"], [u["id"] for u in bucket],
                                                    groups)})
                bucket, used = [], 0
            if unit is not None:
                bucket.append(unit)
                used += unit["minutes"]
    planned = planned[:MAX_SESSIONS]
    with db.get_conn() as conn:
        conn.execute("DELETE FROM tutor_plan_sessions WHERE state = 'planned'")
        for p in planned:
            day = next(slots).isoformat()
            before = old.pop(day, None) or {}
            conn.execute(
                "INSERT INTO tutor_plan_sessions (exam, day, units, minutes, title, event_id, "
                "event_sig, notified) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (p["exam"], day, json.dumps(p["units"]), p["minutes"], p["title"],
                 before.get("event_id"), before.get("event_sig"),
                 before.get("notified") or 0))
    _orphans.extend(r["event_id"] for r in old.values() if r["event_id"])
    return len(planned)


class _Orphans:
    """
    אירועי יומן של מפגשים שכבר לא קיימים; נמחקים בסנכרון הבא. נשמרים בבסיס
    הנתונים, כי אחרי הפעלה מחדש של השרת הם היו נשכחים והאירועים היו נשארים
    ביומן לתמיד.
    """
    KEY = "plan_orphans"

    def _load(self) -> list:
        from app import tutor_rg
        return [e for e in (tutor_rg.kv_get(self.KEY) or "").split(",") if e]

    def _save(self, items: list) -> None:
        from app import tutor_rg
        tutor_rg.kv_set(self.KEY, ",".join(dict.fromkeys(items)) or None)

    def append(self, event_id: str) -> None:
        self._save(self._load() + [event_id])

    def extend(self, event_ids) -> None:
        self._save(self._load() + list(event_ids))

    def remove(self, event_id: str) -> None:
        self._save([e for e in self._load() if e != event_id])

    def clear(self) -> None:
        self._save([])

    def __iter__(self):
        return iter(self._load())


_orphans = _Orphans()


# ================================================================ יומן

def _calendar():
    from app import executors
    return executors._service()


def _event_body(session: dict) -> dict:
    s = settings()
    start = datetime.combine(date.fromisoformat(session["day"]), s["start"])
    end = datetime.combine(date.fromisoformat(session["day"]), s["end"])
    agenda = "\n".join(f"• {line}" for line in agenda_lines(session))
    return {
        "summary": "📚 לימודים: " + (session["title"] or ""),
        "description": (f"מערך המפגש (כ-{session['minutes']} דקות לימוד נטו):\n{agenda}\n\n"
                        "לפתיחה: לכתוב לניקול 'מתחילים'."),
        "start": {"dateTime": start.isoformat(timespec="seconds"), "timeZone": "Asia/Jerusalem"},
        "end": {"dateTime": end.isoformat(timespec="seconds"), "timeZone": "Asia/Jerusalem"},
        "colorId": COLOR_STUDY,
    }


async def _busy(session: dict) -> Optional[str]:
    """שם האירוע שתופס את חלון המפגש, או None כשהוא פנוי."""
    from app import executors
    s = settings()
    day = date.fromisoformat(session["day"])
    start = datetime.combine(day, s["start"], tzinfo=tutor.TZ)
    end = datetime.combine(day, s["end"], tzinfo=tutor.TZ)
    mine = {r["event_id"] for r in tutor._rows(
        "SELECT event_id FROM tutor_plan_sessions WHERE event_id IS NOT NULL")}
    for ev in await executors.fetch_events(start, end):
        if ev.get("id") in mine or ev.get("colorId") == COLOR_STUDY \
                or "לימוד" in (ev.get("summary") or ""):
            continue                                  # אירוע לימודים (שלנו או של רון)
        if (ev["end"] - ev["start"]) >= timedelta(hours=23):
            continue                                  # אירוע של יום שלם לא חוסם
        if ev["start"] < end and ev["end"] > start:
            return ev.get("summary") or "אירוע"
    return None


async def sync_calendar() -> list[str]:
    """
    כותב ליומן את המפגשים הקרובים ומעדכן את אלה שהשתנו. מפגש שהחלון שלו
    תפוס באירוע אחר נדחה למועד הבא. מחזיר הערות לרון (למשל על דחיות).
    """
    service = _calendar()
    if service is None:
        return ["היומן לא מחובר, אז המפגשים לא נכתבו אליו."]
    notes = []

    def drop_orphans():
        for event_id in list(_orphans):
            try:
                service.events().delete(calendarId="primary", eventId=event_id).execute()
            except Exception as exc:
                logger.info("מחיקת אירוע לימוד ישן נכשלה: %s", exc)
            _orphans.remove(event_id)

    await asyncio.to_thread(drop_orphans)
    for _ in range(6):                               # דחייה עלולה לחשוף התנגשות נוספת
        moved = False
        for session in tutor._rows(
                "SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                "ORDER BY day LIMIT ?", (CALENDAR_AHEAD,)):
            clash = await _busy(session)
            if clash:
                _block(session["day"])
                notes.append(f"{_day_label(session['day'])}: החלון תפוס ({clash}), "
                             "המפגש נדחה למועד הבא.")
                rebuild()
                moved = True
                break
        if not moved:
            break

    def write():
        drop_orphans()
        rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                           "ORDER BY day")
        for i, session in enumerate(rows):
            if i >= CALENDAR_AHEAD:
                if session["event_id"]:              # התרחק מהחלון הקרוב: מורידים מהיומן
                    try:
                        service.events().delete(calendarId="primary",
                                                eventId=session["event_id"]).execute()
                    except Exception:
                        pass
                    tutor._exec("UPDATE tutor_plan_sessions SET event_id = NULL, "
                                "event_sig = NULL WHERE id = ?", (session["id"],))
                continue
            body = _event_body(session)
            sig = json.dumps(body, ensure_ascii=False, sort_keys=True)
            if session["event_id"] and session["event_sig"] == sig:
                continue
            try:
                if session["event_id"]:
                    service.events().patch(calendarId="primary", eventId=session["event_id"],
                                           body=body).execute()
                    event_id = session["event_id"]
                else:
                    event_id = service.events().insert(calendarId="primary",
                                                       body=body).execute()["id"]
            except Exception as exc:
                logger.warning("כתיבת מפגש ליומן נכשלה: %s", exc)
                notes.append("לא הצלחתי לכתוב מפגש ליומן. אנסה שוב בסנכרון הבא.")
                break
            tutor._exec("UPDATE tutor_plan_sessions SET event_id = ?, event_sig = ? "
                        "WHERE id = ?", (event_id, sig, session["id"]))

    await asyncio.to_thread(write)
    return notes


async def refresh() -> list[str]:
    rebuild()
    return await sync_calendar()


# ================================================================ תצוגה

def _day_label(day: str) -> str:
    d = date.fromisoformat(day)
    return f"יום {DAY_LABEL[d.weekday()]} {d:%d/%m}"


def plan_text(notes: Optional[list] = None, exam: Optional[dict] = None) -> str:
    """exam = רק המפגשים של קורס אחד, ואז מוצגים יותר מהם."""
    from app import tutor_exam, tutor_teach
    rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state IN ('planned', 'active') "
                       "ORDER BY day, id")
    if exam:
        rows = [r for r in rows if r["exam"] == exam["code"]]
    shown = 15 if exam else 6
    lines = [f"🗓 מפגשי הלימוד{' — ' + exam['name'] if exam else ''} — {settings_text()}"]
    if not rows:
        lines.append("אין מה לתכנן כרגע: או שאין עדיין חומר, או שעברת על הכול.")
        return "\n".join(lines)
    lines.append("")
    for r in rows[:shown]:
        mark = " ▶ פעיל" if r["state"] == "active" else (" 📅" if r["event_id"] else "")
        lines.append(f"{_day_label(r['day'])} · {r['title']} "
                     f"({len(json.loads(r['units']))} יחידות, כ-{r['minutes']} דק'){mark}")
    if len(rows) > shown:
        lines.append(f"ועוד {len(rows) - shown} מפגשים."
                     + ("" if exam else " לרשימה של קורס אחד: 'תוכנית המפגשים בכלכלה'."))
    lines.append("")
    for exam in ([exam] if exam else tutor_teach._targets()):
        mine = [r for r in rows if r["exam"] == exam["code"]]
        if not mine:
            continue
        last = date.fromisoformat(mine[-1]["day"])
        day, estimated = tutor._exam_day(exam)
        line = f"{exam['name']}: {len(mine)} מפגשים, סיום משוער {last:%d/%m/%y}"
        if day:
            margin = (day - last).days
            when = f"{day:%d/%m/%y}" + (" בהערכה" if estimated else "")
            if margin >= tutor_exam.RESERVE_DAYS:
                line += f" — {margin} ימים לפני הבחינה ({when}). ✅"
            elif margin >= 0:
                line += (f" — רק {margin} ימים לפני הבחינה ({when}), כמעט בלי זמן "
                         "לסימולציות. ⚠️")
            else:
                line += (f" — {-margin} ימים אחרי הבחינה ({when}). בקצב הזה לא מספיקים; "
                         "צריך עוד יום לימוד בשבוע או מפגשים ארוכים יותר. ⚠️")
        lines.append(line)
    lines.append("")
    lines.append(f"📅 = נכתב ליומן ({CALENDAR_AHEAD} המפגשים הקרובים). לפתיחת מפגש: 'מתחילים'.")
    for note in notes or []:
        lines.append("• " + note)
    return "\n".join(lines)


# ================================================================ מערך המפגש

def steps(session: dict) -> list[dict]:
    """
    שלבי המפגש לפי הסדר: חימום, ואז לכל יחידה הסבר ומיד תרגול עליה, הפסקה
    באמצע, כרטיסיות וסיכום.
    """
    if session.get("plan"):
        return json.loads(session["plan"])            # מפגש פעיל: השלבים לא זזים באמצע
    s = settings()
    ids = json.loads(session["units"])
    by_id = {u["id"]: u for u in remaining_units(session["exam"], set())}
    out = [{"kind": "review", "label": "חימום: חזרה על מה שכבר למדת", "minutes": WARMUP_MIN}]
    half, used, paused = session["minutes"] / 2, 0, not s["break"]
    for uid in ids:
        unit = by_id.get(uid)
        if unit is None:
            continue                                  # הושלמה בינתיים מחוץ למפגש
        if not paused and used >= half:
            out.append({"kind": "break", "label": f"הפסקה של {s['break']} דקות",
                        "minutes": s["break"]})
            paused = True
        questions = unit["mcq"] + unit["opened"]
        practice = round(unit["mcq"] * MCQ_MIN + unit["opened"] * OPEN_MIN)
        if unit["big"]:                               # רק מה שנכנס במפגש אחד
            per = practice / max(questions, 1)
            questions = max(1, int(unit["minutes"] / per))
            practice = round(questions * per)
        if unit["kind"] != "booklet":
            out.append({"kind": "teach", "unit": uid, "label": "הסבר: " + unit["title"],
                        "minutes": max(3, min(12, unit["minutes"] - practice))})
        if questions:
            out.append({"kind": "practice", "unit": uid, "big": unit["big"],
                        "label": f"תרגול: {questions} שאלות על {unit['title']}",
                        "minutes": max(2, min(practice, unit["minutes"]))})
        used += unit["minutes"]
    out.append({"kind": "cards", "label": "כרטיסיות: מושגים ונוסחאות", "minutes": 5})
    out.append({"kind": "summary", "label": "סיכום המפגש", "minutes": 5})
    return out


def agenda_lines(session: dict) -> list[str]:
    return [f"{st['label']} ({st['minutes']} דק')" for st in steps(session)]


ICONS = {"review": "🔁", "teach": "🎓", "practice": "✍️", "break": "☕", "cards": "🃏",
         "summary": "🏁"}


async def _send_step(chat_id: int, session: dict) -> None:
    plan = steps(session)
    i = min(session["step"], len(plan) - 1)
    st = plan[i]
    sid = session["id"]
    text = (f"שלב {i + 1} מתוך {len(plan)} · {ICONS[st['kind']]} {st['label']}\n"
            f"(כ-{st['minutes']} דקות)")
    if st["kind"] == "break":
        buttons = [[{"text": "✅ חזרתי, ממשיכים", "callback_data": f"tp:n:{sid}:{i}"}]]
    elif st["kind"] == "summary":
        buttons = [[{"text": "🏁 סיום המפגש", "callback_data": f"tp:n:{sid}:{i}"}]]
    else:
        buttons = [[{"text": "▶️ התחל", "callback_data": f"tp:g:{sid}:{i}"},
                    {"text": "✅ סיימתי, הלאה", "callback_data": f"tp:n:{sid}:{i}"}],
                   [{"text": "⏸ מספיק להיום", "callback_data": f"tp:e:{sid}"}]]
        if st["kind"] == "teach":                     # אותו הסבר, כשיחה חיה בדפדפן
            buttons.insert(1, [{"text": "🎥 שיעור חי (שיחה עם לוח)",
                                "callback_data": f"tp:v:{sid}:{i}"}])
    db.add_message(chat_id, "assistant", "[מפגש לימוד] " + text)
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": text,
                                    "reply_markup": {"inline_keyboard": buttons}})


def active_session() -> Optional[dict]:
    return tutor._one("SELECT * FROM tutor_plan_sessions WHERE state = 'active'")


async def start_session(chat_id: int) -> str:
    """פותח את המפגש של היום (או הקרוב). "" = נשלחה הודעה."""
    session = active_session()
    if session:
        await _send_step(chat_id, session)
        return ""
    rebuild()
    session = tutor._one("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                         "ORDER BY day LIMIT 1")
    if session is None:
        return "אין מפגש מתוכנן: או שאין עדיין חומר, או שעברת על הכול. 💪"
    today = tutor._today().isoformat()
    plan = steps(session)
    if session["day"] != today and session["event_id"]:
        _orphans.append(session["event_id"])          # התחלנו מוקדם: האירוע המקורי יוסר
        session["event_id"] = None
    tutor._exec(
        "UPDATE tutor_plan_sessions SET state = 'active', step = 0, started_at = ?, day = ?, "
        "plan = ?, event_id = ? WHERE id = ?",
        (tutor._now().isoformat(), today, json.dumps(plan, ensure_ascii=False),
         session["event_id"], session["id"]))
    session = tutor._one("SELECT * FROM tutor_plan_sessions WHERE id = ?", (session["id"],))
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": (
        f"📚 מפגש: {session['title']}\n{len(plan)} שלבים, כ-{session['minutes']} דקות לימוד "
        "נטו.\nבכל שלב: 'התחל' פותח אותו, ו'סיימתי, הלאה' עובר לבא.")})
    await _send_step(chat_id, session)
    return ""


async def _run_step(chat_id: int, session: dict, st: dict) -> None:
    """מפעיל את הכלי של השלב."""
    from app import tutor_teach
    reply = ""
    tutor._exec("UPDATE tutor_plan_sessions SET cur_unit = ? WHERE id = ?",
                (st.get("unit") if st["kind"] == "practice" else None, session["id"]))
    if st["kind"] == "review":
        if tutor_teach._open_mistakes(session["exam"]):
            reply = await tutor_teach.practice_mistake(chat_id)
        else:
            q = _due_question(session["exam"])
            if q:
                await tutor.send_question(chat_id, q)
            else:
                reply = "אין חזרות שמחכות היום. אפשר לעבור הלאה."
    elif st["kind"] == "teach":
        unit = tutor._one("SELECT * FROM tutor_units WHERE id = ?", (st["unit"],))
        reply = await tutor_teach.start_lesson_unit(chat_id, unit) if unit else "היחידה לא נמצאה."
    elif st["kind"] == "practice":
        q = _unit_question(st["unit"])
        if q:
            await tutor.send_question(chat_id, q)
        else:
            reply = "אין שאלות חדשות על היחידה הזאת. אפשר לעבור הלאה."
    elif st["kind"] == "cards":
        reply = await tutor_teach.start_cards(chat_id, tutor._one(
            "SELECT * FROM tutor_exams WHERE code = ?", (session["exam"],)))
    if reply:
        await tutor._tg("sendMessage", {"chat_id": chat_id, "text": reply})


def _due_question(code: str) -> Optional[dict]:
    return tutor._one(
        "SELECT q.* FROM tutor_questions q JOIN tutor_reviews r ON r.question_id = q.id "
        "WHERE q.active = 1 AND q.exam = ? AND r.due <= ? ORDER BY r.due LIMIT 1",
        (code, tutor._today().isoformat()))


def _unit_question(unit_id: int, exclude: int = -1) -> Optional[dict]:
    return tutor._one(
        "SELECT q.* FROM tutor_questions q LEFT JOIN tutor_reviews r ON r.question_id = q.id "
        "WHERE q.active = 1 AND q.unit_id = ? AND r.question_id IS NULL AND q.id != ? "
        "ORDER BY (q.kind != 'mcq'), q.id LIMIT 1", (unit_id, exclude))


def pick_for_session(exam_code: str, exclude: Optional[int]) -> Optional[dict]:
    """
    בזמן שלב תרגול במפגש, "שאלה נוספת" נשארת בתוך היחידה של השלב. None =
    אין מפגש כזה או שהשאלות של היחידה נגמרו (ואז הבחירה הרגילה ממשיכה).
    """
    session = active_session()
    if not session or not session["cur_unit"]:
        return None
    if exam_code and exam_code != session["exam"]:
        return None
    return _unit_question(session["cur_unit"], exclude or -1)


def _close(session: dict, complete: bool) -> int:
    """סוגר מפגש: היחידות שהשלבים שלהן עברו מסומנות כנלמדו. מחזיר כמה יחידות."""
    plan = steps(session)
    reached = len(plan) if complete else session["step"]
    covered = {st["unit"] for st in plan[:reached] if st.get("unit")}
    still = {st["unit"] for st in plan[reached:] if st.get("unit")}
    still |= {st["unit"] for st in plan if st.get("big")}     # גדולה: לפי השאלות שנשארו
    now = tutor._now().isoformat()
    with db.get_conn() as conn:
        for uid in covered - still:
            conn.execute("INSERT OR IGNORE INTO tutor_plan_done (unit_id, at) VALUES (?, ?)",
                         (uid, now))
        conn.execute("UPDATE tutor_plan_sessions SET state = ?, finished_at = ?, "
                     "cur_unit = NULL WHERE id = ?",
                     ("done" if complete else "partial", now, session["id"]))
    return len(covered - still)


async def _finish(chat_id: int, session: dict, complete: bool) -> None:
    learned = _close(session, complete)
    stats = tutor._one(
        "SELECT COUNT(*) AS n, SUM(a.grade >= 3) AS ok FROM tutor_attempts a "
        "WHERE a.at >= ?", (session["started_at"],))
    minutes = round((tutor._now() - datetime.fromisoformat(session["started_at"]))
                    .total_seconds() / 60)
    notes = await refresh()
    nxt = tutor._one("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                     "ORDER BY day LIMIT 1")
    lines = ["🏁 המפגש הושלם." if complete else "⏸ עצרנו כאן. מה שלא הספקנו חוזר לתור.",
             f"למדת {minutes} דקות, {learned} יחידות."]
    if stats["n"]:
        lines.append(f"שאלות: {stats['ok'] or 0} נכונות מתוך {stats['n']}.")
    if nxt:
        lines.append(f"המפגש הבא: {_day_label(nxt['day'])} · {nxt['title']}.")
    lines += ["• " + n for n in notes]
    if complete:
        lines.append("לדרך: 'שיעור שמע' על הנושא של היום.")
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": "\n".join(lines)})


async def handle_callback(callback: dict) -> None:
    chat_id = callback["message"]["chat"]["id"]
    message_id = callback["message"]["message_id"]
    await tutor._tg("answerCallbackQuery", {"callback_query_id": callback["id"]})
    parts = callback.get("data", "").split(":")
    verb = parts[1] if len(parts) > 1 else ""
    sid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else -1
    session = tutor._one("SELECT * FROM tutor_plan_sessions WHERE id = ?", (sid,))
    if verb == "s":                                   # מההתראה: פתיחת המפגש
        reply = await start_session(chat_id)
        if reply:
            await tutor._tg("sendMessage", {"chat_id": chat_id, "text": reply})
        return
    if session is None or session["state"] != "active":
        await tutor._tg("sendMessage", {"chat_id": chat_id, "text": (
            "המפגש הזה כבר לא פעיל. 'מתחילים' פותח את הבא.")})
        return
    plan = steps(session)
    if verb == "g":
        i = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else session["step"]
        if 0 <= i < len(plan):
            await _run_step(chat_id, session, plan[i])
        return
    if verb == "v":                                   # שלב הסבר כשיעור חי
        from app import tutor_live
        i = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else session["step"]
        unit = (tutor._one("SELECT * FROM tutor_units WHERE id = ?", (plan[i].get("unit"),))
                if 0 <= i < len(plan) else None)
        reply = await tutor_live.open_room(chat_id, unit=unit) if unit else "אין יחידה לשלב הזה."
        if reply:
            await tutor._tg("sendMessage", {"chat_id": chat_id, "text": reply})
        return
    await tutor._tg("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": message_id,
                                               "reply_markup": {"inline_keyboard": []}})
    if verb == "e":
        await _finish(chat_id, session, complete=False)
        return
    if verb == "n":
        i = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else session["step"]
        if i != session["step"]:
            return                                    # לחיצה כפולה על הודעה ישנה
        if session["step"] + 1 >= len(plan):
            await _finish(chat_id, session, complete=True)
            return
        from app import tutor_teach
        tutor_teach._clear(chat_id)                   # שיעור שנשאר פתוח מהשלב הקודם
        tutor._exec("UPDATE tutor_plan_sessions SET step = step + 1, cur_unit = NULL "
                    "WHERE id = ?", (sid,))
        await _send_step(chat_id, tutor._one(
            "SELECT * FROM tutor_plan_sessions WHERE id = ?", (sid,)))


# ================================================================ מתזמן

async def tick(send_with_button) -> str:
    """
    כל עשר דקות: התראה רבע שעה לפני מפגש. פעם ביום (אחרי חמש בבוקר): בנייה
    מחדש של התוכנית וסנכרון היומן.
    """
    from app import tutor_rg
    now, today = tutor._now(), tutor._today().isoformat()
    if tutor_rg.kv_get("plan_refreshed") != today and now.hour >= 5:
        tutor_rg.kv_set("plan_refreshed", today)
        await refresh()
    s = settings()
    session = tutor._one("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                         "AND day = ? AND notified = 0", (today,))
    if not session:
        return "אין התראה"
    start = datetime.combine(tutor._today(), s["start"], tzinfo=tutor.TZ)
    if not start - timedelta(minutes=15) <= now <= start + timedelta(minutes=30):
        return "עוד לא הזמן"
    tutor._exec("UPDATE tutor_plan_sessions SET notified = 1 WHERE id = ?", (session["id"],))
    await send_with_button(
        f"📚 מפגש לימוד ב-{s['start']:%H:%M}: {session['title']}\n"
        f"כ-{session['minutes']} דקות לימוד נטו, עם הפסקה באמצע.",
        {"inline_keyboard": [[{"text": "▶️ מתחילים",
                               "callback_data": f"tp:s:{session['id']}"}]]})
    return "נשלחה התראה"


# ================================================================ פקודות וכלים

async def show_plan(chat_id: int, exam: Optional[dict] = None) -> str:
    return plan_text(await refresh(), exam)


async def skip_next(chat_id: int) -> str:
    rebuild()
    session = tutor._one("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                         "ORDER BY day LIMIT 1")
    if session is None:
        return "אין מפגש מתוכנן לדלג עליו."
    if session["event_id"]:
        _orphans.append(session["event_id"])
        tutor._exec("UPDATE tutor_plan_sessions SET event_id = NULL WHERE id = ?",
                    (session["id"],))
    _block(session["day"])
    notes = await refresh()
    nxt = tutor._one("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                     "ORDER BY day LIMIT 1")
    return (f"דילגתי על המפגש של {_day_label(session['day'])}. החומר שלו עבר למפגש הבא"
            + (f": {_day_label(nxt['day'])}." if nxt else ".")
            + "".join("\n• " + n for n in notes))


PLAN_RE = (r"תו?כנית (ה)?מפגשים|רשימת (ה)?(מפגשים|שיעורים)|מערכי (ה)?(שיעור|לימוד)|"
           r"מערך (ה)?לימוד|לוח (ה)?(לימודים|מפגשים)|מפגשי (ה)?לימוד|מתי אני לומד|"
           r"(ה)?מפגשים (שבנית|שתכננת|הקרובים|הבאים)|(ה)?שיעורים (שבנית|שתכננת)|"
           r"^סנכרני (את )?(ה)?יומן")


def is_plan_request(t: str) -> bool:
    return bool(re.search(PLAN_RE, t))


async def quick(chat_id: int, t: str) -> Optional[str]:
    if is_schedule_request(t):
        reply = set_schedule(t)
        if reply.startswith("עודכן"):
            reply += "\n\n" + plan_text(await refresh())
        return reply
    # בכל מקום במשפט ("תציגי לי את תוכנית המפגשים לקורס כלכלה"), ולפני כל פקודה אחרת
    if re.search(PLAN_RE, t):
        return await show_plan(chat_id, tutor.resolve_exam(t))
    if re.search(r"^(מתחילים|בוא[י]? נתחיל ללמוד|מפגש לימוד|להתחיל (את ה)?מפגש|"
                 r"ממשיכים( במפגש)?|המשך מפגש)$", t):
        return await start_session(chat_id)
    if re.search(r"^(דלגי על המפגש|אין לימודים היום|לא אלמד היום|בטלי את המפגש|"
                 r"לא לומד היום)", t):
        return await skip_next(chat_id)
    return None


async def study_sessions(action: str = "plan", schedule: str = "", exam: str = "") -> str:
    from app import tutor_teach
    if action == "start":
        return tutor_teach._quiet(await start_session(tutor._owner), "המפגש נפתח.")
    if action == "skip":
        return await skip_next(tutor._owner)
    if action == "set":
        reply = set_schedule(schedule)
        return reply + ("\n\n" + plan_text(await refresh()) if reply.startswith("עודכן") else "")
    return await show_plan(tutor._owner, tutor.resolve_exam(exam) if exam else None)


READ_EXECUTORS = {"study_sessions": study_sessions}
READ = set(READ_EXECUTORS)

TOOLS = [
    tutor._fn("study_sessions", (
        "מפגשי הלימוד הקבועים (מערכי שיעור ביומן): plan = רשימת המפגשים/השיעורים "
        "שתוכננו ומתי כל קורס יסתיים ('תציגי את תוכנית המפגשים', 'אילו שיעורים "
        "בנית', גם לקורס אחד); start = לפתוח את המפגש ('מתחילים'); skip = לדלג על המפגש הקרוב; "
        "set = לשנות ימים ושעות (schedule: 'ראשון ורביעי 18:00-20:30 הפסקה 15')."), {
        "action": {"type": "string", "enum": ["plan", "start", "skip", "set"]},
        "schedule": {"type": "string", "description": "רק ל-set: ימים, שעות והפסקה"},
        "exam": tutor._EXAM}),
]


def register() -> None:
    init_tables()
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)
