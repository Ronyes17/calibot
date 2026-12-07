#!/usr/bin/env python3
"""
קולט שיעור אחד מאתר הקורסים — מהמחשב הביתי של רון.

למה מהמחשב: חומת האש של האתר חוסמת גישה אוטומטית מכתובת השרת (403),
אבל מהחיבור הביתי של רון האתר נפתח רגיל. הסקריפט הזה פונה לאתר מה-IP
הביתי ועם העוגייה של רון (אותה גישה שיש לו בדפדפן — בלי להתחזות ובלי
לעקוף שום הגנה), מוריד סרטון אחד או חוברת אחת, ושולח את הקובץ לשרת של
ניקול. השרת מתמלל, קורא ומכין שאלות; מפתחות ה-API נשארים בשרת בלבד.

הרצה: פעם אחת = פריט אחד, ואז יוצא. Windows Task Scheduler מריץ אותו
כל 5 דקות בין 19:00 ל-02:00 (ההתקנה: tools/rg_local_setup.ps1).

קונפיגורציה (משתני סביבה או backend/tools/rg_local.env ליד הסקריפט):
  NIKOL_URL           כתובת השרת, למשל https://nikol-assistant.duckdns.org
  STUDY_UPLOAD_TOKEN  אותו טוקן שמוגדר בשרת (.env)
  RG_COOKIE           שורת העוגייה: wordpress_logged_in_...=...
  RG_LOCAL_HOURS      ברירת מחדל 19:00-02:00
  RG_COURSES          economics=economics-isa,accounting=full-accounting-isa-2,
                      finance=full-finance-isa
  RG_MAX_PER_RUN_DAY  תקרת סרטונים ליממה (ברירת מחדל 90)
  RG_DELAY_SEC        השהיה בין בקשות (ברירת מחדל 8)

דורש: Python 3.10+, httpx, ffmpeg ב-PATH. את הפענוח (מבנה הדף, הנגן,
החוברת) מייבאים מ-app.tutor_rg כדי לא לשכפל קוד.
"""

import datetime as dt
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin, urlparse

# מאפשר "from app import tutor_rg" כשרצים מתוך backend/tools
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

STATE_DIR = Path(__file__).resolve().parent
_nothing_left = False
_capped = False


def load_env() -> None:
    env_file = STATE_DIR / "rg_local.env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def log(msg: str) -> None:
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def in_window(hours: str) -> bool:
    start_s, end_s = hours.split("-")
    now = dt.datetime.now().time()
    start = dt.time(*map(int, start_s.split(":")))
    end = dt.time(*map(int, end_s.split(":")))
    return start <= now <= end if start <= end else (now >= start or now <= end)


def main() -> int:
    load_env()
    import httpx
    from app import tutor_rg as rg

    base = os.environ.get("NIKOL_URL", "").rstrip("/")
    token = os.environ.get("STUDY_UPLOAD_TOKEN", "")
    cookie = os.environ.get("RG_COOKIE", "")
    hours = os.environ.get("RG_LOCAL_HOURS", "19:00-02:00")
    delay = float(os.environ.get("RG_DELAY_SEC", "8"))
    max_day = int(os.environ.get("RG_MAX_PER_RUN_DAY", "90"))
    courses = dict(p.split("=", 1) for p in os.environ.get(
        "RG_COURSES",
        "economics=economics-isa,accounting=full-accounting-isa-2,finance=full-finance-isa"
    ).split(",") if "=" in p)

    if not (base and token and cookie):
        log("חסרה קונפיגורציה (NIKOL_URL / STUDY_UPLOAD_TOKEN / RG_COOKIE).")
        return 2
    if not os.environ.get("RG_IGNORE_WINDOW") and not in_window(hours):
        log(f"מחוץ לשעות {hours} — יוצא.")
        return 0
    if not shutil.which("ffmpeg"):
        log("ffmpeg לא נמצא ב-PATH. התקן ffmpeg והוסף אותו ל-PATH.")
        return 2

    # תקרה יומית מקומית
    counter = STATE_DIR / "rg_count.txt"
    today = dt.date.today().isoformat()
    used = 0
    if counter.exists():
        d, _, n = counter.read_text().partition(":")
        if d == today:
            used = int(n or 0)
    # התקרה היומית חלה על סרטונים בלבד; חוברות ממשיכות להיקלט גם אחריה
    capped = used >= max_day

    ua = {"User-Agent": rg.USER_AGENT}
    site = httpx.Client(timeout=60.0, follow_redirects=True,
                        headers={**ua, "Cookie": cookie})
    # דף הקורס ציבורי. בלי עוגייה הוא מסמן את שיעור הדוגמה החינמי, וכך
    # parse_outline מעביר אותו לסוף והקליטה מתחילה משיעור 1.
    anon = httpx.Client(timeout=60.0, follow_redirects=True, headers=ua)
    api = httpx.Client(timeout=120.0, headers={**ua})

    # מה כבר עובד בשרת
    try:
        state = _server_get(api, f"{base}/study/rg/done", token).json()
        done = set(state["done"])
        # רשימת הקורסים מנוהלת בשרת ('הוסיפי קורס' בטלגרם). שרת ישן: לפי הקובץ המקומי.
        if state.get("courses"):
            courses = [(exam, slug) for exam, slug in state["courses"]]
        else:
            courses = list(courses.items())
        # לא מעלים מהר ממה שהשרת מעבד: אחרת התור והדיסק שלו מתמלאים, וכשהמכסה
        # של התמלול נגמרת כל מה שהועלה נכשל.
        if state.get("pause_until"):
            until = state["pause_until"][:16].replace("T", " ")
            why = state.get("pause_reason") or "מכסת התמלול נגמרה"
            log(f"השרת השהה את הקליטה: {why}. ממשיכים ב-{until}.")
            return 5
        if state.get("queued", 0) >= state.get("max_queue", 10 ** 9):
            log(f"השרת עוד מעבד {state['queued']} פריטים — מחכה שיתפנה.")
            return 6
    except Exception as exc:
        log(f"לא הצלחתי לשאול את השרת מה כבר נקלט: {exc}")
        return 1

    # הפריט הבא: לפי סדר הקורסים, ובתוך קורס לפי סדר הדף
    item = None
    booklets = _load_booklets()
    for exam, slug in courses:
        try:
            page = anon.get(f"{rg.BASE}/courses/{slug}/")
        except Exception as exc:
            log(f"קריאת דף הקורס {slug} נכשלה: {exc}")
            continue
        if page.status_code in (403, 429, 503):
            log(f"האתר חסם ({page.status_code}) — יוצא בלי לנסות שוב.")
            return 3
        topics = rg.parse_outline(page.text, slug)
        _send_order(api, base, token, exam, slug, topics, booklets)
        # חוברת לכל שיעור: מגלים פעם אחת (דף הנושא הראשון של השיעור) ושומרים
        # במטמון מקומי, כך שגם שיעורים שכל הסרטונים שלהם כבר נקלטו מקבלים חוברת.
        firsts = {}
        for t in topics:
            firsts.setdefault(t["lesson"], t)
        found = 0
        for lesson, first in firsts.items():
            key = f"{slug}/{lesson}"
            if key in booklets or found >= 3:
                continue
            found += 1
            r = site.get(first["url"])
            if r.status_code in (403, 429, 503):
                log(f"האתר חסם ({r.status_code}) — יוצא.")
                return 3
            if not rg.is_logged_in(r.text):
                log("לא מחובר — העוגייה כנראה פגה. רענן אותה (RG_COOKIE).")
                return 4
            booklets[key] = rg.find_questions_booklet(r.text) or ""
            _save_booklets(booklets)
            _sleep(delay)
        for lesson, first in firsts.items():
            url = booklets.get(f"{slug}/{lesson}")
            if url and url not in done:
                item = {"exam": exam, **first, "booklet": url}
                break
        if not item and not capped:
            for topic in topics:
                if topic["url"] not in done:
                    item = {"exam": exam, **topic}
                    break
        if item:
            break
    if not item:
        if capped:
            global _capped
            _capped = True
            log("הגעתי לתקרה היומית של סרטונים, ואין חוברות שממתינות — יוצא.")
            return 0
        global _nothing_left
        _nothing_left = True
        log("אין מה לקלוט — הכול עודכן.")
        return 0

    booklet = item.get("booklet")
    log(f"פריט: {'חוברת תרגילים — ' + item['lesson'] if booklet else item['title']} "
        f"({item['exam']})")
    try:
        kind, files, upload_url, html = None, [], None, ""
        if not booklet:
            topic = site.get(item["url"])
            if topic.status_code in (403, 429, 503):
                log(f"האתר חסם ({topic.status_code}) — יוצא.")
                return 3
            html = topic.text
            if not rg.is_logged_in(html):
                log("לא מחובר — העוגייה כנראה פגה. רענן אותה (RG_COOKIE).")
                return 4

        if booklet:
            kind, upload_url = "booklet", booklet
            base_img = booklet.rsplit("/", 1)[0] + "/files/mobile/"
            for n in range(1, 121):
                r = site.get(f"{base_img}{n}.jpg")
                if r.status_code == 404:
                    break
                if r.status_code in (403, 429, 503):
                    log(f"האתר חסם ({r.status_code}) — יוצא.")
                    return 3
                files.append(("files", (f"{n}.jpg", r.content, "image/jpeg")))
                _sleep(delay)
            title = f"חוברת תרגילים — {item['lesson']}"
            if not files:
                log("לא נמצאו עמודים בחוברת — מסמן ומדלג.")
        else:
            video = rg.find_video(html)
            if not video:
                log("אין סרטון בדף — מסמן כנקלט ומדלג.")
                _mark(api, base, token, item, "video", [])
                return 0
            embed = site.get(
                f"https://iframe.mediadelivery.net/embed/{video[0]}/{video[1]}",
                headers={"Referer": "https://iframe.mediadelivery.net/"})
            info = rg.embed_info(embed.text)
            if info["drm"] or not info["playlist"]:
                log("סרטון מוגן או בלי playlist — מדלג.")
                _mark(api, base, token, item, "video", [])
                return 0
            master = site.get(info["playlist"])
            variant = rg.lowest_variant(master.text, info["playlist"])
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "a.mp3"
                _ffmpeg(variant, out)
                kind, upload_url, title = "video", item["url"], item["title"]
                files = [("files", ("a.mp3", out.read_bytes(), "audio/mpeg"))]

        log(f"מעלה לשרת ({kind}, {len(files)} קבצים)…")
        resp = api.post(
            f"{base}/study/rg/upload",
            headers={"X-Study-Token": token},
            data={"exam": item["exam"], "kind": kind, "url": upload_url,
                  "lesson": item["lesson"], "title": title},
            files=files or [("files", ("none", b"", "application/octet-stream"))],
        )
        resp.raise_for_status()
        result = resp.json().get("result")
        log("הועלה. השרת מתמלל ומכין שאלות ברקע." if result == "accepted"
            else f"נקלט: {result}")
        if kind == "video":
            counter.write_text(f"{today}:{used + 1}")
    except Exception as exc:
        log(f"שגיאה: {exc}")
        return 1
    return 0


BOOKLETS = STATE_DIR / "rg_booklets.json"


def _load_booklets() -> dict:
    import json
    try:
        return json.loads(BOOKLETS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_booklets(data: dict) -> None:
    import json
    BOOKLETS.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _sleep(sec: float) -> None:
    import time
    time.sleep(sec)


def _ffmpeg(playlist: str, out: Path) -> None:
    """
    הורדת האודיו. חיבור שנתקע נכשל אחרי 30 שניות בלי תנועה (במקום לחכות
    לתקרה הכוללת), ffmpeg מנסה להתחבר מחדש לבד, ותקרה כוללת של 15 דקות.
    """
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-user_agent", "NikolStudyBot/1.0",
         "-headers", "Referer: https://iframe.mediadelivery.net/\r\n",
         "-rw_timeout", "30000000",
         "-reconnect", "1", "-reconnect_on_network_error", "1",
         "-reconnect_delay_max", "10",
         "-i", playlist, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(out)],
        check=True, timeout=900)


_order_sent: dict = {}


def _send_order(api, base, token, exam, slug, topics, booklets) -> None:
    """
    מדווח לשרת על סדר הקורס באתר (פעם אחת, ושוב רק כשמשהו השתנה). חוברת
    התרגילים של שיעור באה אחרי הנושא האחרון שלו. כשל כאן לא עוצר את הקליטה.
    """
    items, last = [], {}
    for i, t in enumerate(topics):
        items.append({"url": t["url"], "position": i * 10})
        last[t["lesson"]] = i * 10
    for lesson, pos in last.items():
        url = booklets.get(f"{slug}/{lesson}")
        if url:
            items.append({"url": url, "position": pos + 5})
    if not items or _order_sent.get(exam) == items:
        return
    try:
        resp = api.post(f"{base}/study/rg/order", headers={"X-Study-Token": token},
                        json={"exam": exam, "items": items})
        if resp.status_code == 200:
            _order_sent[exam] = items
            changed = resp.json().get("changed")
            if changed:
                log(f"סדר הקורס עודכן בשרת ({exam}): {changed} פריטים.")
    except Exception as exc:
        log(f"עדכון סדר הקורס נכשל (לא עוצר את הקליטה): {exc}")


def _server_get(client, url, token, params=None, **kwargs):
    """
    קריאה לשרת של ניקול. הטוקן נשלח בכותרת ולא בכתובת, כדי שלא יירשם ביומני
    הגישה. שרת בגרסה ישנה מכיר רק טוקן בכתובת, ואז מנסים שוב כך.
    """
    resp = client.get(url, headers={"X-Study-Token": token}, params=params or {}, **kwargs)
    if getattr(resp, "status_code", 200) == 403:
        resp = client.get(url, params={**(params or {}), "token": token}, **kwargs)
    return resp


def _mark(api, base, token, item, kind, files):
    try:
        api.post(f"{base}/study/rg/upload", headers={"X-Study-Token": token},
                 data={"exam": item["exam"], "kind": kind, "url": item["url"],
                       "lesson": item["lesson"], "title": item["title"]},
                 files=[("files", ("none", b"", "application/octet-stream"))])
    except Exception:
        pass


LOCK = STATE_DIR / "rg_loop.lock"


def _lock_fresh() -> bool:
    """True כשלולאה אחרת חיה (נגעה בקובץ הנעילה ב-40 הדקות האחרונות)."""
    import time
    try:
        return time.time() - LOCK.stat().st_mtime < 40 * 60
    except OSError:
        return False


def _asked_to_run() -> bool:
    import httpx
    base = os.environ.get("NIKOL_URL", "").rstrip("/")
    token = os.environ.get("STUDY_UPLOAD_TOKEN", "")
    try:
        r = _server_get(httpx, f"{base}/study/rg/command", token, timeout=20.0)
        return bool(r.json().get("run"))
    except Exception:
        return False


def _tell_finished() -> None:
    import httpx
    base = os.environ.get("NIKOL_URL", "").rstrip("/")
    token = os.environ.get("STUDY_UPLOAD_TOKEN", "")
    try:
        _server_get(httpx, f"{base}/study/rg/command", token, params={"finished": 1},
                    timeout=20.0)
    except Exception:
        pass


def _poll() -> int:
    """
    רץ כל שתי דקות (משימה מתוזמנת). אם רון ביקש מניקול בטלגרם להתחיל
    לקלוט, ואין לולאה שכבר רצה — מתחיל לולאה שנעצרת כשהוא מבקש לעצור.
    """
    load_env()
    if _lock_fresh() or not _asked_to_run():
        return 0
    os.environ["RG_REMOTE"] = "1"
    return _loop()


def _loop() -> int:
    """
    מצב "למד כל עוד המחשב דלוק": מתעלם מחלון השעות, קולט פריט אחר פריט עם
    השהיה, עד שאין עוד מה לקלוט, שהאתר חוסם, או שעוצרים עם Ctrl+C.
    מיועד להרצה ידנית כשרון יושב מול המחשב.
    """
    import time
    os.environ["RG_IGNORE_WINDOW"] = "1"
    log("מצב רציף: קולטת שיעורים כל עוד החלון פתוח. עצירה עם Ctrl+C.")
    idle = 0
    remote = bool(os.environ.get("RG_REMOTE"))
    try:
        return _loop_body(idle, remote)
    finally:
        try:
            LOCK.unlink()
        except OSError:
            pass
        if remote:
            _tell_finished()


def _loop_body(idle: int, remote: bool) -> int:
    import time
    while True:
        LOCK.write_text(str(os.getpid()))
        if remote and not _asked_to_run():
            log("התבקשתי לעצור.")
            return 0
        rc = main()
        if rc == 0 and _capped:
            log("הגעתי לתקרה היומית — סיימתי להיום.")
            return 0
        if rc == 3:
            log("האתר חסם — עוצרת.")
            return 3
        if rc == 4:
            log("העוגייה פגה — עוצרת.")
            return 4
        if rc == 2:
            return 2
        if rc in (5, 6):                              # השרת ביקש לחכות
            try:
                time.sleep(600 if rc == 5 else 60)
            except KeyboardInterrupt:
                log("נעצר ידנית.")
                return 0
            continue
        if rc == 0 and _nothing_left:
            idle += 1
            if idle >= 2:
                log("אין עוד מה לקלוט כרגע — סיימתי.")
                return 0
        else:
            idle = 0
        try:
            time.sleep(float(os.environ.get("RG_DELAY_SEC", "8")))
        except KeyboardInterrupt:
            log("נעצר ידנית.")
            return 0


if __name__ == "__main__":
    if "--poll" in sys.argv:
        sys.exit(_poll())
    if "--loop" in sys.argv or "--now" in sys.argv:
        sys.exit(_loop())
    if _lock_fresh():            # לולאה רציפה כבר רצה — לא מביאים אותו פריט פעמיים
        sys.exit(0)
    sys.exit(main())
