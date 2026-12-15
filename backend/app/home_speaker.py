"""
הכרזות ברמקול הביתי (Google Nest / כל רמקול Cast).

הרמקול מקבל שידור רק מתוך הרשת הביתית, והשרת בענן. לכן: השרת מכין את ההכרזה
כקובץ שמע עם כתובת ציבורית חד-פעמית ושם אותה בתור; סוכן קטן על המחשב הביתי
(tools/nest_agent.py) שואל כל כמה שניות אם יש משהו בתור, ומורה לרמקול לנגן את
הכתובת. הרמקול מוריד את הקובץ בעצמו מהשרת.
"""
import logging
import re
import secrets
from datetime import datetime, timedelta
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS home_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT NOT NULL UNIQUE, body TEXT NOT NULL, audio BLOB NOT NULL,
    created_at TEXT NOT NULL, played_at TEXT
);
"""

FRESH_MIN = 20                  # הכרזה שלא נוגנה בזמן הזה כבר לא רלוונטית
AGENT_ALIVE_MIN = 10            # הסוכן נחשב מחובר אם שאל בדקות האחרונות
MAX_TEXT = 900


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)


def _kv(key: str, value: Optional[str] = "__get__") -> Optional[str]:
    from app import tutor_rg
    if value == "__get__":
        return tutor_rg.kv_get(key)
    tutor_rg.kv_set(key, value)
    return value


def enabled() -> bool:
    return _kv("home_speaker") != "off"


def agent_alive() -> bool:
    seen = _kv("home_seen")
    try:
        return bool(seen) and tutor._now() - datetime.fromisoformat(seen) \
            <= timedelta(minutes=AGENT_ALIVE_MIN)
    except ValueError:
        return False


async def announce(text: str, force: bool = False) -> bool:
    """
    מכניסה הכרזה לתור של הרמקול. לא עושה כלום כשההכרזות כבויות או כשהמחשב
    הביתי לא מחובר (אין מי שינגן), אלא אם force.
    """
    from app import tutor_live
    text = re.sub(r"\s+", " ", text or "").strip()[:MAX_TEXT]
    if not text or not (force or (enabled() and agent_alive())):
        return False
    try:
        mp3 = await tutor_live.speak(text)
    except Exception as exc:
        logger.warning("הכנת הכרזה נכשלה: %s", exc)
        return False
    if not mp3:
        return False
    tutor._exec("INSERT INTO home_queue (token, body, audio, created_at) VALUES (?, ?, ?, ?)",
                (secrets.token_urlsafe(24), text, mp3, tutor._now().isoformat()))
    return True


def next_item() -> Optional[dict]:
    """הפריט הבא לניגון (הישן ביותר שעוד טרי), ורישום שהסוכן מחובר."""
    from app import tutor_live
    _kv("home_seen", tutor._now().isoformat())
    limit = (tutor._now() - timedelta(minutes=FRESH_MIN)).isoformat()
    tutor._exec("DELETE FROM home_queue WHERE created_at < ?",
                ((tutor._now() - timedelta(days=1)).isoformat(),))
    if not enabled():
        return None
    row = tutor._one("SELECT id, token, body FROM home_queue WHERE played_at IS NULL "
                     "AND created_at >= ? ORDER BY id LIMIT 1", (limit,))
    base = tutor_live._public_url()
    if not row or not base.startswith("https://"):
        return None
    return {"id": row["id"], "text": row["body"], "url": f"{base}/home/audio/{row['token']}.mp3"}


def mark_played(item_id) -> None:
    tutor._exec("UPDATE home_queue SET played_at = ? WHERE id = ?",
                (tutor._now().isoformat(), item_id))


def audio(token: str) -> Optional[bytes]:
    row = tutor._one("SELECT audio FROM home_queue WHERE token = ?", (token,))
    return bytes(row["audio"]) if row else None


# ---------------------------------------------------------------- פקודות בטלגרם

SAY_RE = r"^(תכריזי|תגידי|תשמיעי) ברמקול[:\s]+(.+)$"
SWITCH_RE = r"^(הכרזות ברמקול|רמקול)[:\s]*(כבי|הפעילי|לכבות|להפעיל|כבוי|פעיל)$|^(כבי|הפעילי) (את )?(ה)?(הכרזות ברמקול|רמקול)$"
STATUS_RE = r"^(בדיקת רמקול|מצב (ה)?רמקול|רמקול)$"


def status_text() -> str:
    if not enabled():
        return "🔈 ההכרזות ברמקול כבויות. להפעלה: 'הפעילי רמקול'."
    if agent_alive():
        return "🔊 הרמקול מחובר: המחשב הביתי מקשיב לתור ההכרזות."
    return ("🔈 ההכרזות פעילות, אבל המחשב הביתי לא מחובר כרגע (הוא צריך להיות דלוק, "
            "ועליו רץ nest_agent). עד שיתחבר, ההכרזות לא מוכנות ולא נשמרות.")


async def quick(chat_id: int, t: str) -> Optional[str]:
    m = re.search(SAY_RE, t)
    if m:
        if not agent_alive():
            return status_text()
        ok = await announce(m.group(2), force=True)
        return "🔊 נשלח לרמקול." if ok else "הכנת ההקראה נכשלה, נסה שוב."
    m = re.search(SWITCH_RE, t)
    if m:
        off = "כב" in t
        _kv("home_speaker", "off" if off else "on")
        return status_text()
    if re.search(STATUS_RE, t):
        if enabled() and agent_alive():
            await announce("בדיקה. הרמקול מחובר לניקול.", force=True)
            return status_text() + " שלחתי הכרזת בדיקה."
        return status_text()
    return None
