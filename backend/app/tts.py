"""
תשובות קוליות — ניקול עונה בקול כשמדברים אליה בקול.

edge-tts משתמש בקולות הנוירליים של מיקרוסופט: חינמי, בלי מפתח,
ועם קול עברי טבעי. הסינתזה מייצרת mp3; טלגרם דורש OGG/Opus כדי
שההודעה תוצג כהודעה קולית (עיגול עם גל), אז ממירים עם ffmpeg.
אם ffmpeg חסר — שולחים כקובץ שמע רגיל. אם הסינתזה נכשלת —
נשלח טקסט בלבד, כרגיל. הקול לעולם לא חוסם תשובה.
"""

import asyncio
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# קול עברי נשי — מתאים לניקול. אפשר להחליף ב-.env
VOICE = os.getenv("TTS_VOICE", "he-IL-HilaNeural")

# תקרה: תשובות ארוכות נשארות טקסט. אף אחד לא רוצה נאום של דקה.
MAX_CHARS = int(os.getenv("TTS_MAX_CHARS", "400"))

_FFMPEG = shutil.which("ffmpeg")

# קול טבעי יותר: Gemini TTS (AI Studio). פעיל כשמוגדר TTS_GEMINI_MODEL
# ויש GEMINI_API_KEY. כל כישלון (מכסה, מודל לא קיים) -> חזרה ל-edge-tts.
GEMINI_TTS_MODEL = os.getenv("TTS_GEMINI_MODEL", "")
GEMINI_TTS_VOICE = os.getenv("TTS_GEMINI_VOICE", "Kore")
GEMINI_TTS_STYLE = os.getenv(
    "TTS_GEMINI_STYLE",
    "דברי בעברית, בטון חם, טבעי ושיחתי, כמו עוזרת אישית שמדברת עם חבר:")


GEMINI_TTS_TEMPERATURE = os.getenv("TTS_GEMINI_TEMPERATURE", "0.5")
_steady = True

PCM_RATE = 24000
TAIL_GAP_MS, TAIL_BURST_MS = 150, 300
TAIL_KEEP_MS = 60
SILENT_RMS = 104                # ‎-50dB מתחת לעוצמה המרבית


HOT_PEAK = 30000                # חלון שמגיע (כמעט) לעוצמה המרבית
HOT_WINDOWS = 3                 # כמה חלונות כאלה בסוף ההקלטה הם הפרץ
BURST_MS = 400                  # הפרץ כולו נמצא בחלק הזה של סוף ההקלטה
QUIET_PEAK = 3000               # השקט שלפני הפרץ


def _trim_clipped_burst(pcm: bytes, rate: int = PCM_RATE) -> bytes:
    """
    נמדד על 16 הקלטות אמיתיות מהשרת, ונמצא בכולן: הדיבור דועך, אחרי 50 עד 100
    אלפיות שנייה של שקט בא פרץ רעש של כ-170 אלפיות שנייה בעוצמה המרבית. הדיבור
    עצמו מגיע עד כ-85% מהמרב ולא יותר, ולכן הסימן הוא כמה חלונות של 10 אלפיות
    שנייה שמגיעים למרב, ב-400 אלפיות השנייה האחרונות, אחרי שקט. חותכים מתחילת
    השקט הזה, כך שסוף המילה האחרונה נשאר.
    """
    import array
    win = rate // 100
    look = min(len(pcm) // 2, rate * 2)
    if look < win * 60:
        return pcm
    tail = array.array("h")
    tail.frombytes(pcm[len(pcm) - look * 2:])
    wins = [tail[i:i + win] for i in range(0, len(tail) - win + 1, win)]
    peaks = [max(abs(v) for v in w) for w in wins]
    end = len(wins) - 1
    while end >= 0 and peaks[end] < SILENT_RMS * 2:
        end -= 1
    first = max(0, end - BURST_MS // 10)
    hot = [i for i in range(first, end + 1) if peaks[i] >= HOT_PEAK]
    if len(hot) < HOT_WINDOWS:
        return pcm
    k = hot[0] - 1
    onset = 0
    while k >= 0 and peaks[k] > QUIET_PEAK and onset < 3:   # העלייה של הפרץ עצמו
        k -= 1
        onset += 1
    if k < 0 or peaks[k] > QUIET_PEAK:
        return pcm                                    # אין שקט לפני: זה דיבור חזק, לא הפרץ
    quiet_end = k
    while k > 0 and peaks[k - 1] <= QUIET_PEAK and quiet_end - k < 25:
        k -= 1
    if quiet_end - k + 1 < 2:
        return pcm                                    # שקט של חלון בודד אינו הפסקה
    # לפני הפרץ יש לפעמים רחש חלש (כ-80 אלפיות שנייה). חותכים בנקודה השקטה ביותר
    # שבין סוף הדיבור לפרץ: מה שלפניה הוא דעיכת המילה האחרונה, מה שאחריה רחש.
    cut = min(range(k, quiet_end + 1), key=lambda i: (peaks[i], i))
    keep = (len(pcm) // 2 - look) + (cut + 1) * win
    return pcm[:keep * 2]


def trim_tail(pcm: bytes, rate: int = PCM_RATE) -> bytes:
    """
    מודל הקול מסיים כל הקלטה ברעש: אחרי המילה האחרונה באה שתיקה של כרבע שנייה,
    ואחריה פרץ רעש חזק וקצר (כ-170 אלפיות שנייה, זהה בין הקלטות). זה הרעש
    שנשמע בסוף כל קטע ובכל תפר בין קטעים. כאן הוא נחתך.

    נחתך רק מה שנראה כך בדיוק: קטע קצר בסוף, אחרי שתיקה ברורה, שהוא רועש
    (הרבה חציות אפס) או בעוצמה מרבית. מילה אחרונה אמיתית אחרי הפסקה לא נחתכת.
    """
    import array
    import math
    pcm = _trim_clipped_burst(pcm, rate)
    win = rate // 100                                 # 10 אלפיות שנייה
    look = min(len(pcm) // 2, int(rate * 1.5))
    if look < win * 40:
        return pcm
    tail = array.array("h")
    tail.frombytes(pcm[len(pcm) - look * 2:])
    wins = [tail[i:i + win] for i in range(0, len(tail) - win + 1, win)]
    loud = [math.sqrt(sum(v * v for v in w) / win) >= SILENT_RMS for w in wins]
    end = len(wins) - 1
    while end >= 0 and not loud[end]:
        end -= 1
    if end < 0:
        return pcm
    # הולכים אחורה מהסוף עד שתיקה ארוכה. בתוך פרץ הרעש עצמו יש רגעים שקטים
    # קצרים, ולכן רק שתיקה של TAIL_GAP_MS ומעלה נחשבת לגבול שלפניו.
    need, quiet, i = TAIL_GAP_MS // 10, 0, end
    while i >= 0 and quiet < need and (end - i) * 10 <= TAIL_BURST_MS + TAIL_GAP_MS:
        quiet = 0 if loud[i] else quiet + 1
        i -= 1
    if quiet < need:
        return pcm                                    # אין שתיקה ברורה לפני הסוף: זה דיבור
    start = i + quiet                                 # החלון השקט האחרון לפני הפרץ
    gap = i
    while gap >= 0 and not loud[gap]:
        gap -= 1
    if gap < 0 or (end - start) * 10 > TAIL_BURST_MS:
        return pcm
    burst = [v for w in wins[start + 1:end + 1] for v in w]
    crossings = sum((burst[i] >= 0) != (burst[i - 1] >= 0) for i in range(1, len(burst)))
    noisy = crossings / 2 / (len(burst) / rate) >= 3300
    clipped = max(abs(v) for v in burst) >= 32000
    if not (noisy or clipped):
        return pcm
    keep = (len(pcm) // 2 - look) + (gap + 1) * win + rate * TAIL_KEEP_MS // 1000
    return pcm[:keep * 2]


async def gemini_pcm(text: str, style: Optional[str] = None,
                     timeout: float = 30.0) -> Optional[bytes]:
    """PCM 24kHz מונו מ-Gemini TTS. None כשהוא לא מוגדר או נכשל."""
    key = os.getenv("GEMINI_API_KEY", "")
    if not (GEMINI_TTS_MODEL and key and _FFMPEG):
        return None
    import base64
    import httpx
    global _steady
    style = GEMINI_TTS_STYLE if style is None else style
    body = {
        "contents": [{"parts": [{"text": f"{style}\n{text}" if style else text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {
                "prebuiltVoiceConfig": {"voiceName": GEMINI_TTS_VOICE}}},
        },
    }
    if _steady and GEMINI_TTS_TEMPERATURE:            # פחות אקראיות: אותו קול ואותה נימה בין הקלטות
        body["generationConfig"]["temperature"] = float(GEMINI_TTS_TEMPERATURE)
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{GEMINI_TTS_MODEL}:generateContent")
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers={"x-goog-api-key": key}, json=body)
            if resp.status_code == 400 and "temperature" in body["generationConfig"]:
                _steady = False                       # המודל לא מקבל את הפרמטר: בלי, ולא לנסות שוב
                logger.warning("Gemini TTS דחה temperature: %s", resp.text[:200])
                del body["generationConfig"]["temperature"]
                resp = await client.post(url, headers={"x-goog-api-key": key}, json=body)
        if resp.status_code >= 400:
            logger.warning("Gemini TTS %s: %s", resp.status_code, resp.text[:300])
            return None
        part = resp.json()["candidates"][0]["content"]["parts"][0]
        return trim_tail(base64.b64decode(part["inlineData"]["data"]))
    except Exception as exc:
        logger.warning("Gemini TTS נכשל: %s", exc)
        return None


async def _gemini_tts(text: str) -> Optional[bytes]:
    """PCM 24kHz מ-Gemini -> OGG/Opus. None בכשל."""
    pcm = await gemini_pcm(text)
    if not pcm:
        return None
    proc = await asyncio.create_subprocess_exec(
        _FFMPEG, "-hide_banner", "-loglevel", "error",
        "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", "pipe:0",
        "-c:a", "libopus", "-b:a", "32k", "-f", "ogg", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate(pcm)
    return out if proc.returncode == 0 and out else None


async def synthesize(text: str) -> tuple[Optional[bytes], str]:
    """
    (בייטים, סוג) — סוג הוא 'voice' (ogg/opus) או 'audio' (mp3).
    (None, '') בכל כישלון.
    """
    if not text or len(text) > MAX_CHARS:
        return None, ""

    natural = await _gemini_tts(text)
    if natural:
        return natural, "voice"

    try:
        import edge_tts
    except ImportError:
        logger.warning("edge-tts לא מותקן — אין תשובות קוליות")
        return None, ""

    tmp = Path(tempfile.mkdtemp())
    mp3 = tmp / "reply.mp3"
    try:
        await edge_tts.Communicate(text, VOICE).save(str(mp3))

        if _FFMPEG:
            ogg = tmp / "reply.ogg"
            proc = await asyncio.create_subprocess_exec(
                _FFMPEG, "-y", "-i", str(mp3),
                "-c:a", "libopus", "-b:a", "32k", str(ogg),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
            if proc.returncode == 0 and ogg.exists():
                return ogg.read_bytes(), "voice"

        return mp3.read_bytes(), "audio"

    except Exception as exc:
        logger.error("סינתזת קול נכשלה: %s", exc)
        return None, ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
