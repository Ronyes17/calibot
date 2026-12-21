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
DEFAULTS = {"days": "6,2", "start": "18:00", "end": "20:30", "break": "15", "split": "1"}
MAX_SPLIT = 3                   # כמה קורסים לכל היותר ביום לימוד אחד
MIN_BLOCK = 60                  # חלק של קורס ביום לימוד: לפחות שעה
MIN_WEIGHTED = 40               # כשהזמנים נאמרו במפורש: לפחות 40 דקות לקורס
WARMUP_MIN = 10                 # חזרות בתחילת מפגש
WRAPUP_MIN = 7                  # כרטיסיות (4) וסיכום (3)
LESSON_BREAK = 0.75             # מפגש מלא לפחות כך לא פותח שיעור חדש של הקורס
WEAK_EVERY = 8                  # אחרי כל כך הרבה מפגשי לימוד בקורס: מפגש חזרה על נקודות חולשה
SIMS_PER_COURSE = 4             # סימולציות אחרי סיום החומר של קורס, עד יום הבחינה
SLACK = 0                       # בלי חריגה: מפגש לא ארוך מהחלק שלו ביום
MCQ_MIN, OPEN_MIN = 1.0, 5.0    # דקות לשאלה
PRACTICE_CAP = 8                # תרגול אמריקאי ליחידת הסבר במפגש; שאר השאלות חוזרות בתרגול המרווח
WARMUP_SPLIT = 5                # חימום קצר כשיש כמה קורסים ביום (שלושה חימומים ביום)
# זמן הסבר של יחידה, לפי מדידה של שיעורים חיים אמיתיים: גם יחידה קצרה לוקחת
# כמה תורות (פתיחה, שאלות, המתנה לתשובה), ומעבר לזה הזמן גדל עם אורך התמלול.
TEACH_MIN, TEACH_MAX = 4, 25
# הסבר של ניקול: כ-3/4 מאורך הסרטון (מדברים ~750 תווי תמלול לדקה, וההסבר מתמצת)
TEACH_CHARS = 1000              # תווים של תמלול לכל דקת הסבר
PACE_MIN, PACE_MAX = 0.6, 1.5   # תיקון לפי הקצב בפועל, בגבולות האלה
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
    # slot = החלק ביום הלימוד (0 = הראשון), כשיום מחולק בין כמה קורסים
    tutor.add_columns("tutor_plan_sessions", {"slot": "INTEGER NOT NULL DEFAULT 0"})
    # kind: learn = חומר חדש | weak = חזרה על נקודות חולשה | sim = סימולציה
    tutor.add_columns("tutor_plan_sessions", {"kind": "TEXT NOT NULL DEFAULT 'learn'"})


# ================================================================ הגדרות

def _kv(key: str) -> str:
    from app import tutor_rg
    return tutor_rg.kv_get("plan_" + key) or DEFAULTS[key]


def settings() -> dict:
    days = [int(d) for d in _kv("days").split(",") if d.strip().isdigit()] or [6, 2]
    start, end = (time.fromisoformat(_kv(k)) for k in ("start", "end"))
    span = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    pause = int(_kv("break"))
    split = max(1, min(MAX_SPLIT, int(_kv("split")) if _kv("split").isdigit() else 1))
    while split > 1 and (span - pause * (split - 1)) // split < MIN_BLOCK:
        split -= 1                                    # היום קצר מדי לכל כך הרבה קורסים
    # יום מחולק: ההפסקה היא בין קורס לקורס, ולא באמצע מפגש
    gap = pause if split > 1 else 0
    usable = span - gap * (split - 1)
    # חלוקת היום בין הקורסים: לפי משקלים שנאמרו ("שעתיים כלכלה ושעה חשבונאות",
    # "6 שעות שבועיות כלכלה ו-5 חשבונאות"), ובלעדיהם שווה בשווה
    weights = _weights(split)
    if weights:
        total = sum(weights)
        blocks = [int(usable * w / total) for w in weights]
        blocks[0] += usable - sum(blocks)             # השארית לחלק הראשון, שהיום יתמלא
        if min(blocks) < MIN_WEIGHTED or len(set(weights)) == 1:   # קצר מדי לקורס, או משקלים שווים
            blocks = [usable // split] * split
    else:
        blocks = [usable // split] * split
    inner = pause if split == 1 else 0
    return {"days": days, "start": start, "end": end, "break": pause, "split": split,
            "block": blocks[0], "blocks": blocks, "gap": gap, "inner": inner,
            "weighted": bool(weights) and len(set(blocks)) > 1,
            "net": max(30, min(blocks) - inner - _warmup(split) - WRAPUP_MIN),
            "nets": [max(30, b - inner - _warmup(split) - WRAPUP_MIN) for b in blocks]}


def _weights(split: int) -> list[int]:
    """המשקלים של חלקי היום, לפי סדר הקורסים. ריק = חלוקה שווה."""
    from app import tutor_rg
    raw = tutor_rg.kv_get("plan_weights") or ""
    weights = [int(w) for w in raw.split(",") if w.strip().isdigit() and int(w) > 0]
    return weights if len(weights) == split and split > 1 else []


def slot_window(day: date, slot: int) -> tuple[datetime, datetime]:
    """מתי החלק הזה של יום הלימוד מתחיל ונגמר."""
    s = settings()
    slot = max(0, min(slot or 0, s["split"] - 1))
    before = sum(s["blocks"][:slot]) + slot * s["gap"]
    start = datetime.combine(day, s["start"]) + timedelta(minutes=before)
    end = start + timedelta(minutes=s["blocks"][slot])
    if slot == s["split"] - 1 and s.get("end"):        # החלק האחרון נגמר בסוף היום (בלי שארית עיגול)
        end = max(end, datetime.combine(day, s["end"]))
    return start, end


def settings_text() -> str:
    s = settings()
    days = " ו".join(DAY_LABEL[d] for d in s["days"])
    if s["split"] > 1:
        pause = f" והפסקה של {s['break']} דק' ביניהם" if s["break"] else ""
        if s["weighted"]:
            from app import tutor_teach
            names = [e["name"] for e in tutor_teach._targets()]
            parts = ", ".join(f"{names[i] if i < len(names) else f'קורס {i + 1}'} {b} דק'"
                              for i, b in enumerate(s["blocks"]))
            return f"ימי {days}, {s['start']:%H:%M}–{s['end']:%H:%M}, בכל יום: {parts}{pause}"
        return (f"ימי {days}, {s['start']:%H:%M}–{s['end']:%H:%M}, {s['split']} קורסים "
                f"בכל יום (כ-{s['block']} דק' לכל אחד){pause}")
    pause = f", הפסקה של {s['break']} דק' באמצע" if s["break"] else ""
    return f"ימי {days}, {s['start']:%H:%M}–{s['end']:%H:%M}{pause}"


def _split_request(text: str) -> Optional[int]:
    """כמה קורסים ביום לימוד: 'שעתיים כלכלה ושעתיים חשבונאות', 'שני קורסים בכל יום'."""
    if re.search(r"קורס אחד (בכל|ב|ל)|רק קורס אחד|בלי לחלק|קורס אחרי קורס", text):
        return 1
    m = re.search(r"(\d|שני|שתי|שלושה|שלוש)\s+קורסים\s+(בכל|ב|ל|במקביל)", text)
    if m:
        word = m.group(1)
        return int(word) if word.isdigit() else NUMBER_WORDS[word]
    names = [e for e in tutor.exams() if any(
        w and re.search(rf"(^|[\s,ו])(ב|ל)?{re.escape(w)}", text)
        for w in (x.lstrip("ו") for x in re.split(r"[\s,']+", e["name"])) if len(w) >= 4)]
    if len(names) >= 2 and re.search(r"שעה|שעתיים|שעות|דקות|חצי", text):
        return len(names)
    return None


def _course_times(text: str) -> list[tuple[str, int]]:
    """
    זמן לכל קורס מתוך הניסוח: 'שעתיים כלכלה ושעה וחצי חשבונאות', '6 שעות כלכלה,
    5 חשבונאות ו-5 מימון'. מספר בלי יחידה יורש את היחידה האחרונה שנאמרה.
    מחזיר [(קוד קורס, דקות)] לפי סדר הקורסים. ריק = לא נאמרו זמנים לקורסים.
    """
    from app import tutor_teach
    exams = tutor_teach._targets()
    order = {e["code"]: i for i, e in enumerate(exams)}
    found = {}
    for e in exams:
        words = [w.lstrip("ו") for w in re.split(r"[\s,']+", e["name"]) if len(w.lstrip("ו")) >= 4]
        for w in words:
            m = re.search(rf"(^|[\s,ו])(ב|ל)?{re.escape(w)}", text)
            if m and e["code"] not in found:
                found[e["code"]] = m.start()
    if len(found) < 2:
        return []
    # לכל קורס: הקטע של הטקסט שלפני שמו (עד שם הקורס הקודם)
    cuts = sorted(found.items(), key=lambda kv: kv[1])
    times, unit = {}, None
    for i, (code, at) in enumerate(cuts):
        chunk = text[(cuts[i - 1][1] if i else 0):at]
        chunk = re.sub(r"(ו|,)?\s*(ה)?(שבועיות|בשבוע|שבועי|ביום|בכל יום)", " ", chunk)
        # ביטוי הזמן האחרון לפני שם הקורס הוא שלו ("4 שעות מ-16:00, שעתיים כלכלה" → שעתיים)
        hits = list(re.finditer(
            r"\d{2,3}\s*דק\w*|\d+(?:\.\d+)?\s*שעות(?:\s+וחצי|\s+ורבע)?|שעתיים(?:\s+וחצי|\s+ורבע)?|"
            r"(?:שלוש|ארבע|חמש)\s+שעות|(?<![\w-])[ובל]?שעה(?:\s+וחצי|\s+ורבע)?(?![\w:])|\d+(?:\.\d+)?(?![\d:.])", chunk))
        minutes = None
        if hits:
            last = re.sub(r"^[ובל](?=שע)", "", hits[-1].group(0))
            minutes = _duration_minutes(last)
            if minutes:
                unit = "דק" if re.search(r"\d{2,3}\s*דק", last) else "שעה"
            elif unit and re.fullmatch(r"\d+(?:\.\d+)?", last):   # "5 חשבונאות": כמו היחידה הקודמת
                minutes = round(float(last) * (60 if unit == "שעה" else 1))
        if minutes:
            times[code] = minutes
    if len(times) < 2:
        return []
    return sorted(times.items(), key=lambda kv: order[kv[0]])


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
    day_text = re.sub(r"שני\s+(ה)?קורסים", " ", text)   # "שני קורסים" אינו יום שני
    days = [DAY_NAMES[n] for n in DAY_NAMES
            if re.search(rf"(^|[\s,ובל]){n}($|[\s,])", day_text)]
    # טווח ימים: "ראשון עד חמישי" = כל הימים שביניהם
    week = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"]
    span = re.search(rf"({'|'.join(week)})\s*(?:עד|-|–)\s*(?:יום\s+)?({'|'.join(week)})", day_text)
    if span and week.index(span.group(1)) < week.index(span.group(2)):
        days += [DAY_NAMES[n] for n in week[week.index(span.group(1)):week.index(span.group(2)) + 1]]
    order = [DAY_NAMES[n] for n in week]
    days = sorted(dict.fromkeys(days), key=order.index)
    m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(?:-|–|עד)\s*(\d{1,2})(?::(\d{2}))?", text)
    start_only = None if m else (
        re.search(r"(?:מהשעה|בשעה|משעה|לשעה)\s*(\d{1,2})(?::(\d{2}))?", text)
        or re.search(r"(?:^|\s)(?:מ|ב|ל)-?(\d{1,2}):(\d{2})", text))
    pause = re.search(r"הפסקה\s*(?:של\s*)?(\d{1,3})", text)
    no_pause = bool(re.search(r"(בלי|ללא) הפסקה", text))
    duration = None if m else _duration_minutes(text)
    weekly = _weekly(text)
    split = _split_request(text)
    times = _course_times(text)
    equal = bool(re.search(r"חלוקה שווה|שווה בשווה|אותו זמן לכל קורס|באופן שווה", text))
    if times:
        split = len(times)
        duration = None
    if split and split > 1 and not m:
        # "שעתיים כלכלה ושעתיים חשבונאות": האורך שנאמר הוא של כל קורס. אורך היום
        # כולו נלקח רק כשהוא נאמר במפורש ("כל יום לימוד 4 שעות").
        whole = re.search(r"(יום (ה)?לימוד|יום (ה)?לימודים|מפגש|סך הכול|סהכ)[^,.]{0,25}?"
                          r"((\d+(?:\.\d+)?)\s*שעות|שעתיים|שלוש שעות|ארבע שעות|חמש שעות)", text)
        if whole:
            duration = _duration_minutes(whole.group(4))
        elif duration and not times:
            duration = duration * split + current["break"] * (split - 1)
    if times and not m and not re.search(r"(יום (ה)?לימוד|יום (ה)?לימודים|מפגש)[^,.]{0,25}?שע", text) \
            and not re.search(r"שבועי|בשבוע", text):
        # "שעתיים כלכלה ושעה חשבונאות" בלי שעות ליום: אורך היום הוא הסכום
        duration = sum(t for _, t in times) + current["break"] * (len(times) - 1)
    if not (days or m or start_only or pause or no_pause or duration or weekly or split or equal):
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
    if split and ((end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)) \
            // split < MIN_BLOCK and split > 1:
        return (f"היום קצר מדי ל-{split} קורסים: כל קורס צריך לפחות שעה. האריכו את "
                "המפגש או בחרו פחות קורסים ביום.")
    if split:
        tutor_rg.kv_set("plan_split", str(min(split, MAX_SPLIT)))
    if times:                                         # משקלים לפי הזמנים שנאמרו, בסדר הקורסים
        tutor_rg.kv_set("plan_weights", ",".join(str(t) for _, t in times))
    elif equal or (split and split != current["split"]):
        tutor_rg.kv_set("plan_weights", None)        # חלוקה שווה
    tutor_rg.kv_set("plan_start", f"{start:%H:%M}")
    tutor_rg.kv_set("plan_end", f"{end:%H:%M}")
    if days:
        tutor_rg.kv_set("plan_days", ",".join(str(d) for d in days))
    if no_pause:
        tutor_rg.kv_set("plan_break", "0")
    elif pause:
        tutor_rg.kv_set("plan_break", str(min(int(pause.group(1)), 60)))
    changed = (days or m or start_only or pause or no_pause or duration or split or equal)
    return ("עודכן: " if changed else "לא שיניתי עדיין: ") + settings_text() + "." + ask


SCHEDULE_RE = (r"(לשנות|תשני|שני את|לעדכן|תעדכני|עדכני|להאריך|לקצר|תאריכי|תקצרי|להוסיף|"
               r"תוסיפי|הוסיפי|להוריד|תורידי|אורך|תדירות|בשבוע|במקום|רוצה ללמוד)")
# רק המפגשים הקבועים: "שיעור נהיגה ביום שלישי" הוא אירוע ביומן, לא שינוי של התוכנית
SCHEDULE_TOPIC = r"(מפגש|לימוד|ללמוד|נלמד|אורך (ה)?שיעור|(ה)?שיעורים|תדירות|קורסים)"
ONE_TIME = r"(^|\s)(מחר|מחרתיים|היום|הערב|השבוע|בשבוע הבא)(\s|$)|\d{1,2}[./]\d{1,2}"


def is_schedule_request(t: str) -> bool:
    """בקשה לשנות את זמני המפגשים, בניסוח חופשי — לא שאלה על חומר הלימוד."""
    if re.search(r"^(ימי|שעות|זמני) (ה)?לימוד", t):
        return True
    if re.search(r"(כל|בכל) יום (ה)?לימוד(ים)?\s", t) and _split_request(t):
        return True                                   # "כל יום לימוד: שעתיים כלכלה ושעתיים חשבונאות"
    if re.search(r"חלוקה שווה|שווה בשווה|אותו זמן לכל קורס", t) and re.search(r"קורס|לימוד", t):
        return True
    if len(_course_times(t)) >= 2 and re.search(r"שבועי|בשבוע|ביום|בכל יום|לימוד|מפגש|חלוק|שעות", t):
        return True                                   # "6 שעות שבועיות כלכלה, 5 חשבונאות ו-5 מימון"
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

def _warmup(split: int) -> int:
    return WARMUP_MIN if split <= 1 else WARMUP_SPLIT


def pace() -> tuple[float, int]:
    """
    כמה זמן מפגש לוקח בפועל לעומת התכנון: היחס החציוני במפגשים האחרונים שהושלמו
    (לפחות 3, וזמנים סבירים). (1.0, 0) עד שיש מספיק מפגשים.
    """
    rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'done' AND kind = 'learn' "
                       "AND started_at IS NOT NULL AND finished_at IS NOT NULL "
                       "ORDER BY finished_at DESC LIMIT 8")
    s = settings()
    ratios = []
    for r in rows:
        try:
            took = (datetime.fromisoformat(r["finished_at"]) -
                    datetime.fromisoformat(r["started_at"])).total_seconds() / 60
        except ValueError:
            continue
        planned = r["minutes"] + _warmup(s["split"]) + WRAPUP_MIN
        if 10 <= took <= planned * 3:                 # מפגש שנזנח לשעות או נסגר מיד לא נספר
            ratios.append(took / planned)
    if len(ratios) < 3:
        return 1.0, 0
    ratios.sort()
    mid = ratios[len(ratios) // 2]
    return max(PACE_MIN, min(PACE_MAX, mid)), len(ratios)


def _unit_cost(unit: dict, mcq: int, opened: int, factor: float = 1.0) -> int:
    if unit["kind"] == "booklet":
        teach, practice = 0, mcq * MCQ_MIN + opened * OPEN_MIN
    else:
        chars = unit["chars"] if "chars" in unit.keys() else len(unit["content"])
        teach = min(TEACH_MAX, max(TEACH_MIN, chars / TEACH_CHARS))
        practice = min(PRACTICE_CAP, mcq * MCQ_MIN) + opened * OPEN_MIN
    return max(3, round((teach + practice) * factor))


def remaining_units(code: str, skip: set, net: Optional[int] = None) -> list[dict]:
    """
    יחידות שעוד לא נלמדו, לפי סדר הקורס, עם הערכת זמן לכל אחת. net = הזמן נטו
    של מפגש אחד של הקורס הזה (ביום מחולק: החלק שלו).
    """
    rows = tutor._rows(
        "SELECT u.id, u.exam, u.title, u.kind, LENGTH(u.content) AS chars, u.source, "
        "(SELECT COUNT(*) FROM tutor_questions q WHERE q.unit_id = u.id AND q.active = 1) AS total, "
        "(SELECT COUNT(*) FROM tutor_questions q LEFT JOIN tutor_reviews r "
        " ON r.question_id = q.id WHERE q.unit_id = u.id AND q.active = 1 "
        " AND q.kind = 'mcq' AND r.question_id IS NULL) AS mcq, "
        "(SELECT COUNT(*) FROM tutor_questions q LEFT JOIN tutor_reviews r "
        " ON r.question_id = q.id WHERE q.unit_id = u.id AND q.active = 1 "
        " AND q.kind = 'open' AND r.question_id IS NULL) AS opened, "
        "EXISTS (SELECT 1 FROM tutor_plan_done d WHERE d.unit_id = u.id) AS done "
        "FROM tutor_units u LEFT JOIN tutor_rg_items i ON i.url = u.source "
        "WHERE u.exam = ? AND u.kind != 'past_exam' "
        # לפי סדר הקורס באתר; מה שאין לו מקום ידוע (העלאה ידנית) בא אחריו, לפי סדר הקליטה
        "ORDER BY (i.position IS NULL), i.position, u.id", (code,))
    out, net, taken = [], net or settings()["net"], set()
    factor = pace()[0]
    for u in rows:
        # סרטון שנקלט פעמיים (ניסיון חוזר) יצר שתי יחידות זהות: מלמדים אחת
        twin = (u["source"], u["title"]) if u["source"] and u["kind"] == "transcript" else None
        if twin and twin in taken:
            continue
        if twin:
            taken.add(twin)
        if u["done"] or u["id"] in skip:
            continue
        # חוברת שכל התרגילים שלה כבר נפתרו נגמרה. יחידת הסבר שהשאלות שלה תורגלו
        # בחופשי אבל היא עצמה לא נלמדה במפגש עדיין נלמדת (בלי שלב תרגול).
        if u["total"] and not (u["mcq"] or u["opened"]) and u["kind"] == "booklet":
            continue
        cost = _unit_cost(u, u["mcq"], u["opened"], factor)
        # יחידה גדולה ממפגש שלם (חוברת עם עשרות תרגילים) נפרסת על כמה מפגשים:
        # בכל מפגש עובדים עליה כמה שנכנס, והיא נשארת בתור עד שהשאלות נגמרות.
        out.append({"id": u["id"], "exam": u["exam"], "title": u["title"], "kind": u["kind"],
                    "mcq": u["mcq"], "opened": u["opened"], "minutes": min(cost, net),
                    "big": cost > net, "cost": cost})
    return out


def _fit(units: list[dict], net: int) -> list[dict]:
    """
    אותן יחידות, עם האורך המותאם למפגש של net דקות (בלי לשלוף שוב). יחידה גדולה
    ממפגש (חוברת עם עשרות תרגילים) מופיעה כמה פעמים, פעם לכל מפגש שהיא תתפוס,
    כדי שתאריך הסיום יכלול את כל הזמן שלה.
    """
    out = []
    for u in units:
        left = u["cost"]
        while left > net:
            out.append(dict(u, minutes=net, big=True))
            left -= net
        if left >= 3 or left == u["cost"]:
            out.append(dict(u, minutes=left, big=u["cost"] > net))
    return out


def _slots(first: date, include_today: bool):
    s, blocked, extra = settings(), _blocked(), extra_days()
    day = first if include_today else first + timedelta(days=1)
    while True:
        if (day.weekday() in s["days"] or day.isoformat() in extra) \
                and day.isoformat() not in blocked:
            yield day
        day += timedelta(days=1)


def extra_days() -> set:
    """ימי השלמה חד-פעמיים (מפגש שהוחמץ והושלם ביום שאינו יום לימוד)."""
    from app import tutor_rg
    try:
        days = json.loads(tutor_rg.kv_get("plan_extra") or "[]")
    except ValueError:
        days = []
    return {d for d in days if d >= tutor._today().isoformat()}


def add_extra_day(day: str) -> None:
    from app import tutor_rg
    tutor_rg.kv_set("plan_extra", json.dumps(sorted(extra_days() | {day})))


def _title(exam_name: str, unit_ids: list, groups: dict, titles: Optional[dict] = None) -> str:
    """
    "כלכלה — שיעור 1 · תזוזות של עקומת התמורה". הנושא הוא של היחידה הראשונה במפגש
    עצמו, לא של תחילת השיעור באתר: שיעור שנפרש על כמה מפגשים מקבל כותרת שונה לכל אחד.
    """
    from app import tutor_exam
    labels = list(dict.fromkeys(groups.get(u, "חומר נוסף") for u in unit_ids))
    nums = [int(m.group(1)) for m in (re.match(r"שיעור (\d+)", l) for l in labels) if m]
    first = (titles or {}).get(unit_ids[0]) if unit_ids else None
    topic = tutor_exam.short_title(re.sub(r"^(יחידה|פרק)\s*\d+\s*[–\-:]\s*", "", first), 40) \
        if first else ""
    if nums and len(nums) == len(labels):
        span = f"שיעור {nums[0]}" if len(nums) == 1 else f"שיעורים {nums[0]}–{nums[-1]}"
        if not topic and len(nums) == 1:
            topic = labels[0].split(" · ", 1)[-1]
        return f"{exam_name} — {span}" + (f" · {topic}" if topic else "")
    if topic:
        return f"{exam_name} — {topic}"
    return f"{exam_name} — {labels[0]}" + (" ועוד" if len(labels) > 1 else "")


def _sims_left(exam: dict) -> int:
    """כמה סימולציות עוד מתוכננות לקורס (רק לקורס שיש לו תאריך בחינה ושאלות)."""
    if not SIMS_PER_COURSE or not tutor._exam_day(exam)[0]:
        return 0
    done = tutor._one("SELECT COUNT(*) AS n FROM tutor_plan_sessions WHERE exam = ? "
                      "AND kind = 'sim' AND state IN ('done', 'partial', 'active')",
                      (exam["code"],))["n"]
    started = tutor._one("SELECT 1 AS x FROM tutor_plan_done d JOIN tutor_units u "
                         "ON u.id = d.unit_id WHERE u.exam = ? LIMIT 1", (exam["code"],))
    has_units = tutor._one("SELECT 1 AS x FROM tutor_units WHERE exam = ? "
                           "AND kind != 'past_exam' LIMIT 1", (exam["code"],))
    return max(0, SIMS_PER_COURSE - done) if (started or has_units) else 0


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
    old = {(r["day"], r["slot"]): r for r in tutor._rows(
        "SELECT * FROM tutor_plan_sessions WHERE state = 'planned'")}
    skip = set(json.loads(active["units"])) if active else set()
    # חלק של היום שכבר נלמד (או שהשעה שלו עברה) לא מתוכנן שוב להיום
    taken = {r["slot"] for r in tutor._rows(
        "SELECT slot FROM tutor_plan_sessions WHERE day = ? AND state IN "
        "('done', 'partial', 'active')", (today.isoformat(),))}
    naive = now.replace(tzinfo=None)
    open_today = [j for j in range(s["split"]) if j not in taken
                  and naive < slot_window(today, j)[0] + timedelta(minutes=45)]
    queues = []                                       # לכל קורס: המפגשים שלו לפי הסדר
    pending = [(e, remaining_units(e["code"], skip)) for e in tutor_teach._targets()]
    sims_left = {e["code"]: _sims_left(e) for e, _ in pending}
    pending = [(e, units) for e, units in pending if units or sims_left[e["code"]]]
    exam_days = {e["code"]: tutor._exam_day(e)[0] for e, _ in pending}
    for k, (exam, units) in enumerate(pending):
        groups = tutor_exam.lesson_groups(exam["code"])
        bucket, used, planned = [], 0, []
        # יחידה לא יכולה להיות ארוכה מהחלק של הקורס שלה ביום. הקורס ה-k מקבל את
        # החלקים k, k+n, ... (n = כמה קורסים נשארו), ובחלוקה לפי זמנים הם שונים
        # זה מזה: המפגש נבנה לפי הקצר שבהם, כדי שייכנס בכל אחד.
        n_tracks = max(1, min(len(pending), s["split"]))
        mine = [s["nets"][j] for j in range(s["split"]) if j % n_tracks == k % n_tracks]
        net = min(mine) if mine else s["net"]
        titles = {u["id"]: u["title"] for u in units}
        for unit in _fit(units, net) + [None]:
            # מפגש שכבר כמעט מלא לא מתחיל שיעור חדש של הקורס: השיעור הבא פותח מפגש
            new_lesson = unit is not None and bucket and \
                groups.get(unit["id"]) != groups.get(bucket[-1]["id"]) and used >= net * LESSON_BREAK
            if unit is None or new_lesson or (bucket and used + unit["minutes"] > net + SLACK):
                if bucket:
                    planned.append({"exam": exam["code"], "units": [u["id"] for u in bucket],
                                    "minutes": used,
                                    "title": _title(exam["name"], [u["id"] for u in bucket],
                                                    groups, titles)})
                bucket, used = [], 0
            if unit is not None:
                bucket.append(unit)
                used += unit["minutes"]
        if WEAK_EVERY:                                # מפגש חולשות אחרי כל כמה מפגשי לימוד
            done_learn = tutor._one(
                "SELECT COUNT(*) AS n FROM tutor_plan_sessions WHERE exam = ? AND kind = 'learn' "
                "AND state = 'done' AND id > COALESCE((SELECT MAX(id) FROM tutor_plan_sessions "
                "WHERE exam = ? AND kind = 'weak' AND state IN ('done', 'partial')), 0)",
                (exam["code"], exam["code"]))["n"]
            mixed, count = [], done_learn
            for p in planned:
                mixed.append(p)
                count += 1
                if count % WEAK_EVERY == 0 and p is not planned[-1]:
                    mixed.append({"exam": exam["code"], "units": [], "minutes": net, "kind": "weak",
                                  "title": f"{exam['name']} — חזרה על נקודות חולשה"})
            planned = mixed
        for i in range(sims_left[exam["code"]]):      # אחרי החומר: סימולציות עד הבחינה
            planned.append({"exam": exam["code"], "units": [], "minutes": net, "kind": "sim",
                            "title": f"{exam['name']} — סימולציה"})
        if planned:
            queues.append(planned)
    # יום מחולק: כל חלק שייך לקורס אחר, לפי סדר הקורסים. קורס שהסתיים מפנה את
    # מקומו לקורס הבא, וכשנשאר קורס אחד הוא מקבל את כל חלקי היום.
    placed = []
    for day in _slots(today, bool(open_today)):
        if not queues or len(placed) >= MAX_SESSIONS:
            break
        tracks = queues[:s["split"]]
        for j in (open_today if day == today else range(s["split"])):
            track = tracks[j % len(tracks)]
            # סימולציה ביום הבחינה או אחריו כבר לא רלוונטית
            while track and track[0].get("kind") == "sim" and \
                    exam_days.get(track[0]["exam"]) and day >= exam_days[track[0]["exam"]]:
                track.pop(0)
            if track:
                placed.append((day.isoformat(), j, track.pop(0)))
        queues = [q for q in queues if q]
    with db.get_conn() as conn:
        conn.execute("DELETE FROM tutor_plan_sessions WHERE state = 'planned'")
        for day, slot, p in placed:
            before = old.pop((day, slot), None) or {}
            conn.execute(
                "INSERT INTO tutor_plan_sessions (exam, day, slot, units, minutes, title, kind, "
                "event_id, event_sig, notified) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (p["exam"], day, slot, json.dumps(p["units"]), p["minutes"], p["title"],
                 p.get("kind", "learn"), before.get("event_id"), before.get("event_sig"),
                 before.get("notified") or 0))
    _orphans.extend(r["event_id"] for r in old.values() if r["event_id"])
    return len(placed)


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
    start, end = slot_window(date.fromisoformat(session["day"]), session.get("slot") or 0)
    agenda = "\n".join(f"• {line}" for line in agenda_lines(session))
    return {
        "summary": "📚 לימודים: " + (session["title"] or ""),
        "description": (f"מערך המפגש (כ-{session['minutes']} דקות לימוד נטו):\n{agenda}\n\n"
                        "לפתיחה: לכתוב לניקול 'יום לימודים' (אזור הלמידה) או 'מתחילים'."),
        "start": {"dateTime": start.isoformat(timespec="seconds"), "timeZone": "Asia/Jerusalem"},
        "end": {"dateTime": end.isoformat(timespec="seconds"), "timeZone": "Asia/Jerusalem"},
        "colorId": COLOR_STUDY,
    }


class _Events:
    """אירועי היומן לשבועות הקרובים, נשלפים פעם אחת לכל סנכרון (לא קריאה לכל מפגש)."""
    DAYS = 28

    def __init__(self):
        self.start = self.end = None
        self.items: list = []

    async def around(self, start: datetime, end: datetime) -> list:
        from app import executors
        if self.start is None or start < self.start or end > self.end:
            self.start = min(start, tutor._now().replace(hour=0, minute=0, second=0, microsecond=0))
            self.end = max(end, self.start + timedelta(days=self.DAYS))
            self.items = await executors.fetch_events(self.start, self.end)
        return [ev for ev in self.items if ev["start"] < end and ev["end"] > start]


async def _busy(session: dict, events: Optional[_Events] = None) -> Optional[str]:
    """שם האירוע שתופס את חלון המפגש, או None כשהוא פנוי."""
    from app import executors
    start, end = (t.replace(tzinfo=tutor.TZ) for t in slot_window(
        date.fromisoformat(session["day"]), session.get("slot") or 0))
    mine = {r["event_id"] for r in tutor._rows(
        "SELECT event_id FROM tutor_plan_sessions WHERE event_id IS NOT NULL")}
    found = (await events.around(start, end)) if events else await executors.fetch_events(start, end)
    for ev in found:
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
    ahead = CALENDAR_AHEAD * settings()["split"]      # אותו מספר ימים, גם כשיום מחולק

    def drop_orphans():
        for event_id in list(_orphans):
            try:
                service.events().delete(calendarId="primary", eventId=event_id).execute()
            except Exception as exc:
                logger.info("מחיקת אירוע לימוד ישן נכשלה: %s", exc)
            _orphans.remove(event_id)

    await asyncio.to_thread(drop_orphans)
    events = _Events()
    for _ in range(6):                               # דחייה עלולה לחשוף התנגשות נוספת
        moved = False
        for session in tutor._rows(
                "SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                "ORDER BY day, slot LIMIT ?", (ahead,)):
            clash = await _busy(session, events)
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
                           "ORDER BY day, slot")
        for i, session in enumerate(rows):
            if i >= ahead:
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
    await asyncio.to_thread(rebuild)                  # לא חוסם את שאר הבוט בזמן הבנייה
    return await sync_calendar()


# ================================================================ תצוגה

def _day_label(day: str) -> str:
    d = date.fromisoformat(day)
    return f"יום {DAY_LABEL[d.weekday()]} {d:%d/%m}"


SHORT_NAME = {"סטטיסטיקה ומימון": "מימון"}


def _parts(exam_code: str) -> dict:
    """
    session id -> "שיעור 3 (חלק 2/4)": מספר השיעור בקורס, ואיזה חלק ממנו המפגש
    (שיעור באתר שנפרש על כמה מפגשים). נספר על כל המפגשים של הקורס, גם שהושלמו.
    """
    from app import tutor_exam
    groups = tutor_exam.lesson_groups(exam_code)
    rows = tutor._rows("SELECT id, units, kind, state FROM tutor_plan_sessions WHERE exam = ? "
                       "AND state != 'missed' ORDER BY day, slot, id", (exam_code,))
    learned = {r["unit_id"] for r in tutor._rows("SELECT unit_id FROM tutor_plan_done")}
    special = {r["id"]: ("🧪 סימולציה" if r["kind"] == "sim" else "🎯 חזרת חולשות")
               for r in rows if (r["kind"] or "learn") != "learn"}
    rows = [r for r in rows if r["id"] not in special]
    keys = {}
    for r in rows:
        nums = []
        for u in json.loads(r["units"]):
            if r["state"] in ("done", "partial") and u not in learned:
                continue                              # מפגש שנעצר: מה שלא נלמד חזר לתור וייספר שם
            m = re.match(r"שיעור (\d+)", groups.get(u, ""))
            if m and int(m.group(1)) not in nums:
                nums.append(int(m.group(1)))
        keys[r["id"]] = tuple(nums)
    total = {}                                        # שיעור -> בכמה מפגשים הוא נלמד
    for k in keys.values():
        for n in k:
            total[n] = total.get(n, 0) + 1
    seen, out = {}, {}
    for sid, k in keys.items():
        labels = []
        for n in k:
            seen[n] = seen.get(n, 0) + 1
            labels.append(f"שיעור {n}" + (f" (חלק {seen[n]}/{total[n]})" if total[n] > 1 else ""))
        out[sid] = " + ".join(labels) or "חומר נוסף"
    out.update(special)
    return out


def _length(r: dict) -> int:
    start, end = slot_window(date.fromisoformat(r["day"]), r["slot"])
    return int((end - start).total_seconds() // 60)


def plan_text(notes: Optional[list] = None, exam: Optional[dict] = None) -> str:
    """
    הודעה קצרה: לכל מפגש שעה, קורס, מספר שיעור ואורך; בסוף שורה לכל קורס.
    exam = רק המפגשים של קורס אחד, ואז מוצגים יותר מהם.
    """
    from app import tutor_exam, tutor_teach
    rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state IN ('planned', 'active') "
                       "ORDER BY day, slot, id")
    if exam:
        rows = [r for r in rows if r["exam"] == exam["code"]]
    lines = [f"🗓 תוכנית הלימודים{' — ' + exam['name'] if exam else ''}"]
    if not rows:
        lines.append("אין מה לתכנן כרגע: או שאין עדיין חומר, או שעברת על הכול.")
        return "\n".join(lines + ["• " + n for n in notes or []])
    names = {e["code"]: SHORT_NAME.get(e["name"], e["name"]) for e in tutor_teach._targets()}
    parts = {}
    for code in {r["exam"] for r in rows}:
        parts.update(_parts(code))
    days = list(dict.fromkeys(r["day"] for r in rows))
    shown_days = days[:CALENDAR_AHEAD] if not exam else days
    shown = [r for r in rows if r["day"] in shown_days][:15 if exam else 99]
    day = None
    for r in shown:
        if not exam and r["day"] != day:
            day = r["day"]
            lines += ["", _day_label(day).replace("יום ", "")]
        start = slot_window(date.fromisoformat(r["day"]), r["slot"])[0]
        mark = " ▶" if r["state"] == "active" else ""
        what = parts.get(r["id"], "")
        if exam:
            lines.append(f"{_day_label(r['day']).replace('יום ', '')} {start:%H:%M} · {what} · "
                         f"{_length(r)} דק'{mark}")
        else:
            lines.append(f"{start:%H:%M} · {names.get(r['exam'], r['exam'])} · {what} · "
                         f"{_length(r)} דק'{mark}")
    if len(rows) > len(shown):
        lines += ["", f"ועוד {len(rows) - len(shown)} מפגשים"
                  + ("" if exam else " ('תוכנית המפגשים בכלכלה' לקורס אחד)")]
    lines.append("")
    late = False
    for ex in ([exam] if exam else tutor_teach._targets()):
        every = [r for r in rows if r["exam"] == ex["code"]]
        mine = [r for r in every if (r.get("kind") or "learn") != "sim"]
        sims = len(every) - len(mine)
        if not every:
            continue
        if not mine:                                  # החומר נגמר: נשארו רק סימולציות
            lines.append(f"{SHORT_NAME.get(ex['name'], ex['name'])}: החומר הושלם ✅ · "
                         f"עוד {sims} סימולציות עד הבחינה")
            continue
        last = date.fromisoformat(mine[-1]["day"])
        count = "מפגש אחד" if len(mine) == 1 else f"{len(mine)} מפגשים"
        line = f"{SHORT_NAME.get(ex['name'], ex['name'])}: {count} · סיום {last:%d/%m/%y}"
        if sims:
            line += f" · ואז {sims} סימולציות"
        when, estimated = tutor._exam_day(ex)
        if when:
            margin = (when - last).days
            if margin >= tutor_exam.RESERVE_DAYS:
                line += f" ✅ {margin} ימים לפני הבחינה"
            elif margin > 0:
                line += f" ⚠️ רק {margin} ימים לפני הבחינה"
            elif margin == 0:
                line += " ⚠️ ביום הבחינה"
            else:
                line += f" ⚠️ {-margin} ימים אחרי הבחינה"
            late = late or margin < tutor_exam.RESERVE_DAYS
        lines.append(line)
    if not exam and len(rows) > 1:                      # שורת סיכום לכל התוכנית
        study = [r for r in rows if (r.get("kind") or "learn") != "sim"] or rows
        first, last = date.fromisoformat(study[0]["day"]), date.fromisoformat(study[-1]["day"])
        weeks = max(1, round(((last - first).days + 1) / 7))
        hours = sum(r["minutes"] for r in study) / 60
        lines.append(f"סה\"כ: {len(study)} מפגשים · כ-{hours:.0f} שעות לימוד · {weeks} שבועות "
                     f"({first:%d/%m/%y}–{last:%d/%m/%y})")
        factor, n = pace()
        if n:
            lines.append(f"הזמנים מותאמים לקצב שלך ב-{n} המפגשים האחרונים "
                         f"({'מהר' if factor < 1 else 'לאט'} ב-{abs(round((factor - 1) * 100))}% מההערכה).")
    if late:
        lines.append("כדי להספיק: עוד יום לימוד בשבוע או מפגשים ארוכים יותר.")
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
    kind = session.get("kind") or "learn"
    if kind == "sim":
        return [{"kind": "sim", "minutes": session["minutes"] + WRAPUP_MIN,
                 "label": "סימולציה בתנאי בחינה: שעון, בלי משוב עד ההגשה"}]
    if kind == "weak":
        minutes = max(10, session["minutes"])
        return [{"kind": "weak", "minutes": minutes, "n": max(5, int(minutes / 1.5)),
                 "label": "חזרה על נקודות חולשה: שאלות שטעית בהן ונושאים חלשים"},
                {"kind": "cards", "label": "כרטיסיות: מושגים ונוסחאות", "minutes": 4},
                {"kind": "summary", "label": "סיכום המפגש", "minutes": 3}]
    s = settings()
    ids = json.loads(session["units"])
    by_id = {u["id"]: u for u in remaining_units(session["exam"], set())}
    from app import tutor_teach
    out = []
    if _due_question(session["exam"]) or tutor_teach._open_mistakes(session["exam"]):
        out.append({"kind": "review", "label": "חימום: חזרה על מה שכבר למדת",
                    "minutes": _warmup(s["split"])})  # במפגש הראשון אין על מה לחזור: ישר ללמוד
    half, used, paused = session["minutes"] / 2, 0, not s["inner"]
    others = sum(by_id[u]["minutes"] for u in ids if u in by_id and not by_id[u]["big"])
    for uid in ids:
        unit = by_id.get(uid)
        if unit is None:
            continue                                  # הושלמה בינתיים מחוץ למפגש
        if unit["big"]:                               # יחידה גדולה: מה שנשאר לה במפגש הזה
            unit = {**unit, "minutes": max(3, min(unit["minutes"], session["minutes"] - others))}
        if not paused and used >= half:
            out.append({"kind": "break", "label": f"הפסקה של {s['break']} דקות",
                        "minutes": s["break"]})
            paused = True
        questions = unit["mcq"] + unit["opened"]
        if unit["kind"] != "booklet" and unit["mcq"] * MCQ_MIN > PRACTICE_CAP:
            unit = {**unit, "mcq": int(PRACTICE_CAP / MCQ_MIN)}   # השאר בתרגול המרווח
            questions = unit["mcq"] + unit["opened"]
        practice = round(unit["mcq"] * MCQ_MIN + unit["opened"] * OPEN_MIN)
        if unit["big"]:                               # רק מה שנכנס במפגש אחד
            per = practice / max(questions, 1)
            questions = max(1, int(unit["minutes"] / per))
            practice = round(questions * per)
        if unit["kind"] == "booklet":                 # בלי המזהה הטכני של השיעור באתר
            unit = {**unit, "title": re.sub(r"\s+—\s+[\w\-]+$", "", unit["title"])}
        if unit["kind"] != "booklet":
            out.append({"kind": "teach", "unit": uid, "label": "הסבר: " + unit["title"],
                        "minutes": max(3, min(TEACH_MAX, unit["minutes"] - practice))})
        if questions:
            out.append({"kind": "practice", "unit": uid, "big": unit["big"], "n": questions,
                        "label": ("תרגול: שאלה אחת על " if questions == 1 else
                                  f"תרגול: {questions} שאלות על ") + unit["title"],
                        "minutes": max(2, min(practice, unit["minutes"]))})
        used += unit["minutes"]
    out.append({"kind": "cards", "label": "כרטיסיות: מושגים ונוסחאות", "minutes": 4})
    out.append({"kind": "summary", "label": "סיכום המפגש", "minutes": 3})
    return out


def agenda_lines(session: dict) -> list[str]:
    return [f"{st['label']} ({st['minutes']} דק')" for st in steps(session)]


ICONS = {"review": "🔁", "teach": "🎓", "practice": "✍️", "break": "☕", "cards": "🃏",
         "summary": "🏁", "weak": "🎯", "sim": "🧪"}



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


def next_planned() -> Optional[dict]:
    return tutor._one("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                      "ORDER BY day, slot LIMIT 1")


def next_in_order(studied: Optional[list] = None) -> Optional[dict]:
    """
    המפגש שנפתח עכשיו: של הקורס הראשון, לפי סדר הקורסים, שעוד לא נלמד היום.
    השעון לא קובע את הסדר: מי שמתחיל את היום באיחור, אחרי שהחלק של הקורס הראשון
    כבר עבר, עדיין מתחיל ממנו ולא מהקורס שהחלק שלו חל עכשיו.
    """
    from app import tutor_teach
    rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' ORDER BY day, slot")
    if not rows:
        return None
    if studied is None:
        studied = [r["exam"] for r in tutor._rows(
            "SELECT exam FROM tutor_plan_sessions WHERE day = ? AND state IN "
            "('done', 'partial', 'active')", (tutor._today().isoformat(),))]
    first = {}
    for r in rows:
        first.setdefault(r["exam"], r)
    for exam in tutor_teach._targets():
        if exam["code"] in first and exam["code"] not in studied:
            return first[exam["code"]]
    return rows[0]


def activate(session: dict) -> dict:
    """הופך מפגש מתוכנן לפעיל וקובע את השלבים שלו. מחזיר את המפגש המעודכן."""
    today = tutor._today().isoformat()
    plan = steps(session)
    event_id = session["event_id"]
    if session["day"] != today and event_id:
        _orphans.append(event_id)                     # התחלנו מוקדם: האירוע המקורי יוסר
        event_id = None
    tutor._exec(
        "UPDATE tutor_plan_sessions SET state = 'active', step = 0, started_at = ?, day = ?, "
        "plan = ?, event_id = ? WHERE id = ?",
        (tutor._now().isoformat(), today, json.dumps(plan, ensure_ascii=False),
         event_id, session["id"]))
    return tutor._one("SELECT * FROM tutor_plan_sessions WHERE id = ?", (session["id"],))


def advance(session: dict) -> Optional[dict]:
    """עובר לשלב הבא. None = זה היה השלב האחרון, והמפגש צריך להיסגר."""
    from app import tutor_teach
    if session["step"] + 1 >= len(steps(session)):
        return None
    tutor_teach._clear(tutor._owner)                  # שיעור שנשאר פתוח מהשלב הקודם
    tutor._exec("UPDATE tutor_plan_sessions SET step = step + 1, cur_unit = NULL "
                "WHERE id = ?", (session["id"],))
    return tutor._one("SELECT * FROM tutor_plan_sessions WHERE id = ?", (session["id"],))


async def start_session(chat_id: int) -> str:
    """פותח את המפגש של היום (או הקרוב). "" = נשלחה הודעה."""
    session = active_session()
    if session:
        await _send_step(chat_id, session)
        return ""
    rebuild()
    session = next_in_order()
    if session is None:
        return "אין מפגש מתוכנן: או שאין עדיין חומר, או שעברת על הכול. 💪"
    session = activate(session)
    plan = steps(session)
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
    elif st["kind"] == "weak":
        q = weak_question(session["exam"])
        if q:
            await tutor.send_question(chat_id, q)
        else:
            reply = "אין כרגע שאלות חולשה לחזור עליהן. אפשר לעבור הלאה."
    elif st["kind"] == "sim":
        from app import tutor_exam
        exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (session["exam"],))
        reply = await tutor_exam.start_sim(chat_id, exam["name"], cap_minutes=st["minutes"])
    elif st["kind"] == "cards":
        reply = await tutor_teach.start_cards(chat_id, tutor._one(
            "SELECT * FROM tutor_exams WHERE code = ?", (session["exam"],)),
            units=json.loads(session["units"]))
    if reply:
        await tutor._tg("sendMessage", {"chat_id": chat_id, "text": reply})


# חימום חוזר רק על מה שנלמד במפגשים: שאלה שנענתה פעם על יחידה שעוד לא נלמדה
# (תרגול חופשי, בדיקות) לא צריכה לפתוח מפגש על חומר אחר.
LEARNED = ("(q.unit_id IS NULL OR EXISTS "
           "(SELECT 1 FROM tutor_plan_done d WHERE d.unit_id = q.unit_id))")


def weak_question(code: str, seen: tuple = ()) -> Optional[dict]:
    """
    שאלה לחזרת חולשות: קודם שאלות שנכשלת בהן (הכי קשות קודם), אחר כך שאלות שעוד לא
    ראית מהיחידות שבהן הדיוק שלך הכי נמוך.
    """
    marks = ",".join("?" * len(seen)) or "-1"
    q = tutor._one(
        "SELECT q.* FROM tutor_questions q JOIN tutor_reviews r ON r.question_id = q.id "
        f"WHERE q.active = 1 AND q.exam = ? AND q.id NOT IN ({marks}) "
        "AND (r.lapses > 0 OR r.ease < 2.3) ORDER BY r.lapses DESC, r.ease, r.due LIMIT 1",
        (code, *seen))
    if q:
        return q
    return tutor._one(
        "SELECT q.* FROM tutor_questions q LEFT JOIN tutor_reviews r ON r.question_id = q.id "
        f"WHERE q.active = 1 AND q.exam = ? AND r.question_id IS NULL AND q.id NOT IN ({marks}) "
        "AND q.unit_id IN (SELECT q2.unit_id FROM tutor_attempts a JOIN tutor_questions q2 "
        " ON q2.id = a.question_id WHERE q2.exam = ? GROUP BY q2.unit_id "
        " HAVING AVG(a.grade >= 3) < 0.7) ORDER BY q.id LIMIT 1", (code, *seen, code))


def _due_question(code: str) -> Optional[dict]:
    return tutor._one(
        "SELECT q.* FROM tutor_questions q JOIN tutor_reviews r ON r.question_id = q.id "
        f"WHERE q.active = 1 AND q.exam = ? AND r.due <= ? AND {LEARNED} "
        "ORDER BY r.due LIMIT 1",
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
    if session and (session.get("kind") or "learn") == "weak" and \
            (not exam_code or exam_code == session["exam"]):
        plan = steps(session)
        if plan[min(session["step"], len(plan) - 1)]["kind"] == "weak":
            return weak_question(session["exam"], (exclude or -1,))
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


_background: set = set()


def _sync_later() -> None:
    """סנכרון היומן ברקע: כמה קריאות לגוגל, שלא צריכות לעכב את מי שמחכה בדף."""
    import asyncio

    async def run():
        try:
            await sync_calendar()
        except Exception as exc:
            logger.warning("סנכרון היומן ברקע נכשל: %s", exc)
    task = asyncio.get_running_loop().create_task(run())
    _background.add(task)
    task.add_done_callback(_background.discard)


async def _finish(chat_id: int, session: dict, complete: bool, wait_calendar: bool = True) -> str:
    """סוגר את המפגש, שולח סיכום לטלגרם ומחזיר אותו."""
    learned = _close(session, complete)
    stats = tutor._one(
        "SELECT COUNT(*) AS n, SUM(a.grade >= 3) AS ok FROM tutor_attempts a "
        "WHERE a.at >= ?", (session["started_at"],))
    minutes = round((tutor._now() - datetime.fromisoformat(session["started_at"]))
                    .total_seconds() / 60)
    if wait_calendar:
        notes = await refresh()
    else:                                             # מאזור הלמידה: הדף לא מחכה ליומן
        rebuild()
        notes = []
        _sync_later()
    nxt = next_in_order()
    lines = ["🏁 המפגש הושלם." if complete else "⏸ עצרנו כאן. מה שלא הספקנו חוזר לתור.",
             f"למדת {minutes} דקות, {learned} יחידות."
             if minutes <= max(session["minutes"] * 3, 60)   # מפגש שנשאר פתוח שעות: השעון לא אומר כלום
             else f"למדת {learned} יחידות."]
    if stats["n"]:
        lines.append(f"שאלות: {stats['ok'] or 0} נכונות מתוך {stats['n']}.")
    if nxt and nxt["day"] == tutor._today().isoformat():
        gap = settings()["gap"]
        lines.append((f"☕ הפסקה של {gap} דקות, ואז " if gap else "עכשיו ")
                     + f"החלק הבא של היום: {nxt['title']}. 'מתחילים' כשחוזרים.")
    elif nxt:
        lines.append(f"המפגש הבא: {_day_label(nxt['day'])} · {nxt['title']}.")
    lines += ["• " + n for n in notes]
    if complete and not (nxt and nxt["day"] == tutor._today().isoformat()):
        lines.append("לדרך: 'שיעור שמע' על הנושא של היום.")
    text = "\n".join(lines)
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": text})
    if complete and (session.get("kind") or "learn") == "learn":
        from app import tutor_extras                  # נסגר שיעור שלם של הקורס: דף סיכום, ברקע
        if tutor_extras.sheets_due(session["exam"]):
            tutor._spawn(tutor_extras.after_session(chat_id, session))
    return text


async def handle_callback(callback: dict) -> None:
    chat_id = callback["message"]["chat"]["id"]
    message_id = callback["message"]["message_id"]
    await tutor._tg("answerCallbackQuery", {"callback_query_id": callback["id"]})
    parts = callback.get("data", "").split(":")
    verb = parts[1] if len(parts) > 1 else ""
    sid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else -1
    session = tutor._one("SELECT * FROM tutor_plan_sessions WHERE id = ?", (sid,))
    if verb == "d":                                   # מההתראה: אזור הלמידה בדפדפן
        from app import tutor_live
        reply = await tutor_live.open_day(chat_id)
        if reply:
            await tutor._tg("sendMessage", {"chat_id": chat_id, "text": reply})
        return
    if verb in ("x", "z", "h", "j"):                  # יום השלמה / תוספת שעות או יום לימוד
        from app import tutor_extras
        await tutor._tg("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": message_id,
                                                   "reply_markup": {"inline_keyboard": []}})
        value = parts[2] if len(parts) > 2 else ""
        reply = (await tutor_extras.accept_makeup(chat_id, value) if verb == "x"
                 else await tutor_extras.apply_advice(verb, value) if verb in ("h", "j")
                 else "בסדר, התוכנית נשארת כמו שהיא.")
        await tutor._tg("sendMessage", {"chat_id": chat_id, "text": reply})
        return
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
        moved = advance(session)
        if moved is None:
            await _finish(chat_id, session, complete=True)
            return
        await _send_step(chat_id, moved)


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
        try:
            from app import tutor_extras
            await tutor_extras.makeup_offer(send_with_button)
            await tutor_extras.pace_offer(send_with_button)
        except Exception:
            logger.exception("הצעת יום השלמה נכשלה")
    s = settings()
    rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                       "AND day = ? AND notified = 0 ORDER BY slot", (today,))
    if not rows:
        return "אין התראה"
    session = rows[0]                                 # התראה אחת ליום, לפני החלק הראשון
    start = slot_window(tutor._today(), session["slot"])[0].replace(tzinfo=tutor.TZ)
    if not start - timedelta(minutes=15) <= now <= start + timedelta(minutes=30):
        return "עוד לא הזמן"
    tutor._exec("UPDATE tutor_plan_sessions SET notified = 1 WHERE state = 'planned' "
                "AND day = ?", (today,))
    if len(rows) > 1:
        body = "\n".join(f"• {slot_window(tutor._today(), r['slot'])[0]:%H:%M} {r['title']}"
                         for r in rows)
        text = f"📚 יום לימודים ב-{start:%H:%M}:\n{body}"
    else:
        text = (f"📚 מפגש לימוד ב-{start:%H:%M}: {session['title']}\n"
                f"כ-{session['minutes']} דקות לימוד נטו"
                + (", עם הפסקה באמצע." if s["inner"] else "."))
    await send_with_button(text, {"inline_keyboard": [
        [{"text": "🎥 לאזור הלמידה", "callback_data": f"tp:d:{session['id']}"}],
        [{"text": "▶️ מתחילים כאן בטלגרם", "callback_data": f"tp:s:{session['id']}"}]]})
    try:                                              # גם בקול, ברמקול הביתי
        from app import home_speaker, tutor_exam
        first = tutor_exam.short_title(session["title"].replace(" — ", ", ").replace(" · ", ", "), 80)
        await home_speaker.announce(
            f"רון, יום הלימודים מתחיל בשעה {start:%H:%M}. מתחילים עם {first}.")
    except Exception:
        logger.exception("הכרזה ברמקול נכשלה")
    return "נשלחה התראה"


# ================================================================ פקודות וכלים

async def show_plan(chat_id: int, exam: Optional[dict] = None) -> str:
    return plan_text(await refresh(), exam)


async def skip_next(chat_id: int) -> str:
    rebuild()
    session = next_planned()
    if session is None:
        return "אין מפגש מתוכנן לדלג עליו."
    for r in tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                         "AND day = ? AND event_id IS NOT NULL", (session["day"],)):
        _orphans.append(r["event_id"])
        tutor._exec("UPDATE tutor_plan_sessions SET event_id = NULL WHERE id = ?", (r["id"],))
    _block(session["day"])
    notes = await refresh()
    nxt = next_planned()
    return (f"דילגתי על המפגש של {_day_label(session['day'])}. החומר שלו עבר למפגש הבא"
            + (f": {_day_label(nxt['day'])}." if nxt else ".")
            + "".join("\n• " + n for n in notes))


PLAN_RE = (r"תו?כנית (ה)?מפגשים|רשימת (ה)?(מפגשים|שיעורים)|מערכי (ה)?(שיעור|לימוד)|"
           r"מערך (ה)?לימוד|לוח (ה)?(לימודים|מפגשים)|מפגשי (ה)?לימוד|מתי אני לומד|"
           r"(ה)?מפגשים (שבנית|שתכננת|הקרובים|הבאים)|(ה)?שיעורים (שבנית|שתכננת)|"
           r"^סנכרני (את )?(ה)?יומן|"
           # שאלות על היקף התוכנית: נענות מהתוכנית עצמה, לא מהערכה של המודל
           r"כמה (סה.?כ |בסך הכו?ל |סך הכו?ל |עוד )?(מפגשים|שיעורים|שעות|זמן|ימים|שבועות|חודשים)"
           r"( של לימוד| לימוד)? (יש|היו|יהיו|יהיה|נשארו|צריך|נצטרך|ייקח|יקח|לוקח|זה|נותרו|נלמד|אלמד)|"
           r"כמה (שבועות|חודשים|זמן) (נלמד|אלמד|נותרו|נשארו)|"
           r"מתי (אסיים|נסיים|מסיימים|אגמור|נגמור|מסיימת|נגמר|נגמרת) (את )?(ה)?(קורס|לימוד|חומר|תו?כנית)|"
           r"(אספיק|נספיק) (לסיים|לגמור|עד הבחינה)")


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
    if action == "day":
        from app import tutor_live
        return tutor_teach._quiet(await tutor_live.open_day(tutor._owner),
                                  "הקישור לאזור הלמידה נשלח.")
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
        "בנית', גם לקורס אחד); day = להתחיל יום לימודים: שולח קישור לאזור הלמידה בדפדפן, שבו "
        "כל המפגשים של היום ('יום לימודים', 'אזור הלמידה'); start = להריץ את המפגש כאן "
        "בטלגרם ('מתחילים'); skip = לדלג על המפגש הקרוב; set = לשנות ימים, שעות וכמה קורסים "
        "בכל יום, גם בזמנים שונים לכל קורס (schedule: 'ראשון ורביעי 16:00-20:00, שעתיים כלכלה "
        "ושעה חשבונאות', או '6 שעות שבועיות כלכלה, 5 חשבונאות ו-5 מימון'; 'חלוקה שווה' מבטל)."), {
        "action": {"type": "string", "enum": ["plan", "day", "start", "skip", "set"]},
        "schedule": {"type": "string", "description": "רק ל-set: ימים, שעות, הפסקה, קורסים ביום"},
        "exam": tutor._EXAM}),
]


def register() -> None:
    init_tables()
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)
