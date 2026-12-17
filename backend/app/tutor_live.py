"""
שיעור חי: כיתה בדפדפן שבה מדברים עם ניקול כמו בשיעור פרטי.

"שיעור חי" (או הכפתור 🎥 בשלב הסבר של מפגש) שולח קישור. בדף יש לוח, שעליו
מופיעה ההמחשה של מה שניקול מסבירה כרגע (תרשים, טבלה או תרשים זרימה),
וכתוביות. רון מדבר, ניקול עונה בקול; אפשר לקטוע אותה, ואפשר גם להקליד.

איך זה עובד:
- הדיבור של רון מזוהה בדפדפן עצמו כשהוא תומך בכך (כרום); בדפדפנים אחרים
  ההקלטה נשלחת לשרת לתמלול.
- כל תור הוא קריאה אחת למודל, עם אותו מנוע של השיעור הסוקרטי, בניסוח
  קצר שמתאים לדיבור. ההמחשה מצוירת בשרת ונשלחת כתמונה.
- התשובה מוקראת משפט-משפט, כך שהקול מתחיל מהר ולא מחכה לכל התשובה.

זו שיחה בתורות מהירים ולא שיחת טלפון: בין סוף הדיבור של רון לתחילת התשובה
עוברות כמה שניות (מודל + הקראה).

הקישור אישי, אקראי ותקף לכמה שעות; מי שאין לו אותו לא מגיע לשום דבר.
"""

import hashlib
import json
import logging
import os
import re
import secrets
from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

ROOM_HOURS = 3
MAX_TEXT = 1500                 # אורך תור של רון
MAX_SPEAK = 1000                # אורך קטע להקראה
# כל קטע מוקלט בנפרד, וכל מעבר בין קטעים נשמע כתפר: הקול נפתח מחדש. לכן
# מעט קטעים וארוכים: פתיחה קצרה שמתחילה להתנגן מהר, ובזמן שהיא מתנגנת
# שאר התשובה מוקלט כיחידה אחת, פסקה שלמה ולא משפט-משפט.
# קטעי ההקראה גדלים בהדרגה. נמדד בשרת: מנוע הקול מקליט כ-3 שניות ועוד שנייה לכל 45
# תווים, והשמע נמשך שנייה לכל 11 תווים. פתיחה קצרה מתחילה לדבר אחרי כ-5 שניות,
# וכל קטע מספיק להיות מוכן בזמן שקודמיו מתנגנים, בלי שתיקה בתפר.
FIRST_PART = 160                # הקטע הראשון בתשובה: משפט או שניים
MIN_FIRST = 80                  # ולא קצר מזה
SECOND_PART = 300               # השני
THIRD_PART = 600                # השלישי
PART = 900                      # שאר הקטעים
PART_PAUSE = 0.35               # שניות של שקט בסוף כל קטע הקראה
FADE_IN, FADE_OUT = 0.015, 0.08   # כניסה ויציאה רכות: הקלטה שנחתכת בבת אחת נשמעת כנקישה
MAX_AUDIO_BYTES = 6 * 1024 * 1024
MAX_TURNS = 80                  # תקרה לשיעור אחד, נגד לולאה שנתקעה בדפדפן
DAY_HOURS = 8                   # אזור הלמידה פתוח ליום לימודים שלם
QUIZ_REVIEW = 5                 # שאלות חזרה בחימום
QUIZ_MAX = 15                   # שאלות לשלב תרגול אחד
MAX_ANSWER = 3000               # תשובה לשאלה פתוחה
MAX_CONTEXT = 45000             # חומר של שיעור אחד: תמלול מלא של סרטון ארוך, לא רק תחילתו
EARLY_TURNS = 2                 # בתורות הראשונים שיעור על חומר ארוך לא יכול להסתיים
LONG_CONTEXT = 5000

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_live (
    token TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, exam TEXT, topic TEXT NOT NULL,
    context TEXT NOT NULL, history TEXT NOT NULL DEFAULT '[]', turns INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
    board TEXT                                          -- ההמחשה האחרונה, לטעינה מחדש של הדף
);
"""

LIVE_PROMPT = (
    "את ניקול, מורה פרטית, בשיעור חי בעל פה עם רון. הוא לומד לבחינת הרישוי בנושא "
    "{exam}. נושא השיעור: {topic}.\n"
    "רון עוד לא מכיר את החומר: התפקיד שלך ללמד אותו, לא לבחון אותו. את מעבירה את "
    "כל חומר הקורס שלמטה, לפי הסדר שלו, רעיון אחרי רעיון.\n"
    "בכל תור:\n"
    "- למדי רעיון אחד עד הסוף, בשמונה עד שתים עשרה משפטים: מה הוא אומר, למה זה "
    "כך (ההיגיון שמאחוריו), דוגמה מוחשית עם מספרים מהחומר, ואיך זה מתחבר למה "
    "שכבר למדנו. אם בחומר יש נוסחה, כלל או הגדרה — אמרי אותם במלואם והסבירי כל "
    "חלק. אל תקצרי ואל תדלגי על פרטים שמופיעים בחומר.\n"
    "- רק בסוף התור, שאלה קצרה אחת שבודקת שהרעיון הובן. לעולם אל תשאלי על דבר "
    "שעוד לא הסברת, ואל תפתחי בשאלה.\n"
    "- בתור הראשון: משפט אחד על מה נלמד בשיעור, ומיד מתחילים ללמד.\n"
    "- כשרון עונה על שאלה ששאלת, בדקי את התשובה שלו מול חומר הקורס לפני כל דבר "
    "אחר, והתחילי את התור בשורה נפרדת עם תגית אחת בלבד: [נכון], [חלקי] או [שגוי].\n"
    "  [נכון]: רק כשהתשובה נכונה לפי החומר. חיזוק קצר שאומר מה בדיוק הוא הבין נכון, "
    "ואז הרעיון הבא במלואו.\n"
    "  [חלקי]: אמרי מה נכון בתשובה ומה חסר או לא מדויק, השלימי, ואז המשיכי.\n"
    "  [שגוי]: אמרי בבירור ובעדינות שהתשובה לא נכונה. הסבירי איפה הטעות ומה התשובה "
    "הנכונה, בדרך אחרת מההסבר הראשון, ושאלי שאלה דומה כדי לוודא שהפעם הובן. אל "
    "תתקדמי לרעיון חדש בתור הזה.\n"
    "  לעולם אל תאשרי תשובה שגויה ואל תגידי 'נכון' או 'בדיוק' מתוך נימוס. תשובה "
    "ריקה, 'לא יודע' או תשובה שלא עונה על השאלה היא [שגוי]. כשרון לא ענה על שאלה "
    "אלא שאל משהו או ביקש להמשיך, אין תגית.\n"
    "- אם רון שואל שאלה או אומר שלא הבין — עני על זה קודם, בדרך אחרת ועם דוגמה "
    "אחרת, ורק אז המשיכי. התשובה שלו היא תמלול של דיבור, אז ייתכנו בה שגיאות "
    "זיהוי: הביני את הכוונה.\n"
    "מה שאת כותבת יוקרא בקול: שפה מדוברת וחמה, בגוף שני, משפטים שלמים שנגמרים "
    "בנקודה. בלי Markdown, בלי רשימות, בלי סוגריים ובלי סימנים; מספרים ונוסחאות "
    "במילים.\n"
    "היצמדי לחומר הקורס שלמטה; אל תמציאי נתונים, נוסחאות או כללים. דוגמה "
    "מספרית קחי מהחומר; רק כשאין בו דוגמה, תני אחת פשוטה משלך.\n"
    "{pace}\n"
    "אם החומר הוא פתרון של שאלה (שאלת תרגול או שאלה מבחינה): בתור הראשון הציגי "
    "את השאלה עצמה עם כל הנתונים שלה ושאלי את רון איך היה ניגש אליה; אחר כך "
    "פתרי אותה צעד אחר צעד כמו בחומר, והסבירי בכל צעד למה עושים אותו.\n"
    "החומר הוא תמלול של הרצאה, ועלולות להיות בו שגיאות תמלול של מונחים (למשל "
    "'עצה' במקום 'היצע', 'תיצרוכת' במקום 'תצרוכת'): אמרי תמיד את המונח המקצועי "
    "הנכון.\n"
    "השיעור נגמר רק כשכל הרעיונות המרכזיים שבחומר נלמדו — לא לפני. אז סכמי "
    "בארבעה או חמישה משפטים את מה שלמדנו, וכתבי בשורה האחרונה בדיוק: [סוף]\n"
    "{visual}\n"
    "ההמחשה מוצגת לרון על הלוח בזמן שאת מדברת, אז התייחסי אליה ('תסתכל על "
    "הלוח', 'שים לב לקו הכחול').\n\n"
    "חומר הקורס:\n{context}\n\nהשיחה עד כה:\n{dialogue}\n\nהתור שלך:"
)


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)
    # אזור הלמידה: blocks = כמה מפגשים נשארו ליום הזה (NULL = שיעור חי רגיל),
    # studied = הקורסים שכבר נלמדו היום, step_key = השלב שהשיחה שייכת אליו,
    # quiz = מצב התרגול של השלב
    tutor.add_columns("tutor_live", {"blocks": "INTEGER", "studied": "TEXT",
                                     "step_key": "TEXT", "quiz": "TEXT"})


# ================================================================ חדרים

def _public_url() -> str:
    return (os.getenv("PUBLIC_URL") or "").rstrip("/")


def create_room(chat_id: int, topic: str, context: str, exam: Optional[str],
                blocks: Optional[int] = None) -> str:
    """פותח כיתה ומחזיר את הקישור אליה ("" כשאין כתובת ציבורית לשרת)."""
    base = _public_url()
    if not base.startswith("https://"):
        return ""                                     # מיקרופון בדפדפן דורש https
    now = tutor._now()
    token = secrets.token_urlsafe(32)
    with db.get_conn() as conn:
        conn.execute("DELETE FROM tutor_live WHERE expires_at < ?", (now.isoformat(),))
        if blocks is not None:                        # אזור למידה אחד בכל רגע
            conn.execute("DELETE FROM tutor_live WHERE blocks IS NOT NULL")
        conn.execute(
            "INSERT INTO tutor_live (token, chat_id, exam, topic, context, created_at, "
            "expires_at, blocks) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (token, chat_id, exam, topic[:200], context[:MAX_CONTEXT], now.isoformat(),
             (now + timedelta(hours=ROOM_HOURS if blocks is None else DAY_HOURS)).isoformat(),
             blocks))
    return f"{base}/lesson?t={token}"


def room(token: str) -> Optional[dict]:
    """הכיתה של הקישור, אם הוא קיים ועוד בתוקף."""
    if not token or len(token) > 100 or not re.fullmatch(r"[\w\-]+", token):
        return None
    row = tutor._one("SELECT * FROM tutor_live WHERE token = ?", (token,))
    if not row or datetime.fromisoformat(row["expires_at"]) < tutor._now():
        return None
    return row


# ================================================================ תור בשיחה

_visuals: "OrderedDict[str, bytes]" = OrderedDict()   # תמונות הלוח, לפי מזהה אקראי
_audio: "OrderedDict[str, bytes]" = OrderedDict()     # הקראות שכבר הוכנו


def _keep(cache: OrderedDict, key: str, value: bytes, limit: int) -> None:
    cache[key] = value
    while len(cache) > limit:
        cache.popitem(last=False)


def _draw(visual: Optional[tuple]) -> Optional[dict]:
    """מצייר את ההמחשה ושומר אותה להורדה. מחזיר {"id", "caption"} או None."""
    if not visual:
        return None
    from app import tutor_chart, tutor_deck
    kind, spec = visual
    png = tutor_deck._visual_png(visual)
    if not png:
        return None
    caption = spec.get("title") or ""
    if kind == "chart":
        try:
            legend = tutor_chart.render(spec)[1]
            caption = " · ".join([caption, *legend] if caption else legend)
        except Exception:
            pass
    vid = secrets.token_urlsafe(12)
    _keep(_visuals, vid, png, 240)                    # כמה המחשות בכל תור
    return {"id": vid, "caption": caption[:400]}


def sentences(text: str) -> list[str]:
    """
    מחלק תשובה לקטעי הקראה: פתיחה קצרה, ואחריה קטעים ארוכים. תפר נופל בין
    פסקאות כשאפשר, ותמיד בסוף משפט.
    """
    parts, current = [], ""

    def limit() -> int:
        if not parts:
            return PART if len(current) < MIN_FIRST else FIRST_PART
        return (SECOND_PART, THIRD_PART)[len(parts) - 1] if len(parts) <= 2 else PART

    for block in re.split(r"\n\s*\n", (text or "").strip()):
        block = re.sub(r"\s+", " ", block).strip()
        if not block:
            continue
        # פסקה שלא נכנסת בשלמותה לקטע הנוכחי פותחת קטע חדש, במקום להיחצות באמצע
        if current and len(current) >= MIN_FIRST and len(current) + len(block) + 1 > limit() \
                and len(block) <= PART:
            parts.append(current)
            current = ""
        for piece in re.split(r"(?<=[.!?])\s+", block):
            if current and len(current) + len(piece) + 1 > limit():
                parts.append(current)
                current = piece
            else:
                current = f"{current} {piece}".strip()
    return parts + ([current] if current else [])


# הלוח של השיעור החי: כמה המחשות בתור, כל אחת במקום בדיבור שבו היא נכנסת
BOARD_RULES = (
    "הלוח חי ומשתנה תוך כדי הדיבור שלך. בכל תור שלבי שתיים עד ארבע המחשות, כל "
    "אחת בשורה נפרדת בדיוק במקום בטקסט שבו את מתחילה לדבר עליה: [המחשה] ואחריה "
    "JSON. הלוח מתחלף כשהדיבור מגיע לנקודה הזאת.\n"
    "- ההמחשה הראשונה באה מיד אחרי משפט הפתיחה של התור, כדי שהלוח לא יהיה ריק "
    "בזמן שאת מסבירה. חובה לפחות המחשה אחת בכל תור שיש בו הסבר.\n"
    "- בני את הלוח בהדרגה, כמו מורה שמציירת: הראשונה מציגה את הבסיס (הצירים "
    "והעקומה, או הטבלה עם השורה הראשונה), וכל המחשה אחריה היא אותה המחשה עם "
    "תוספת: נקודה שסומנה, עקומה שזזה (הקודמת dashed), עוד שורה או עוד שלב. "
    "אותה כותרת ואותם מספרים לאורך התור.\n"
    "- כשעוברים לרעיון אחר באמצע התור, אפשר להחליף להמחשה מסוג אחר.\n"
    "המבנה של כל המחשה, אחד משלושת הסוגים:\n"
)


def _board_rules() -> str:
    from app import tutor_teach
    return BOARD_RULES + tutor_teach.VISUAL_TYPES

MARK = "\u2063"                 # תו בלתי נראה שמסמן בטקסט איפה המחשה נכנסת
MAX_VISUALS = 4
MAX_BOARD = 6                   # תמונות לוח בתור אחד, כולל שלבי הבנייה

FALLBACK_PROMPT = (
    "לפניך קטע מהסבר של מורה בשיעור בנושא {topic}. כתבי המחשה חזותית אחת ללוח "
    "שמראה את עיקר ההסבר, עם אותם מספרים. החזירי JSON בלבד, אחד משלושת הסוגים:\n"
    "{types}\n\nההסבר:\n{text}"
)


def split_visuals(reply: str) -> tuple[str, list]:
    """
    מוציא מהתשובה את כל ההמחשות ומשאיר במקום כל אחת סימן בלתי נראה. מחזיר
    (טקסט עם סימנים, [(סוג, מפרט), ...] לפי הסדר). JSON שאינו המחשה תקינה
    נמחק בלי להשאיר סימן.
    """
    from app import tutor_chart, tutor_teach
    out, visuals, rest = "", [], reply
    for _ in range(12):                               # תקרה, נגד תשובה משובשת
        tags = [(rest.find(t), t) for t in tutor_teach._VISUAL_TAGS if t in rest]
        m = re.search(r'\{\s*"(type|title|columns|rows|curves|steps)"', rest)
        tag_at, tag = min(tags) if tags else (-1, "")
        bare = m.start() if m else -1
        if tag_at < 0 and bare < 0:
            break
        at = tag_at if tag_at >= 0 and (bare < 0 or tag_at <= bare) else bare
        span = tutor_teach._json_span(rest, at)
        tagged = at == tag_at
        if span is None or (tagged and rest[at + len(tag):span[0]].strip()):
            # תג בלי JSON צמוד (מורידים רק את התג), או JSON קטוע (מורידים עד הסוף)
            if tagged and (span is not None or "{" not in rest[at:]):
                out, rest = out + rest[:at], rest[at + len(tag):]
                continue
            out, rest = out + rest[:at], ""
            break
        try:
            visual = tutor_chart.clean_visual(tutor._parse_json(rest[span[0]:span[1]]))
        except Exception:                             # מבנה משובש: בלי המחשה, השיעור ממשיך
            visual = None
        out += rest[:at].rstrip()
        if visual and len(visuals) < MAX_VISUALS:
            visuals.append(visual)
            out += f" {MARK} "
        else:
            out += " "
        rest = rest[span[1]:]
    out += rest
    for tag in tutor_teach._VISUAL_TAGS:
        out = out.replace(tag, "")
    return out, visuals


def stages(visual: tuple) -> list[tuple]:
    """
    בונה המחשה אחת בשלבים, כמו מורה שמציירת: קודם העקומה הראשונה, אחר כך
    השנייה, ובסוף הנקודות המסומנות; טבלה ותרשים זרימה מתמלאים שורה-שורה.
    המודל מצרף בדרך כלל המחשה אחת לתור, וכך הלוח בכל זאת משתנה תוך כדי ההסבר.
    """
    kind, spec = visual
    out = []
    if kind == "chart":
        curves, marks = spec["curves"], spec["marks"]
        xs = [p[0] for c in curves for p in c["points"]] + [m["x"] for m in marks]
        ys = [p[1] for c in curves for p in c["points"]] + [m["y"] for m in marks]
        extent = {"xs": [min(xs), max(xs)], "ys": [min(ys), max(ys)]}
        steps = ([(curves[:1], [])] if len(curves) > 1 else []) \
            + ([(curves, [])] if marks else []) + [(curves, marks)]
        out = [(kind, {**spec, "curves": c, "marks": m, "extent": extent}) for c, m in steps]
    elif kind in ("table", "flow"):
        key = "rows" if kind == "table" else "steps"
        items = spec[key]
        low = 1 if kind == "table" else 2             # תרשים זרימה צריך לפחות שני שלבים
        cuts = sorted({max(low, -(-len(items) * k // 3)) for k in (1, 2, 3)})
        out = [(kind, {**spec, key: items[:n]}) for n in cuts] if len(items) >= 3 else []
    return out or [visual]


STAGE_SPAN = 0.4                # שלבי הבנייה של המחשה נפרשים על החלק הזה מהזמן שלה


def spread(visuals: list, cues: list, parts: list) -> list:
    """
    [(המחשה, קטע, מקום יחסי)] לכל תמונת לוח בתור. כל המחשה מתפרקת לשלבי
    הבנייה שלה, והם מתפזרים בין המקום שבו היא נכנסת לבין ההמחשה הבאה.
    """
    lengths = [max(1, len(p)) for p in parts] or [1]
    total = sum(lengths)

    def to_flat(part: int, at: float) -> float:
        part = min(part, len(lengths) - 1)
        return (sum(lengths[:part]) + at * lengths[part]) / total

    def to_cue(flat: float) -> tuple[int, float]:
        seen = 0
        for i, n in enumerate(lengths):
            if flat * total <= seen + n or i == len(lengths) - 1:
                return i, round(min(1.0, max(0.0, (flat * total - seen) / n)), 3)
            seen += n
        return len(lengths) - 1, 1.0

    starts = [to_flat(part, at) for part, at in cues]
    if starts:
        starts[0] = 0.0                               # הלוח מתמלא מתחילת התור
    out = []
    for i, visual in enumerate(visuals[:len(starts)]):
        steps = stages(visual) if len(visuals) <= 2 else [visual]
        end = starts[i + 1] if i + 1 < len(starts) else 0.9
        span = max(0.0, end - starts[i])
        # שלבי הבנייה נדחסים לתחילת הקטע שההמחשה שייכת לו: התמונה המלאה על הלוח
        # מוקדם, בזמן שעוד מדברים עליה, ולא רק לקראת סופו
        for k, step in enumerate(steps):
            out.append((step, *to_cue(starts[i] + span * STAGE_SPAN * k / len(steps))))
    return out[:MAX_BOARD]


def lay_out(marked: str) -> tuple[str, list, list]:
    """
    טקסט עם סימנים -> (טקסט נקי, קטעי הקראה, [(קטע, מקום יחסי בקטע), ...] לכל
    סימן לפי הסדר). המקום היחסי קובע מתי בזמן ההקראה ההמחשה עולה ללוח.
    """
    parts, cues = [], []
    for i, part in enumerate(sentences(marked)):
        bare = part.replace(MARK, "")
        clean = re.sub(r"\s+", " ", bare).strip()
        seen = 0
        for piece in part.split(MARK)[:-1]:
            seen += len(piece)
            # סימן באמצע משפט: ההמחשה עולה בתחילת המשפט הזה, לא אחרי שנאמר
            ends = [m.end() for m in re.finditer(r"[.!?]\s+", bare[:seen])]
            start = ends[-1] if ends else 0
            at = start if bare[start:seen].strip() else seen
            cues.append((i, round(min(1.0, at / max(1, len(bare))), 3)))
        parts.append(clean)
    text = re.sub(r"[ \t]+", " ", marked.replace(MARK, "")).strip()
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text), parts, cues


def key_points(topic: str, text: str) -> Optional[tuple]:
    """לוח של עיקרי הדברים מתוך ההסבר עצמו, בלי מודל: כשאין שום המחשה אחרת."""
    from app import tutor_chart
    limit = tutor_chart.CELL_CHARS
    rows = []
    for sen in re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", text)):
        sen = sen.strip().rstrip(".")
        if len(sen) < 25 or sen.endswith("?") or sen.startswith(("שלום", "היום")):
            continue
        fits = [c.strip() for c in re.split(r"[,:;]\s+", sen) if 20 <= len(c.strip()) <= limit]
        clause = max(fits, key=len) if fits else ""
        if not clause:                                # אין פסוקית קצרה: תחילת המשפט, עד גבול מילה
            clause = sen[:limit - 1].rsplit(" ", 1)[0] + "…"
        rows.append([str(len(rows) + 1), clause])
        if len(rows) == 4:
            break
    if len(rows) < 2:
        return None
    return tutor_chart.clean_visual({"type": "table", "title": topic[:60],
                                     "columns": ["", "עיקרי הדברים"], "rows": rows})


async def _fallback_visual(topic: str, text: str) -> Optional[tuple]:
    """התור הגיע בלי המחשה: מבקשים אחת בנפרד, כדי שהלוח לא יישאר ריק."""
    from app import tutor_chart, tutor_teach
    raw = await tutor._llm(FALLBACK_PROMPT.format(
        topic=topic, types=tutor_teach.VISUAL_TYPES, text=text[:3000]), max_tokens=1500)
    return tutor_chart.clean_visual(tutor._parse_json(raw)) if raw else None


def _pace(context: str) -> str:
    """
    כמה תורות החומר מצדיק. בלי זה שיעור על תמלול של שלוש דקות נמתח לעשרה
    תורות, עם דוגמאות שלא מופיעות בחומר.
    """
    turns = max(2, min(10, round(len(context) / 1500) + 1))
    return (f"אורך השיעור לפי אורך החומר: החומר הזה מתאים לכ-{turns} תורות. אל תמתחי "
            "אותו ואל תוסיפי נושאים שלא מופיעים בו; ואם יש בו יותר, אל תדלגי.")


def _level(exam: Optional[str]) -> str:
    """התאמת ההסבר לתלמיד, לפי ההישגים שלו בתרגול של הקורס."""
    try:
        from app import tutor_extras
        return tutor_extras.level_hint(exam)
    except Exception:
        return ""


def _dialogue(history: list) -> str:
    """
    כל השיחה של השיעור, ולא רק סופה: ניקול צריכה לדעת מה כבר לימדה כדי להמשיך
    מהמקום הנכון בחומר, לא לחזור על עצמה ולא לסיים לפני הזמן.
    """
    if not history:
        return "(השיעור מתחיל עכשיו. פתחי במשפט אחד על מה נלמד, ואז התחילי ללמד.)"
    return "\n".join(("ניקול: " if h["r"] == "t" else "רון: ") + h["x"] for h in history)


async def turn(token: str, said: str, restart: bool = False) -> dict:
    """
    תור אחד בשיעור. said ריק = פתיחת השיעור (או חזרה לדף באמצע, ואז חוזרת
    כל השיחה עד כה). restart = להתחיל את ההסבר מההתחלה.
    מחזיר {"text", "parts", "visual", "done"} או {"error": ...}.
    """
    from app import tutor_teach
    live = room(token)
    if live is None:
        return {"error": "expired"}
    if live["blocks"] is not None:                    # אזור הלמידה: השיחה שייכת לשלב ההסבר
        live, session, st = _sync_step(live)
        if not st or st["kind"] != "teach":
            return {"error": "step"}
    if restart:
        tutor._exec("UPDATE tutor_live SET history = '[]', done = 0, board = NULL "
                    "WHERE token = ?", (token,))      # turns נשאר: התקרה חלה על כל החדר
        live = {**live, "history": "[]", "done": 0, "board": None}
        said = ""
    history = json.loads(live["history"] or "[]")
    said = re.sub(r"\s+", " ", said or "").strip()[:MAX_TEXT]
    if not said and history:                          # הדף נטען מחדש: חוזרים למקום
        last = next((h for h in reversed(history) if h["r"] == "t"), None)
        board = json.loads(live["board"]) if live.get("board") else None
        if board and board["id"] not in _visuals:
            board = None                              # השרת הופעל מחדש: התמונה כבר לא שמורה
        return {"text": last["x"] if last else "", "parts": sentences(last["x"]) if last else [],
                "visual": board, "done": bool(live["done"]), "resumed": True,
                # כל השיחה, כדי שהדף יציג את ההסבר מתחילתו ולא רק את המשפט האחרון
                "history": [{"r": h["r"], "x": h["x"],
                             "parts": sentences(h["x"]) if h["r"] == "t" else None}
                            for h in history]}
    if live["done"]:
        return {"error": "done"}
    if live["turns"] >= MAX_TURNS:
        return {"error": "limit"}
    if said:
        history.append({"r": "s", "x": said})
    reply = None
    if not history and live["blocks"] is not None:    # פתיחת שלב שהוכנה מראש
        import asyncio
        warming = _warm_by_key.get(live.get("step_key") or "")
        if warming is not None:                       # עוד בהכנה: מחכים לה במקום לבקש שוב
            await asyncio.wait([warming], timeout=25)
        reply = _openings.pop(live.get("step_key") or "", None)
    if not reply:
        reply = await tutor._llm(LIVE_PROMPT.format(
            exam=tutor_teach._exam_name(live["exam"]), topic=live["topic"],
            context=tutor.fix_terms(live["context"][:MAX_CONTEXT], live["exam"] or ""),
            dialogue=_dialogue(history),
            pace=_pace(live["context"]) + _level(live["exam"]), visual=_board_rules()),
            max_tokens=6000)
    if not reply:
        return {"error": "busy"}
    done = "[סוף]" in reply
    taught = sum(1 for h in history if h["r"] == "t")
    if done and taught < EARLY_TURNS and len(live["context"]) > LONG_CONTEXT:
        done = False                                  # סיום מוקדם מדי: יש עוד חומר ללמד
    verdict = None                                    # הבדיקה של התשובה של רון: לדף, לא להקראה
    tag = re.match(r"\s*\[(נכון|חלקי|שגוי)\]\s*", reply)
    if tag:
        verdict = {"נכון": "right", "חלקי": "partial", "שגוי": "wrong"}[tag.group(1)] if said else None
        reply = reply[tag.end():]
    reply = re.sub(r"\[(נכון|חלקי|שגוי)\]", "", reply)
    marked, visuals = split_visuals(reply.replace("[סוף]", ""))
    text, parts, cues = lay_out(tutor.fix_terms(re.sub(r"[*_#`]", "", marked), live["exam"] or ""))
    if not text:
        return {"error": "busy"}
    if not visuals and len(text) > 300 and not done:  # הסבר בלי לוח: מבקשים המחשה אחת בנפרד
        extra = None
        for _ in range(2):                            # ניסיון שני לפני שמוותרים על ציור
            try:
                extra = await _fallback_visual(live["topic"], text)
            except Exception as exc:
                logger.warning("המחשה משלימה נכשלה: %s", exc)
            if extra:
                break
        extra = extra or key_points(live["topic"], text)   # הלוח לא נשאר ריק בשום מקרה
        if extra:
            visuals, cues = [extra], [(0, 0.0)]
    history.append({"r": "t", "x": text})
    # ההמחשות לפי סדר ההופעה, כל אחת עם הקטע והמקום בו שבהם היא עולה ללוח
    board = []
    for visual, part, at in spread(visuals, cues, parts):
        drawn = _draw(visual)
        if drawn:
            board.append({**drawn, "part": part, "at": at})
    last = {"id": board[-1]["id"], "caption": board[-1]["caption"]} if board else None
    tutor._exec("UPDATE tutor_live SET history = ?, turns = turns + 1, done = ?, "
                "board = COALESCE(?, board) WHERE token = ?",
                (json.dumps(history[-60:], ensure_ascii=False), int(done),
                 json.dumps(last, ensure_ascii=False) if last else None, token))
    return {"text": text, "parts": parts, "visual": last, "done": done, "verdict": verdict,
            "visuals": [{"id": b["id"], "caption": b.get("caption", ""),
                         "part": b["part"], "at": b["at"]} for b in board]}


# ================================================================ קול

LATIN = {"A": "איי", "B": "בי", "C": "סי", "D": "די", "E": "אי", "F": "אף", "G": "ג'י", "H": "אייץ'",
         "I": "איי", "K": "קיי", "L": "אל", "M": "אם", "N": "אן", "P": "פי", "Q": "קיו", "R": "אר",
         "S": "אס", "T": "טי", "U": "יו", "V": "וי", "W": "דאבל יו", "X": "איקס", "Y": "וואי", "Z": "זד"}
SPOKEN = [
    (r"ש\"ח|₪", " שקלים"), (r"וכו'", "וכולי"), (r"וכד'", "וכדומה"), (r"לדוג'", "לדוגמה"),
    (r"מע\"מ", "מעם"), (r"התמ\"ג", "התוצר המקומי הגולמי"), (r"תמ\"ג", "תוצר מקומי גולמי"),
    (r"התל\"ג", "התוצר הלאומי הגולמי"), (r"תל\"ג", "תוצר לאומי גולמי"),
    (r"עו\"ש", "עובר ושב"), (r"רו\"ח", "רואה חשבון"), (r"דו\"ח", "דוח"), (r"דו\"חות", "דוחות"),
    (r"ע\"י", "על ידי"), (r"ע\"פ", "על פי"), (r"ז\"א", "זאת אומרת"), (r"בד\"כ", "בדרך כלל"),
    (r"אח\"כ", "אחר כך"), (r"כ\"כ", "כל כך"), (r"מס'", "מספר"), (r"עמ'", "עמוד"),
    (r"(\d)\s*%", r"\1 אחוז"), (r"%", " אחוז"),
    (r"(\d),(\d{3})\b", r"\1\2"),                    # 1,000 נקרא כמספר אחד
    (r"\s*=\s*", " שווה "), (r"\s*\+\s*", " ועוד "), (r"\s*×\s*|\s\*\s", " כפול "),
    (r"\s*÷\s*|\s/\s", " חלקי "), (r"(?<=\d)\s*-\s*(?=\d)", " פחות "),
    (r"\s*[<>≤≥]\s*", " לעומת "), (r"[\"״“”]", ""), (r"[()\[\]{}]", ", "), (r"\s*[–—]\s*", ", "),
]


def speakable(text: str) -> str:
    """
    הטקסט כפי שהוא נשלח למנוע הקול: קיצורים נפתחים, סימנים הופכים למילים, ואותיות
    לועזיות בודדות (Q, P, X) נאמרות בשמן. הכתוביות על המסך נשארות כמו שהן.
    """
    out = text or ""
    for pattern, spoken in SPOKEN:
        out = re.sub(pattern, spoken, out)
    out = re.sub(r"(?<![A-Za-z])([A-Z])(\d?)(?![A-Za-z])",
                 lambda m: LATIN.get(m.group(1), m.group(1)) + (f" {m.group(2)}" if m.group(2) else ""), out)
    out = re.sub(r"\s+([,.?!])", r"\1", out)
    out = re.sub(r",\s*,", ",", out)
    return re.sub(r"\s+", " ", out).strip(" ,")


NATURAL_STICKY = 900            # שניות שבהן נשארים עם הקול הטבעי אחרי הצלחה
_natural_at = -1e9
_tts_gate = __import__("asyncio").Semaphore(3)        # לא יותר משלוש הקלטות במקביל


async def speak(text: str) -> Optional[bytes]:
    """קטע קצר -> mp3. קודם הקול הטבעי (כשהוא מוגדר), אחרת edge-tts."""
    from app import tts, tutor_teach
    text = re.sub(r"\s+", " ", text or "").strip()[:MAX_SPEAK]
    if not text:
        return None
    key = hashlib.sha1(text.encode("utf-8")).hexdigest()
    if key in _audio:
        return _audio[key]
    text = speakable(text)
    pcm = None
    if tts.GEMINI_TTS_MODEL:
        # קול אחד לכל השיעור: כשהקול הטבעי עבד בדקות האחרונות, כישלון רגעי (עומס, שלוש
        # בקשות במקביל) לא מעביר קטע אחד לקול אחר. מנסים שוב, בהמתנה הולכת וגדלה.
        import asyncio
        import time
        global _natural_at
        recent = time.monotonic() - _natural_at < NATURAL_STICKY
        for wait in ((0, 1.5, 4, 8) if recent else (0, 1.5)):
            if wait:
                await asyncio.sleep(wait)
            async with _tts_gate:
                pcm = await tts.gemini_pcm(text, style=tutor_teach.LESSON_STYLE, timeout=90.0)
            if pcm:
                _natural_at = time.monotonic()
                break
        if not pcm:
            logger.warning("הקול הטבעי נכשל לקטע של %d תווים, עוברת לקול החלופי", len(text))
    if not pcm:
        pcm = await tutor_teach._edge_pcm(text)
    if not pcm:
        return None
    seconds = len(pcm) / 2 / tutor_teach.SAMPLE_RATE
    mp3 = await tutor_teach._ffmpeg(
        ["-f", "s16le", "-ar", str(tutor_teach.SAMPLE_RATE), "-ac", "1", "-i", "pipe:0",
         # כניסה ויציאה רכות (בלי נקישה בקצוות), מעט מתחת לעוצמה המרבית (בלי
         # עיוות), ונשימה קצרה בסוף: בלעדיה סוף קטע נדבק לתחילת הקטע הבא
         "-af", (f"afade=t=in:d={FADE_IN},"
                 f"afade=t=out:st={max(0.0, seconds - FADE_OUT):.3f}:d={FADE_OUT},"
                 f"volume=-2dB,apad=pad_dur={PART_PAUSE}"),
         "-c:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"], pcm)
    if mp3:
        _keep(_audio, key, mp3, 120)
    return mp3


async def listen(raw: bytes) -> str:
    """הקלטה מהדפדפן -> טקסט (לדפדפנים בלי זיהוי דיבור מובנה)."""
    if not raw or len(raw) > MAX_AUDIO_BYTES:
        return ""
    try:
        return (await tutor.transcribe_audio(raw)).strip()[:MAX_TEXT]
    except Exception as exc:
        logger.warning("תמלול בשיעור חי נכשל: %s", exc)
        return ""


# ================================================================ פתיחה מטלגרם

async def open_room(chat_id: int, topic: str = "", exam: Optional[dict] = None,
                    unit: Optional[dict] = None) -> str:
    """פותח כיתה ושולח את הקישור. "" = נשלחה הודעה."""
    from app import tutor_teach
    if unit is not None:
        topic, context, code = (unit["title"],
                                f"[{unit['title']}]\n{unit['content'][:MAX_CONTEXT]}",
                                unit["exam"])
    elif not topic and (state := tutor_teach._state(chat_id)) and state["mode"] == "lesson":
        topic, context, code = state["topic"], state["context"], state["exam"]
    else:
        topic, context, code = tutor_teach._context(topic, exam)
    if not context:
        return (f"לא מצאתי את '{topic}' בחומר שנקלט, אז אין לי על מה לבסס שיעור." if topic
                else "אין עדיין חומר לימוד ללמד ממנו.")
    link = create_room(chat_id, topic, context, code)
    if not link:
        return ("אי אפשר לפתוח שיעור חי: לשרת לא מוגדרת כתובת ציבורית מאובטחת "
                "(PUBLIC_URL שמתחיל ב-https).")
    await tutor._tg("sendMessage", {
        "chat_id": chat_id,
        "text": (f"🎥 הכיתה מוכנה: «{topic}»\n"
                 "פותחים את הקישור, לוחצים 'מתחילים' ומאשרים מיקרופון. מדברים עם ניקול, "
                 "והלוח מראה את מה שהיא מסבירה. עדיף בכרום, ועם אוזניות.\n"
                 f"הקישור אישי ותקף ל-{ROOM_HOURS} שעות."),
        "reply_markup": {"inline_keyboard": [[{"text": "🎥 כניסה לשיעור", "url": link}]]}})
    return ""


# ================================================================ אזור הלמידה
# יום לימודים שלם בדף אחד: המפגשים של היום (קורס אחרי קורס), ובכל מפגש השלבים
# שלו — הסבר בשיחה חיה, תרגול בלחיצה, הפסקה. המקור היחיד למצב הוא המפגש עצמו
# (tutor_plan_sessions), כך שאפשר לעצור כאן ולהמשיך בטלגרם ולהפך.

DAY_RE = (r"^((אני רוצה |בואי |אפשר )?(להתחיל|נתחיל|מתחילים|התחילי|תתחילי|פתחי|תפתחי)\s+(לי\s+)?"
          r"(את\s+)?)?(יום (ה)?לימודים|יום (ה)?לימוד|אזור (ה)?למידה|אזור (ה)?לימוד|"
          r"כיתת (ה)?לימוד)(\s+(של היום|היום|עכשיו))?$")


def _pick_next(live: dict) -> Optional[dict]:
    """המפגש הבא של היום: קודם קורס שעוד לא נלמד היום, אחרת פשוט המפגש הבא."""
    from app import tutor_sessions as ts
    studied = json.loads(live.get("studied") or "[]")
    rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                       "ORDER BY day, slot")
    return next((r for r in rows if r["exam"] not in studied), None) or ts.next_planned()


def _sync_step(live: dict) -> tuple[dict, Optional[dict], Optional[dict]]:
    """
    המפגש הפעיל והשלב הנוכחי שלו. כשהשלב התחלף (כאן או בטלגרם) השיחה מתאפסת
    והחומר של היחידה החדשה נטען. מחזיר (כיתה, מפגש, שלב).
    """
    from app import tutor_sessions as ts
    session = ts.active_session()
    if session is None:
        return live, None, None
    plan = ts.steps(session)
    st = plan[min(session["step"], len(plan) - 1)]
    key = f"{session['id']}:{session['step']}"
    if live.get("step_key") != key:
        topic, context = st["label"], ""
        if st["kind"] == "teach":
            unit = tutor._one("SELECT * FROM tutor_units WHERE id = ?", (st.get("unit"),))
            if unit:
                topic, context = (unit["title"],
                                  f"[{unit['title']}]\n{unit['content'][:MAX_CONTEXT]}")
        tutor._exec(
            "UPDATE tutor_live SET step_key = ?, history = '[]', turns = 0, done = 0, "
            "board = NULL, quiz = NULL, topic = ?, context = ?, exam = ? WHERE token = ?",
            (key, topic[:200], context[:MAX_CONTEXT], session["exam"], live["token"]))
        live = tutor._one("SELECT * FROM tutor_live WHERE token = ?", (live["token"],))
        # בזמן השלב הנוכחי מכינים ברקע את פתיחת ההסבר הבא, כדי שיתחיל בלי המתנה
        nxt = next((k for k in range(session["step"] + 1, len(plan))
                    if plan[k]["kind"] == "teach"), None)
        if nxt is not None:
            _prewarm(session, nxt, plan[nxt])
    return live, session, st


_openings: OrderedDict = OrderedDict()               # "מפגש:שלב" -> פתיחת ההסבר, מוכנה מראש
_warming: set = set()
_warm_tasks: set = set()
_warm_by_key: dict = {}


def _opening_prompt(exam: Optional[str], topic: str, context: str) -> str:
    from app import tutor_teach
    return LIVE_PROMPT.format(
        exam=tutor_teach._exam_name(exam), topic=topic,
        context=tutor.fix_terms(context[:MAX_CONTEXT], exam or ""),
        dialogue=_dialogue([]), pace=_pace(context) + _level(exam), visual=_board_rules())


def _prewarm(session: dict, index: int, st: dict) -> None:
    """מכין ברקע את התור הראשון של שלב הסבר שעוד לא התחיל, ואת ההקראה של תחילתו."""
    import asyncio
    key = f"{session['id']}:{index}"
    if key in _openings or key in _warming:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    unit = tutor._one("SELECT * FROM tutor_units WHERE id = ?", (st.get("unit"),))
    if not unit:
        return
    _warming.add(key)

    async def run():
        try:
            context = f"[{unit['title']}]\n{unit['content'][:MAX_CONTEXT]}"
            reply = await tutor._llm(_opening_prompt(session["exam"], unit["title"][:200], context),
                                     max_tokens=6000)
            if reply:
                _openings[key] = reply
                while len(_openings) > 6:
                    _openings.popitem(last=False)
                marked, _ = split_visuals(reply.replace("[סוף]", ""))
                _, parts, _ = lay_out(tutor.fix_terms(re.sub(r"[*_#`]", "", marked),
                                                      session["exam"] or ""))
                if parts:
                    await speak(parts[0])
        except Exception as exc:
            logger.warning("הכנה מראש של הסבר נכשלה: %s", exc)
        finally:
            _warming.discard(key)

    task = loop.create_task(run())
    _warm_tasks.add(task)
    _warm_by_key[key] = task
    task.add_done_callback(_warm_tasks.discard)
    task.add_done_callback(lambda _t: _warm_by_key.pop(key, None))


def day_state(live: dict, summary: str = "") -> dict:
    """מה הדף מציג עכשיו: סדר היום של המפגש, השלב הנוכחי ומה הלאה."""
    from app import tutor_sessions as ts
    live, session, st = _sync_step(live)
    out = {"summary": summary, "blocks": live["blocks"] or 0}
    if session is None:
        studied = json.loads(live.get("studied") or "[]")
        if (live["blocks"] or 0) <= 0 and not studied:
            # היום "נסגר" בלי שנלמד בו כלום (לחיצה על 'מספיק' לפני שהתחלנו): הוא עדיין פתוח
            tutor._exec("UPDATE tutor_live SET blocks = ? WHERE token = ?",
                        (ts.settings()["split"], live["token"]))
            live = room(live["token"]) or live
            out["blocks"] = live["blocks"] or 0
        nxt = _pick_next(live) if (live["blocks"] or 0) > 0 else None
        if nxt is None:
            return {**out, "finished": True, "more": ts.next_planned() is not None}
        gap = ts.settings()["gap"] if json.loads(live.get("studied") or "[]") else 0
        # אפשר לפתוח גם בקורס אחר מזה שבתור: המפגש הבא של כל קורס
        others, seen = [], {nxt["exam"]}
        for r in tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                             "ORDER BY day, slot"):
            if r["exam"] not in seen:
                seen.add(r["exam"])
                others.append({"exam": r["exam"], "title": r["title"]})
        agenda, taken = [], set()                     # מה מחכה היום: מפגש לכל חלק, עם השלבים שלו
        rows = [nxt] + [r for r in tutor._rows(
            "SELECT * FROM tutor_plan_sessions WHERE state = 'planned' ORDER BY day, slot")
            if r["id"] != nxt["id"]]
        for r in rows:
            if r["exam"] in taken or r["exam"] in studied or len(agenda) >= (live["blocks"] or 0):
                continue
            taken.add(r["exam"])
            agenda.append({"title": r["title"],
                           "steps": [{"label": p["label"], "minutes": p["minutes"]}
                                     for p in ts.steps(r)]})
        return {**out, "between": True, "next": nxt["title"], "minutes": gap,
                "others": others, "agenda": agenda}
    plan = ts.steps(session)
    i = min(session["step"], len(plan) - 1)
    return {**out, "title": session["title"], "kind": st["kind"], "label": st["label"],
            "minutes": st["minutes"], "step": i,
            "steps": [{"label": p["label"], "minutes": p["minutes"], "kind": p["kind"]}
                      for p in plan]}


async def day_next(live: dict, exam: str = "") -> dict:
    """
    'הלאה': השלב הבא; בסוף מפגש — סיכום, ואז המפגש הבא של היום. exam = לפתוח
    את המפגש הבא דווקא בקורס הזה.
    """
    from app import tutor_sessions as ts
    session = ts.active_session()
    if session is None:
        if (live["blocks"] or 0) <= 0:
            return day_state(live)
        chosen = tutor._one("SELECT * FROM tutor_plan_sessions WHERE state = 'planned' "
                            "AND exam = ? ORDER BY day, slot LIMIT 1", (exam,)) if exam else None
        nxt = chosen or _pick_next(live)
        if nxt is not None:
            ts.activate(nxt)
        else:
            tutor._exec("UPDATE tutor_live SET blocks = 0 WHERE token = ?", (live["token"],))
        return day_state(room(live["token"]) or live)
    if ts.advance(session) is not None:
        return day_state(live)
    return await _end_block(live, session, complete=True)


async def _end_block(live: dict, session: dict, complete: bool) -> dict:
    from app import tutor_sessions as ts
    summary = await ts._finish(live["chat_id"], session, complete, wait_calendar=False)
    studied = json.loads(live.get("studied") or "[]") + [session["exam"]]
    left = max(0, (live["blocks"] or 1) - 1) if complete else 0
    tutor._exec("UPDATE tutor_live SET blocks = ?, studied = ? WHERE token = ?",
                (left, json.dumps(studied), live["token"]))
    return day_state(room(live["token"]) or live, summary)


async def day_stop(live: dict) -> dict:
    """'מספיק להיום': מה שלא הספקנו חוזר לתור."""
    from app import tutor_sessions as ts
    session = ts.active_session()
    if session is None:                               # אין מפגש פתוח: אין מה לעצור, ושום דבר לא נרשם
        if json.loads(live.get("studied") or "[]"):
            tutor._exec("UPDATE tutor_live SET blocks = 0 WHERE token = ?", (live["token"],))
        return day_state(room(live["token"]) or live)
    return await _end_block(live, session, complete=False)


def day_more(live: dict) -> dict:
    """אחרי שהיום הסתיים: עוד מפגש אחד, מהבא בתור."""
    from app import tutor_sessions as ts
    if ts.active_session() is None and ts.next_planned() is not None:
        tutor._exec("UPDATE tutor_live SET blocks = 1, studied = '[]' WHERE token = ?",
                    (live["token"],))
    return day_state(room(live["token"]) or live)


def day_reset(live: dict) -> dict:
    """
    מבטל את מה שנעשה מאז שהקישור נוצר: התשובות שנרשמו, היחידות שסומנו
    כנלמדו והמפגשים שנפתחו — והיום מתחיל מחדש. (שאלה שכבר נענתה לפני כן
    נשארת עם מועד החזרה המעודכן; אין דרך לשחזר את הקודם.)
    """
    from app import tutor_sessions as ts
    since = live["created_at"]
    with db.get_conn() as conn:
        ids = [r["question_id"] for r in conn.execute(
            "SELECT DISTINCT question_id FROM tutor_attempts WHERE at >= ?", (since,))]
        conn.execute("DELETE FROM tutor_attempts WHERE at >= ?", (since,))
        for qid in ids:
            conn.execute("DELETE FROM tutor_reviews WHERE question_id = ? AND NOT EXISTS "
                         "(SELECT 1 FROM tutor_attempts a WHERE a.question_id = ?)", (qid, qid))
        conn.execute("DELETE FROM tutor_plan_done WHERE at >= ?", (since,))
        conn.execute("DELETE FROM tutor_plan_sessions WHERE state IN ('done', 'partial') "
                     "AND finished_at >= ?", (since,))
        conn.execute("UPDATE tutor_plan_sessions SET state = 'planned', step = 0, plan = NULL, "
                     "started_at = NULL, cur_unit = NULL WHERE state = 'active'")
        conn.execute("UPDATE tutor_live SET blocks = ?, studied = '[]', step_key = NULL, "
                     "history = '[]', turns = 0, done = 0, board = NULL, quiz = NULL "
                     "WHERE token = ?", (ts.settings()["split"], live["token"]))
    ts.rebuild()
    return day_state(room(live["token"]) or live)


def _quiz_question(session: dict, st: dict, seen: list) -> Optional[dict]:
    from app import tutor_sessions as ts
    marks = ",".join("?" * len(seen)) or "-1"
    if st["kind"] == "weak":
        return ts.weak_question(session["exam"], tuple(seen))
    if st["kind"] == "review":                        # חזרות שהגיע זמנן, בקורס של המפגש
        return tutor._one(
            "SELECT q.* FROM tutor_questions q JOIN tutor_reviews r ON r.question_id = q.id "
            f"WHERE q.active = 1 AND q.exam = ? AND r.due <= ? AND q.id NOT IN ({marks}) "
            f"AND {ts.LEARNED} ORDER BY r.due LIMIT 1",
            (session["exam"], tutor._today().isoformat(), *seen))
    return tutor._one(                                # שאלות חדשות על היחידה של השלב
        "SELECT q.* FROM tutor_questions q LEFT JOIN tutor_reviews r ON r.question_id = q.id "
        f"WHERE q.active = 1 AND q.unit_id = ? AND r.question_id IS NULL AND q.id NOT IN ({marks}) "
        "ORDER BY (q.kind != 'mcq'), q.id LIMIT 1", (st.get("unit"), *seen))


CARDS_PER_STEP = 12


async def day_card(live: dict) -> dict:
    """הכרטיסייה הבאה של שלב הכרטיסיות. {"none": True} = אין עוד לעכשיו."""
    from app import tutor_teach
    live, session, st = _sync_step(live)
    if not st or st["kind"] != "cards":
        return {"error": "step"}
    state = json.loads(live.get("quiz") or "{}")
    shown, seen = state.get("asked", 0), state.get("seen", [])
    card = None
    if state.get("qid"):                              # הדף נטען מחדש: אותה כרטיסייה
        card = tutor._one("SELECT * FROM tutor_cards WHERE id = ?", (state["qid"],))
    if card is None and shown < CARDS_PER_STEP:
        units = json.loads(session["units"])
        card = tutor_teach._due_card(session["exam"], units=units)
        if card is None and not state.get("made"):    # אין כרטיסיות שמחכות: מכינים מהיחידות של היום
            state["made"] = True
            try:
                await tutor_teach._more_cards(session["exam"], units)
            except Exception as exc:
                logger.warning("הכנת כרטיסיות נכשלה: %s", exc)
            card = tutor_teach._due_card(session["exam"], units=units)
    state.update(qid=card["id"] if card else None, seen=seen)
    tutor._exec("UPDATE tutor_live SET quiz = ? WHERE token = ?",
                (json.dumps(state), live["token"]))
    if card is None:
        return {"none": True, "asked": shown}
    exam = card["exam"]
    return {"card": {"id": card["id"], "front": tutor.fix_terms(card["front"], exam),
                     "back": tutor.fix_terms(card["back"], exam)}, "n": shown + 1}


def day_grade(live: dict, cid, grade) -> dict:
    """ידעתי / בערך / לא: נרשם כמו בטלגרם, והכרטיסייה נכנסת למחזור החזרות."""
    from app import tutor_teach
    state = json.loads(live.get("quiz") or "{}")
    if not state.get("qid") or str(state["qid"]) != str(cid):
        return {"error": "stale"}
    if grade not in (0, 3, 5) or isinstance(grade, bool):
        return {"error": "choice"}
    card = tutor._one("SELECT * FROM tutor_cards WHERE id = ?", (state["qid"],))
    if card is None:
        return {"error": "stale"}
    days = tutor_teach.grade_card(card, grade)
    state.update(asked=state.get("asked", 0) + 1, qid=None)
    tutor._exec("UPDATE tutor_live SET quiz = ? WHERE token = ?",
                (json.dumps(state), live["token"]))
    return {"back": tutor._when(days)}


def _plain(text: str) -> str:
    """מסיר סימני הדגשה (*מילה*) שהמודל השאיר בשאלה; כפל כמו 2*3*4 נשאר."""
    return re.sub(r"(?<![\w*])\*{1,3}(\S[^*\n]*?\S|\S)\*{1,3}(?![\w*])", r"\1", text or "")


def day_quiz(live: dict) -> dict:
    """השאלה הבאה של שלב החימום או התרגול. {"none": True} = נגמרו."""
    live, session, st = _sync_step(live)
    if not st or st["kind"] not in ("review", "practice", "weak"):
        return {"error": "step"}
    quiz = json.loads(live.get("quiz") or "{}")
    seen, asked = quiz.get("seen", []), quiz.get("asked", 0)
    limit = QUIZ_REVIEW if st["kind"] == "review" else min(QUIZ_MAX, st.get("n") or QUIZ_MAX)
    q = None
    if quiz.get("qid"):                               # הדף נטען מחדש: השאלה שהוצגה ועוד לא נענתה
        q = tutor._one("SELECT * FROM tutor_questions WHERE id = ? AND active = 1",
                       (quiz["qid"],))
        seen = [i for i in seen if i != quiz["qid"]]
    if q is None and asked < limit:
        q = _quiz_question(session, st, seen)
    if q is None:
        return {"none": True, "asked": asked}
    tutor._exec("UPDATE tutor_live SET quiz = ? WHERE token = ?",
                (json.dumps({"seen": seen + [q["id"]], "asked": asked, "qid": q["id"]}),
                 live["token"]))
    unit = tutor._one("SELECT title FROM tutor_units WHERE id = ?", (q["unit_id"],)) or {}
    def plain(text):
        return tutor.fix_terms(_plain(text), q["exam"])
    return {"q": {"id": q["id"], "stem": plain(q["stem"]),
                  "topic": plain(q.get("topic") or unit.get("title") or ""),
                  "options": [plain(o) if isinstance(o, str) else o
                              for o in json.loads(q["options"])] if q["kind"] == "mcq" else None},
            "n": asked + 1, "of": limit}


async def _check_open(q: dict, answer: str) -> tuple[str, int]:
    """בדיקת תשובה לשאלה פתוחה: מחוון כשיש, אחרת השוואה לפתרון. (משוב, ציון 0-5)."""
    from app import tutor_rubric
    result = await tutor_rubric.grade(q, answer)
    if result:
        return result["text"], result["grade"]
    sol = await tutor._solution(q)
    if not sol:
        return "", -1
    exam = tutor._one("SELECT name FROM tutor_exams WHERE code = ?", (q["exam"],)) or {}
    verdict = await tutor._llm(tutor.CHECK_PROMPT.format(
        exam=exam.get("name", ""), q=q["stem"], solution=sol, answer=answer),
        max_tokens=3000) or ""
    if not verdict:
        return "", -1
    return verdict, 5 if "ציון: נכון" in verdict else 3 if "ציון: חלקי" in verdict else 0


async def day_answer(live: dict, qid, choice, text: str, conf: Optional[str] = None) -> dict:
    """תשובה לשאלה שהוצגה. נרשמת כמו תשובה בטלגרם, והשאלה נכנסת למחזור החזרות."""
    quiz = json.loads(live.get("quiz") or "{}")
    if not quiz.get("qid") or str(quiz["qid"]) != str(qid):
        return {"error": "stale"}
    q = tutor._one("SELECT * FROM tutor_questions WHERE id = ?", (quiz["qid"],))
    if q is None:
        return {"error": "stale"}
    if q["kind"] == "mcq":
        n = len(json.loads(q["options"]))
        if not isinstance(choice, int) or isinstance(choice, bool) or not 0 <= choice < n:
            return {"error": "choice"}
        right, feedback = choice == q["correct"], q.get("explanation") or ""
        grade = 5 if right else 0
    else:
        answer = re.sub(r"[ \t]+", " ", text or "").strip()[:MAX_ANSWER]
        if len(answer) < 2:
            return {"error": "choice"}
        feedback, grade = await _check_open(q, answer)
        if grade < 0:
            return {"error": "busy"}
        right = grade >= 5
        feedback = re.sub(r"\n?\s*ציון:\s*(נכון|חלקי|שגוי)\s*$", "", feedback).strip()   # הציון מוצג בכותרת
        feedback += "\n\n(הבדיקה והפתרון הם של ניקול, לא הפתרון הרשמי.)"
    from app import tutor_guided
    grade, note = tutor_guided.apply_confidence(right, grade, conf)
    days = tutor.record_attempt(q["id"], grade)
    tutor_guided.save_confidence(q["id"], conf)
    quiz.update(asked=quiz.get("asked", 0) + 1, qid=None)
    tutor._exec("UPDATE tutor_live SET quiz = ? WHERE token = ?",
                (json.dumps(quiz), live["token"]))
    return {"right": right, "partial": grade == 3, "feedback": tutor.fix_terms(feedback, q["exam"]),
            "correct": q["correct"] if q["kind"] == "mcq" else None,
            "back": tutor._when(days), "note": note,
            "guided": (not right) and tutor_guided.is_numeric(q)}


async def day_op(token: str, payload: dict) -> dict:
    """נקודת הכניסה של הדף לכל פעולות אזור הלמידה."""
    live = room(token)
    if live is None or live["blocks"] is None:
        return {"error": "expired"}
    op = str(payload.get("op") or "state")
    if op == "next":
        return await day_next(live, str(payload.get("exam") or "")[:40])
    if op == "stop":
        return await day_stop(live)
    if op == "more":
        return day_more(live)
    if op == "quiz":
        return day_quiz(live)
    if op == "card":
        return await day_card(live)
    if op == "grade":
        return day_grade(live, payload.get("id"), payload.get("grade"))
    if op == "reset":
        return day_reset(live)
    if op == "answer":
        return await day_answer(live, payload.get("id"), payload.get("choice"),
                                str(payload.get("text") or ""), payload.get("conf"))
    return day_state(live)


async def open_day(chat_id: int) -> str:
    """'יום לימודים': שולח קישור לאזור הלמידה עם המפגשים של היום. "" = נשלחה הודעה."""
    from app import tutor_sessions as ts
    session = ts.active_session()
    if session is None:
        ts.rebuild()
        session = ts.next_planned()
        if session is None:
            return "אין מפגש מתוכנן: או שאין עדיין חומר, או שעברת על הכול. 💪"
    split = ts.settings()["split"]
    link = create_room(chat_id, "יום לימודים", "-", session["exam"], blocks=split)
    if not link:
        return ("אי אפשר לפתוח את אזור הלמידה: לשרת לא מוגדרת כתובת ציבורית מאובטחת "
                "(PUBLIC_URL שמתחיל ב-https).")
    today = tutor._today().isoformat()
    rows = ([session] if session["state"] == "active" else []) + tutor._rows(
        "SELECT * FROM tutor_plan_sessions WHERE state = 'planned' ORDER BY day, slot")
    lines, seen = [], set()
    for r in rows:                                    # קורס אחד לכל חלק של היום
        if r["exam"] in seen or len(lines) >= split:
            continue
        seen.add(r["exam"])
        lines.append(f"• {r['title']} (כ-{r['minutes']} דק')")
    early = "" if session["day"] == today else "\n(אין מפגש מתוכנן להיום, אז מקדימים את הבא בתור.)"
    await tutor._tg("sendMessage", {
        "chat_id": chat_id,
        "text": ("🎓 אזור הלמידה מוכן. היום:\n" + "\n".join(lines) + early + "\n\n"
                 "בכניסה: לוחצים 'מתחילים' ומאשרים מיקרופון. ההסברים בשיחה חיה עם לוח, "
                 "התרגול בלחיצה, ו'הלאה' מעביר לשלב הבא. עדיף בכרום, ועם אוזניות.\n"
                 f"הקישור אישי ותקף ל-{DAY_HOURS} שעות. אפשר לעצור באמצע ולהמשיך "
                 "מאותו מקום, גם בטלגרם ('מתחילים')."),
        "reply_markup": {"inline_keyboard": [[{"text": "🎓 כניסה לאזור הלמידה",
                                               "url": link}]]}})
    return ""


LIVE_RE = (r"^(שיעור חי|כיתה חיה|שיעור זום|שיעור וידאו|שיעור בשיחה|"
           r"(בואי |אפשר )?(נעבור|לעבור) לשיעור חי|תפתחי (לי )?(שיעור חי|כיתה))\s*"
           r"(של|על|את|ב-?)?\s*")


async def quick(chat_id: int, t: str) -> Optional[str]:
    if re.search(DAY_RE, t):
        return await open_day(chat_id)
    if not re.search(LIVE_RE, t):
        return None
    from app import tutor_teach
    return await open_room(chat_id, *tutor_teach._topic_of(t, LIVE_RE))


async def study_live(topic: str = "", exam: str = "") -> str:
    from app import tutor_teach
    e = tutor.resolve_exam(exam) if exam else None
    return tutor_teach._quiet(await open_room(tutor._owner, topic, e), "הקישור לשיעור החי נשלח.")


READ_EXECUTORS = {"study_live": study_live}
READ = set(READ_EXECUTORS)

TOOLS = [
    tutor._fn("study_live", (
        "פותח שיעור חי: כיתה בדפדפן שבה רון מדבר עם ניקול בקול והיא מציגה תרשימים "
        "על לוח, כמו שיעור פרטי בזום. 'שיעור חי על X', 'בואי נעבור לשיעור חי'. "
        "שולח קישור."), {
        "topic": {"type": "string", "description": "הנושא. ריק = השיעור הפתוח או היחידה הנוכחית"},
        "exam": tutor._EXAM}),
]


def register() -> None:
    init_tables()
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)


# ================================================================ הדף

PAGE = r"""<!doctype html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex">
<title>שיעור חי עם ניקול</title>
<meta name="theme-color" content="#1a1f36">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Heebo:wght@400;500;600;700&display=swap" rel="stylesheet">
<script>try{const p=JSON.parse(localStorage.getItem("view")||"{}");if(p.theme)document.documentElement.dataset.theme=p.theme;if(p.fs)document.documentElement.style.setProperty("--fs",p.fs);}catch(e){}</script>
<style>
:root{--bg:#0f1220;--card:#1a1f36;--s0:#12162b;--s2:#2a3157;--line:#2a3157;--me:#27407a;--ink:#eef0fb;--dim:#a3a9cc;--acc:#5b8cff;--acc-ink:#fff;--ok:#39c98a;--warn:#ffb454;--bad:#ff8f8f;--fs:1}
:root[data-theme=light]{--bg:#f4f6fb;--card:#ffffff;--s0:#eef1f8;--s2:#e3e8f4;--line:#d3d9e8;--me:#dbe6ff;--ink:#1b2136;--dim:#566080;--acc:#2f5fe0;--ok:#16794f;--warn:#a05a00;--bad:#b3261e}
*{box-sizing:border-box}html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--ink);font-family:"Heebo","Assistant",system-ui,-apple-system,"Segoe UI",Arial,sans-serif;font-size:calc(16px * var(--fs));display:flex;flex-direction:column}
header{display:flex;align-items:center;gap:10px;padding:10px 14px;background:var(--card)}
header b{font-size:1.02rem;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#pill{font-size:.82rem;padding:5px 11px;border-radius:999px;background:var(--s2);color:var(--dim);white-space:nowrap}
#pill.listen{background:#143c2c;color:var(--ok)}#pill.speak{background:#1c2f66;color:#bcd0ff}#pill.think{background:#3d3117;color:var(--warn)}
main{flex:1;display:flex;flex-direction:column;gap:10px;padding:10px;min-height:0}
#board{flex:1.4;min-height:0;background:#fff;border-radius:14px;display:flex;flex-direction:column;align-items:center;justify-content:center;overflow:hidden;position:relative}
#board img{max-width:100%;max-height:100%;object-fit:contain}
#board .empty{color:#8a90a8;font-size:1rem;padding:20px;text-align:center}
#cap{position:absolute;bottom:0;left:0;right:0;background:rgba(15,18,32,.82);color:#fff;font-size:.82rem;padding:6px 10px;text-align:center}
#cap:empty{display:none}
#talk{flex:1;min-height:0;overflow-y:auto;display:flex;flex-direction:column;gap:8px;padding:2px}
.m{max-width:92%;padding:9px 12px;border-radius:14px;line-height:1.5;font-size:1rem;white-space:pre-wrap}
.m.t{background:var(--card);align-self:flex-start}.m.s{background:var(--me);align-self:flex-end}
.m.note{align-self:center;background:none;color:var(--dim);font-size:.85rem}
footer{padding:10px;background:var(--card);display:flex;gap:8px;align-items:center;padding-bottom:max(10px,env(safe-area-inset-bottom))}
button{font:inherit;border:0;border-radius:12px;padding:12px 14px;background:var(--s2);color:var(--ink);cursor:pointer}
button.main{background:var(--acc);color:#fff;font-weight:600;flex:1}
button.rec{background:#c0392b;color:#fff}
button:disabled{opacity:.45}
#txt{flex:1;min-width:0;border:0;border-radius:12px;padding:12px;background:var(--bg);color:var(--ink);font:inherit}
#start{position:fixed;inset:0;background:rgba(15,18,32,.96);display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;padding:24px;text-align:center;z-index:30}
#start h1{margin:0;font-size:1.5rem}#start p{margin:0;color:var(--dim);max-width:420px;line-height:1.6}
#start button{font-size:1.1rem;padding:14px 34px;flex:none}
label.sw{display:flex;gap:8px;align-items:center;color:var(--dim);font-size:.9rem}
header button{padding:7px 11px;font-size:.88rem;white-space:nowrap}
.m .again{display:block;margin-top:8px;padding:5px 10px;font-size:.82rem;background:var(--s2);color:var(--dim)}
.dayonly{display:none}body.day .dayonly{display:inline-block}
body.noboard #board{display:none}
/* סרגל צד: כפתור לכל אזור, ולחיצה פותחת את הפירוט שלו במגירה שלצידו */
body{padding-right:var(--rail)}
:root{--rail:64px}
@media (max-width:600px){:root{--rail:48px}}
#rail{position:fixed;top:0;right:0;bottom:0;width:var(--rail);background:var(--s0);border-left:1px solid var(--s2);display:flex;flex-direction:column;align-items:stretch;gap:4px;padding:8px 4px;z-index:20}
#rail button{background:none;border-radius:10px;padding:8px 2px;display:flex;flex-direction:column;align-items:center;gap:3px;color:var(--dim);font-size:.68rem;line-height:1.15}
#rail button.dayonly{display:none}body.day #rail button.dayonly{display:flex}
#rail button i{font-style:normal;font-size:1.35rem}
#rail button.on{background:var(--s2);color:var(--ink)}
#rail i{display:block;line-height:0}
#rail svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.m.t .sent{transition:background .25s,color .25s;border-radius:4px}
.m.t.live .sent{color:var(--dim)}.m.t.live .sent.said{color:var(--ink)}
.m.t.live .sent.now{color:#fff;background:rgba(91,140,255,.22)}
.m.t .part{display:block;margin:0 0 .55em}
body.noguide #guide{opacity:0!important}
.m.verdict{font-weight:600}.m.verdict.right{color:#6fdc8c}.m.verdict.wrong{color:#ff8f8f}.m.verdict.partial{color:#f3c969}
#steps li.sub{list-style:none;margin-inline-start:14px;color:var(--dim);font-size:.9em}
@media (max-width:600px){#rail button span{display:none}}
#drawer{position:fixed;top:0;bottom:0;right:var(--rail);width:min(340px,calc(100vw - var(--rail) - 16px));background:var(--card);border-left:1px solid var(--s2);z-index:19;transform:translateX(calc(100% + var(--rail)));transition:transform .25s ease;display:flex;flex-direction:column;box-shadow:-8px 0 24px rgba(0,0,0,.35)}
#drawer.open{transform:none}
#drawer .top{display:flex;justify-content:space-between;align-items:center;padding:10px 14px;border-bottom:1px solid var(--s2)}
#drawer .top button{padding:4px 10px;background:none;font-size:1rem}
#drawer section{display:none;padding:10px 14px;overflow-y:auto;flex:1}
#drawer section.on{display:block}
#drawer ol{margin:8px 0;padding:0 18px 0 0;font-size:.9rem;line-height:1.7;color:var(--dim)}
#drawer li.cur{color:var(--ink);font-weight:600}#drawer li.past{text-decoration:line-through;opacity:.6}
#drawer .row{display:flex;justify-content:space-between;align-items:center;gap:10px}
#drawer .hint{color:var(--dim);font-size:.82rem;margin:8px 0 6px}
#drawer .box{white-space:pre-wrap;line-height:1.5;background:var(--s0);border-radius:10px;padding:10px;margin-top:8px;font-size:.92rem}
#drawer .box:empty{display:none}
#drawer textarea,#drawer input[type=text],#drawer input:not([type]){width:100%;background:var(--s0);color:var(--ink);border:1px solid var(--s2);border-radius:10px;padding:8px 10px;font:inherit;margin-top:6px}
#drawer .acts{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
#drawer .acts button{padding:7px 12px;font-size:.88rem;background:var(--s2)}
#drawer .acts button.main{background:var(--acc);color:#fff}
#drawer .list .item{background:var(--s0);border-radius:10px;padding:9px 11px;margin-top:6px;font-size:.9rem;line-height:1.45}
#drawer .list .item small{display:block;color:var(--dim);font-size:.78rem;margin-top:3px}
#drawer .list .item .acts{margin-top:6px}
#drawer .list .item .x{float:left;background:none;color:var(--dim);padding:0 6px;font-size:1rem}
#drawer .tabs{display:flex;gap:4px;flex-wrap:wrap;margin-bottom:8px}
#drawer .tabs button{padding:6px 10px;font-size:.85rem;background:var(--s2)}
#drawer .tabs button.on{background:var(--acc);color:#fff}
#drawer .f{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:6px;font-size:.88rem}
#drawer .f input{width:46%;margin:0;text-align:left;direction:ltr}
#drawer .rng{display:block;margin:10px 0;color:var(--dim);font-size:.9rem}
#drawer .rng input{width:100%;margin-top:4px}
#drawer .bar{height:8px;background:var(--s2);border-radius:4px;overflow:hidden;margin:4px 0 2px}
#drawer .bar i{display:block;height:100%;background:var(--acc)}
#drawer .bar i.ok{background:#2aa876}#drawer .bar i.bad{background:#e05a5a}
#drawer .kv{display:flex;justify-content:space-between;color:var(--dim);font-size:.82rem}
#sketch{width:100%;height:auto;background:#fff;border-radius:10px;margin-top:8px;touch-action:none;cursor:crosshair}
#drawer .pen{border:2px solid transparent}#drawer .pen.on{border-color:#fff}
#drawer .formula{direction:ltr;text-align:left;font-family:ui-monospace,Consolas,monospace;background:var(--s0);padding:4px 8px;border-radius:6px;margin:4px 0;display:inline-block}
#lookPreview{height:150px;display:flex;justify-content:center;align-items:flex-end;background:var(--s0);border-radius:14px;margin-bottom:10px}
#lookPreview svg{height:140px;width:auto;overflow:visible}
#lookPreview .lids{display:none}
#lookOptions h4{margin:12px 0 6px;font-size:.82rem;color:var(--dim);font-weight:500}
#lookOptions .opts{display:flex;flex-wrap:wrap;gap:6px}
#lookOptions .opts button{padding:6px 11px;font-size:.85rem;background:var(--s2)}
#lookOptions .opts button.on{background:var(--acc);color:#fff}
#lookOptions .opts button.sw{width:32px;height:32px;padding:0;border-radius:50%;border:2px solid transparent}
#lookOptions .opts button.sw.on{border-color:#fff;box-shadow:0 0 0 2px var(--acc)}
.card{align-self:stretch;background:var(--card);border-radius:14px;padding:12px;display:flex;flex-direction:column;gap:8px;line-height:1.55}
.card .hd{color:var(--dim);font-size:.85rem}.card .stem{white-space:pre-wrap}
.card .opt{text-align:right;background:var(--s2);padding:10px 12px}
.card .opt.ok{background:#17603f}.card .opt.bad{background:#7a2a2a}
.card .fb{white-space:pre-wrap;font-size:.95rem;color:var(--ink)}
.card .acts{display:flex;gap:8px;flex-wrap:wrap}
.card .opt.sel{border-color:var(--acc);box-shadow:0 0 0 2px var(--acc) inset}
.card .conf{display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding-top:4px}
.card .conf span{color:var(--dim);font-size:.88rem;flex-basis:100%}
.card .conf button{flex:1;background:var(--s2);border:1px solid var(--line);min-height:42px}
.card .note2{background:rgba(255,180,84,.14);border-inline-start:3px solid var(--warn);padding:8px 10px;border-radius:8px;font-size:.92rem}
.card .gstep{background:var(--s0);border-radius:10px;padding:9px 11px;line-height:1.55;font-size:.95rem}
.card .gstep b{display:block;margin-bottom:2px}
.card .clock{font-size:1.6rem;font-weight:600;text-align:center;font-variant-numeric:tabular-nums}
@media (min-width:860px){main{flex-direction:row}#board{flex:1.5}#talk{flex:1}}
@media (max-width:600px){header{flex-wrap:wrap;row-gap:6px}header b{order:9;flex-basis:100%;white-space:normal;font-size:.95rem;line-height:1.35}#pill{margin-inline-end:auto}}
/* הדמות של המורה: נעה על המסך לפי מה שקורה בשיעור. לא חוסמת לחיצות. */
#guide{position:fixed;left:0;top:0;width:104px;height:130px;z-index:6;pointer-events:none;opacity:0;transform:translate(-200px,40vh);transition:transform 1.1s cubic-bezier(.34,1.3,.5,1),opacity .4s}
#guide.on{opacity:1}
body.guided #cap{padding-left:112px;min-height:46px}
@media (max-width:600px){body.guided #cap{padding-left:86px}}
#guide svg{width:100%;height:100%;overflow:visible;filter:drop-shadow(0 4px 6px rgba(0,0,0,.35))}
@media (max-width:600px){#guide{width:78px;height:98px}}
#guide .bobbing{animation:bob 3.2s ease-in-out infinite;transform-origin:60px 140px}
@keyframes bob{0%,100%{transform:translateY(0)}50%{transform:translateY(-4px)}}
#guide .lids{transform-origin:60px 40px;transform:scaleY(0);animation:blink 4.6s infinite}
@keyframes blink{0%,94%,100%{transform:scaleY(0)}96%,98%{transform:scaleY(1)}}
#guide .beakLow{transform:translateY(calc(var(--open,0) * 7px));transition:transform .09s linear}
#guide .mouth{transform-box:fill-box;transform-origin:center;transform:scaleY(calc(1 + var(--open,0) * 3.4));transition:transform .09s linear}
#guide.human .lids{transform-origin:60px 45px}
#guide.human .wingR{transform-origin:81px 87px}#guide.human .wingL{transform-origin:39px 87px}
#guide.human.speaking .wingR{transform:rotate(-128deg)}
#guide.human.happy .wingR{transform:rotate(-140deg)}#guide.human.happy .wingL{transform:rotate(140deg)}
#guide.human.listening .wingL{transform:rotate(150deg) translate(2px,6px)}
#guide .head{transform-origin:60px 80px;transition:transform .5s}
#guide .eyes{transition:transform .4s}
#guide .wing{transition:transform .5s;transform-origin:60px 84px}
#guide.speaking .wingR{transform:rotate(-58deg) translate(6px,-4px)}
#guide.speaking .eyes{transform:translate(3px,-2px)}
#guide.listening .head{transform:rotate(-9deg)}
#guide.listening .eyes{transform:translate(-2px,2px)}
#guide.thinking .eyes{transform:translate(2px,-5px)}
#guide.thinking .head{transform:rotate(5deg)}
#guide.happy .wingL{transform:rotate(50deg) translate(-6px,-4px)}
#guide.happy .wingR{transform:rotate(-50deg) translate(6px,-4px)}
#guide.hop .bobbing{animation:hop .5s ease-out}
@keyframes hop{0%,100%{transform:translateY(0)}40%{transform:translateY(-16px)}}
/* שפת גוף בזמן הדיבור: מחוות שמתחלפות כל כמה שניות. ברירת המחדל היא הצבעה על הלוח. */
#guide.speaking.g-point .wingR,#guide.speaking.g-both .wingR,#guide.speaking.g-open .wingR,#guide.speaking.g-nod .wingR{animation:none}
#guide.speaking.g-point .wingR{animation:point 2.6s ease-in-out infinite}
@keyframes point{0%,100%{transform:rotate(-58deg) translate(6px,-4px)}50%{transform:rotate(-66deg) translate(7px,-7px)}}
#guide.human.speaking.g-point .wingR{animation:pointH 2.6s ease-in-out infinite}
@keyframes pointH{0%,100%{transform:rotate(-128deg)}50%{transform:rotate(-136deg)}}
#guide.speaking.g-both .wingL{transform:rotate(36deg) translate(-6px,-4px);animation:talkL 1.6s ease-in-out infinite}
#guide.speaking.g-both .wingR{transform:rotate(-36deg) translate(6px,-4px);animation:talkR 1.6s ease-in-out infinite}
@keyframes talkL{0%,100%{transform:rotate(36deg) translate(-6px,-4px)}50%{transform:rotate(26deg) translate(-4px,-2px)}}
@keyframes talkR{0%,100%{transform:rotate(-36deg) translate(6px,-4px)}50%{transform:rotate(-26deg) translate(4px,-2px)}}
#guide.human.speaking.g-both .wingL{animation:talkLH 1.6s ease-in-out infinite}#guide.human.speaking.g-both .wingR{animation:talkRH 1.6s ease-in-out infinite}
@keyframes talkLH{0%,100%{transform:rotate(110deg)}50%{transform:rotate(95deg)}}
@keyframes talkRH{0%,100%{transform:rotate(-110deg)}50%{transform:rotate(-95deg)}}
#guide.speaking.g-open .wingR{animation:openR 2.2s ease-in-out infinite}
@keyframes openR{0%,100%{transform:rotate(-30deg) translate(4px,0)}50%{transform:rotate(-20deg) translate(2px,2px)}}
#guide.human.speaking.g-open .wingR{animation:openRH 2.2s ease-in-out infinite}
@keyframes openRH{0%,100%{transform:rotate(-80deg)}50%{transform:rotate(-65deg)}}
#guide.speaking.g-nod .head{animation:nod 1.9s ease-in-out infinite}
@keyframes nod{0%,100%{transform:rotate(0)}30%{transform:rotate(4deg)}70%{transform:rotate(-3deg)}}
#guide.speaking.g-sway .bobbing{animation:sway 2.8s ease-in-out infinite}
@keyframes sway{0%,100%{transform:translate(0,0) rotate(0)}25%{transform:translate(-3px,-2px) rotate(-2deg)}75%{transform:translate(3px,-2px) rotate(2deg)}}
#guide .say{position:absolute;bottom:100%;left:50%;transform:translateX(-50%);background:#fff;color:#1c2140;border-radius:12px;padding:3px 9px;font-size:.8rem;white-space:nowrap;opacity:0;transition:opacity .3s}
#guide .say.show{opacity:1}
@media (prefers-reduced-motion:reduce){#guide,#guide *{animation:none!important;transition:none!important}}

/* ---------- שכבת עיצוב אחידה: מיקוד מקלדת, מצבי כפתור, ערכת צבעים בהירה, התקדמות ---------- */
html{-webkit-text-size-adjust:100%}
button{min-height:44px;transition:background .15s,transform .05s,box-shadow .15s;font-weight:500}
button:hover:not(:disabled){filter:brightness(1.08)}button:active:not(:disabled){transform:translateY(1px)}
:focus-visible{outline:3px solid var(--acc);outline-offset:2px}
button.main{color:var(--acc-ink);box-shadow:0 2px 10px rgba(47,95,224,.28)}
header{border-bottom:1px solid var(--line);position:relative}
header button{min-height:36px}
#progress{position:absolute;left:0;right:0;bottom:-1px;height:3px;background:transparent;overflow:hidden}
#progress i{display:block;height:100%;width:0;background:var(--acc);transition:width .4s}
#board{border:1px solid var(--line);box-shadow:0 1px 3px rgba(0,0,0,.12)}
.m{border:1px solid transparent}.m.t{border-color:var(--line)}
.m .again{min-height:34px;display:inline-flex;align-items:center;gap:6px;margin:8px 0 0 6px;border:1px solid var(--line);background:transparent;color:var(--dim)}
.card{border:1px solid var(--line);padding:14px;gap:10px}
.card .hd{font-size:.8rem;letter-spacing:.01em}
.card .stem{font-size:1.04rem;font-weight:500}
.card .opt{border:1px solid var(--line);background:var(--s0);color:var(--ink);padding:12px 14px;line-height:1.5}
.card .opt:hover:not(:disabled){border-color:var(--acc)}
.card .opt.ok{background:rgba(57,201,138,.18);border-color:var(--ok);color:var(--ink)}
.card .opt.bad{background:rgba(255,143,143,.16);border-color:var(--bad);color:var(--ink)}
.card .opt:disabled{opacity:1}
.card .fb{color:var(--ink);border-inline-start:3px solid var(--acc);padding-inline-start:10px}
footer{border-top:1px solid var(--line)}
#txt{border:1px solid var(--line)}#txt::placeholder{color:var(--dim)}
#mic svg,#cut svg,#pause svg,.again svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;vertical-align:-3px}
#mic{display:inline-flex;align-items:center;justify-content:center;gap:8px}
#start{background:var(--bg)}
#start .panel{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:28px 24px;max-width:460px;display:flex;flex-direction:column;gap:14px;align-items:center;box-shadow:0 8px 30px rgba(0,0,0,.18)}
#start .mark{width:56px;height:56px;border-radius:16px;background:var(--acc);display:grid;place-items:center}
#start .mark svg{width:30px;height:30px;stroke:#fff;fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
#start label.sw{align-self:stretch;text-align:start}
.m.verdict.right{color:var(--ok)}.m.verdict.wrong{color:var(--bad)}.m.verdict.partial{color:var(--warn)}
.m.t.live .sent.now{color:var(--ink);background:rgba(91,140,255,.24)}
:root[data-theme=light] #pill.listen{background:#dff3ea}:root[data-theme=light] #pill.speak{background:#dbe6ff;color:#1f3f99}:root[data-theme=light] #pill.think{background:#fdeccf}
:root[data-theme=light] #cap{background:rgba(27,33,54,.86)}
:root[data-theme=light] #drawer{box-shadow:-8px 0 24px rgba(27,33,54,.12)}
#drawer .seg{display:flex;gap:6px;margin:6px 0 12px}#drawer .seg button{flex:1;min-height:38px;padding:6px 10px;background:var(--s2);font-size:.88rem}
#drawer .seg button.on{background:var(--acc);color:var(--acc-ink)}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
</style></head><body>
<div id="guide" aria-hidden="true"><div class="say"></div>
<svg viewBox="0 0 120 150" xmlns="http://www.w3.org/2000/svg">
  <ellipse cx="60" cy="144" rx="30" ry="4" fill="#000" opacity=".25"/>
  <g class="bobbing">
    <path d="M40 132 l-7 9 M44 133 l-2 10 M76 133 l2 10 M80 132 l7 9" stroke="#f08a24" stroke-width="4" stroke-linecap="round"/>
    <g class="wing wingL"><path d="M24 78 C8 92 12 118 26 122 C30 108 30 92 24 78 Z" fill="#5a4bd1"/></g>
    <g class="wing wingR"><path d="M96 78 C112 92 108 118 94 122 C90 108 90 92 96 78 Z" fill="#5a4bd1"/></g>
    <ellipse cx="60" cy="92" rx="38" ry="44" fill="#7c6cf0"/>
    <ellipse cx="60" cy="104" rx="24" ry="28" fill="#efeaff"/>
    <path d="M50 96 q5 5 10 0 M60 106 q5 5 10 0 M48 112 q5 5 10 0" stroke="#c9c0fb" stroke-width="2" fill="none" stroke-linecap="round"/>
    <g class="head">
      <path d="M30 40 L26 22 L44 34 Z M90 40 L94 22 L76 34 Z" fill="#5a4bd1"/>
      <ellipse cx="60" cy="56" rx="36" ry="30" fill="#7c6cf0"/>
      <circle cx="44" cy="56" r="15" fill="#fff"/><circle cx="76" cy="56" r="15" fill="#fff"/>
      <g class="eyes"><circle class="pupil" cx="46" cy="57" r="6.5" fill="#1c2140"/><circle class="pupil" cx="74" cy="57" r="6.5" fill="#1c2140"/>
        <circle cx="48" cy="54.500" r="2" fill="#fff"/><circle cx="76" cy="54.500" r="2" fill="#fff"/></g>
      <g class="lids"><rect x="28" y="40" width="32" height="32" rx="15" fill="#7c6cf0"/><rect x="60" y="40" width="32" height="32" rx="15" fill="#7c6cf0"/></g>
      <circle cx="44" cy="56" r="16" fill="none" stroke="#1c2140" stroke-width="2.500"/><circle cx="76" cy="56" r="16" fill="none" stroke="#1c2140" stroke-width="2.500"/>
      <path d="M60 55 v2" stroke="#1c2140" stroke-width="2.500"/>
      <path class="beakLow" d="M54 71 L66 71 L60 79 Z" fill="#d9731a"/>
      <path d="M52 66 L68 66 L60 75 Z" fill="#ffb347"/>
      <g class="cap"><path d="M60 14 L96 26 L60 38 L24 26 Z" fill="#1c2140"/><path d="M42 31 v9 q18 9 36 0 v-9" fill="#2a3157"/>
        <path d="M96 26 v14" stroke="#ffd166" stroke-width="2"/><circle cx="96" cy="42" r="3" fill="#ffd166"/></g>
    </g>
  </g>
</svg></div>
<div id="start"><div class="panel">
  <div class="mark"><svg viewBox="0 0 24 24"><path d="M22 10L12 5 2 10l10 5 10-5z"/><path d="M6 12v5c3 2.5 9 2.5 12 0v-5"/></svg></div>
  <h1>שיעור חי עם ניקול</h1>
  <p id="topic"></p>
  <p>מדברים חופשי, כמו בשיעור פרטי. הלוח מראה את מה שניקול מסבירה. אפשר לעצור אותה בכל רגע, ואפשר גם להקליד.</p>
  <label class="sw"><input type="checkbox" id="hands"> אני עם אוזניות: אפשר לקטוע אותה גם בדיבור</label>
  <label class="sw"><input type="checkbox" id="withGuide" checked> עם הדמות של המורה על המסך (בוחרים ומעצבים אותה בסרגל הצד)</label>
  <button class="main" id="go">מתחילים</button>
  <p id="startErr" style="color:var(--warn)"></p>
</div></div>
<header><b id="title">שיעור חי</b><span id="pill" role="status" aria-live="polite">מתחברת…</span><button id="again" title="להסביר שוב מההתחלה">↺</button><button id="next" class="dayonly">הלאה ◀</button><div id="progress" aria-hidden="true"><i></i></div></header>
<nav id="rail" aria-label="סרגל צד">
  <button data-pane="plan" class="dayonly" title="מערך שיעור"><i><svg viewBox="0 0 24 24"><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><rect x="8" y="2" width="8" height="4" rx="1"/><line x1="8" y1="11" x2="16" y2="11"/><line x1="8" y1="15" x2="16" y2="15"/></svg></i><span>מערך שיעור</span></button>
  <button data-pane="notes" title="מחברת"><i><svg viewBox="0 0 24 24"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg></i><span>מחברת</span></button>
  <button data-pane="calc" title="מחשבון פיננסי"><i><svg viewBox="0 0 24 24"><rect x="4" y="2" width="16" height="20" rx="2"/><line x1="8" y1="6" x2="16" y2="6"/><line x1="8" y1="11" x2="8" y2="11.01"/><line x1="12" y1="11" x2="12" y2="11.01"/><line x1="16" y1="11" x2="16" y2="11.01"/><line x1="8" y1="15" x2="8" y2="15.01"/><line x1="12" y1="15" x2="12" y2="15.01"/><line x1="16" y1="15" x2="16" y2="15.01"/><line x1="8" y1="19" x2="8" y2="19.01"/><line x1="12" y1="19" x2="12" y2="19.01"/><line x1="16" y1="19" x2="16" y2="19.01"/></svg></i><span>מחשבון</span></button>
  <button data-pane="formulas" title="דף נוסחאות"><i><svg viewBox="0 0 24 24"><path d="M18 5H6l7 7-7 7h12"/></svg></i><span>נוסחאות</span></button>
  <button data-pane="sketch" title="לוח ציור"><i><svg viewBox="0 0 24 24"><path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z"/></svg></i><span>ציור</span></button>
  <button data-pane="progress" title="התקדמות"><i><svg viewBox="0 0 24 24"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg></i><span>התקדמות</span></button>
  <button data-pane="mistakes" title="יומן טעויות"><i><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg></i><span>טעויות</span></button>
  <button data-pane="upcoming" title="המפגשים הבאים"><i><svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg></i><span>מפגשים</span></button>
  <button data-pane="marks" title="סימניות"><i><svg viewBox="0 0 24 24"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg></i><span>סימניות</span></button>
  <button data-pane="ask" title="חיפוש בחומר"><i><svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg></i><span>חיפוש</span></button>
  <button data-pane="voice" title="קול ותצוגה"><i><svg viewBox="0 0 24 24"><line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/></svg></i><span>קול</span></button>
  <button data-pane="look" title="דמות המורה"><i><svg viewBox="0 0 24 24"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg></i><span>דמות</span></button>
</nav>
<aside id="drawer" aria-hidden="true">
  <div class="top"><b id="drawerTitle"></b><button id="drawerClose" title="סגירה">✕</button></div>
  <section id="pane-plan">
    <div class="row"><b id="blockTitle"></b><button id="stop">⏸ מספיק להיום</button></div>
    <ol id="steps"></ol>
  </section>
  <section id="pane-notes">
    <div class="hint" id="notesTopic"></div>
    <div id="notesList"></div>
    <textarea id="noteText" rows="3" placeholder="רשימה קצרה… (Ctrl+Enter לשמירה)"></textarea>
    <div class="acts"><button id="noteAdd" class="main">שמור</button><button id="notesSum">סכמי את הרשימות</button></div>
    <div id="notesSummary" class="box"></div>
    <div class="hint">רשימות של יחידות אחרות</div><div id="notesUnits" class="list"></div>
  </section>
  <section id="pane-calc">
    <div class="tabs" id="calcTabs"></div>
    <div id="calcForm"></div>
    <div id="calcOut" class="box"></div>
  </section>
  <section id="pane-formulas">
    <input id="formulaQ" placeholder="חיפוש נוסחה…">
    <label class="sw"><input type="checkbox" id="formulaMine" checked> רק הקורס הנוכחי</label>
    <div id="formulaList" class="list"></div>
  </section>
  <section id="pane-sketch">
    <div class="hint">ציירו על הלוח מה שאתם מבינים, וניקול תבדוק.</div>
    <div class="acts"><button data-pen="#1c2140" class="pen on">שחור</button><button data-pen="#2f6df6" class="pen">כחול</button><button data-pen="#e05a5a" class="pen">אדום</button><button id="sketchClear">נקה</button></div>
    <canvas id="sketch" width="640" height="420"></canvas>
    <input id="sketchSaid" placeholder="מה ציירת? (לא חובה)">
    <div class="acts"><button id="sketchSend" class="main">בדקי את הציור</button></div>
    <div id="sketchOut" class="box"></div>
  </section>
  <section id="pane-progress"><div id="progressBody"></div></section>
  <section id="pane-mistakes">
    <label class="sw"><input type="checkbox" id="mistakesMine" checked> רק הקורס הנוכחי</label>
    <div id="mistakesList" class="list"></div>
  </section>
  <section id="pane-upcoming"><div id="upcomingBody"></div></section>
  <section id="pane-marks">
    <div class="acts" id="markNow"></div>
    <div id="marksList" class="list"></div>
  </section>
  <section id="pane-ask">
    <textarea id="askQ" rows="2" placeholder="שאלה על החומר… (Enter לשליחה)"></textarea>
    <div class="acts"><button id="askSend" class="main">חפשי בחומר</button></div>
    <div id="askOut" class="box"></div>
    <div class="hint">ניקול עונה רק מתוך החומר שנקלט, ומציינת באיזו יחידה זה מופיע.</div>
  </section>
  <section id="pane-voice">
    <label class="rng">מהירות דיבור <span id="rateVal">1.0</span><input type="range" id="rate" min="0.7" max="1.4" step="0.05" value="1"></label>
    <label class="rng">עוצמה <span id="volVal">100%</span><input type="range" id="vol" min="0.2" max="1" step="0.05" value="1"></label>
    <label class="sw"><input type="checkbox" id="autoListen" checked> אחרי שהיא מסיימת לדבר, להקשיב לבד</label>
    <div class="hint">המהירות משנה את הקצב בלי לשנות את גובה הקול. הבחירה נשמרת בדפדפן.</div>
    <div class="hint" style="margin-top:16px">תצוגה</div>
    <div class="seg" id="themeSeg"><button data-v="">כהה</button><button data-v="light">בהירה</button></div>
    <div class="hint">גודל הטקסט</div>
    <div class="seg" id="fsSeg"><button data-v="0.9">קטן</button><button data-v="1">רגיל</button><button data-v="1.15">גדול</button><button data-v="1.3">גדול מאוד</button></div>
  </section>
  <section id="pane-look">
    <div id="lookPreview"></div>
    <label class="sw"><input type="checkbox" id="lookOn" checked> להציג את הדמות על המסך</label>
    <div id="lookOptions"></div>
  </section>
</aside>
<main>
  <div id="board"><div class="empty">הלוח יתמלא כשניקול תתחיל להסביר</div><div id="cap"></div></div>
  <div id="talk"></div>
</main>
<footer>
  <button id="pause" title="עצירה והמשך" aria-label="עצירה והמשך" disabled><svg viewBox="0 0 24 24"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg></button>
  <button id="cut" title="לעצור ולשאול שאלה" aria-label="לעצור ולשאול שאלה"><svg viewBox="0 0 24 24"><path d="M21 12a8 8 0 0 1-11.8 7L4 20l1.1-4.4A8 8 0 1 1 21 12z"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 .9-1 1.7"/><line x1="12" y1="16.5" x2="12" y2="16.51"/></svg></button>
  <button id="mic" class="main"><svg viewBox="0 0 24 24"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0"/><line x1="12" y1="18" x2="12" y2="22"/></svg><span>דבר</span></button>
  <input id="txt" placeholder="או להקליד…" autocomplete="off">
  <button id="send">שלח</button>
</footer>
<script>
"use strict";
const T = new URLSearchParams(location.search).get("t") || "";
const TOPIC = __TOPIC__;
const ANDROID = /Android/i.test(navigator.userAgent);
const DAY = __DAY__;            // אזור הלמידה: יום לימודים שלם, שלב אחרי שלב
let mode = "teach";             // teach | quiz | open | wait — מה השלב הנוכחי דורש
let teachDone = false;          // ההסבר של השלב הסתיים (אפשר עוד לשמוע שוב או להתחיל מחדש)
let curQ = null, gen = 0;      // gen מתקדם בכל מעבר שלב: תשובה שהגיעה באיחור לשלב קודם נזנחת
const $ = id => document.getElementById(id);
const pill = $("pill"), talk = $("talk"), board = $("board"), cap = $("cap");
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
let state = "idle";          // idle | speaking | listening | thinking | done
let rec = null, playing = false, playToken = 0, recorder = null, stream = null, handsFree = false;
let quietRuns = 0, stopped = false;   // הקשבה שנגמרה בלי דיבור מתחדשת כמה פעמים, אלא אם נעצרה ביד
let wake = null, ticker = null;       // מסך דלוק בזמן השיעור; שעון ההפסקה
let barge = false;           // מקשיבים בזמן שניקול מדברת (רק עם אוזניות), כדי לקטוע בדיבור
const audioEl = new Audio(); // נגן אחד לכל השיעור: נפתח בלחיצה על "מתחילים", אחרת הדפדפן חוסם קול
const SILENCE = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";

$("topic").textContent = DAY ? "כל המפגשים של היום במקום אחד: הסבר בשיחה חיה, תרגול והפסקות." : "הנושא: " + TOPIC;
$("title").textContent = TOPIC;
if (DAY) { document.body.classList.add("day"); document.querySelector("#start h1").textContent = "אזור הלמידה"; }

function setState(s, label) {
  state = s;
  document.body.classList.toggle("noguide", mode === "quiz" || mode === "open");   // הדמות לא מסתירה תשובות
  pill.className = s === "listening" ? "listen" : s === "speaking" ? "speak" : s === "thinking" ? "think" : "";
  pill.textContent = label || {idle: "מוכנה", speaking: "ניקול מדברת", listening: "מקשיבה לך…",
                              thinking: "חושבת…", done: "השיעור הסתיים"}[s];
  $("mic").innerHTML = s === "listening" ? '<svg viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2"/></svg><span>סיימתי לדבר</span>' : '<svg viewBox="0 0 24 24"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0"/><line x1="12" y1="18" x2="12" y2="22"/></svg><span>דבר</span>';
  $("mic").classList.toggle("rec", s === "listening");
  $("mic").disabled = s === "thinking" || s === "done" || (mode !== "teach" && mode !== "teachback");
  $("cut").disabled = mode !== "teach";
  $("send").disabled = s === "thinking" || s === "done" || mode === "quiz" || mode === "wait";
  $("txt").placeholder = mode === "open" ? "התשובה שלך…" : mode === "guided" ? "התשובה הסופית, במספרים…" : mode === "teachback" ? "ההסבר שלך…" : "או להקליד…";
  document.body.classList.toggle("noboard", mode !== "teach" && !teachDone);   // בתרגול ובהפסקה הלוח מפנה מקום
  moveGuide();
}

// ---- הדמות של המורה: הולכת למקום שמתאים למה שקורה עכשיו, והפה זז כשהיא מדברת
const guide = $("guide");
let guideOn = false, mouth = null;
// הדמות נבחרת ומעוצבת בסרגל הצד: אישה, גבר או חיה, ולאדם גם צבע עור, שיער, זקן,
// משקפיים, כובע ובגדים. הכול מצויר כאן ב-SVG, ונשמר בדפדפן.
const OWL = guide.querySelector("svg").innerHTML;
const SKIN = ["#f8dcc8", "#eebd96", "#cf9566", "#9c6640", "#62402a"];
const HAIR_C = ["#1d1b1b", "#5b3b24", "#c99d4c", "#b4472b", "#a3a3a3"];
const CLOTH_C = ["#4f7cff", "#2aa876", "#e05a5a", "#8a5cf0", "#ecb21f", "#3a3f58"];
const LOOK = {
  type: {name: "דמות", vals: {woman: "אישה", man: "גבר", animal: "ינשופה"}},
  skin: {name: "צבע עור", colors: SKIN},
  hair: {name: "שיער", vals: {long: "ארוך", bob: "קארה", tail: "אסוף", short: "קצר", curly: "מתולתל", bald: "בלי"}},
  hairColor: {name: "צבע שיער", colors: HAIR_C},
  beard: {name: "זקן", vals: {none: "בלי", stubble: "זיפים", full: "מלא", mustache: "שפם"}},
  glasses: {name: "משקפיים", vals: {none: "בלי", round: "עגולים", square: "מרובעים"}},
  hat: {name: "כובע", vals: {none: "בלי", cap: "מצחייה", beanie: "צמר", grad: "סיום"}},
  clothes: {name: "בגדים", vals: {shirt: "חולצה", suit: "חליפה", hoodie: "קפוצ'ון"}},
  color: {name: "צבע הבגד", colors: CLOTH_C},
};
const LOOK_DEFAULT = {type: "woman", skin: 1, hair: "long", hairColor: 1, beard: "none", glasses: "none", hat: "none", clothes: "shirt", color: 0};
function cleanLook(raw) {                            // רק ערכים מוכרים: מה שנשמר בדפדפן לא נכנס ל-SVG כמו שהוא
  const out = {};
  for (const k in LOOK_DEFAULT) {
    const def = LOOK[k], v = raw ? raw[k] : undefined;
    out[k] = def.colors ? (Number.isInteger(v) && v >= 0 && v < def.colors.length ? v : LOOK_DEFAULT[k])
                        : (typeof v === "string" && Object.prototype.hasOwnProperty.call(def.vals, v) ? v : LOOK_DEFAULT[k]);
  }
  return out;
}
let look = LOOK_DEFAULT;
try { look = cleanLook(JSON.parse(localStorage.getItem("guideLook") || "null")); } catch (e) {}
function personSvg(c) {
  const skin = SKIN[c.skin], hair = HAIR_C[c.hairColor], cloth = CLOTH_C[c.color], dark = "#1c2140";
  const shade = "rgba(0,0,0,.14)";
  let back = "", top = "", face = "", hat = "", body = "", beard = "";
  // שיער: מה שמאחורי הראש, ומה שמעליו
  const fringe = '<path d="M35 50 Q33 21 60 21 Q87 21 85 50 Q80 33 60 33 Q40 33 35 50 Z" fill="' + hair + '"/>';
  if (c.hair === "long") { back = '<path d="M33 46 Q31 20 60 20 Q89 20 87 46 L89 92 Q76 98 60 98 Q44 98 31 92 Z" fill="' + hair + '"/>'; top = fringe; }
  else if (c.hair === "bob") { back = '<path d="M33 46 Q31 20 60 20 Q89 20 87 46 L88 70 Q60 80 32 70 Z" fill="' + hair + '"/>'; top = fringe; }
  else if (c.hair === "tail") { back = '<circle cx="60" cy="17" r="9" fill="' + hair + '"/>'; top = fringe; }
  else if (c.hair === "short") top = fringe;
  else if (c.hair === "curly") top = [[40, 32], [49, 25], [60, 22], [71, 25], [80, 32], [36, 42], [84, 42]].map(p => '<circle cx="' + p[0] + '" cy="' + p[1] + '" r="9" fill="' + hair + '"/>').join("");
  // זקן
  if (c.beard === "full") beard = '<path d="M37 54 Q38 80 60 80 Q82 80 83 54 Q78 66 60 65 Q42 66 37 54 Z" fill="' + hair + '"/>';
  else if (c.beard === "stubble") beard = '<path d="M38 55 Q39 77 60 77 Q81 77 82 55 Q78 66 60 65 Q42 66 38 55 Z" fill="' + hair + '" opacity=".3"/>';
  else if (c.beard === "mustache") beard = '<path d="M50 61 Q55 57 60 60 Q65 57 70 61 Q65 64 60 62 Q55 64 50 61 Z" fill="' + hair + '"/>';
  // משקפיים
  if (c.glasses === "round") face = '<g fill="none" stroke="' + dark + '" stroke-width="2"><circle cx="50" cy="50" r="7.5"/><circle cx="70" cy="50" r="7.5"/><path d="M57.500 50 h5"/></g>';
  else if (c.glasses === "square") face = '<g fill="none" stroke="' + dark + '" stroke-width="2"><rect x="42" y="43.500" width="15" height="12" rx="2.500"/><rect x="63" y="43.500" width="15" height="12" rx="2.500"/><path d="M57 49 h6"/></g>';
  // כובע
  if (c.hat === "cap") hat = '<path d="M35 36 Q35 15 60 15 Q85 15 85 36 Z" fill="' + cloth + '"/><path d="M35 36 Q22 34 18 40 Q30 41 46 38 Z" fill="' + cloth + '"/><path d="M35 36 h50" stroke="' + shade + '" stroke-width="3"/>';
  else if (c.hat === "beanie") hat = '<path d="M34 38 Q34 13 60 13 Q86 13 86 38 Z" fill="' + cloth + '"/><rect x="32" y="32" width="56" height="9" rx="4.500" fill="' + cloth + '"/><rect x="32" y="32" width="56" height="9" rx="4.500" fill="' + shade + '"/><circle cx="60" cy="11" r="5" fill="#fff"/>';
  else if (c.hat === "grad") hat = '<path d="M60 8 L96 20 L60 32 L24 20 Z" fill="' + dark + '"/><path d="M42 25 v9 q18 8 36 0 v-9" fill="#2a3157"/><path d="M96 20 v14" stroke="#ffd166" stroke-width="2"/><circle cx="96" cy="36" r="3" fill="#ffd166"/>';
  // בגדים
  const torso = '<path d="M37 86 Q37 78 48 78 L72 78 Q83 78 83 86 L84 126 L36 126 Z" fill="' + cloth + '"/>';
  if (c.clothes === "suit") body = torso + '<path d="M52 78 L60 100 L68 78 Z" fill="#fff"/><path d="M58 84 l2 -4 l2 4 l-1.500 14 l-1 0 Z" fill="#c0392b"/><path d="M52 78 L60 100 L50 96 L46 80 Z M68 78 L60 100 L70 96 L74 80 Z" fill="' + shade + '"/>';
  else if (c.clothes === "hoodie") body = '<path d="M40 82 Q40 66 60 66 Q80 66 80 82 Z" fill="' + cloth + '"/><path d="M40 82 Q40 66 60 66 Q80 66 80 82 Z" fill="' + shade + '"/>' + torso + '<path d="M56 82 v12 M64 82 v12" stroke="#fff" stroke-width="1.500" stroke-linecap="round"/><path d="M46 108 h28 v10 h-28 Z" fill="' + shade + '"/>';
  else body = torso + '<path d="M51 78 L60 88 L69 78 L66 76 L60 82 L54 76 Z" fill="#fff"/>';
  const arm = (x, x2) => '<path d="M' + x + ' 87 L' + x2 + ' 113" stroke="' + cloth + '" stroke-width="10" stroke-linecap="round" fill="none"/><circle cx="' + x2 + '" cy="117" r="5.500" fill="' + skin + '"/>';
  return '<ellipse cx="60" cy="146" rx="28" ry="4" fill="#000" opacity=".25"/><g class="bobbing">'
    + '<path d="M46 124 v18 M74 124 v18" stroke="#2a3157" stroke-width="12" stroke-linecap="butt"/>'
    + '<path d="M38 144 h14 M68 144 h14" stroke="' + dark + '" stroke-width="5" stroke-linecap="round"/>'
    + '<g class="wing wingL">' + arm(39, 31) + '</g><g class="wing wingR">' + arm(81, 89) + '</g>'
    + (c.hair === "long" ? '' : '') + '<g class="head">' + back + '</g>'
    + body + '<g class="head">'
    + '<rect x="54" y="68" width="12" height="12" rx="4" fill="' + skin + '"/><rect x="54" y="72" width="12" height="5" fill="' + shade + '"/>'
    + '<circle cx="35" cy="52" r="4.500" fill="' + skin + '"/><circle cx="85" cy="52" r="4.500" fill="' + skin + '"/>'
    + '<ellipse cx="60" cy="50" rx="25" ry="26" fill="' + skin + '"/>' + top + beard
    + '<path d="M45 42 q5 -3 10 0 M65 42 q5 -3 10 0" stroke="' + hair + '" stroke-width="2.200" fill="none" stroke-linecap="round"/>'
    + '<g class="eyes"><circle cx="50" cy="50" r="3.400" fill="' + dark + '"/><circle cx="70" cy="50" r="3.400" fill="' + dark + '"/><circle cx="51" cy="49" r="1" fill="#fff"/><circle cx="71" cy="49" r="1" fill="#fff"/></g>'
    + '<g class="lids"><rect x="45" y="45" width="10" height="10" rx="4" fill="' + skin + '"/><rect x="65" y="45" width="10" height="10" rx="4" fill="' + skin + '"/></g>'
    + '<path d="M59 54 q1.500 4 3 0" stroke="' + shade + '" stroke-width="2" fill="none" stroke-linecap="round"/>'
    + '<path d="M53 64 Q60 69 67 64" stroke="#a8433f" stroke-width="2.200" fill="none" stroke-linecap="round"/>'
    + '<ellipse class="mouth" cx="60" cy="66" rx="4.500" ry="1" fill="#7a2a2a"/>'
    + face + hat + '</g></g>';
}
function lookSvg(c) { return c.type === "animal" ? OWL : personSvg(c); }
function applyLook() {
  guide.querySelector("svg").innerHTML = lookSvg(look);
  guide.dataset.kind = look.type === "animal" ? "animal" : "human";
  moveGuide();
}
function renderLook() {                              // אזור הבחירה שבמגירה
  $("lookOn").checked = guideOn;
  $("lookPreview").innerHTML = '<svg viewBox="0 0 120 150" xmlns="http://www.w3.org/2000/svg">' + lookSvg(look) + "</svg>";
  const box = $("lookOptions"); box.textContent = "";
  for (const key in LOOK) {
    if (look.type === "animal" && key !== "type") continue;              // לחיה אין מה לעצב
    if (key === "beard" && look.type !== "man") continue;
    if (key === "hairColor" && look.hair === "bald" && (look.beard === "none" || look.type !== "man")) continue;
    const def = LOOK[key];
    add(box, "h4", "", def.name);
    const row = add(box, "div", "opts");
    const pick = v => { look = cleanLook(Object.assign({}, look, {[key]: v})); saveLook(); applyLook(); renderLook(); };
    if (def.colors) def.colors.forEach((col, i) => {
      const b = add(row, "button", "sw" + (look[key] === i ? " on" : ""), "");
      b.style.background = col; b.title = def.name + " " + (i + 1); b.onclick = () => pick(i);
    });
    else Object.keys(def.vals).forEach(v => {
      if (key === "hair" && look.type === "man" && (v === "long" || v === "bob" || v === "tail")) return;
      if (key === "hair" && look.type === "woman" && v === "bald") return;
      add(row, "button", look[key] === v ? "on" : "", def.vals[v]).onclick = () => pick(v);
    });
  }
}
function saveLook() { try { localStorage.setItem("guideLook", JSON.stringify(look)); } catch (e) {} }
function setGuideOn(on) {
  guideOn = on; document.body.classList.toggle("guided", on);
  try { localStorage.setItem("guide", on ? "1" : "0"); } catch (e) {}
  if (on) moveGuide(); else { guide.className = ""; guideTalk(false); }
}
$("lookOn").onchange = e => setGuideOn(e.target.checked);
function moveGuide(hop) {
  if (!guideOn) return;
  const w = guide.offsetWidth, h = guide.offsetHeight, foot = document.querySelector("footer").getBoundingClientRect();
  const boardOn = getComputedStyle(board).display !== "none";
  let x, y, pose = "", say = "";
  if (state === "listening") {                       // ליד כפתור הדיבור, מטה אוזן
    const m = $("mic").getBoundingClientRect();
    x = m.left + m.width / 2 - w / 2; y = m.top - h * 0.8; pose = "listening"; say = "אני מקשיבה";
  } else if (state === "thinking") {                 // מעל אזור השיחה, חושבת
    const t = talk.getBoundingClientRect();
    x = t.left + t.width / 2 - w / 2; y = Math.max(50, t.top - h * 0.35); pose = "thinking"; say = "רגע…";
  } else if (boardOn && (state === "speaking" || mode === "teach" || teachDone)) {   // בפינת הלוח, מצביעה עליו
    const b = board.getBoundingClientRect();      // עומדת על שורת הכיתוב, שמפנה לה מקום
    x = b.left + 4; y = b.bottom - h + 4; pose = state === "speaking" ? "speaking" : "";
  } else {                                           // תרגול, הפסקה, סוף: בפינה, לא מסתירה
    x = 6; y = foot.top - h - 4; pose = state === "done" ? "happy" : "";
  }
  x = Math.max(2, Math.min(innerWidth - w - 2, x)); y = Math.max(2, Math.min(innerHeight - h - 2, y));
  guide.style.transform = "translate(" + Math.round(x) + "px," + Math.round(y) + "px)";
  guide.className = "on " + (guide.dataset.kind || "animal") + " " + pose + (pose === "speaking" && gesture ? " " + gesture : "");
  const bubble = guide.querySelector(".say");
  bubble.textContent = say; bubble.classList.toggle("show", !!say);
  if (hop) { guide.classList.add("hop"); setTimeout(() => guide.classList.remove("hop"), 520); }
}
// שפת גוף: בזמן דיבור ארוך הדמות מחליפה מחווה כל כמה שניות, במקום לקפוא במקום
const GESTURES = ["g-point", "g-both", "g-open", "g-nod", "g-sway", "g-point"];
let gestureTimer = null, gesture = "";
function gestureLoop(on) {
  clearTimeout(gestureTimer); gestureTimer = null;
  guide.classList.remove(...GESTURES); gesture = "";
  if (!on || !guideOn) return;
  const next = () => {
    const pool = GESTURES.filter(g => g !== gesture);
    gesture = pool[Math.floor(Math.random() * pool.length)];
    guide.classList.remove(...GESTURES); guide.classList.add(gesture);
    gestureTimer = setTimeout(next, 3200 + Math.random() * 2800);
  };
  next();
}
function guideTalk(on) {                             // תנועת פה: נפתח ונסגר בקצב של הברות
  clearInterval(mouth); mouth = null;
  gestureLoop(on);
  if (!guideOn || !on) { guide.style.setProperty("--open", 0); return; }
  let wide = false;
  mouth = setInterval(() => {
    wide = !wide;
    guide.style.setProperty("--open", wide ? (0.45 + Math.random() * 0.55).toFixed(2) : (Math.random() * 0.15).toFixed(2));
  }, 95 + Math.random() * 40);
}
function guideCheer() {                              // תשובה נכונה: שמחה קצרה
  if (!guideOn) return;
  guide.classList.add("happy", "hop");
  setTimeout(() => { guide.classList.remove("hop"); moveGuide(); }, 900);
}
addEventListener("resize", () => moveGuide());
function bubble(cls, text, parts, cues) {
  const d = document.createElement("div");
  d.className = "m " + cls;
  if (cls === "t" && parts && parts.length) {        // משפט-משפט, כדי לסמן את מה שנאמר עכשיו
    parts.forEach((p, i) => {
      const block = document.createElement("span"); block.className = "part";
      let at = 0;
      p.split(/(?<=[.!?])\s+/).forEach(sen => {
        const sp = document.createElement("span"); sp.className = "sent"; sp.textContent = sen + " ";
        sp.dataset.p = i; sp.dataset.a = at; at += sen.length + 1; sp.dataset.b = at;
        block.appendChild(sp);
      });
      d.appendChild(block);
    });
  } else d.textContent = text;
  if (cls === "t" && parts && parts.length) {        // כל הסבר אפשר לשמוע שוב, עם הלוח שלו
    const b = document.createElement("button");
    b.className = "again"; b.textContent = "לשמוע שוב"; b.onclick = () => replay(parts, cues, d);
    d.appendChild(b);
    if (mode === "teach") {                          // לא הבנתי: אותו חומר בדרך אחרת
      const o = document.createElement("button");
      o.className = "again other"; o.textContent = "לא הבנתי, תסבירי אחרת";
      o.onclick = () => { if (teachDone || mode !== "teach") return; sendTurn("לא הבנתי את ההסבר האחרון. תסבירי אותו שוב בדרך אחרת ופשוטה יותר, עם דוגמה מספרית, ואל תתקדמי לחומר חדש עד שאאשר שהבנתי."); };
      d.appendChild(o);
    }
  }
  talk.appendChild(d);
  // הסבר ארוך נפתח מתחילתו, לא מהשורה האחרונה שלו
  if (cls === "t") talk.scrollTop = Math.max(0, d.offsetTop - talk.offsetTop - 6); else talk.scrollTop = talk.scrollHeight;
  return d;
}
async function replay(parts, cues, el) {
  if (state === "thinking") return;
  const prev = state, label = pill.textContent;
  stopListening(); stopSpeaking();
  await speak(parts, cues, el);
  if (state === "idle" && (prev === "done" || mode !== "teach")) setState(prev === "done" ? "done" : "idle", label);
}
async function restart() {
  if (state === "thinking" || (DAY && mode !== "teach" && !teachDone)) return;
  stopListening(); stopSpeaking(); gen++;
  talk.textContent = ""; teachDone = false; mode = "teach";
  bubble("note", "מתחילים את ההסבר מההתחלה");
  sendTurn("", true);
}
function showVisual(v) {
  if (!v) return;
  let img = board.querySelector("img");
  if (!img) { board.querySelector(".empty")?.remove(); img = document.createElement("img"); board.insertBefore(img, cap); }
  img.alt = v.caption || "המחשה";
  img.onload = () => moveGuide(true);                // הלוח התחלף: קפיצה קטנה, ומתיישרת לגודל החדש
  img.onerror = () => { img.remove(); cap.textContent = ""; };   // התמונה כבר לא בשרת: לוח ריק, לא סמל שבור
  img.src = "lesson/visual/" + encodeURIComponent(v.id) + "?t=" + encodeURIComponent(T);
  cap.textContent = v.caption || "";
}
async function api(path, body, raw) {
  const r = await fetch(path, raw ? {method: "POST", body} :
    {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  if (!r.ok) throw new Error("http " + r.status);
  return r;
}
const ERR = {expired: "הקישור פג תוקף. בקש מניקול בטלגרם 'שיעור חי' כדי לקבל קישור חדש.",
             done: "השיעור הזה הסתיים.", limit: "הגענו לאורך המרבי של שיעור אחד.",
             busy: "המודל עמוס כרגע. נסה שוב בעוד רגע.",
             step: "השלב התחלף. טוענת מחדש…", stale: "השאלה הזאת כבר לא פעילה.",
             choice: "לא קיבלתי תשובה. נסה שוב."};

// ---- אזור הלמידה: סדר היום, מעבר בין שלבים, תרגול
async function day(op, extra) {
  try { return await (await api("lesson/day", Object.assign({t: T, op}, extra || {}))).json(); }
  catch (e) { return {error: "net"}; }
}
function card(head) {
  const c = document.createElement("div"); c.className = "card";
  if (head) { const h = document.createElement("div"); h.className = "hd"; h.textContent = head; c.appendChild(h); }
  talk.appendChild(c); talk.scrollTop = talk.scrollHeight; return c;
}
function add(parent, tag, cls, text) {
  const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text;
  parent.appendChild(e); talk.scrollTop = talk.scrollHeight; return e;
}
function action(parent, label, fn, main) {
  const b = add(parent, "button", main ? "main" : "", label);
  b.onclick = () => { parent.querySelectorAll("button").forEach(x => x.disabled = true); fn(); };
  return b;
}
function renderAgenda(j) {
  $("blockTitle").textContent = j.title || (j.agenda ? "המפגשים של היום" : j.finished ? "יום הלימודים הסתיים" : "");
  $("stop").style.display = j.steps ? "" : "none";    // 'מספיק להיום' רק כשיש מפגש פתוח
  document.querySelector("#progress i").style.width = j.steps ? Math.round(100 * (j.step + 1) / j.steps.length) + "%" : "0";
  const ol = $("steps"); ol.textContent = "";
  (j.agenda || []).forEach(a => {                     // בין מפגשים: מה מחכה, עם השלבים
    const li = document.createElement("li"); li.className = "cur"; li.textContent = a.title; ol.appendChild(li);
    a.steps.forEach(st => { const s = document.createElement("li"); s.className = "sub";
      s.textContent = st.label + " (" + st.minutes + " דק')"; ol.appendChild(s); });
  });
  (j.steps || []).forEach((st, i) => {
    const li = document.createElement("li");
    li.textContent = st.label + " (" + st.minutes + " דק')";
    li.className = i < j.step ? "past" : i === j.step ? "cur" : "";
    ol.appendChild(li);
  });
}
async function keepAwake() {                         // שהמסך לא ייכבה באמצע הסבר ארוך
  try {
    if (navigator.wakeLock && !wake) {
      wake = await navigator.wakeLock.request("screen");
      wake.addEventListener("release", () => { wake = null; });
    }
  } catch (e) {}
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && $("start").style.display === "none") keepAwake();
});
function countdown(parent, minutes) {                // שעון להפסקה
  const el = add(parent, "div", "clock", "");
  const end = Date.now() + minutes * 60000;
  const show = () => {
    const left = Math.max(0, Math.round((end - Date.now()) / 1000));
    el.textContent = left ? String(Math.floor(left / 60)).padStart(2, "0") + ":" + String(left % 60).padStart(2, "0")
                          : "ההפסקה נגמרה";
    if (!left) { clearInterval(ticker); ticker = null; }
  };
  clearInterval(ticker); ticker = setInterval(show, 1000); show();
}
function loadStep(j) {
  stopListening(); stopSpeaking(); curQ = null; gen++; teachDone = false;
  clearInterval(ticker); ticker = null;
  if (!j.error) talk.textContent = "";               // שלב חדש, מסך נקי: בלי כפתורים של השלב הקודם
  if (j.error) {
    mode = "wait"; bubble("note", j.error === "net" ? "החיבור נכשל. נסה שוב." : (ERR[j.error] || "משהו השתבש."));
    setState(j.error === "expired" ? "done" : "idle");
    if (j.error !== "expired") action(card(), "לנסות שוב", async () => loadStep(await day("state")), true);
    return;
  }
  renderAgenda(j);
  if (j.summary) bubble("t", j.summary);
  if (j.finished) {
    mode = "wait"; $("title").textContent = "יום הלימודים הסתיים"; $("next").disabled = true;
    setState("done", "סיימנו להיום"); bubble("note", "אפשר לסגור את הדף. הסיכום נשלח גם לטלגרם.");
    if (j.more) action(card("רוצה להמשיך?"), "ללמוד עוד מפגש ▶", async () => { state = "idle"; loadStep(await day("more")); }, true);
    return;
  }
  $("next").disabled = false;
  if (j.between) {
    mode = "wait"; $("title").textContent = "הבא: " + j.next; setState("idle", j.minutes ? "הפסקה" : "מוכנה");
    const c = card(j.minutes ? "☕ הפסקה של " + j.minutes + " דקות" : "המפגש הבא");
    add(c, "div", "stem", j.next);
    if (j.minutes) countdown(c, j.minutes);
    action(c, j.minutes ? "חזרתי, ממשיכים ◀" : "מתחילים ▶", goNext, true);
    (j.others || []).forEach(o => action(c, "במקום זה: " + o.title, () => goNext(o.exam)));
    return;
  }
  $("title").textContent = j.label;
  bubble("note", "שלב " + (j.step + 1) + " מתוך " + j.steps.length + " · " + j.label);
  if (j.kind === "teach") { mode = "teach"; setState("idle"); sendTurn(""); return; }
  if (j.kind === "review" || j.kind === "practice" || j.kind === "weak") { mode = "quiz"; nextQuestion(); return; }
  if (j.kind === "cards") { nextCard(); return; }
  mode = "wait";
  setState("idle", j.kind === "break" ? "הפסקה" : "מוכנה");
  const c = card(j.kind === "break" ? "☕ " + j.label : j.label);
  if (j.kind === "break") countdown(c, j.minutes);
  if (j.kind === "sim") add(c, "div", "stem", "הסימולציה רצה בטלגרם, עם שעון ובלי משוב עד ההגשה: כתוב שם לניקול 'סימולציה'. כשתסיים, חזור לכאן ולחץ הלאה.");
  if (j.kind === "summary") add(c, "div", "stem", "זה סוף המפגש. בלחיצה הוא ייסגר, היחידות יסומנו כנלמדו ותקבל סיכום.");
  action(c, j.kind === "break" ? "חזרתי, ממשיכים ◀" : j.kind === "summary" ? "🏁 סיום המפגש" : "הלאה ◀", goNext, true);
}
async function goNext(exam) {
  $("next").disabled = true; setState("thinking", "רגע…");
  loadStep(await day("next", typeof exam === "string" ? {exam} : null));
}
async function nextCard() {                          // כרטיסיות: שאלה, להפוך, ולסמן כמה ידעתי
  mode = "wait"; setState("thinking", "מביאה כרטיסייה…");
  const j = await day("card");
  if (j.error) { loadStep(j.error === "step" ? await day("state") : j); return; }
  setState("idle", "כרטיסיות");
  if (j.none) {
    action(card(j.asked ? "סיימת את הכרטיסיות לעכשיו" : "אין כרטיסיות שמחכות"), "לשלב הבא ◀", goNext, true); return;
  }
  const c = card("כרטיסייה " + j.n);
  add(c, "div", "stem", j.card.front);
  const flip = add(c, "button", "main", "להפוך");
  flip.onclick = () => {
    flip.remove();
    add(c, "div", "fb", j.card.back);
    const acts = add(c, "div", "acts");
    [["✅ ידעתי", 5], ["🤔 בערך", 3], ["❌ לא", 0]].forEach(([label, grade]) => action(acts, label, async () => {
      const r = await day("grade", {id: j.card.id, grade});
      if (r.error && r.error !== "stale") { bubble("note", r.error === "net" ? "החיבור נכשל. נסה שוב." : (ERR[r.error] || "משהו השתבש.")); acts.querySelectorAll("button").forEach(b => b.disabled = false); return; }
      if (r.back) add(c, "div", "hd", "🔁 תחזור " + r.back + ".");
      if (grade === 5) guideCheer();
      nextCard();
    }, grade === 5));
  };
}
async function nextQuestion() {
  mode = "quiz"; setState("thinking", "מביאה שאלה…");
  const j = await day("quiz");
  if (j.error) { loadStep(j.error === "step" ? await day("state") : j); return; }
  if (j.none) {
    mode = "wait"; setState("idle", "מוכנה");
    const c = card(j.asked ? "סיימת את שאלות השלב" : "אין שאלות שמחכות לשלב הזה");
    action(c, "לשלב הבא ◀", goNext, true); return;
  }
  showQuestion(j.q, "שאלה " + j.n + " מתוך עד " + j.of);
}
function showQuestion(q, head) {                    // שאלה על המסך: מהתרגול, או 'תרגל שוב' מיומן הטעויות
  stopListening(); stopSpeaking(); curQ = q;
  const c = card(head + (q.topic ? " · " + q.topic : ""));
  add(c, "div", "stem", q.stem);
  q.card = c;
  if (q.options) {
    mode = "quiz"; setState("idle", "תרגול");
    q.buttons = q.options.map((o, i) => {
      const b = add(c, "button", "opt", "אבגדהו"[i] + ". " + o);
      b.onclick = () => {                            // בוחרים תשובה, ואז כמה בטוחים בה: זה מה ששולח
        q.buttons.forEach(x => x.classList.remove("sel")); b.classList.add("sel"); q.choice = i;
        if (!q.confRow) {
          q.confRow = add(c, "div", "conf"); add(q.confRow, "span", "", "כמה אתה בטוח?");
          [["sure", "בטוח"], ["unsure", "לא בטוח"], ["guess", "מנחש"]].forEach(([v, label]) => {
            const cb = add(q.confRow, "button", "", label);
            cb.onclick = () => { q.confRow.querySelectorAll("button").forEach(x => x.disabled = true); answer({choice: q.choice, conf: v}); };
          });
        }
      };
      return b;
    });
  } else {
    mode = "open"; setState("idle", "שאלה פתוחה");
    add(c, "div", "hd", "כתוב את התשובה למטה ושלח. אפשר גם לדלג.");
    q.skip = action(c, "דלג על השאלה", q.retry ? backToLesson : nextQuestion);
  }
}
async function answer(body) {
  const q = curQ; if (!q) return;
  curQ = null;
  (q.buttons || []).forEach(b => b.disabled = true); if (q.skip) q.skip.disabled = true;
  if (body.text) bubble("s", body.text);
  const was = mode; mode = "wait"; setState("thinking", "בודקת…");
  const j = await (q.retry ? tool : day)("answer", Object.assign({id: q.id}, body));
  if (j.error) {
    bubble("note", j.error === "net" ? "החיבור נכשל. נסה שוב." : (ERR[j.error] || "משהו השתבש."));
    if (j.error === "stale") { q.retry ? backToLesson() : nextQuestion(); return; }
    curQ = q; mode = was; (q.buttons || []).forEach(b => b.disabled = false); if (q.skip) q.skip.disabled = false;
    setState("idle"); return;
  }
  if (q.buttons) {
    q.buttons[j.correct]?.classList.add("ok");
    if (!j.right) q.buttons[body.choice]?.classList.add("bad");
  }
  if (j.right) guideCheer();
  const c = card(j.right ? "✅ נכון" : j.partial ? "🟡 חלקי" : "❌ לא נכון");
  if (j.note) add(c, "div", "note2", j.note);
  if (j.feedback) add(c, "div", "fb", j.feedback);
  add(c, "div", "hd", "השאלה תחזור " + j.back + ".");
  const acts = add(c, "div", "acts");
  const onward = q.retry ? backToLesson : nextQuestion;
  if (j.guided) action(acts, "פתרון מודרך, צעד אחר צעד", () => guidedStart(q.id, onward), true);
  if (q.retry) { action(acts, "חזרה לשיעור", backToLesson, !j.guided); action(acts, "עוד טעות לתרגל", () => openPane("mistakes")); }
  else { action(acts, "שאלה נוספת", nextQuestion, !j.guided); action(acts, "לשלב הבא ◀", goNext); }
  setState("idle", "תרגול");
}
// ---- פתרון מודרך: דוגמה פתורה, ואז שתי שאלות דומות שבהן הצעדים נעלמים בהדרגה
let guidedCtx = null;
function stepLine(parent, k, st) {
  const d = add(parent, "div", "gstep"); add(d, "b", "", (k + 1) + ". " + (st.title || "צעד"));
  add(d, "div", "", st.work); return d;
}
async function guidedStart(qid, onward) {
  mode = "wait"; setState("thinking", "מכינה פתרון מודרך…");
  const j = await tool("guided", {id: qid});
  if (j.error) { bubble("note", ERR[j.error] || "הפתרון המודרך לא הוכן. נמשיך."); setState("idle"); onward(); return; }
  setState("idle", "פתרון מודרך");
  const c = card("דוגמה פתורה: הפתרון של השאלה, צעד אחר צעד");
  let k = 0;
  const more = () => {
    stepLine(c, k, j.steps[k]); k++;
    if (k < j.steps.length) action(c, "הצעד הבא", () => { c.querySelectorAll("button").forEach(b => b.remove()); more(); }, true);
    else action(c, j.twins.length ? "הבנתי, עכשיו שאלה דומה" : "הבנתי, ממשיכים", () => j.twins.length ? guidedTwin(qid, j, 0, onward) : onward(), true);
  };
  more();
}
function guidedTwin(qid, j, i, onward) {
  const t = j.twins[i];
  const c = card(i === 0 ? "שאלה דומה: הצעדים מוכנים, חסר רק האחרון" : "עוד שאלה דומה: הפעם רק הצעד הראשון מוכן");
  add(c, "div", "stem", t.question);
  t.steps.forEach((st, k) => stepLine(c, k, st));
  add(c, "div", "hd", "השלם את הפתרון וכתוב למטה את התשובה הסופית" + (t.unit ? " (" + t.unit + ")" : "") + ".");
  guidedCtx = {qid, j, i, onward, card: c};
  guidedCtx.skip = action(c, "דלג", () => { guidedCtx = null; onward(); });
  mode = "guided"; setState("idle", "פתרון מודרך");
}
async function guidedSubmit(value) {
  const g = guidedCtx; if (!g) return;
  bubble("s", value); mode = "wait"; setState("thinking", "בודקת…");
  const r = await tool("guided_check", {id: g.qid, twin: g.i, value});
  if (r.error) { bubble("note", r.error === "choice" ? "צריך תשובה במספרים. נסה שוב." : (ERR[r.error] || "משהו השתבש.")); mode = "guided"; setState("idle", "פתרון מודרך"); return; }
  guidedCtx = null; if (g.skip) g.skip.remove();
  if (r.right) guideCheer();
  const c = card(r.right ? "✅ נכון" : "❌ לא יצא נכון. התשובה: " + r.answer + (r.unit ? " " + r.unit : ""));
  const shown = g.j.twins[g.i].steps.length;
  r.rest.forEach((st, k) => stepLine(c, shown + k, st));
  const last = g.i + 1 >= g.j.twins.length;
  action(c, last ? "חזרה לתרגול" : "עוד שאלה דומה, עם פחות עזרה", () => last ? g.onward() : guidedTwin(g.qid, g.j, g.i + 1, g.onward), true);
  setState("idle", "פתרון מודרך");
}
// ---- "עכשיו תסביר אתה": רון מסביר את הנושא במילים שלו, וניקול בודקת מול החומר
let teachBackNext = null;
function teachBackStart(next) {
  teachBackNext = next;
  const c = card("עכשיו תסביר אתה");
  add(c, "div", "stem", "הסבר את הנושא במילים שלך, כאילו אתה מלמד מישהו שלא מכיר אותו. אפשר לדבר או להקליד. שתיים-שלוש דקות מספיקות.");
  action(c, "דלג", () => { mode = "wait"; next(); });
  mode = "teachback"; setState("idle", "תורך להסביר");
}
async function teachBackSubmit(text) {
  bubble("s", text); mode = "wait"; setState("thinking", "בודקת את ההסבר שלך…");
  const r = await tool("teachback", {text});
  if (r.error) { bubble("note", r.error === "choice" ? "ההסבר קצר מדי. נסה להרחיב." : (ERR[r.error] || "משהו השתבש.")); mode = "teachback"; setState("idle", "תורך להסביר"); return; }
  if (r.score >= 80) guideCheer();
  const c = card("ההסבר שלך: " + r.score + " מתוך 100");
  const list = (title, arr) => { if (arr && arr.length) { add(c, "div", "hd", title); arr.forEach(x => add(c, "div", "gstep", "• " + x)); } };
  list("מה הסברת נכון", r.right); list("מה חסר", r.missing); list("מה לא מדויק", r.wrong);
  if (r.tip) add(c, "div", "fb", r.tip);
  const next = teachBackNext; teachBackNext = null;
  action(c, "ממשיכים ◀", next || (() => setState("idle")), true);
  action(c, "לנסות להסביר שוב", () => teachBackStart(next));
  setState("idle", "ההסבר שלך נבדק");
}
function deliver(text) {                             // דיבור או הקלדה: לאן זה הולך לפי המצב
  if (mode === "teachback") return teachBackSubmit(text);
  if (mode === "guided") return guidedSubmit(text);
  if (mode === "open") return answer({text});
  return sendTurn(text);
}
async function backToLesson() {                      // אחרי תרגול חוזר מהסרגל: חזרה למקום בשיעור
  if (DAY) { loadStep(await day("state")); return; }
  mode = "teach"; setState("idle");
}
$("again").onclick = restart;
// ---- סרגל הצד והמגירה
const PANES = {plan: "מערך שיעור", notes: "מחברת", calc: "מחשבון פיננסי", formulas: "דף נוסחאות", sketch: "לוח ציור",
               progress: "התקדמות", mistakes: "יומן טעויות", upcoming: "המפגשים הבאים", marks: "סימניות",
               ask: "חיפוש בחומר", voice: "קול ותצוגה", look: "דמות המורה"};
const PANE_OPEN = {notes: loadNotes, formulas: loadFormulas, progress: loadProgress, mistakes: loadMistakes,
                   upcoming: loadUpcoming, marks: loadMarks, sketch: initSketch, calc: initCalc};
async function tool(op, extra) {
  try { return await (await api("lesson/tool", Object.assign({t: T, op}, extra || {}))).json(); }
  catch (e) { return {error: "net"}; }
}
function errText(e) { return e === "net" ? "החיבור נכשל. נסה שוב." : e === "empty" ? "אין מה לשלוח." : e === "full" ? "המחברת של היחידה מלאה." : e === "limit" ? "הגעת למכסת הבדיקות לשעה הזאת." : (ERR[e] || "משהו השתבש."); }
function item(parent, text, small) {
  const d = add(parent, "div", "item", text);
  if (small) add(d, "small", "", small);
  return d;
}
function openPane(name) {
  const drawer = $("drawer");
  const same = !name || (drawer.classList.contains("open") && $("pane-" + name).classList.contains("on"));
  document.querySelectorAll("#rail button").forEach(b => b.classList.toggle("on", !same && b.dataset.pane === name));
  if (same) { drawer.classList.remove("open"); drawer.setAttribute("aria-hidden", "true"); return; }
  Object.keys(PANES).forEach(k => $("pane-" + k).classList.toggle("on", k === name));
  $("drawerTitle").textContent = PANES[name];
  drawer.classList.add("open"); drawer.setAttribute("aria-hidden", "false");
  if (name === "plan") document.querySelector("#steps li.cur")?.scrollIntoView({block: "center"});
  if (name === "look") renderLook();
  if (PANE_OPEN[name]) PANE_OPEN[name]();
}

// ---- מחברת
async function loadNotes() { renderNotes(await tool("notes")); }
function renderNotes(j) {
  if (j.error) { $("notesTopic").textContent = errText(j.error); return; }
  $("notesTopic").textContent = j.topic ? "רשימות על: " + j.topic : "רשימות כלליות";
  const list = $("notesList"); list.textContent = "";
  j.notes.forEach(n => {
    const d = item(list, n.text, n.at.replace("T", " "));
    const x = add(d, "button", "x", "✕"); x.title = "מחיקה";
    x.onclick = async () => renderNotes(await tool("note_del", {id: n.id}));
  });
  const units = $("notesUnits"); units.textContent = "";
  j.units.filter(u => u.unit !== j.unit).forEach(u => item(units, u.title, u.n + " רשימות"));
}
async function saveNote() {
  const text = $("noteText").value.trim(); if (!text) return;
  const j = await tool("note_add", {text});
  if (j.error) { $("notesSummary").textContent = errText(j.error); return; }
  $("noteText").value = ""; renderNotes(j);
}
$("noteAdd").onclick = saveNote;
$("noteText").addEventListener("keydown", e => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) saveNote(); });
$("notesSum").onclick = async () => {
  $("notesSummary").textContent = "מסכמת…";
  const j = await tool("notes_sum");
  $("notesSummary").textContent = j.error ? errText(j.error) : j.summary;
};

// ---- מחשבון פיננסי: הכול בדף, בלי שרת
const CALC = {
  fv: {name: "ערך עתידי", fields: [["pv", "סכום היום (PV)"], ["r", "ריבית לתקופה %"], ["n", "מספר תקופות"]],
       run: v => ["FV = " + fmt(v.pv * Math.pow(1 + v.r / 100, v.n)), "PV × (1 + r)ⁿ"]},
  pv: {name: "ערך נוכחי", fields: [["fv", "סכום עתידי (FV)"], ["r", "ריבית לתקופה %"], ["n", "מספר תקופות"]],
       run: v => ["PV = " + fmt(v.fv / Math.pow(1 + v.r / 100, v.n)), "FV ÷ (1 + r)ⁿ"]},
  pvfa: {name: "ערך נוכחי של סדרה", fields: [["pmt", "תשלום תקופתי"], ["r", "ריבית לתקופה %"], ["n", "מספר תשלומים"]],
         run: v => { const i = v.r / 100; const f = i ? (1 - Math.pow(1 + i, -v.n)) / i : v.n; return ["PV = " + fmt(v.pmt * f), "מקדם מענ״ס: " + f.toFixed(4)]; }},
  fvfa: {name: "ערך עתידי של סדרה", fields: [["pmt", "תשלום תקופתי"], ["r", "ריבית לתקופה %"], ["n", "מספר תשלומים"]],
         run: v => { const i = v.r / 100; const f = i ? (Math.pow(1 + i, v.n) - 1) / i : v.n; return ["FV = " + fmt(v.pmt * f), "מקדם מעע״ס: " + f.toFixed(4)]; }},
  pmt: {name: "תשלום להלוואה", fields: [["pv", "סכום ההלוואה"], ["r", "ריבית לתקופה %"], ["n", "מספר תשלומים"]],
        run: v => { const i = v.r / 100; const p = i ? v.pv * i / (1 - Math.pow(1 + i, -v.n)) : v.pv / v.n; return ["תשלום = " + fmt(p), "סך התשלומים: " + fmt(p * v.n) + " · ריבית כוללת: " + fmt(p * v.n - v.pv)]; }},
  eff: {name: "ריבית אפקטיבית", fields: [["r", "ריבית נקובה שנתית %"], ["m", "מספר חיובים בשנה"]],
        run: v => ["אפקטיבית = " + (100 * (Math.pow(1 + v.r / 100 / v.m, v.m) - 1)).toFixed(4) + "%", "(1 + r/m)ᵐ − 1"]},
  npv: {name: "NPV", fields: [["r", "שיעור היוון %"], ["c0", "השקעה היום (שלילי)"], ["cf", "תזרימים, מופרדים בפסיק"]], text: ["cf"],
        run: v => { const i = v.r / 100; const cfs = String(v.cf).split(/[,\s]+/).filter(Boolean).map(Number); let npv = v.c0; cfs.forEach((c, k) => npv += c / Math.pow(1 + i, k + 1)); return ["NPV = " + fmt(npv), npv > 0 ? "חיובי: הפרויקט כדאי לפי שיעור ההיוון הזה" : "לא חיובי: לא כדאי לפי שיעור ההיוון הזה"]; }},
  irr: {name: "IRR", fields: [["c0", "השקעה היום (שלילי)"], ["cf", "תזרימים, מופרדים בפסיק"]], text: ["cf"],
        run: v => { const cfs = [Number(v.c0)].concat(String(v.cf).split(/[,\s]+/).filter(Boolean).map(Number)); const f = r => cfs.reduce((s, c, k) => s + c / Math.pow(1 + r, k), 0); let lo = -0.99, hi = 10; if (f(lo) * f(hi) > 0) return ["אין פתרון בטווח", "בדוק את הסימנים של התזרימים"]; for (let k = 0; k < 200; k++) { const mid = (lo + hi) / 2; (f(lo) * f(mid) <= 0) ? hi = mid : lo = mid; } return ["IRR = " + (100 * (lo + hi) / 2).toFixed(3) + "%", "השיעור שבו NPV = 0"]; }},
};
function fmt(x) { return isFinite(x) ? x.toLocaleString("he-IL", {maximumFractionDigits: 2}) : "—"; }
let calcKind = "fv";
function initCalc() {
  const tabs = $("calcTabs");
  if (!tabs.children.length) Object.keys(CALC).forEach(k => { const b = add(tabs, "button", k === calcKind ? "on" : "", CALC[k].name); b.onclick = () => { calcKind = k; initCalc(); }; });
  tabs.querySelectorAll("button").forEach((b, i) => b.classList.toggle("on", Object.keys(CALC)[i] === calcKind));
  const form = $("calcForm"); form.textContent = ""; $("calcOut").textContent = "";
  const def = CALC[calcKind];
  def.fields.forEach(([key, label]) => {
    const row = add(form, "label", "f", label);
    const inp = add(row, "input", ""); inp.dataset.key = key; inp.inputMode = "decimal";
    inp.addEventListener("input", runCalc);
  });
  const note = add(form, "div", "hint", "ריבית לתקופה: אם התשלומים חודשיים, ריבית שנתית חלקי 12. התוצאה מתעדכנת תוך כדי הקלדה.");
}
function runCalc() {
  const v = {}; let ok = true;
  $("calcForm").querySelectorAll("input").forEach(i => {
    const text = i.value.trim(); if (!text) ok = false;
    v[i.dataset.key] = (CALC[calcKind].text || []).includes(i.dataset.key) ? text : Number(text.replace(/,/g, ""));
    if (typeof v[i.dataset.key] === "number" && !isFinite(v[i.dataset.key])) ok = false;
  });
  if (!ok) { $("calcOut").textContent = ""; return; }
  try { const [a, b] = CALC[calcKind].run(v); $("calcOut").textContent = a + "\n" + b; } catch (e) { $("calcOut").textContent = "בדוק את הנתונים."; }
}

// ---- דף נוסחאות
let formulaTimer = null;
async function loadFormulas() {
  const j = await tool("formulas", {q: $("formulaQ").value, mine: $("formulaMine").checked});
  const list = $("formulaList"); list.textContent = "";
  if (j.error) { item(list, errText(j.error)); return; }
  if (!j.formulas.length) { item(list, j.total ? "אין נוסחה שמתאימה לחיפוש." : "דף הנוסחאות עוד לא נבנה. בטלגרם: 'דף נוסחאות'."); return; }
  j.formulas.forEach(f => {
    const d = item(list, f.name, [f.use, f.unit].filter(Boolean).join(" · "));
    const code = document.createElement("div"); code.className = "formula"; code.textContent = f.formula; d.insertBefore(code, d.querySelector("small"));
    if (f.example) add(d, "small", "", "דוגמה: " + f.example);
  });
}
$("formulaQ").addEventListener("input", () => { clearTimeout(formulaTimer); formulaTimer = setTimeout(loadFormulas, 250); });
$("formulaMine").onchange = loadFormulas;

// ---- לוח ציור
let sketchReady = false, pen = "#1c2140", drawing = false, drewAnything = false;
function initSketch() {
  if (sketchReady) return; sketchReady = true;
  const cv = $("sketch"), ctx = cv.getContext("2d");
  ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, cv.width, cv.height); ctx.lineCap = "round"; ctx.lineJoin = "round";
  const pos = e => { const r = cv.getBoundingClientRect(); return [(e.clientX - r.left) * cv.width / r.width, (e.clientY - r.top) * cv.height / r.height]; };
  cv.addEventListener("pointerdown", e => { drawing = true; drewAnything = true; cv.setPointerCapture(e.pointerId); ctx.beginPath(); ctx.moveTo(...pos(e)); });
  cv.addEventListener("pointermove", e => { if (!drawing) return; ctx.strokeStyle = pen; ctx.lineWidth = 3; ctx.lineTo(...pos(e)); ctx.stroke(); });
  cv.addEventListener("pointerup", () => drawing = false); cv.addEventListener("pointercancel", () => drawing = false);
  document.querySelectorAll("#pane-sketch .pen").forEach(b => b.onclick = () => { pen = b.dataset.pen; document.querySelectorAll("#pane-sketch .pen").forEach(x => x.classList.toggle("on", x === b)); });
  $("sketchClear").onclick = () => { ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, cv.width, cv.height); drewAnything = false; $("sketchOut").textContent = ""; };
  $("sketchSend").onclick = async () => {
    if (!drewAnything) { $("sketchOut").textContent = "הלוח ריק."; return; }
    $("sketchOut").textContent = "ניקול מסתכלת על הציור…"; $("sketchSend").disabled = true;
    const j = await tool("sketch", {png: cv.toDataURL("image/png"), said: $("sketchSaid").value});
    $("sketchSend").disabled = false;
    $("sketchOut").textContent = j.error ? errText(j.error) : j.feedback;
  };
}

// ---- התקדמות
async function loadProgress() {
  const j = await tool("progress"), body = $("progressBody"); body.textContent = "";
  if (j.error) { body.textContent = errText(j.error); return; }
  if (j.streak) add(body, "div", "hint", j.streak + " ימי לימוד ברצף");
  const cal = j.calibration;
  if (cal && cal.sure.n + cal.unsure.n + cal.guess.n >= 5) {   // כיול: התחושה מול המציאות
    const d = add(body, "div", "item"); add(d, "b", "", "כמה אפשר לסמוך על התחושה שלך");
    [["sure", "כשאתה בטוח"], ["unsure", "כשאתה לא בטוח"], ["guess", "כשאתה מנחש"]].forEach(([k, label]) => {
      if (cal[k].n) add(d, "div", "kv").append(span(label), span("צודק ב-" + Math.round(100 * cal[k].ok / cal[k].n) + "% (" + cal[k].n + " תשובות)"));
    });
  }
  j.exams.forEach(e => {
    const d = add(body, "div", "item"); add(d, "b", "", e.name);
    if (e.days_left != null) add(d, "small", "", "הבחינה בעוד " + e.days_left + " ימים" + (e.estimated ? " (הערכה)" : ""));
    const pct = e.units ? Math.round(100 * e.learned / e.units) : 0;
    add(d, "div", "kv").append(span("נלמד במפגשים"), span(e.learned + " / " + e.units + " יחידות · " + pct + "%"));
    add(add(d, "div", "bar"), "i", "").style.width = pct + "%";
    if (e.accuracy != null) {
      add(d, "div", "kv").append(span("דיוק בתרגול"), span(e.accuracy + "% · " + e.seen + " נענו · " + e.due + " לחזרה היום"));
      add(add(d, "div", "bar"), "i", e.accuracy >= 70 ? "ok" : "bad").style.width = e.accuracy + "%";
    }
    if (e.lessons.length) { add(d, "small", "", "לפי שיעור (מהחלש לחזק):"); e.lessons.forEach(l => add(d, "small", "", l.ok + "% · " + l.name + " (" + l.n + ")")); }
  });
  if (!j.exams.length) add(body, "div", "hint", "אין עדיין נתונים.");
}
function span(t) { const s = document.createElement("span"); s.textContent = t; return s; }

// ---- יומן טעויות
async function loadMistakes() {
  const j = await tool("mistakes", {mine: $("mistakesMine").checked}), list = $("mistakesList"); list.textContent = "";
  if (j.error) { item(list, errText(j.error)); return; }
  if (!j.mistakes.length) { item(list, "אין טעויות פתוחות. 💪"); return; }
  add(list, "div", "hint", j.total + " שאלות שהתשובה האחרונה עליהן הייתה שגויה");
  j.mistakes.forEach(m => {
    const d = item(list, m.stem, [m.exam, m.lesson, m.at].filter(Boolean).join(" · "));
    if (m.explanation) { const det = add(d, "details", ""); add(det, "summary", "", "ההסבר"); add(det, "div", "", m.explanation); }
    const acts = add(d, "div", "acts");
    add(acts, "button", "main", "תרגל שוב").onclick = async () => {
      const r = await tool("mistake_q", {id: m.id});
      if (r.error) { item(list, errText(r.error)); return; }
      openPane(""); r.q.retry = true; showQuestion(r.q, "תרגול חוזר");
    };
  });
}
$("mistakesMine").onchange = loadMistakes;

// ---- המפגשים הבאים
async function loadUpcoming() {
  const j = await tool("upcoming"), body = $("upcomingBody"); body.textContent = "";
  if (j.error) { body.textContent = errText(j.error); return; }
  add(body, "div", "hint", j.schedule);
  j.exams.forEach(e => {
    const fin = e.finish ? e.finish.split("-").reverse().slice(0, 2).join("/") : "—";
    const ex = e.exam_day ? e.exam_day.split("-").reverse().slice(0, 2).join("/") + (e.estimated ? " (הערכה)" : "") : "—";
    item(body, (e.ok ? "✅ " : "⚠️ ") + e.name, "סיום הלימוד: " + fin + " · הבחינה: " + ex);
  });
  add(body, "div", "hint", "המפגשים הקרובים");
  j.sessions.forEach(s => item(body, (s.active ? "▶ " : "") + s.label + " " + s.time + " · " + s.title, "כ-" + s.minutes + " דק' לימוד"));
  if (!j.sessions.length) item(body, "אין מפגשים מתוכננים.");
}

// ---- סימניות
async function loadMarks() { renderMarks(await tool("marks")); }
function renderMarks(j) {
  const now = $("markNow"), list = $("marksList"); now.textContent = ""; list.textContent = "";
  if (j.error) { item(list, errText(j.error)); return; }
  if (j.unit) add(now, "button", j.unitMarked ? "main" : "", (j.unitMarked ? "🔖 היחידה מסומנת" : "🔖 לחזור ליחידה הזאת")).onclick = async () => renderMarks(await tool("mark", {kind: "unit", id: j.unit}));
  if (j.question) add(now, "button", j.questionMarked ? "main" : "", (j.questionMarked ? "🔖 השאלה מסומנת" : "🔖 לחזור לשאלה הזאת")).onclick = async () => renderMarks(await tool("mark", {kind: "question", id: j.question}));
  if (!j.bookmarks.length) { item(list, "אין סימניות. 'לחזור לזה' מסמן את היחידה או השאלה שעל המסך."); return; }
  j.bookmarks.forEach(b => {
    const d = item(list, (b.kind === "unit" ? "📘 " : "❓ ") + b.title, [b.note, b.at].filter(Boolean).join(" · "));
    const x = add(d, "button", "x", "✕"); x.title = "הסרה";
    x.onclick = async () => renderMarks(await tool("mark", {kind: b.kind, id: b.ref}));
  });
}

// ---- חיפוש בחומר
async function askNow() {
  const q = $("askQ").value.trim(); if (!q) return;
  $("askOut").textContent = "מחפשת בחומר…"; $("askSend").disabled = true;
  const j = await tool("ask", {q});
  $("askSend").disabled = false;
  $("askOut").textContent = j.error ? errText(j.error) : j.answer + (j.sources && j.sources.length ? "\n\nמקורות: " + j.sources.join(" · ") : "");
}
$("askSend").onclick = askNow;
$("askQ").addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); askNow(); } });

// ---- הגדרות קול
const voicePrefs = (() => { try { return JSON.parse(localStorage.getItem("voice") || "{}"); } catch (e) { return {}; } })();
function applyVoice() {
  const rate = Math.min(1.4, Math.max(0.7, Number(voicePrefs.rate) || 1)), vol = Math.min(1, Math.max(0.2, Number(voicePrefs.vol) || 1));
  // טעינת קטע חדש מאפסת את המהירות לברירת המחדל, אז גם היא נקבעת
  audioEl.defaultPlaybackRate = rate; audioEl.playbackRate = rate; audioEl.preservesPitch = true; audioEl.volume = vol;
  $("rate").value = rate; $("rateVal").textContent = rate.toFixed(2).replace(/0$/, ""); $("vol").value = vol; $("volVal").textContent = Math.round(vol * 100) + "%";
  $("autoListen").checked = voicePrefs.autoListen !== false;
  try { localStorage.setItem("voice", JSON.stringify(voicePrefs)); } catch (e) {}
}
$("rate").oninput = e => { voicePrefs.rate = Number(e.target.value); applyVoice(); };
$("vol").oninput = e => { voicePrefs.vol = Number(e.target.value); applyVoice(); };
$("autoListen").onchange = e => { voicePrefs.autoListen = e.target.checked; applyVoice(); };
applyVoice();
document.querySelectorAll("#rail button").forEach(b => b.onclick = () => openPane(b.dataset.pane));
$("drawerClose").onclick = () => openPane("");
$("next").onclick = () => { if (state !== "thinking") goNext(); };
$("stop").onclick = async () => { openPane(""); setState("thinking", "סוגרת…"); loadStep(await day("stop")); };

async function sendTurn(text, again) {
  stopListening(); stopSpeaking();
  if (text) bubble("s", text);
  setState("thinking");
  const g = gen;
  let j, spoke = 0;
  try { j = await (await api("lesson/turn", {t: T, text: text || "", restart: !!again})).json(); }
  catch (e) { if (g === gen) { bubble("note", "החיבור נכשל. נסה שוב."); setState("idle"); } return; }
  if (g !== gen) return;
  if (j.error) {
    if (DAY && (j.error === "step" || j.error === "done")) { loadStep(await day("state")); return; }
    bubble("note", ERR[j.error] || "משהו השתבש.");
    setState(j.error === "busy" ? "idle" : "done"); return;
  }
  spoke = playToken + 1;                             // המזהה שההקראה של התור הזה תקבל
  if (j.resumed && j.history) {                      // חזרה לדף: כל השיחה, ולא רק הסוף
    j.history.slice(0, -1).forEach(h => bubble(h.r === "t" ? "t" : "s", h.x, h.parts));
    const el = bubble("t", j.text, j.parts); showVisual(j.visual);
    if (!j.done) await speak(j.parts || [j.text], null, el);   // שיעור שהסתיים לא מוקרא שוב מהסוף
    else spoke = playToken;
  } else {
    if (j.verdict) {                                 // הבדיקה של התשובה שלך, לפני ההסבר
      bubble("note verdict " + j.verdict, {right: "✅ תשובה נכונה", partial: "🟡 נכון חלקית", wrong: "❌ לא נכון, בוא נעבור על זה"}[j.verdict]);
      if (j.verdict === "right") guideCheer();
    }
    const cues = j.visuals && j.visuals.length ? j.visuals : null;
    const el = bubble("t", j.text, j.parts, cues);
    if (!cues) showVisual(j.visual);
    await speak(j.parts || [j.text], cues, el);
  }
  if (g !== gen) return;                             // בינתיים עברנו שלב
  const cut = playToken !== spoke;                   // נקטעה (✋, "לשמוע שוב"): מי שקטע ממשיך משם
  if (j.done && DAY) {
    stopListening(); mode = "wait"; teachDone = true; setState("idle", "ההסבר הסתיים");
    const c = card("סיימנו את ההסבר");
    action(c, "לשלב הבא ◀", goNext, true);
    action(c, "עכשיו אני אסביר", () => teachBackStart(goNext));
    action(c, "↺ להסביר שוב מההתחלה", restart); return;
  }
  if (j.done) {
    stopListening(); setState("done"); bubble("note", "סיימנו. אפשר לסגור את הדף ולחזור לטלגרם.");
    const c = card(); const b = add(c, "button", "", "↺ להסביר שוב מההתחלה");
    b.onclick = () => { c.remove(); state = "idle"; restart(); }; return;
  }
  if (cut || (state !== "speaking" && state !== "idle")) return;   // נקטעה: כבר מקשיבים או חושבים
  barge = false;
  if (voicePrefs.autoListen === false && !rec) { setState("idle", "תורך"); return; }   // הגדרות קול: בלי הקשבה אוטומטית
  if (rec) setState("listening"); else startListening();
}

// ---- הקראה: קטע אחרי קטע; הבא מוכן בזמן שהנוכחי מתנגן
const BOARD_LEAD = 1.5;                             // שניות שבהן ההמחשה מקדימה את המשפט שלה
const audioLen = new Map();                         // כתובת -> אורך בשניות, לפי גודל הקובץ (64kbps קבוע)
function fetchAudio(text, again) {
  return api("lesson/audio", {t: T, text}).then(r => r.blob()).then(b => {
    const url = URL.createObjectURL(b); audioLen.set(url, b.size * 8 / 64000); return url; })
    .catch(() => again ? null : fetchAudio(text, true));        // ניסיון שני, שלא ידולג קטע באמצע
}
async function speak(parts, cues, el) {
  const mine = ++playToken;
  setState("speaking");
  // הלוח מתחלף תוך כדי הדיבור: כל המחשה עולה כשההקראה מגיעה למקום שלה בטקסט
  const pending = (cues || []).slice();
  pending.forEach(v => { const im = new Image(); im.src = "lesson/visual/" + encodeURIComponent(v.id) + "?t=" + encodeURIComponent(T); });   // נטענות מראש: ההחלפה מיידית
  const due = (i, frac) => {
    while (pending.length && (pending[0].part < i || (pending[0].part === i && pending[0].at <= frac + 0.02)))
      showVisual(pending.shift());
  };
  const flush = () => { if (pending.length) showVisual(pending[pending.length - 1]); pending.length = 0; };
  // והטקסט נגלל יחד עם הדיבור, כדי שהמשפט שנאמר עכשיו יהיה על המסך
  const total = parts.reduce((n, p) => n + p.length, 0) || 1;
  let before = 0;
  let nowEl = null;
  const follow = (i, frac) => {
    if (!el || !el.isConnected) return;
    const pos = frac * parts[i].length;
    const sents = el.querySelectorAll('.sent[data-p="' + i + '"]');
    if (sents.length) {                              // המשפט שנאמר עכשיו מסומן ונשאר מול העיניים
      let cur = sents[sents.length - 1];
      for (const sp of sents) if (pos < +sp.dataset.b) { cur = sp; break; }
      if (cur !== nowEl) {
        el.classList.add("live");
        el.querySelectorAll(".sent").forEach(sp => { sp.classList.remove("now");
          if (+sp.dataset.p < i || (+sp.dataset.p === i && +sp.dataset.b <= +cur.dataset.a)) sp.classList.add("said"); });
        cur.classList.add("now"); nowEl = cur;
        const top = cur.offsetTop - talk.offsetTop - talk.clientHeight * 0.3;
        talk.scrollTo({top: Math.max(0, top), behavior: "smooth"});
      }
      return;
    }
    const room = el.offsetHeight - talk.clientHeight * 0.55;
    if (room <= 0) return;
    const at = (before + frac * parts[i].length) / total;
    talk.scrollTop = Math.max(0, el.offsetTop - talk.offsetTop - 6 + at * room);
  };
  const settle = () => { if (el && el.isConnected) { el.classList.remove("live"); el.querySelectorAll(".sent").forEach(sp => sp.classList.remove("now", "said")); } };
  due(0, 0);
  if (handsFree && mode === "teach" && !teachDone) startListening(true);   // קטיעה בדיבור: רק בזמן הסבר
  // כל הקטעים מוזמנים מראש (עד שלושה במקביל), כדי שלא תהיה שתיקה בין קטע לקטע
  const urls = [];
  const order = i => { if (i < parts.length && !urls[i]) urls[i] = fetchAudio(parts[i]); };
  for (let i = 0; i < parts.length; i++) {
    order(i); order(i + 1); order(i + 2);
    const url = await urls[i];
    if (mine !== playToken) { flush(); settle(); return; }     // נקטעה: הלוח מציג את המצב הסופי של התור
    due(i, 0); follow(i, 0);
    if (!url) { due(i, 1); before += parts[i].length; continue; }   // בלי קול: הכתוביות נשארות
    await new Promise(done => {
      const finish = () => { audioEl.onended = audioEl.onerror = audioEl.onpause = audioEl.ontimeupdate = null; audioLen.delete(url); URL.revokeObjectURL(url); done(); };
      audioEl.onended = audioEl.onerror = finish; curFinish = finish;
      audioEl.onpause = () => { if (!userPaused) finish(); };     // עצירה של רון משאירה את המקום
      // בטלפונים האורך של קובץ שמע כזה לא תמיד ידוע לנגן (Infinity), ואז המסך והלוח
      // לא התקדמו עם הדיבור: לוקחים את האורך מגודל הקובץ
      const known = audioLen.get(url) || 0;
      const tick = () => {
        if (mine !== playToken) return;
        const dur = isFinite(audioEl.duration) && audioEl.duration > 0 ? audioEl.duration : known;
        if (!dur) return;
        const frac = Math.min(1, audioEl.currentTime / dur);
        due(i, Math.min(1, frac + BOARD_LEAD / dur)); follow(i, frac);   // הלוח מקדים מעט את המילים
      };
      audioEl.ontimeupdate = tick;
      audioEl.src = url; playing = true;
      audioEl.playbackRate = audioEl.defaultPlaybackRate || 1;
      audioEl.onplaying = () => { guideTalk(true); showPause(); };
      audioEl.play().catch(finish);
    });
    playing = false; audioEl.onplaying = null; guideTalk(false); curFinish = null; showPause();
    if (mine !== playToken) { flush(); settle(); return; }
    due(i, 1); before += parts[i].length;
  }
  flush(); settle();
  if (mine === playToken && state === "speaking") setState("idle");
}
let userPaused = false, curFinish = null;
const PAUSE_ICON = '<svg viewBox="0 0 24 24"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>', PLAY_ICON = '<svg viewBox="0 0 24 24"><path d="M7 4l13 8-13 8z"/></svg>';
function showPause() {
  const b = $("pause"); b.disabled = !(playing || userPaused);
  b.innerHTML = userPaused ? PLAY_ICON : PAUSE_ICON; b.classList.toggle("main", userPaused);
  b.title = userPaused ? "להמשיך מאותו מקום" : "עצירה";
}
function togglePause() {                             // עוצר במקום, וממשיך מאותה מילה
  if (!userPaused) {
    if (!playing) return;
    userPaused = true; stopListening(); audioEl.pause(); guideTalk(false);
    pill.className = ""; pill.textContent = "בהשהיה";
  } else {
    userPaused = false; pill.className = "speak"; pill.textContent = "ניקול מדברת";
    audioEl.play().catch(() => { if (curFinish) curFinish(); });
  }
  showPause();
}
function stopSpeaking() {
  const held = userPaused; userPaused = false;
  playToken++; guideTalk(false);
  if (playing) { try { audioEl.pause(); } catch (e) {} playing = false; }
  if (held && curFinish) curFinish();                // היה בהשהיה: משחררים את ההקראה שחיכתה
  showPause();
}

// ---- הקשבה: זיהוי דיבור בדפדפן, ואם אין — הקלטה שנשלחת לתמלול
function startListening(whileSpeaking) {
  if (state === "thinking" || state === "done") return;
  stopped = false; if (!whileSpeaking) quietRuns = 0;
  if (SR) return startRecognition(whileSpeaking);
  if (!whileSpeaking) startRecording();
}
function startRecognition(whileSpeaking) {
  if (rec) { if (!whileSpeaking) barge = false; return; }
  barge = !!whileSpeaking;
  rec = new SR(); rec.lang = "he-IL"; rec.interimResults = true; rec.continuous = false;
  let finalText = "", live = null;
  rec.onresult = e => {
    let interim = "";
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const r = e.results[i];
      if (r.isFinal) finalText += r[0].transcript + " "; else interim += r[0].transcript;
    }
    if (barge && (finalText + interim).trim().length > 3) { stopSpeaking(); setState("listening"); barge = false; }
    if (!barge) {
      if (!live) live = bubble("s", "");
      live.textContent = (finalText + interim).trim() || "…";
      talk.scrollTop = talk.scrollHeight;
    }
  };
  rec.onerror = e => {
    if (e.error !== "no-speech" && e.error !== "aborted") stopped = true;   // תקלה אמיתית: לא מנסים שוב לבד
    if (e.error === "not-allowed" || e.error === "service-not-allowed") bubble("note", "אין הרשאה למיקרופון. אפשר להקליד.");
  };
  rec.onend = () => {
    rec = null;
    const said = finalText.trim();
    if (live) live.remove();
    if (said && !barge) deliver(said);
    else if (barge && state === "speaking") startRecognition(true);   // ממשיכים להקשיב עד סוף הדיבור
    else if (state === "listening") {
      // הדפדפן מפסיק להקשיב אחרי כמה שניות של שקט. מי שחושב על התשובה לא צריך ללחוץ שוב:
      // ממשיכים להקשיב עוד כמה סבבים, ורק אז חוזרים ל"מוכנה".
      // באנדרואיד כל התחלת הקשבה משמיעה צפצוף של המכשיר, אז שם לא מחדשים לבד
      if (!ANDROID && !stopped && !said && quietRuns < 4) { quietRuns++; startRecognition(false); }
      else setState("idle");
    }
  };
  try { rec.start(); if (!barge) setState("listening"); } catch (e) { rec = null; }
}
async function startRecording() {
  if (recorder) return;
  try {
    stream = stream || await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}});
  } catch (e) { bubble("note", "אין הרשאה למיקרופון. אפשר להקליד."); return; }
  const chunks = [];
  recorder = new MediaRecorder(stream);
  recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
  recorder.onstop = async () => {
    const type = recorder.mimeType || "audio/webm"; recorder = null;
    const blob = new Blob(chunks, {type});
    if (blob.size < 1500) { setState("idle"); return; }
    setState("thinking", "מתמללת…");
    const form = new FormData(); form.append("t", T); form.append("audio", blob, "speech");
    try {
      const j = await (await api("lesson/stt", form, true)).json();
      if (j.text) deliver(j.text); else { bubble("note", "לא שמעתי. נסה שוב."); setState("idle"); }
    } catch (e) { bubble("note", "התמלול נכשל. אפשר להקליד."); setState("idle"); }
  };
  recorder.start(); setState("listening");
  autoStop(recorder);
}
function autoStop(r) {                               // עוצר אחרי שתיקה של שנייה וחצי
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const an = ctx.createAnalyser(); an.fftSize = 1024;
    ctx.createMediaStreamSource(stream).connect(an);
    const buf = new Uint8Array(an.fftSize); let spoke = false, quiet = 0; const t0 = Date.now();
    const tick = () => {
      if (recorder !== r) { ctx.close(); return; }
      an.getByteTimeDomainData(buf);
      let sum = 0; for (const v of buf) sum += (v - 128) * (v - 128);
      const loud = Math.sqrt(sum / buf.length) > 6;
      if (loud) { spoke = true; quiet = 0; } else quiet += 100;
      if ((spoke && quiet >= 1500) || Date.now() - t0 > 60000) { r.stop(); ctx.close(); return; }
      setTimeout(tick, 100);
    };
    tick();
  } catch (e) {}
}
function stopListening() {
  stopped = true;
  if (rec) { try { rec.stop(); } catch (e) {} }
  if (recorder && recorder.state === "recording") recorder.stop();
}

$("mic").onclick = () => {
  if (state === "listening") { stopListening(); return; }
  stopSpeaking(); startListening();
};
$("cut").onclick = () => { stopSpeaking(); startListening(); };
$("pause").onclick = togglePause;
function sendTyped() {
  const v = $("txt").value.trim(); if (!v || state === "thinking" || state === "done") return;
  if (mode === "open" || mode === "guided" || mode === "teachback") { $("txt").value = ""; deliver(v); return; }
  if (mode !== "teach") return;
  $("txt").value = ""; sendTurn(v);
}
try { if (localStorage.getItem("guide") === "0") $("withGuide").checked = false; } catch (e) {}
$("send").onclick = sendTyped;
$("txt").addEventListener("keydown", e => { if (e.key === "Enter") sendTyped(); });
$("go").onclick = async () => {
  handsFree = $("hands").checked && !!SR;
  applyLook(); setGuideOn($("withGuide").checked);
  if (!SR && !(navigator.mediaDevices && window.MediaRecorder))
    $("startErr").textContent = "הדפדפן הזה לא תומך במיקרופון. אפשר להקליד.";
  $("start").style.display = "none";
  audioEl.src = SILENCE; audioEl.play().catch(() => {});      // פותח את הקול בתוך הלחיצה
  keepAwake();
  if (DAY) { loadStep(await day("state")); return; }
  sendTurn("");
};
setState("idle");

// תצוגה: ערכת צבעים וגודל טקסט, נשמרים בדפדפן
(function () {
  let view = {}; try { view = JSON.parse(localStorage.getItem("view") || "{}"); } catch (e) {}
  const apply = () => {
    if (view.theme) document.documentElement.dataset.theme = view.theme; else delete document.documentElement.dataset.theme;
    document.documentElement.style.setProperty("--fs", view.fs || 1);
    document.querySelectorAll("#themeSeg button").forEach(b => b.classList.toggle("on", (b.dataset.v || "") === (view.theme || "")));
    document.querySelectorAll("#fsSeg button").forEach(b => b.classList.toggle("on", +b.dataset.v === +(view.fs || 1)));
    try { localStorage.setItem("view", JSON.stringify(view)); } catch (e) {}
  };
  document.querySelectorAll("#themeSeg button").forEach(b => b.onclick = () => { view.theme = b.dataset.v; apply(); });
  document.querySelectorAll("#fsSeg button").forEach(b => b.onclick = () => { view.fs = +b.dataset.v; apply(); });
  apply();
})();
</script></body></html>"""


def page(token: str) -> Optional[str]:
    live = room(token)
    if live is None:
        return None
    return (PAGE.replace("__TOPIC__", json.dumps(live["topic"], ensure_ascii=False)
                         .replace("</", "<\\/"))
            .replace("__DAY__", "true" if live["blocks"] is not None else "false"))
