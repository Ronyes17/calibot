"""
מחליף את הפונקציה telegram_webhook ב-backend/app/api/routes.py.

סדר הטיפול חשוב — כל שלב חוסך את הבאים אחריו:
    1. הרשאה        זר לא מגיע לשום דבר
    2. לחיצת כפתור  callback_query, לא הודעה
    3. הודעה קולית  תמלול -> ממשיך כטקסט רגיל
    4. פקודה מהירה  /today, /tasks — בלי מודל בכלל, מיידי וחינם
    5. אישור בטקסט  "כן"/"לא" על הצעה פתוחה
    6. הסוכן        רק מה שלא נתפס למעלה מגיע למודל
"""

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request, UploadFile, File, Form, Header, HTTPException

from app import agent
from app import confirm
from app import db
from app import executors
from app import policy
from app import vision
from app import vision
from app import voice
from app.api.models import TelegramUpdate
from app.services.google_calendar import GoogleCalendarService
from app import tts
from app.services.telegram import send_telegram_message, send_telegram_voice

logger = logging.getLogger(__name__)
router = APIRouter()
TZ = ZoneInfo("Asia/Jerusalem")

calendar_service = GoogleCalendarService()


@router.get("/study/rg/done")
async def study_rg_done(token: str = "", x_study_token: str = Header(default="")):
    """רשימת הכתובות שכבר עובדו — המחשב מדלג עליהן."""
    from app import tutor_rg
    if not _study_token_ok(x_study_token, token):
        raise HTTPException(status_code=403, detail="bad token")
    paused = tutor_rg.pause_until()
    return {"done": tutor_rg.done_urls(), "courses": tutor_rg.courses(),
            # המחשב מעלה מהר ממה שהשרת מעבד: הוא מחכה כשהתור מלא או כשהמכסה נגמרה
            "queued": tutor_rg.queued(), "max_queue": tutor_rg.MAX_QUEUE,
            "pause_until": paused.isoformat() if paused else "",
            "pause_reason": tutor_rg.pause_reason()}


@router.post("/study/rg/order")
async def study_rg_order(payload: dict, x_study_token: str = Header(default="")):
    """המחשב מדווח על סדר הקורס באתר, כדי שהמפגשים ייבנו לפיו."""
    from app import tutor, tutor_rg
    if not _study_token_ok(x_study_token, ""):
        raise HTTPException(status_code=403, detail="bad token")
    exam, items = str(payload.get("exam") or ""), payload.get("items")
    if not tutor._one("SELECT 1 AS x FROM tutor_exams WHERE code = ?", (exam,)) \
            or not isinstance(items, list) or len(items) > tutor_rg.MAX_ORDER:
        raise HTTPException(status_code=400, detail="bad order")
    return {"changed": tutor_rg.set_order(exam, [i for i in items if isinstance(i, dict)])}


@router.get("/home/next")
async def home_next(x_study_token: str = Header(default="")):
    """המחשב הביתי שואל אם יש הכרזה לנגן ברמקול."""
    from app import home_speaker
    if not _study_token_ok(x_study_token, ""):
        raise HTTPException(status_code=403, detail="bad token")
    return {"item": home_speaker.next_item()}


@router.post("/home/done")
async def home_done(payload: dict, x_study_token: str = Header(default="")):
    from app import home_speaker
    if not _study_token_ok(x_study_token, ""):
        raise HTTPException(status_code=403, detail="bad token")
    home_speaker.mark_played(payload.get("id"))
    return {"ok": True}


@router.get("/home/audio/{name}")
async def home_audio(name: str):
    """הרמקול מוריד מכאן את ההכרזה. הכתובת חד-פעמית ואי אפשר לנחש אותה."""
    from fastapi.responses import Response
    from app import home_speaker
    mp3 = home_speaker.audio(name.removesuffix(".mp3"))
    if not mp3:
        raise HTTPException(status_code=404, detail="gone")
    return Response(mp3, media_type="audio/mpeg")


@router.get("/study/rg/command")
async def study_rg_command(token: str = "", finished: int = 0,
                           x_study_token: str = Header(default="")):
    """המחשב שואל אם רון ביקש קליטה עכשיו. finished=1 מנקה את הבקשה."""
    from app import tutor_rg
    if not _study_token_ok(x_study_token, token):
        raise HTTPException(status_code=403, detail="bad token")
    if finished:
        tutor_rg.local_finished()
        return {"run": False}
    return tutor_rg.local_command()


@router.post("/study/rg/upload")
async def study_rg_upload(
    x_study_token: str = Header(default=""),
    exam: str = Form(...), kind: str = Form(...), url: str = Form(...),
    lesson: str = Form(default=""), title: str = Form(default=""),
    files: list[UploadFile] = File(default=[]),
):
    """
    המחשב הביתי מעלה את מה שהוריד מהאתר. השרת מעבד (תמלול/OCR/שאלות),
    כדי שמפתחות ה-API יישארו בשרת בלבד.
    """
    from app import tutor, tutor_rg
    if not _study_token_ok(x_study_token):
        raise HTTPException(status_code=403, detail="bad token")
    if kind not in ("video", "booklet"):
        raise HTTPException(status_code=400, detail="bad kind")
    if not tutor._one("SELECT 1 AS x FROM tutor_exams WHERE code = ?", (exam,)):
        raise HTTPException(status_code=400, detail="bad exam")
    if not tutor_rg.site_url(url) or len(url) > 600:
        raise HTTPException(status_code=400, detail="bad url")
    lesson, title = lesson[:200], title[:300]
    if tutor_rg.pause_until():
        raise HTTPException(status_code=503, detail="paused: quota")
    if len(files) > tutor_rg.MAX_UPLOAD_FILES:
        raise HTTPException(status_code=413, detail="too many files")
    blobs, total = [], 0
    for f in files:
        blob = await f.read(tutor_rg.MAX_UPLOAD_BYTES + 1)
        total += len(blob)
        if total > tutor_rg.MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="too large")
        if blob:
            blobs.append(blob)
    if not blobs:                         # המחשב מסמן פריט כ"דולג" (אין סרטון/DRM)
        await tutor_rg._register_done(exam, kind, url, lesson, title)
        return {"status": "ok", "result": "skipped"}
    # העיבוד (תמלול/OCR/שאלות) לוקח דקות. מאשרים מיד ומעבדים ברקע, כדי
    # שהמחשב לא יחכה ולא ייפול על timeout.
    tutor_rg.mark_processing(exam, kind, url, lesson, title)
    tutor_rg.spawn_ingest(exam, kind, url, lesson, title, blobs)
    return {"status": "ok", "result": "accepted"}


@router.get("/dashboard")
async def dashboard_view(key: str = "", view: str = "today"):
    """דאשבורד קריאה בלבד. מוגן בקישור סודי: /dashboard?key=<DASHBOARD_TOKEN>."""
    from fastapi.responses import HTMLResponse
    from app import dashboard as dash
    from app import executors as _ex
    from app.config import OWNER_CHAT_ID

    if not dash.token_ok(key):
        await _slow_down()
        return HTMLResponse("<h3>404</h3>", status_code=404)
    if view not in ("today", "week"):
        view = "today"
    html_out = await dash.render(int(OWNER_CHAT_ID), _ex.fetch_events,
                                 view=view, key=key)
    # הדף מכיל מידע אישי והמפתח נמצא בכתובת: לא לשמור במטמון, לא להעביר את
    # הכתובת לאתרים אחרים, לא להציג בתוך מסגרת של אתר אחר, לא לאנדקס.
    return HTMLResponse(html_out, headers=_PRIVATE_HEADERS)


_PRIVATE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex, nofollow",
}


async def _slow_down() -> None:
    """מפתח שגוי נענה באיחור, כדי שניחוש שיטתי של המפתח יהיה איטי מאוד."""
    import asyncio
    await asyncio.sleep(1.0)


_LEGAL_STYLE = ("<meta name='viewport' content='width=device-width, initial-scale=1'>"
                "<style>body{font-family:system-ui,sans-serif;max-width:640px;"
                "margin:40px auto;padding:0 16px;line-height:1.6}</style>")


@router.get("/privacy")
async def privacy_page():
    """מדיניות פרטיות — נדרשת לפרסום אפליקציית OAuth בגוגל."""
    from fastapi.responses import HTMLResponse
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Nikol - Privacy Policy</title>{_LEGAL_STYLE}</head><body>
<h1>Nikol - Privacy Policy</h1>
<p>Nikol is a private personal assistant operated by Ron Yeshayahu for his own use only.
It is not offered to the public.</p>
<p><b>Data accessed.</b> With the owner's explicit consent, Nikol accesses the owner's
Google Calendar, Gmail and Google Drive/Sheets to read and manage events, read and send
email, and read or update files the owner asks about.</p>
<p><b>Use.</b> Data is used only to provide assistant features to the owner. It is not
sold or shared with third parties for advertising. Content may be processed by AI service
providers (such as Google Gemini) solely to generate responses.</p>
<p><b>Storage.</b> Data is stored on the owner's private server and deleted on request.
Access can be revoked at any time at https://myaccount.google.com/permissions.</p>
<p>Use of Google API data complies with the Google API Services User Data Policy,
including the Limited Use requirements.</p>
<p>Contact: ronnoy17@gmail.com</p></body></html>""")


@router.get("/terms")
async def terms_page():
    from fastapi.responses import HTMLResponse
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Nikol - Terms of Service</title>{_LEGAL_STYLE}</head><body>
<h1>Nikol - Terms of Service</h1>
<p>Nikol is a private personal assistant used solely by its owner, Ron Yeshayahu.
No service is offered to other users. The software is provided as-is, without warranty.</p>
<p>Contact: ronnoy17@gmail.com</p></body></html>""")


@router.get("/dashboard/manifest.webmanifest")
async def dashboard_manifest(key: str = ""):
    """מאפשר 'הוספה למסך הבית' — הדאשבורד נפתח כאפליקציה במסך מלא."""
    from fastapi.responses import JSONResponse
    from app import dashboard as dash
    if not dash.token_ok(key):
        return JSONResponse({}, status_code=404)
    return JSONResponse({
        "name": "ניקול",
        "short_name": "ניקול",
        "start_url": f"/dashboard?key={key}",
        "scope": "/dashboard",
        "display": "standalone",
        "dir": "rtl",
        "lang": "he",
        "background_color": "#0E1026",
        "theme_color": "#0E1026",
        "icons": [{"src": "/dashboard/icon.png", "sizes": "512x512",
                   "type": "image/png", "purpose": "any maskable"}],
    }, media_type="application/manifest+json")


@router.get("/dashboard/icon.png")
async def dashboard_icon():
    from pathlib import Path
    from fastapi.responses import FileResponse
    return FileResponse(Path(__file__).resolve().parent.parent / "nikol-icon.png",
                        media_type="image/png")


@router.post("/dashboard/chat")
async def dashboard_chat(payload: dict):
    """צ'אט מהפאנל בדאשבורד — אותה ניקול, אותה היסטוריה, בלי טלגרם באמצע."""
    from fastapi.responses import JSONResponse
    from app import dashboard as dash
    from app.config import OWNER_CHAT_ID

    if not dash.token_ok(payload.get("key", "")):
        await _slow_down()
        return JSONResponse({"reply": ""}, status_code=404)
    text = (payload.get("text") or "").strip()[:2000]
    if not text:
        return {"reply": "לא קיבלתי טקסט."}
    try:
        reply = await agent.handle_message(int(OWNER_CHAT_ID), text)
        # reply ריק = ניקול שלחה הצעת אישור עם כפתורים לטלגרם
        return {"reply": reply or "הכנתי הצעה שדורשת אישור — שלחתי אותה לטלגרם שלך 📲"}
    except Exception as exc:
        logger.error("צ'אט הדאשבורד נכשל: %s", exc)
        return {"reply": "משהו השתבש אצלי. נסה שוב?"}


@router.get("/oauth2callback")
async def oauth_callback(request: Request):
    """
    חזרה מגוגל אחרי אישור ההרשאות. בלי הנתיב הזה הדפדפן מקבל
    Not Found וה-token.pickle לעולם לא נוצר.
    """
    logger.info("התקבלה חזרה מ-OAuth")
    return await calendar_service.handle_oauth_callback(request)


# ---------------------------------------------------------------- שיעור חי
# כיתה בדפדפן. כל הנתיבים מוגנים בקישור האישי (t), אקראי ותקף לכמה שעות.

@router.get("/lesson")
async def lesson_page(t: str = ""):
    from fastapi.responses import HTMLResponse
    from app import tutor_live
    html_out = tutor_live.page(t)
    if html_out is None:
        await _slow_down()
        return HTMLResponse("<h3 dir='rtl'>הקישור לא קיים או שפג תוקפו. בקש מניקול 'שיעור חי'.</h3>",
                            status_code=404)
    return HTMLResponse(html_out, headers={
        **_PRIVATE_HEADERS, "Permissions-Policy": "microphone=(self)"})


@router.post("/lesson/turn")
async def lesson_turn(payload: dict):
    from fastapi.responses import JSONResponse
    from app import tutor_live
    if tutor_live.room(str(payload.get("t") or "")) is None:
        return JSONResponse({"error": "expired"}, status_code=404)
    return await tutor_live.turn(str(payload["t"]), str(payload.get("text") or ""),
                                 restart=payload.get("restart") is True)


@router.post("/lesson/tool")
async def lesson_tool(payload: dict):
    """כלי הסרגל של אזור הלמידה: מחברת, סימניות, התקדמות, טעויות, נוסחאות, חיפוש, ציור."""
    from fastapi.responses import JSONResponse
    from app import tutor_live, tutor_tools
    live = tutor_live.room(str(payload.get("t") or ""))
    if live is None:
        return JSONResponse({"error": "expired"}, status_code=404)
    return await tutor_tools.op(live, payload)


@router.post("/lesson/day")
async def lesson_day(payload: dict):
    from fastapi.responses import JSONResponse
    from app import tutor_live
    if tutor_live.room(str(payload.get("t") or "")) is None:
        return JSONResponse({"error": "expired"}, status_code=404)
    return await tutor_live.day_op(str(payload["t"]), payload)


@router.post("/lesson/audio")
async def lesson_audio(payload: dict):
    from fastapi.responses import Response
    from app import tutor_live
    if tutor_live.room(str(payload.get("t") or "")) is None:
        raise HTTPException(status_code=404, detail="expired")
    mp3 = await tutor_live.speak(str(payload.get("text") or ""))
    if not mp3:
        raise HTTPException(status_code=503, detail="no audio")
    return Response(mp3, media_type="audio/mpeg", headers={"Cache-Control": "no-store"})


@router.post("/lesson/stt")
async def lesson_stt(t: str = Form(default=""), audio: UploadFile = File(...)):
    from app import tutor_live
    if tutor_live.room(t) is None:
        raise HTTPException(status_code=404, detail="expired")
    raw = await audio.read(tutor_live.MAX_AUDIO_BYTES + 1)
    if len(raw) > tutor_live.MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="too large")
    return {"text": await tutor_live.listen(raw)}


@router.get("/lesson/visual/{vid}")
async def lesson_visual(vid: str, t: str = ""):
    from fastapi.responses import Response
    from app import tutor_live
    png = tutor_live._visuals.get(vid) if tutor_live.room(t) is not None else None
    if png is None:
        raise HTTPException(status_code=404, detail="not found")
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


from collections import deque
_seen_updates: deque = deque(maxlen=500)

# הסוד שטלגרם מצרף לכל עדכון (X-Telegram-Bot-Api-Secret-Token). נקבע רק אחרי
# שהוובהוק נרשם איתו בהצלחה; עד אז, ואם WEBHOOK_SECRET_ENFORCE=0, אין בדיקה.
_webhook_secret: str = ""


def webhook_secret(bot_token: str) -> str:
    """סוד יציב שנגזר מהטוקן של הבוט, כך שאין מה להגדיר ואין מה לשמור."""
    import hashlib
    import hmac
    return hmac.new((bot_token or "").encode(), b"nikol-webhook", hashlib.sha256).hexdigest()


def expect_webhook_secret(secret: str) -> None:
    import os
    global _webhook_secret
    _webhook_secret = secret if os.getenv("WEBHOOK_SECRET_ENFORCE", "1") != "0" else ""


def _same(a: str, b: str) -> bool:
    import hmac
    return hmac.compare_digest((a or "").encode(), (b or "").encode())


def _study_token_ok(*candidates: str) -> bool:
    from app import tutor_rg
    return bool(tutor_rg.UPLOAD_TOKEN) and any(
        c and _same(c, tutor_rg.UPLOAD_TOKEN) for c in candidates)


@router.post("/webhook")
async def telegram_webhook(
        update: TelegramUpdate,
        x_telegram_bot_api_secret_token: str = Header(default="")):
    if _webhook_secret and not _same(x_telegram_bot_api_secret_token, _webhook_secret):
        logger.warning("נדחה עדכון בלי הסוד של טלגרם (לא הגיע מטלגרם)")
        raise HTTPException(status_code=403, detail="forbidden")
    # טלגרם שולח שוב עדכון שלא נענה מהר. בלי זה הודעה קולית איטית
    # טופלה פעמיים (שני תמלולים, שתי תשובות).
    uid = getattr(update, "update_id", None)
    if uid is not None:
        if uid in _seen_updates:
            return {"status": "ok"}
        _seen_updates.append(uid)
    # --- 2. לחיצה על כפתור ---
    if getattr(update, "callback_query", None):
        chat_id = update.callback_query["message"]["chat"]["id"]
        if not policy.is_allowed(chat_id):
            return {"status": "ok"}
        if str(update.callback_query.get("data", "")).startswith("wk:"):
            from app import workout
            try:
                await workout.handle_callback(update.callback_query)
            except Exception:
                logger.exception("כפתור אימון נכשל")
            return {"status": "ok"}
        if str(update.callback_query.get("data", "")).startswith(("tq:", "ts:", "tc:", "tp:", "tx:")):
            from app import tutor
            await tutor.handle_callback(update.callback_query)
            return {"status": "ok"}
        await confirm.handle_callback(update.callback_query)
        return {"status": "ok"}

    if not update.message:
        return {"status": "ok"}

    chat_id = update.message["chat"]["id"]

    # --- 1. הרשאה ---
    if not policy.is_allowed(chat_id):
        logger.warning("נחסמה פנייה מ-chat_id לא מורשה: %s", chat_id)
        return {"status": "ok"}

    # --- אימות גוגל ---
    if calendar_service.is_authenticated() is not True:
        await send_telegram_message(
            chat_id,
            f"צריך לחבר את חשבון גוגל: {calendar_service.get_auth_url()}",
        )
        return {"status": "ok"}

    # --- 3א0. חומר לימוד: קובץ עם כיתוב "לימוד <בחינה>" -> המורה ---
    from app import tutor
    if tutor.wants(update.message):
        tutor.start_ingest_job(chat_id, update.message)
        if not tutor.is_bare_pdf(update.message):     # סדרת קבצים בלי כיתוב: תשובה אחת, מהמורה
            await send_telegram_message(chat_id, "📚 קיבלתי. קולטת את החומר ברקע…")
        return {"status": "ok"}

    # --- 3א. הקלטה ארוכה / קובץ אודיו: תמלול וסיכום ברקע ---
    from app import features
    if features.is_recording(update.message, voice.MAX_DURATION_SECONDS):
        media = features.media_of(update.message)
        features.start_recording_job(
            chat_id, file_id=media["file_id"], size=media.get("file_size") or 0,
            title=(update.message.get("caption") or media.get("file_name")
                   or media.get("title") or ""))
        await send_telegram_message(chat_id, "🎙 קיבלתי. מעבדת את ההקלטה ברקע…")
        return {"status": "ok"}

    # --- 3. הודעה קולית ---
    text, err = await voice.voice_to_text(update.message)
    if err:
        await send_telegram_message(chat_id, err)
        return {"status": "ok"}

    # --- 3ב00. צילום מסך מאפליקציית האימונים -> תוכנית האימונים ---
    if text is None:
        from app import workout
        if workout.wants(update.message):
            reply = await workout.ingest_photo(chat_id, update.message)
            if reply:
                await send_telegram_message(chat_id, reply)
            return {"status": "ok"}

    # --- 3ב0. צילום של פתרון בכתב יד -> המורה בודק את הדרך ---
    if text is None:
        from app import tutor_solve
        if tutor_solve.wants(chat_id, update.message):
            tutor_solve.start(chat_id, update.message)
            await send_telegram_message(chat_id, "✍️ קיבלתי. בודקת את הפתרון…")
            return {"status": "ok"}

    # --- 3ב. תמונה: אוכל -> יומן תזונה; זימון/משמרות -> הסוכן ---
    if text is None:
        kind, payload, err = await vision.analyze_photo(update.message)
        if err:
            await send_telegram_message(chat_id, err)
            return {"status": "ok"}
        if kind == "meal":
            from app import nutrition
            reply = nutrition.log(chat_id, payload["description"],
                                  payload.get("kcal"), payload.get("protein_g"))
            await send_telegram_message(chat_id, f"📸 {reply}")
            return {"status": "ok"}
        if kind == "receipt":
            from app import features
            reply = features.add_expense(
                chat_id, payload["amount"], payload.get("category") or "אחר",
                payload.get("merchant") or "", payload.get("currency") or "ILS",
                payload.get("date") or "")
            await send_telegram_message(
                chat_id, f"🧾 {reply}\n(טעות? כתוב 'תמחקי את ההוצאה האחרונה')")
            return {"status": "ok"}
        if kind == "schedule":
            text = payload

    user_message = text or update.message.get("text") or update.message.get("caption")

    # --- 3ג. הודעה מועברת ---
    # ככה פגישות באמת נקבעות: מישהו כותב לך, ואתה מעביר לבוט.
    if user_message and _is_forwarded(update.message):
        sender = _forward_sender(update.message)
        prefix = f"הודעה שקיבלתי{f' מ{sender}' if sender else ''}"
        user_message = f"{prefix}:\n{user_message}\n\nמה שרלוונטי ליומן?"
    if not user_message:
        await send_telegram_message(chat_id, "לא הבנתי את ההודעה. תוכל לכתוב?")
        return {"status": "ok"}

    # --- 4. פקודות מהירות ---
    # עוגיית ההתחברות לאתר הקורסים: נשמרת, וההודעה נמחקת מהצ'אט
    if user_message.strip().startswith(("/rgcookie", "/rghelp")):
        from app import tutor_rg
        if user_message.strip().startswith("/rghelp"):
            await send_telegram_message(chat_id, tutor_rg.HELP)
        else:
            reply = tutor_rg.set_cookie(user_message.strip()[len("/rgcookie"):])
            await confirm._tg("deleteMessage", {
                "chat_id": chat_id, "message_id": update.message.get("message_id")})
            await send_telegram_message(chat_id, reply)
        return {"status": "ok"}

    quick = await _quick_command(chat_id, user_message)
    if quick is not None:
        await send_telegram_message(chat_id, quick)
        return {"status": "ok"}

    # --- 4א00. תוכנית האימונים ---
    from app import workout
    workout_reply = await workout.quick(chat_id, user_message)
    if workout_reply is not None:
        if workout_reply:
            from app import tutor_router
            tutor_router.remember(chat_id, workout_reply)
            await send_telegram_message(chat_id, workout_reply)
        return {"status": "ok"}

    # --- 4א0. פקודות לימוד נפוצות, בלי המודל ---
    study_reply = await tutor.quick(chat_id, user_message)
    if study_reply is not None:
        db.add_message(chat_id, "user", user_message)
        if study_reply:
            from app import features as _features, tutor_router
            tutor_router.remember(chat_id, study_reply)
            await _features.send_long(chat_id, study_reply)
        return {"status": "ok"}

    # --- 4א. תשובה באות לשאלת תרגול פתוחה ("ב") ---
    if await tutor.try_text_answer(chat_id, user_message):
        return {"status": "ok"}

    # --- 5. אישור בטקסט ---
    if await confirm.try_text_confirmation(chat_id, user_message):
        return {"status": "ok"}

    # --- 5א. ניסוח חופשי של פקודת לימודים או אימונים, או תשובה קצרה לשאלה של ניקול ---
    from app import tutor_router
    try:
        routed = await tutor_router.route(chat_id, user_message)
    except Exception:
        logger.exception("ניתוב ניסוח חופשי נכשל")
        routed = None
    if routed is not None:
        db.add_message(chat_id, "user", user_message)
        if routed:
            from app import features as _features
            await _features.send_long(chat_id, routed)
        return {"status": "ok"}

    # --- 6. הסוכן ---
    came_as_voice = bool(update.message.get("voice"))
    VOICE_WORDS = ("תקליטי", "בקול", "הקליטי", "תעני בקול")
    want_voice = came_as_voice or any(w in user_message for w in VOICE_WORDS)
    try:
        reply = await agent.handle_message(chat_id, user_message)
        if reply:                      # None = נשלחה הודעת אישור עם כפתורים
            sent_as_voice = False
            if want_voice:
                audio, why = await tts.synthesize(reply)
                if audio:
                    await send_telegram_voice(chat_id, audio, caption=reply[:1024])
                    sent_as_voice = True
                else:
                    logger.info("TTS לא סינתז (%s) — נופל לטקסט", why)
            if not sent_as_voice:
                await send_telegram_message(chat_id, reply)
    except Exception as exc:
        logger.error("הסוכן נכשל: %s", exc)
        await send_telegram_message(chat_id, "משהו השתבש. תנסה שוב?")

    return {"status": "ok"}


def _is_forwarded(message: dict) -> bool:
    return bool(message.get("forward_origin") or message.get("forward_from")
                or message.get("forward_sender_name")
                or message.get("forward_from_chat"))


def _forward_sender(message: dict) -> str:
    origin = message.get("forward_origin") or {}
    user = origin.get("sender_user") or message.get("forward_from") or {}
    if user.get("first_name"):
        return user["first_name"]
    chat = origin.get("chat") or message.get("forward_from_chat") or {}
    if chat.get("title"):
        return chat["title"]
    return origin.get("sender_user_name") or message.get("forward_sender_name", "")


async def _quick_command(chat_id: int, text: str):
    """מחזיר טקסט תשובה, או None אם זו לא פקודה."""
    cmd = text.strip().lower()

    if cmd in ("/today", "/היום"):
        now = datetime.now(TZ)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        events = await executors.fetch_events(start, start + timedelta(days=1))
        if not events:
            return "היומן ריק היום."
        return "\n".join(
            f"{e['start'].astimezone(TZ):%H:%M}  {e['summary']}"
            for e in sorted(events, key=lambda e: e["start"])
        )

    if cmd in ("/tasks", "/משימות"):
        tasks = db.list_open_tasks(chat_id)
        if not tasks:
            return "אין משימות פתוחות."
        return "\n".join(f"[{t['id']}] {t['title']}" for t in tasks)

    if cmd in ("/tomorrow", "/מחר"):
        start = (datetime.now(TZ) + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        events = await executors.fetch_events(start, start + timedelta(days=1))
        if not events:
            return "מחר פנוי."
        return "\n".join(
            f"{e['start'].astimezone(TZ):%H:%M}  {e['summary']}"
            for e in sorted(events, key=lambda e: e["start"])
        )

    if cmd in ("/week", "/שבוע"):
        now = datetime.now(TZ)
        events = await executors.fetch_events(now, now + timedelta(days=7))
        if not events:
            return "השבוע פנוי."
        return "\n".join(
            f"{e['start'].astimezone(TZ):%d/%m %H:%M}  {e['summary']}"
            for e in sorted(events, key=lambda e: e["start"])
        )

    if cmd in ("/reauth", "/התחברות"):
        # אימות מחדש מול גוגל — נדרש אחרי הוספת הרשאות (Drive/Sheets)
        import os as _os
        for f in ("token.pickle",):
            try:
                _os.remove(f)
            except FileNotFoundError:
                pass
        calendar_service.credentials = None
        calendar_service.service = None
        return ("כדי לאשר מחדש את ההרשאות של גוגל (יומן, מייל, Drive, Sheets), "
                f"פתח את הקישור:\n{calendar_service.get_auth_url()}")

    if cmd == "/undo":
        return await executors.undo(chat_id)

    if cmd in ("/start", "/help", "/עזרה"):
        return (
            "אני מנהל לך את היומן ואת המשימות.\n\n"
            "אפשר לדבר איתי חופשי, גם בהודעה קולית.\n\n"
            "/today — מה יש היום\n"
            "/tomorrow — מה יש מחר\n"
            "/week — השבוע הקרוב\n"
            "/tasks — משימות פתוחות\n"
            "/undo — ביטול האירוע האחרון\n"
            "/reauth — אישור מחדש של הרשאות גוגל"
        )

    return None


MAX_DOC_BYTES = 5 * 1024 * 1024


async def _ingest_document(doc: dict) -> tuple[str, str]:
    """הורדת מסמך מטלגרם, חילוץ טקסט, ושמירה בבסיס הידע."""
    import httpx
    from app.config import TELEGRAM_API_TOKEN as TOKEN

    name = doc.get("file_name", "מסמך")
    if doc.get("file_size", 0) > MAX_DOC_BYTES:
        return "", f"{name} גדול מדי (מעל 5MB)."

    lowered = name.lower()
    if not lowered.endswith((".pdf", ".txt", ".md")):
        return "", "אני יודעת לשמור PDF או קובצי טקסט (txt/md)."

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            meta = await client.get(
                f"https://api.telegram.org/bot{TOKEN}/getFile",
                params={"file_id": doc["file_id"]},
            )
            path = meta.json()["result"]["file_path"]
            resp = await client.get(
                f"https://api.telegram.org/file/bot{TOKEN}/{path}"
            )
            resp.raise_for_status()
            raw = resp.content
    except Exception as exc:
        logger.error("הורדת מסמך נכשלה: %s", exc)
        return "", "לא הצלחתי להוריד את הקובץ."

    if lowered.endswith(".pdf"):
        try:
            import io
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw))
            content = "\n".join((p.extract_text() or "") for p in reader.pages)
        except Exception as exc:
            logger.error("חילוץ PDF נכשל: %s", exc)
            return "", "לא הצלחתי לקרוא את ה-PDF."
    else:
        content = raw.decode("utf-8", errors="replace")

    content = content.strip()[:200_000]
    if not content:
        return "", "הקובץ ריק או שלא הצלחתי לחלץ ממנו טקסט."

    db.add_document(name, content)
    return f'נשמר בבסיס הידע: {name}. תוכל לשאול אותי עליו מתי שתרצה.', ""
