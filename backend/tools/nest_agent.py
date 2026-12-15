#!/usr/bin/env python3
"""
מנגן את ההכרזות של ניקול ברמקול Google Nest — מהמחשב הביתי של רון.

הרמקול מקבל שידור רק מתוך הרשת הביתית. הסקריפט שואל את השרת של ניקול כל כמה
שניות אם יש הכרזה בתור, ומורה לרמקול לנגן את הכתובת שלה. רץ כל הזמן ברקע
(ההתקנה: tools/nest_agent_setup.ps1).

קונפיגורציה (אותו rg_local.env שליד הסקריפט):
  NIKOL_URL           כתובת השרת
  STUDY_UPLOAD_TOKEN  אותו טוקן שמוגדר בשרת
  NEST_NAME           שם הרמקול כפי שהוא מופיע ב-Google Home (ריק = הרמקול הראשון שנמצא)
  NEST_VOLUME         עוצמה להכרזות, 0-100 (ריק = בלי לשנות)

דורש: Python 3.10+, httpx, pychromecast  (pip install httpx pychromecast)
"""
import datetime as dt
import os
import sys
import time
from pathlib import Path

STATE_DIR = Path(__file__).resolve().parent
POLL_SEC = 5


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


def find_speaker(name: str):
    import pychromecast
    casts, browser = pychromecast.get_chromecasts(timeout=10)
    browser.stop_discovery()
    names = [c.name for c in casts]
    if name:
        casts = [c for c in casts if c.name.strip().lower() == name.strip().lower()]
    if not casts:
        log(f"לא נמצא רמקול{' בשם ' + name if name else ''}. נמצאו: {', '.join(names) or 'אף אחד'}")
        return None
    cast = casts[0]
    cast.wait(timeout=10)
    log(f"רמקול: {cast.name}")
    return cast


def play(cast, url: str, volume: str) -> None:
    before = cast.status.volume_level if cast.status else None
    if volume.isdigit():
        cast.set_volume(min(100, int(volume)) / 100)
    mc = cast.media_controller
    mc.play_media(url, "audio/mpeg")
    mc.block_until_active(timeout=15)
    deadline = time.time() + 120
    time.sleep(1.5)
    while time.time() < deadline:                     # עד שהניגון נגמר
        mc.update_status()
        if mc.status.player_state in ("IDLE", "UNKNOWN"):
            break
        time.sleep(0.7)
    if volume.isdigit() and before is not None:
        cast.set_volume(before)


def main() -> int:
    import httpx
    load_env()
    base = (os.getenv("NIKOL_URL") or "").rstrip("/")
    token = os.getenv("STUDY_UPLOAD_TOKEN") or ""
    if not base or not token:
        log("חסר NIKOL_URL או STUDY_UPLOAD_TOKEN ב-rg_local.env")
        return 1
    name, volume = os.getenv("NEST_NAME") or "", os.getenv("NEST_VOLUME") or ""
    if "--list" in sys.argv:
        import pychromecast
        casts, browser = pychromecast.get_chromecasts(timeout=10)
        browser.stop_discovery()
        for c in casts:
            print(c.name)
        return 0
    headers = {"X-Study-Token": token}
    cast = None
    with httpx.Client(timeout=20) as client:
        while True:
            try:
                item = client.get(f"{base}/home/next", headers=headers).json().get("item")
                if item:
                    if cast is None:
                        cast = find_speaker(name)
                    if cast is not None:
                        log(f"מנגן: {item['text'][:60]}")
                        try:
                            play(cast, item["url"], volume)
                        except Exception as exc:      # הרמקול התנתק: נחפש אותו מחדש בפעם הבאה
                            log(f"הניגון נכשל: {exc}")
                            cast = None
                    client.post(f"{base}/home/done", headers=headers, json={"id": item["id"]})
                    continue
            except Exception as exc:
                log(f"שגיאה: {exc}")
            time.sleep(POLL_SEC)


if __name__ == "__main__":
    sys.exit(main())
