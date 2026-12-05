"""
בדיקת פתרון בכתב יד.

רון מצלם את דף הפתרון שלו ושולח. אם יש שאלת תרגול פתוחה, הבדיקה היא מול
השאלה והפתרון שלה; אחרת (כיתוב "פתרון") התרגיל נקרא מהתמונה עצמה.
התשובה: איפה השורה הראשונה שבה הדרך השתבשה, למה, ואיך ממשיכים נכון —
ולא רק "נכון/לא נכון".

הקריאה היא למודל הראייה (Gemini), אותו אחד שקורא את החוברות.
"""

import base64
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

CAPTION = re.compile(r"פתרון|פתרתי|תבדקי|בדקי|הדרך שלי|איפה טעיתי")
TAG = "[בדיקת פתרון]"

PROMPT = (
    "בתמונה פתרון בכתב יד של רון, שלומד לבחינת רישוי בנושא {exam}.\n{task}\n"
    "עברי על הפתרון שורה אחרי שורה ובדקי כל צעד: הנוסחה שנבחרה, ההצבה, והחשבון "
    "עצמו (חשבי מחדש כל שורה). כתבי בעברית פשוטה, בלי Markdown, במבנה הזה:\n"
    "מה עשית: משפט אחד על הדרך שרון בחר.\n"
    "השורה הראשונה שבה זה משתבש: צטטי אותה כפי שהיא כתובה, ואמרי מה היה צריך "
    "להיות שם. אם הכול נכון כתבי 'אין — הדרך נכונה'.\n"
    "למה: סוג הטעות — נוסחה לא מתאימה, הצבה שגויה, טעות חשבון, יחידות, סימן, "
    "או קריאה לא נכונה של השאלה.\n"
    "מכאן ממשיכים כך: שלושה-ארבעה צעדים קצרים עד התשובה הנכונה.\n"
    "אם חלק מהכתב לא קריא — אמרי איזה חלק ואל תנחשי מה כתוב בו. אל תמציאי "
    "שורות שלא מופיעות בתמונה.\n"
    "בשורה האחרונה כתבי בדיוק אחד מאלה: [ציון: נכון] / [ציון: חלקי] / [ציון: שגוי]"
)
WITH_QUESTION = (
    "זה הפתרון שלו לתרגיל הבא.\n\nהתרגיל:\n{stem}\n{options}\n"
    "התשובה הנכונה: {correct}\nהפתרון הרשום אצלנו: {solution}"
)
NO_QUESTION = ("התרגיל עצמו אמור להופיע בתמונה או בכיתוב. כיתוב התמונה: {caption}\n"
               "אם אי אפשר להבין מה התרגיל — אמרי זאת ובקשי שיצלם גם את השאלה.")


def _image(message: dict) -> Optional[dict]:
    if message.get("photo"):
        return message["photo"][-1]                   # הגודל הגדול ביותר
    doc = message.get("document") or {}
    return doc if str(doc.get("mime_type", "")).startswith("image/") else None


def _mime(raw: bytes) -> str:
    """סוג התמונה לפי התוכן (קובץ שנשלח כמסמך יכול להיות PNG או WebP)."""
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def open_question(chat_id: int) -> Optional[dict]:
    """שאלת התרגול שרון עובד עליה עכשיו (נשלחה ב-6 השעות האחרונות ועוד לא נענתה)."""
    sess = tutor._session(chat_id)
    if not sess:
        return None
    if tutor._now() - datetime.fromisoformat(sess["asked_at"]) > timedelta(hours=6):
        return None
    return tutor._one("SELECT * FROM tutor_questions WHERE id = ?", (sess["question_id"],))


def wants(chat_id: int, message: dict) -> bool:
    """תמונה שהיא פתרון: כיתוב מתאים, או תמונה בלי כיתוב מיד אחרי שאלת תרגול."""
    if not _image(message):
        return False
    caption = message.get("caption") or ""
    if CAPTION.search(caption):
        return True
    return (not caption and open_question(chat_id) is not None
            and tutor.last_assistant(chat_id).startswith("[שאלת תרגול]"))


async def check(chat_id: int, message: dict) -> None:
    from app import features, tutor_teach, vision
    try:
        raw = await vision._download_photo(_image(message)["file_id"])
        if not raw:
            await features.send_long(chat_id, "לא הצלחתי להוריד את התמונה. נסה לשלוח שוב.")
            return
        q = open_question(chat_id)
        if q:
            options = json.loads(q["options"]) if q["kind"] == "mcq" else []
            task = WITH_QUESTION.format(
                stem=q["stem"],
                options="\n".join(f"{tutor.LETTERS[i]}. {o}" for i, o in enumerate(options)),
                correct=(f"{tutor.LETTERS[q['correct']]}. {options[q['correct']]}"
                         if options else "ראי בפתרון"),
                solution=(q.get("explanation") or "אין — פתרי בעצמך לפני הבדיקה")[:3000])
        else:
            task = NO_QUESTION.format(caption=message.get("caption") or "(אין)")
        reply = await vision.vertex_call([
            {"text": PROMPT.format(exam=tutor_teach._exam_name(q["exam"] if q else None),
                                   task=task)},
            {"inline_data": {"mime_type": _mime(raw),
                             "data": base64.b64encode(raw).decode("ascii")}},
        ], max_tokens=4000, timeout=120.0)
        if not reply:
            await features.send_long(chat_id, "קריאת התמונה נכשלה כרגע. נסה שוב בעוד דקה.")
            return
        mark = re.search(r"\[ציון:\s*(נכון|חלקי|שגוי)\]", reply)
        text = re.sub(r"\[ציון:[^\]]*\]", "", reply).strip()
        tail = ""
        if q and q["kind"] == "open" and mark:
            sess = tutor._session(chat_id)
            grade = {"נכון": 5, "חלקי": 3, "שגוי": 0}[mark.group(1)]
            days = tutor.record_attempt(q["id"], grade, sess["hints"], sess["pushed"])
            tutor._close_session(chat_id, q["id"])
            tail = f"\n\n(נרשם. התרגיל יחזור {tutor._when(days)}.)"
        elif q and q["kind"] == "mcq":
            tail = "\n\nעכשיו בחר את התשובה בכפתורים של השאלה."
        db.add_message(chat_id, "assistant", f"{TAG} {text[:1200]}")
        await features.send_long(chat_id, "✍️ " + text + tail)
    except Exception as exc:
        logger.exception("בדיקת פתרון נכשלה")
        await features.send_long(chat_id, f"בדיקת הפתרון נכשלה: {exc}")


def start(chat_id: int, message: dict) -> None:
    tutor._spawn(check(chat_id, message))
