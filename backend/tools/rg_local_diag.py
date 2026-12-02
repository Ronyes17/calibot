#!/usr/bin/env python3
"""
אבחון בלבד — לא משנה כלום בשרת ולא מוריד שום דבר.
בודק מה האתר מחזיר לעוגייה שבקובץ rg_local.env, כדי להבין למה ניקול
מזהה "לא מחובר". מריצים פעם אחת ושולחים את הפלט.

הרצה:  python backend\\tools\\rg_local_diag.py
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
STATE_DIR = Path(__file__).resolve().parent


def load_env():
    f = STATE_DIR / "rg_local.env"
    if f.exists():
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def facts(html: str) -> dict:
    import re
    body = re.search(r"<body[^>]*class=\"([^\"]*)\"", html)
    return {
        "len": len(html),
        "body_class_has_logged_in": bool(body and "logged-in" in body.group(1).split()),
        "body_class_sample": (body.group(1)[:120] if body else "—"),
        "has_email": "ronnoy17" in html,
        "gate_buy": "רכוש קורס זה" in html,
        "gate_join": "הצטרף לקורס זה" in html,
        "gate_not_registered": "לא רשום" in html,
        "has_video_embed": "mediadelivery.net/embed" in html,
        "has_booklet": "/questions/" in html and "flipbook" in html,
        "logout_link": "התנתק" in html or "logout" in html.lower(),
    }


def main() -> int:
    load_env()
    import httpx
    from app import tutor_rg as rg

    cookie = os.environ.get("RG_COOKIE", "")
    if not cookie:
        print("אין RG_COOKIE בקובץ rg_local.env")
        return 2
    name = cookie.split("=", 1)[0]
    print(f"עוגייה שנשלחת: {name}=<ערך באורך {len(cookie) - len(name) - 1}>")
    print(f"BASE: {rg.BASE}\n")

    slug = list(dict(p.split('=', 1) for p in os.environ.get(
        'RG_COURSES',
        'economics=economics-isa').split(',') if '=' in p).values())[0]
    course_url = f"{rg.BASE}/courses/{slug}/"

    bot_ua = rg.USER_AGENT
    chrome_ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                 "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

    for label, ua in (("User-Agent של הבוט", bot_ua), ("User-Agent של דפדפן", chrome_ua)):
        print(f"===== {label} =====")
        try:
            with httpx.Client(timeout=60.0, follow_redirects=True,
                              headers={"User-Agent": ua, "Cookie": cookie}) as c:
                r = c.get(course_url)
                print(f"דף הקורס: status {r.status_code}")
                f = facts(r.text)
                for k, v in f.items():
                    print(f"  {k}: {v}")
                # נושא ראשון
                topics = rg.parse_outline(r.text, slug)
                if topics:
                    t = c.get(topics[0]["url"])
                    print(f"נושא ראשון '{topics[0]['title'][:40]}': status {t.status_code}")
                    for k, v in facts(t.text).items():
                        print(f"  {k}: {v}")
        except Exception as exc:
            print(f"  שגיאה: {exc}")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
