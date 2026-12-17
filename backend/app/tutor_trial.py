"""
ניסוי קצר: האם לומדים עם ניקול טוב יותר מצפייה בשיעור המוקלט?

ארבע יחידות וידאו שעוד לא נלמדו, באורך דומה. שתיים נלמדות עם ניקול ושתיים
בצפייה בסרטון, בסדר מאוזן (ניקול-וידאו-וידאו-ניקול או להפך) שנקבע בהגרלה.
מיד אחר כך מבחן אחד על כולן, בשאלות שנכתבו מראש ולא הוצגו בשום שלב, מעורבבות
ובלי משוב. בסוף: אחוז הנכונות והדקות בכל שיטה. למחרת אפשר לחזור על המבחן
('ניסוי מבחן חוזר') בשאלות אחרות, כדי לראות מה נשאר בזיכרון.

השאלות נשמרות בתוך הניסוי עצמו ולא במאגר, כדי שלא יופיעו בתרגול.
"""
import asyncio
import json
import logging
import random
import re
from datetime import datetime
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_trial (
    id INTEGER PRIMARY KEY AUTOINCREMENT, exam TEXT NOT NULL, created_at TEXT NOT NULL,
    state TEXT NOT NULL, body TEXT NOT NULL
);
"""
UNITS = 4
NOW_Q, LATER_Q = 5, 3            # שאלות לכל יחידה: במבחן המיידי ובמבחן החוזר
MIN_CHARS, MAX_CHARS = 2500, 14000   # סרטון של כ-4 עד 20 דקות
NOISE = 0.2                      # פער קטן מזה (20 נקודות אחוז) לא אומר כלום במדגם כזה
TRIAL_RE = r"^\s*ניסוי\b"
ARMS = {"nikol": "עם ניקול", "video": "בסרטון"}

Q_PROMPT = (
    "לפניך תמלול של שיעור מוקלט בקורס הכנה לבחינת רישוי בנושא {exam}. כתבי {n} שאלות "
    "אמריקאיות שבודקות אם מי שלמד את השיעור הבין אותו. הכללים:\n"
    "- כל שאלה נשענת רק על מה שנאמר בתמלול, ויש לה תשובה נכונה אחת וברורה.\n"
    "- השאלות בודקות הבנה ויישום (מה יקרה אם, חישוב קצר, הבחנה בין מושגים), לא ציטוט של משפט.\n"
    "- השאלות מכסות חלקים שונים של השיעור, מההתחלה ועד הסוף.\n"
    "- 4 אפשרויות, מסיחים סבירים, בלי 'כל התשובות נכונות'.\n"
    "- אין להזכיר את התמלול, את המרצה או את השיעור בנוסח השאלה.\n"
    'החזירי JSON בלבד: [{{"stem": "...", "options": ["...", "...", "...", "..."], "correct": 0}}]\n\n'
    "התמלול:\n{content}"
)


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)


# ---------------------------------------------------------------- מצב

def _load() -> Optional[dict]:
    row = tutor._one("SELECT * FROM tutor_trial ORDER BY id DESC LIMIT 1")
    if row is None:
        return None
    body = json.loads(row["body"])
    body.update(id=row["id"], exam=row["exam"], state=row["state"])
    return body


def _save(t: dict, state: Optional[str] = None) -> None:
    if state:
        t["state"] = state
    body = {k: v for k, v in t.items() if k not in ("id", "exam", "state")}
    tutor._exec("UPDATE tutor_trial SET state = ?, body = ? WHERE id = ?",
                (t["state"], json.dumps(body, ensure_ascii=False), t["id"]))


# ---------------------------------------------------------------- הכנה

def pick_units(code: str) -> list[dict]:
    """ארבע יחידות וידאו שעוד לא נלמדו, הבאות בתור בקורס, באורך הכי דומה שיש."""
    from app import tutor_sessions as ts
    pool = []
    for u in ts.remaining_units(code, set()):         # לפי סדר הקורס, בלי מה שכבר נלמד
        row = tutor._one("SELECT id, title, kind, LENGTH(content) AS chars FROM tutor_units "
                         "WHERE id = ?", (u["id"],))
        if row["kind"] == "transcript" and MIN_CHARS <= row["chars"] <= MAX_CHARS:
            pool.append(row)
        if len(pool) == 12:
            break
    if len(pool) < UNITS:
        return []
    pool.sort(key=lambda u: u["chars"])
    best = min(range(len(pool) - UNITS + 1),
               key=lambda i: pool[i + UNITS - 1]["chars"] - pool[i]["chars"])
    chosen = pool[best:best + UNITS]
    return sorted(chosen, key=lambda u: u["id"])


def _valid(q) -> Optional[dict]:
    if not isinstance(q, dict):
        return None
    opts = q.get("options")
    stem = str(q.get("stem") or "").strip()
    if not stem or not isinstance(opts, list) or len(opts) != 4:
        return None
    opts = [str(o).strip() for o in opts]
    if any(not o for o in opts) or len(set(opts)) != 4 or q.get("correct") not in (0, 1, 2, 3):
        return None
    return {"stem": stem[:700], "options": [o[:300] for o in opts], "correct": q["correct"]}


async def _questions(exam_name: str, code: str, content: str) -> list[dict]:
    need = NOW_Q + LATER_Q
    for _ in range(2):
        raw = await tutor._llm(Q_PROMPT.format(exam=exam_name, n=need + 2, content=content[:40000]),
                               max_tokens=5000)
        data = tutor._parse_json(raw)
        good = [v for v in (_valid(q) for q in (data if isinstance(data, list) else [])) if v]
        if len(good) >= need:
            out = []
            for q in good[:need]:
                order = list(range(4))                # המודל נוטה לשים את הנכונה ראשונה
                random.shuffle(order)
                out.append({"stem": tutor.fix_terms(q["stem"], code),
                            "options": [tutor.fix_terms(q["options"][i], code) for i in order],
                            "correct": order.index(q["correct"])})
            return out
    return []


async def start(chat_id: int, text: str) -> str:
    from app import tutor_sessions as ts
    old = _load()
    if old and old["state"] in ("study", "test"):
        return "כבר יש ניסוי פתוח. 'ניסוי המשך' ממשיך אותו, 'ניסוי ביטול' מבטל."
    exam = tutor.resolve_exam(text)
    if exam is None:
        nxt = ts.active_session() or ts.next_planned()
        exam = next((e for e in tutor.exams() if nxt and e["code"] == nxt["exam"]), None)
    if exam is None:
        return "לאיזה קורס? למשל: ניסוי כלכלה"
    units = pick_units(exam["code"])
    if not units:
        return f"אין ב{exam['name']} ארבעה שיעורי וידאו שעוד לא נלמדו באורך מתאים לניסוי."
    await tutor._tg("sendMessage", {"chat_id": chat_id,
                                    "text": "מכינה את הניסוי: בוחרת 4 שיעורים וכותבת את שאלות המבחן. כדקה."})
    rows = {u["id"]: tutor._one("SELECT * FROM tutor_units WHERE id = ?", (u["id"],)) for u in units}
    sets = await asyncio.gather(*[_questions(exam["name"], exam["code"], rows[u["id"]]["content"])
                                  for u in units])
    if any(len(s) < NOW_Q + LATER_Q for s in sets):
        return "לא הצלחתי לכתוב מספיק שאלות מבחן טובות לאחד השיעורים. נסה שוב: ניסוי"
    arms = random.choice([["nikol", "video", "video", "nikol"], ["video", "nikol", "nikol", "video"]])
    body = {"chat": chat_id, "stage": 0, "units": [
        {"unit": u["id"], "title": u["title"], "source": rows[u["id"]]["source"], "chars": u["chars"],
         "arm": arm, "questions": qs, "start": None, "end": None}
        for u, arm, qs in zip(units, arms, sets)]}
    tutor._exec("INSERT INTO tutor_trial (exam, created_at, state, body) VALUES (?, ?, 'study', ?)",
                (exam["code"], tutor._now().isoformat(), json.dumps(body, ensure_ascii=False)))
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": (
        f"🔬 ניסוי: ניקול מול שיעור מוקלט, ב{exam['name']}.\n\n"
        "4 שיעורים באורך דומה. שניים תלמד איתי ושניים בצפייה בסרטון, בסדר שהוגרל. "
        f"מיד אחר כך מבחן אחד של {UNITS * NOW_Q} שאלות על כולם, בלי משוב עד הסוף.\n\n"
        "כדי שהתוצאה תהיה הוגנת: בסרטון רק צופים (אפשר לעצור ולחזור, בלי לסכם בכתב), "
        "ואצלי לומדים עד שההסבר נגמר. לחץ 'מתחיל' ו'סיימתי' בזמן אמת, כי הזמן נמדד.")})
    await _send_stage(_load())
    return ""


# ---------------------------------------------------------------- שלבי הלמידה

async def _send_stage(t: dict) -> None:
    i = t["stage"]
    u = t["units"][i]
    head = f"שלב {i + 1} מתוך {UNITS}: {ARMS[u['arm']]}\n«{u['title']}»\n\n"
    if u["arm"] == "video":
        text = head + "צפה בסרטון של השיעור הזה באתר הקורס, מההתחלה ועד הסוף."
        if u.get("source") and str(u["source"]).startswith("https://"):
            text += f"\n{u['source']}"
    else:
        text = head + "לחץ 'מתחיל' ותקבל קישור לשיעור איתי. למד עד שההסבר נגמר."
    await tutor._tg("sendMessage", {"chat_id": t["chat"], "text": text, "reply_markup": {
        "inline_keyboard": [[{"text": "▶️ מתחיל", "callback_data": f"tx:b:{t['id']}:{i}"}]]}})


async def _begin(t: dict, i: int) -> None:
    u = t["units"][i]
    if i != t["stage"] or u["start"]:
        return
    u["start"] = tutor._now().isoformat()
    _save(t)
    text = "⏱ הזמן רץ. לחץ 'סיימתי' ברגע שסיימת."
    if u["arm"] == "nikol":
        from app import tutor_live
        unit = tutor._one("SELECT * FROM tutor_units WHERE id = ?", (u["unit"],))
        link = tutor_live.create_room(t["chat"], u["title"], unit["content"], t["exam"])
        text = (f"השיעור: {link}\n\n" if link else "לא הצלחתי לפתוח את הכיתה. כתוב 'ניסוי ביטול'.\n\n") + text
    await tutor._tg("sendMessage", {"chat_id": t["chat"], "text": text, "reply_markup": {
        "inline_keyboard": [[{"text": "✅ סיימתי", "callback_data": f"tx:e:{t['id']}:{i}"}]]}})


async def _end(t: dict, i: int) -> None:
    u = t["units"][i]
    if i != t["stage"] or not u["start"] or u["end"]:
        return
    u["end"] = tutor._now().isoformat()
    t["stage"] = i + 1
    if t["stage"] < UNITS:
        _save(t)
        await _send_stage(t)
        return
    _prepare_test(t, 0, NOW_Q)
    _save(t, "test")
    await tutor._tg("sendMessage", {"chat_id": t["chat"], "text": (
        f"סיימת את ארבעת השיעורים. עכשיו המבחן: {UNITS * NOW_Q} שאלות, בלי חומר פתוח ובלי משוב עד הסוף. "
        "אם אתה לא יודע, נחש.")})
    await _ask(t)


# ---------------------------------------------------------------- המבחן

def _prepare_test(t: dict, first: int, count: int) -> None:
    order = [[k, j] for k in range(UNITS) for j in range(first, first + count)]
    random.shuffle(order)
    t["order"], t["answers"], t["pos"] = order, [], 0


async def _ask(t: dict) -> None:
    k, j = t["order"][t["pos"]]
    q = t["units"][k]["questions"][j]
    text = f"שאלה {t['pos'] + 1} מתוך {len(t['order'])}\n\n{q['stem']}\n\n" + \
        "\n".join(f"{tutor.LETTERS[i]}. {o}" for i, o in enumerate(q["options"]))
    await tutor._tg("sendMessage", {"chat_id": t["chat"], "text": text, "reply_markup": {
        "inline_keyboard": [[{"text": tutor.LETTERS[i], "callback_data": f"tx:a:{t['id']}:{t['pos']}:{i}"}
                             for i in range(4)]]}})


async def _answer(t: dict, pos: int, choice: int, message_id: int) -> None:
    if t["state"] not in ("test", "retest") or pos != t["pos"] or choice not in (0, 1, 2, 3):
        return                                        # לחיצה כפולה או כפתור ישן
    t["answers"].append(choice)
    t["pos"] += 1
    await tutor._tg("editMessageReplyMarkup", {"chat_id": t["chat"], "message_id": message_id,
                                               "reply_markup": {"inline_keyboard": [[
                                                   {"text": f"ענית: {tutor.LETTERS[choice]}",
                                                    "callback_data": "tx:n"}]]}})
    if t["pos"] < len(t["order"]):
        _save(t)
        await _ask(t)
        return
    retest = t["state"] == "retest"
    t["retest" if retest else "result"] = score(t)
    _save(t, "done")
    await tutor._tg("sendMessage", {"chat_id": t["chat"], "text": report(t, retest)})


def score(t: dict) -> dict:
    out = {arm: {"ok": 0, "n": 0, "minutes": 0.0} for arm in ARMS}
    units = []
    for k, u in enumerate(t["units"]):
        ok = n = 0
        for (uk, j), choice in zip(t["order"], t["answers"]):
            if uk == k:
                n += 1
                ok += choice == u["questions"][j]["correct"]
        minutes = (datetime.fromisoformat(u["end"]) - datetime.fromisoformat(u["start"])).total_seconds() / 60
        out[u["arm"]]["ok"] += ok
        out[u["arm"]]["n"] += n
        out[u["arm"]]["minutes"] += minutes
        units.append({"title": u["title"], "arm": u["arm"], "ok": ok, "n": n, "minutes": round(minutes)})
    for arm in out:
        out[arm]["minutes"] = round(out[arm]["minutes"])
    return {"arms": out, "units": units}


def verdict(res: dict) -> str:
    a, v = res["arms"]["nikol"], res["arms"]["video"]
    if not a["n"] or not v["n"]:
        return ""
    diff = a["ok"] / a["n"] - v["ok"] / v["n"]
    time_note = ""
    if a["minutes"] and v["minutes"]:
        ratio = a["minutes"] / v["minutes"]
        if ratio > 1.25:
            time_note = f" שים לב: אצלי זה לקח {round((ratio - 1) * 100)}% יותר זמן."
        elif ratio < 0.8:
            time_note = f" ואצלי זה לקח {round((1 - ratio) * 100)}% פחות זמן."
    if abs(diff) < NOISE:
        return ("אין הבדל שאפשר לסמוך עליו: במדגם של 4 שיעורים, פער של פחות מ-20 נקודות אחוז "
                "יכול להיות מקרי." + time_note)
    who = "הלמידה איתי" if diff > 0 else "הצפייה בסרטון"
    return (f"{who} הובילה ב-{round(abs(diff) * 100)} נקודות אחוז. זה פער גדול מספיק כדי להיות סימן, "
            "אבל 4 שיעורים הם עדיין מדגם קטן." + time_note)


def report(t: dict, retest: bool = False) -> str:
    res = t["retest" if retest else "result"]
    lines = ["🔬 תוצאות המבחן החוזר (מה נשאר בזיכרון)" if retest else "🔬 תוצאות הניסוי", ""]
    for arm, label in (("nikol", "עם ניקול"), ("video", "בסרטון")):
        a = res["arms"][arm]
        pct = round(100 * a["ok"] / a["n"]) if a["n"] else 0
        lines.append(f"{label}: {a['ok']} מתוך {a['n']} ({pct}%), {a['minutes']} דקות למידה")
    lines.append("")
    for u in res["units"]:
        lines.append(f"• {ARMS[u['arm']]}: {u['ok']}/{u['n']}, {u['minutes']} דק' · {u['title'][:50]}")
    lines += ["", verdict(res)]
    if not retest:
        lines += ["", "מחר, בלי לחזור על החומר: 'ניסוי מבחן חוזר'. זה יראה מה נשאר בזיכרון, "
                      "וזה המדד החשוב יותר."]
    return "\n".join(lines)


# ---------------------------------------------------------------- פקודות וכפתורים

async def quick(chat_id: int, text: str) -> Optional[str]:
    if not re.search(TRIAL_RE, text or ""):
        return None
    t = _load()
    if "ביטול" in text:
        if t and t["state"] in ("study", "test", "retest"):
            _save(t, "cancelled")
            return "הניסוי בוטל."
        return "אין ניסוי פתוח."
    if "תוצאות" in text:
        if not t or "result" not in t:
            return "עוד אין תוצאות. 'ניסוי' מתחיל ניסוי חדש."
        return report(t) + ("\n\n" + report(t, True) if "retest" in t else "")
    if "חוזר" in text:
        if not t or "result" not in t:
            return "המבחן החוזר בא אחרי ניסוי שהושלם."
        if "retest" in t:
            return report(t, True)
        t["chat"] = chat_id
        _prepare_test(t, NOW_Q, LATER_Q)
        _save(t, "retest")
        await tutor._tg("sendMessage", {"chat_id": chat_id, "text": (
            f"מבחן חוזר: {UNITS * LATER_Q} שאלות חדשות על אותם 4 שיעורים, בלי חומר פתוח.")})
        await _ask(t)
        return ""
    if "המשך" in text:
        if not t or t["state"] not in ("study", "test", "retest"):
            return "אין ניסוי פתוח. 'ניסוי' מתחיל אחד."
        t["chat"] = chat_id
        if t["state"] == "study":
            u = t["units"][t["stage"]]
            if u["start"]:
                await tutor._tg("sendMessage", {"chat_id": chat_id, "text": (
                    f"אתה באמצע שלב {t['stage'] + 1}: {ARMS[u['arm']]}, «{u['title']}»."), "reply_markup": {
                    "inline_keyboard": [[{"text": "✅ סיימתי",
                                          "callback_data": f"tx:e:{t['id']}:{t['stage']}"}]]}})
            else:
                await _send_stage(t)
        else:
            await _ask(t)
        return ""
    return await start(chat_id, text)


async def handle_callback(callback: dict) -> None:
    await tutor._tg("answerCallbackQuery", {"callback_query_id": callback["id"]})
    parts = callback.get("data", "").split(":")
    t = _load()
    if len(parts) < 4 or t is None or not parts[2].isdigit() or int(parts[2]) != t["id"] \
            or not all(p.isdigit() for p in parts[3:]):
        return
    verb, nums = parts[1], [int(p) for p in parts[3:]]
    if t["state"] == "study" and verb == "b":
        await _begin(t, nums[0])
    elif t["state"] == "study" and verb == "e":
        await _end(t, nums[0])
    elif verb == "a" and len(nums) == 2:
        await _answer(t, nums[0], nums[1], callback["message"]["message_id"])
