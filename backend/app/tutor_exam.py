"""
מוכנות לבחינה: סימולציות, תוכנית לימודים ומדד מוכנות.

סימולציה — מבחן מלא בתנאי בחינה: מספר השאלות והזמן של הבחינה האמיתית,
בלי משוב עד ההגשה, ובסוף ציון, פירוט לפי שיעור ופירוט הטעויות. כשיש
בחינת עבר רשמית שעוד לא שימשה לסימולציה — משתמשים בה כלשונה; אחרת
נדגמות שאלות מהמאגר, בפיזור על פני כל השיעורים.

תוכנית — מחושבת אחורה מתאריך הבחינה: כמה שאלות חדשות ביום צריך כדי
לכסות את כל החומר, עם ימים שמורים בסוף לסימולציות, ומול הקצב בפועל.

מדד מוכנות — הערכה גסה של הציון הצפוי: דיוק על מה שתורגל, וניחוש על
מה שלא. סימולציות, כשיש, הן הראיה הטובה יותר ומוצגות לצדו.
"""

import json
import logging
import math
import random
import re
from datetime import date, datetime, timedelta
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

SIM_MIN_QUESTIONS = 10          # פחות מזה — אין טעם בסימולציה
RESERVE_DAYS = 10               # ימים אחרונים לפני הבחינה: סימולציות וחזרות
MINUTES_PER_QUESTION = 1.5      # להערכת זמן הלימוד היומי

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_sims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, exam TEXT NOT NULL,
    source TEXT,                       -- past_exam:<unit_id> | bank
    started_at TEXT NOT NULL, deadline TEXT NOT NULL,
    finished_at TEXT, correct INTEGER, total INTEGER NOT NULL,
    current_pos INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tutor_sim_items (
    sim_id INTEGER NOT NULL, pos INTEGER NOT NULL,
    question_id INTEGER NOT NULL, answer INTEGER,
    PRIMARY KEY (sim_id, pos)
);
"""


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)


# ================================================================ שיעורים

def short_title(title: str, limit: int = 40) -> str:
    """כותרת מקוצרת בגבול מילה, בלי סוגריים שנפתחו ולא נסגרו ("מעע"ס (FVF")."""
    t = re.sub(r"\s+", " ", title or "").strip()
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0] if " " in t[:limit] else t[:limit]
    while t.count("(") > t.count(")"):
        t = t[:t.rindex("(")].rstrip()
    return t.rstrip(" -–—·,:") or (title or "").strip()[:limit]


def lesson_groups(exam: str) -> dict:
    """
    unit_id -> שם קבוצה לפירוט ("שיעור 3 · ביקוש והיצע"). יחידות שהגיעו
    מאתר הקורס מקובצות לפי השיעור שלהן; בחינות עבר וחומר אחר בנפרד.
    """
    try:
        rows = tutor._rows(
            "SELECT u.id, u.title, u.kind, i.lesson FROM tutor_units u "
            "LEFT JOIN tutor_rg_items i ON i.url = u.source "
            "WHERE u.exam = ? ORDER BY (i.position IS NULL), i.position, u.id", (exam,))
    except Exception:
        rows = tutor._rows("SELECT id, title, kind, NULL AS lesson FROM tutor_units "
                           "WHERE exam = ? ORDER BY id", (exam,))
    labels, out = {}, {}
    for r in rows:
        if r["kind"] == "past_exam":
            out[r["id"]] = "בחינות עבר"
        elif r["lesson"]:
            if r["lesson"] not in labels:
                labels[r["lesson"]] = f"שיעור {len(labels) + 1} · {short_title(r['title'], 30)}"
            out[r["id"]] = labels[r["lesson"]]
        else:
            out[r["id"]] = "חומר נוסף"
    return out


# ================================================================ סימולציה

def active_sim(chat_id: int) -> Optional[dict]:
    return tutor._one("SELECT * FROM tutor_sims WHERE chat_id = ? AND finished_at IS NULL "
                      "ORDER BY id DESC LIMIT 1", (chat_id,))


def _pick_sim_questions(exam: dict) -> tuple[list[int], str]:
    n = exam.get("questions") or 20
    # בחינת עבר שלמה שעוד לא שימשה
    used = {r["source"] for r in tutor._rows(
        "SELECT source FROM tutor_sims WHERE exam = ?", (exam["code"],))}
    for unit in tutor._rows(
            "SELECT id FROM tutor_units WHERE exam = ? AND kind = 'past_exam' ORDER BY id",
            (exam["code"],)):
        source = f"past_exam:{unit['id']}"
        if source in used:
            continue
        ids = [r["id"] for r in tutor._rows(
            "SELECT id FROM tutor_questions WHERE unit_id = ? AND kind = 'mcq' "
            "AND active = 1 AND correct IS NOT NULL ORDER BY id", (unit["id"],))]
        if len(ids) >= max(SIM_MIN_QUESTIONS, int(n * 0.75)):
            return ids[:n], source

    # מהמאגר: פיזור על פני השיעורים, עדיפות לשאלות שלא הופיעו בסימולציה
    groups = lesson_groups(exam["code"])
    seen_in_sims = {r["question_id"] for r in tutor._rows(
        "SELECT DISTINCT i.question_id FROM tutor_sim_items i JOIN tutor_sims s "
        "ON s.id = i.sim_id WHERE s.exam = ?", (exam["code"],))}
    by_group: dict = {}
    for q in tutor._rows(
            "SELECT id, unit_id FROM tutor_questions WHERE exam = ? AND kind = 'mcq' "
            "AND active = 1 AND correct IS NOT NULL", (exam["code"],)):
        by_group.setdefault(groups.get(q["unit_id"], "חומר נוסף"), []).append(q["id"])
    for ids in by_group.values():
        random.shuffle(ids)
        ids.sort(key=lambda i: i in seen_in_sims)
    picked, order = [], list(by_group)
    random.shuffle(order)
    while len(picked) < n and any(by_group.values()):
        for g in order:
            if by_group[g] and len(picked) < n:
                picked.append(by_group[g].pop(0))
    random.shuffle(picked)
    return picked, "bank"


def _remaining(sim: dict) -> timedelta:
    return datetime.fromisoformat(sim["deadline"]) - tutor._now()


def _clock(delta: timedelta) -> str:
    minutes = max(0, int(delta.total_seconds() // 60))
    return f"{minutes // 60}:{minutes % 60:02d}"


def _item(sim_id: int, pos: int) -> Optional[dict]:
    return tutor._one(
        "SELECT i.pos, i.answer, q.* FROM tutor_sim_items i JOIN tutor_questions q "
        "ON q.id = i.question_id WHERE i.sim_id = ? AND i.pos = ?", (sim_id, pos))


def _sim_question_text(sim: dict, item: dict, chosen: Optional[int] = None) -> str:
    exam = tutor._one("SELECT name FROM tutor_exams WHERE code = ?", (sim["exam"],))
    options = json.loads(item["options"])
    head = (f"🧪 סימולציה · {exam['name']} · שאלה {item['pos'] + 1}/{sim['total']}"
            + ("" if chosen is not None else f" · נותרו {_clock(_remaining(sim))}"))
    body = item["stem"] + "\n\n" + "\n".join(
        f"{tutor.LETTERS[i]}. {o}" for i, o in enumerate(options))
    text = f"{head}\n\n{body}"[:3900]
    if chosen is not None:
        text += f"\n\n✔️ סימנת: {tutor.LETTERS[chosen]}"
    return text


async def _send_sim_question(sim: dict, pos: int) -> None:
    item = _item(sim["id"], pos)
    n = len(json.loads(item["options"]))
    sid = sim["id"]
    keyboard = {"inline_keyboard": [
        [{"text": tutor.LETTERS[i], "callback_data": f"ts:a:{sid}:{pos}:{i}"}
         for i in range(n)],
        [{"text": "⏭ דלג", "callback_data": f"ts:s:{sid}:{pos}"},
         {"text": "🏁 הגש", "callback_data": f"ts:f:{sid}"}],
    ]}
    tutor._exec("UPDATE tutor_sims SET current_pos = ? WHERE id = ?", (pos, sid))
    text = _sim_question_text(sim, item)
    await tutor._tg("sendMessage", {"chat_id": sim["chat_id"], "text": text,
                                    "reply_markup": keyboard})
    db.add_message(sim["chat_id"], "assistant", "[סימולציה] " + text[:800])


def _next_unanswered(sim_id: int, after: int) -> Optional[int]:
    rows = [r["pos"] for r in tutor._rows(
        "SELECT pos FROM tutor_sim_items WHERE sim_id = ? AND answer IS NULL ORDER BY pos",
        (sim_id,))]
    if not rows:
        return None
    later = [p for p in rows if p > after]
    return later[0] if later else rows[0]


async def start_sim(chat_id: int, exam_text: str = "", cap_minutes: int = 0) -> str:
    """מתחיל סימולציה (או ממשיך אחת פתוחה). מחזיר "" כשנשלחה שאלה."""
    await sim_tick(chat_id)
    sim = active_sim(chat_id)
    if sim:
        await tutor._tg("sendMessage", {"chat_id": chat_id, "text": (
            f"יש סימולציה פתוחה, נותרו {_clock(_remaining(sim))}. ממשיכים מאיפה שעצרת.")})
        pos = _next_unanswered(sim["id"], sim["current_pos"] - 1)
        if pos is None:
            await _send_result(sim, "")
        else:
            await _send_sim_question(sim, pos)
        return ""

    exam = tutor.resolve_exam(exam_text) if exam_text else None
    if exam is None:
        targets = [e for e in tutor.exams(only_active=True) if e["target"]
                   and tutor.exam_stats(e["code"])["questions"] >= SIM_MIN_QUESTIONS]
        targets.sort(key=lambda e: (tutor._exam_day(e)[0] or date.max, e["position"]))
        if not targets:
            return "אין עדיין מספיק שאלות לסימולציה באף בחינה."
        exam = targets[0]
    if exam["status"] == "on_hold":
        return f"{exam['name']} בהמתנה."
    ids, source = _pick_sim_questions(exam)
    if len(ids) < SIM_MIN_QUESTIONS:
        return (f"יש רק {len(ids)} שאלות אמריקאיות ב{exam['name']} — לא מספיק "
                f"לסימולציה (צריך לפחות {SIM_MIN_QUESTIONS}).")
    minutes = exam.get("minutes") or 150
    full = exam.get("questions") or 20
    if cap_minutes and cap_minutes < minutes:         # סימולציה בתוך מפגש: חלק יחסי מהבחינה
        ids = ids[:max(SIM_MIN_QUESTIONS, round(full * cap_minutes / minutes))]
    if len(ids) < full:                 # מאגר קטן: זמן יחסי למספר השאלות
        minutes = max(15, round(minutes * len(ids) / full))
    now = tutor._now()
    with db.get_conn() as conn:
        sim_id = conn.execute(
            "INSERT INTO tutor_sims (chat_id, exam, source, started_at, deadline, total) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, exam["code"], source, now.isoformat(),
             (now + timedelta(minutes=minutes)).isoformat(), len(ids))).lastrowid
        for pos, qid in enumerate(ids):
            conn.execute("INSERT INTO tutor_sim_items (sim_id, pos, question_id) "
                         "VALUES (?, ?, ?)", (sim_id, pos, qid))
    sim = tutor._one("SELECT * FROM tutor_sims WHERE id = ?", (sim_id,))
    origin = ("בחינת עבר רשמית של הרשות" if source.startswith("past_exam")
              else "שאלות מהמאגר של ניקול, בפיזור על כל השיעורים")
    await tutor._tg("sendMessage", {"chat_id": chat_id, "text": (
        f"🧪 סימולציה ב{exam['name']}\n"
        f"{len(ids)} שאלות · {_clock(timedelta(minutes=minutes))} שעות · "
        f"ציון עובר {exam.get('pass_score') or 60}\n"
        f"מקור: {origin}.\n"
        "כמו בבחינה: אין משוב עד ההגשה. אפשר לדלג ולחזור, ולהגיש בכל רגע. בהצלחה!")})
    await _send_sim_question(sim, 0)
    return ""


def _finish(sim: dict) -> dict:
    """סוגר סימולציה, רושם את התשובות לחזרה המרווחת, ומחזיר את הסיכום."""
    items = tutor._rows(
        "SELECT i.pos, i.answer, q.id AS qid, q.unit_id, q.stem, q.options, q.correct, "
        "q.explanation FROM tutor_sim_items i JOIN tutor_questions q "
        "ON q.id = i.question_id WHERE i.sim_id = ? ORDER BY i.pos", (sim["id"],))
    correct = sum(1 for it in items if it["answer"] == it["correct"])
    now = tutor._now()
    tutor._exec("UPDATE tutor_sims SET finished_at = ?, correct = ? WHERE id = ?",
                (now.isoformat(), correct, sim["id"]))
    for it in items:
        tutor.record_attempt(it["qid"], 5 if it["answer"] == it["correct"] else 0)
    return {"items": items, "correct": correct, "finished": now}


async def _send_result(sim: dict, lead: str) -> None:
    from app import features
    summary = _finish(sim)
    exam = tutor._one("SELECT * FROM tutor_exams WHERE code = ?", (sim["exam"],))
    items, correct, total = summary["items"], summary["correct"], sim["total"]
    pct = round(100 * correct / total)
    passing = exam.get("pass_score") or 60
    used = summary["finished"] - datetime.fromisoformat(sim["started_at"])
    allowed = datetime.fromisoformat(sim["deadline"]) - datetime.fromisoformat(
        sim["started_at"])
    lines = [lead] if lead else []
    lines += [
        f"🧪 סימולציה ב{exam['name']} — תוצאה",
        f"ציון: {pct} ({correct}/{total}) — "
        + ("עובר ✅" if pct >= passing else "לא עובר ❌") + f" (ציון עובר {passing})",
        f"זמן: {_clock(min(used, allowed))} מתוך {_clock(allowed)}",
    ]
    blank = sum(1 for it in items if it["answer"] is None)
    if blank:
        lines.append(f"בלי תשובה: {blank}")
    groups = lesson_groups(sim["exam"])
    by_group: dict = {}
    for it in items:
        g = by_group.setdefault(groups.get(it["unit_id"], "חומר נוסף"), [0, 0])
        g[1] += 1
        g[0] += it["answer"] == it["correct"]
    if len(by_group) > 1:
        lines.append("\nלפי שיעור:")
        for name, (ok, n) in sorted(by_group.items(), key=lambda kv: kv[1][0] / kv[1][1]):
            lines.append(f"  {name}: {ok}/{n}")
    wrong = [it for it in items if it["answer"] != it["correct"]]
    if wrong:
        lines.append(f"\nטעויות ({len(wrong)}) — נכנסו לחזרות:")
        for it in wrong:
            options = json.loads(it["options"])
            yours = ("לא ענית" if it["answer"] is None
                     else f"{tutor.LETTERS[it['answer']]}. {options[it['answer']]}")
            lines.append(
                f"\nשאלה {it['pos'] + 1}: {it['stem'][:400]}\n"
                f"ענית: {yours}\n"
                f"נכון: {tutor.LETTERS[it['correct']]}. {options[it['correct']]}"
                + (f"\n{it['explanation'][:500]}" if it["explanation"] else ""))
    else:
        lines.append("\nבלי טעויות. 💪")
    text = "\n".join(lines)
    db.add_message(sim["chat_id"], "assistant", text[:1500])
    await features.send_long(sim["chat_id"], text)


async def sim_tick(chat_id: int) -> None:
    """סוגר סימולציה שהזמן שלה נגמר ושולח את התוצאה."""
    sim = active_sim(chat_id)
    if sim and _remaining(sim).total_seconds() <= 0:
        await _send_result(sim, "⏰ הזמן נגמר — הסימולציה הוגשה.")


async def _answer(sim: dict, pos: int, choice: Optional[int],
                  message_id: Optional[int]) -> None:
    """רושם תשובה (או דילוג כש-choice הוא None) ועובר לשאלה הבאה."""
    if _remaining(sim).total_seconds() <= 0:
        await _send_result(sim, "⏰ הזמן נגמר — הסימולציה הוגשה.")
        return
    item = _item(sim["id"], pos)
    if item is None:
        return
    if choice is not None:
        if not 0 <= choice < len(json.loads(item["options"])):
            return
        tutor._exec("UPDATE tutor_sim_items SET answer = ? WHERE sim_id = ? AND pos = ?",
                    (choice, sim["id"], pos))
    if message_id:
        if choice is not None:
            await tutor._tg("editMessageText", {
                "chat_id": sim["chat_id"], "message_id": message_id,
                "text": _sim_question_text(sim, item, chosen=choice)})
        else:
            await tutor._tg("editMessageReplyMarkup", {
                "chat_id": sim["chat_id"], "message_id": message_id,
                "reply_markup": {"inline_keyboard": []}})
    nxt = _next_unanswered(sim["id"], pos)
    if nxt is None:
        await _send_result(sim, "")
    else:
        await _send_sim_question(sim, nxt)


async def handle_callback(callback: dict) -> None:
    """כפתורי סימולציה (callback_data שמתחיל ב-ts:)."""
    chat_id = callback["message"]["chat"]["id"]
    message_id = callback["message"]["message_id"]
    await tutor._tg("answerCallbackQuery", {"callback_query_id": callback["id"]})
    parts = callback.get("data", "").split(":")
    verb = parts[1] if len(parts) > 1 else ""
    sim = tutor._one("SELECT * FROM tutor_sims WHERE id = ?",
                     (int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else -1,))
    if sim is None or sim["finished_at"]:
        await tutor._tg("editMessageReplyMarkup", {
            "chat_id": chat_id, "message_id": message_id,
            "reply_markup": {"inline_keyboard": []}})
        return
    if verb == "a":
        await _answer(sim, int(parts[3]), int(parts[4]), message_id)
    elif verb == "s":
        await _answer(sim, int(parts[3]), None, message_id)
    elif verb == "f":
        blank = tutor._one("SELECT COUNT(*) AS n FROM tutor_sim_items WHERE sim_id = ? "
                           "AND answer IS NULL", (sim["id"],))["n"]
        if blank:
            await tutor._tg("sendMessage", {
                "chat_id": chat_id,
                "text": f"נשארו {blank} שאלות בלי תשובה. להגיש בכל זאת?",
                "reply_markup": {"inline_keyboard": [[
                    {"text": "כן, להגיש", "callback_data": f"ts:F:{sim['id']}"},
                    {"text": "להמשיך", "callback_data": f"ts:c:{sim['id']}"},
                ]]}})
        else:
            await _send_result(sim, "")
    elif verb == "F":
        await tutor._tg("editMessageReplyMarkup", {
            "chat_id": chat_id, "message_id": message_id,
            "reply_markup": {"inline_keyboard": []}})
        await _send_result(sim, "")
    elif verb == "c":
        await tutor._tg("editMessageReplyMarkup", {
            "chat_id": chat_id, "message_id": message_id,
            "reply_markup": {"inline_keyboard": []}})


async def try_text_answer(chat_id: int, text: str) -> bool:
    """'ב' או '2' בזמן סימולציה = תשובה לשאלה הנוכחית."""
    t = text.strip().rstrip(".").strip()
    if len(t) != 1:
        return False
    sim = active_sim(chat_id)
    if not sim:
        return False
    if not tutor.last_assistant(chat_id).startswith("[סימולציה]"):
        return False
    idx = tutor.LETTERS.find(t) if t in tutor.LETTERS else (int(t) - 1 if t.isdigit() else -1)
    item = _item(sim["id"], sim["current_pos"])
    if item is None or not 0 <= idx < len(json.loads(item["options"])):
        return False
    db.add_message(chat_id, "user", text)
    await _answer(sim, sim["current_pos"], idx, None)
    return True


# ================================================================ תוכנית לימודים

def plan(exam: dict, today: Optional[date] = None) -> Optional[dict]:
    """יעד יומי לבחינה אחת. None כשאין חומר או אין תאריך."""
    today = today or tutor._today()
    day, estimated = tutor._exam_day(exam)
    stats = tutor.exam_stats(exam["code"])
    if not stats["questions"] or not day:
        return None
    days_left = (day - today).days
    reserve = min(RESERVE_DAYS, max(0, days_left // 4))
    study_days = max(1, days_left - reserve)
    unseen = stats["questions"] - stats["seen"]
    per_day = math.ceil(unseen / study_days) if unseen else 0

    week_ago = (today - timedelta(days=7)).isoformat()
    firsts = tutor._rows(
        "SELECT MIN(a.at) AS first FROM tutor_attempts a JOIN tutor_questions q "
        "ON q.id = a.question_id WHERE q.exam = ? GROUP BY a.question_id", (exam["code"],))
    new_week = sum(1 for r in firsts if r["first"] >= week_ago)
    new_today = sum(1 for r in firsts if r["first"] >= today.isoformat())
    pace = new_week / 7
    finish = today + timedelta(days=math.ceil(unseen / pace)) if pace > 0 and unseen else None
    units_total = stats["units"]
    units_touched = tutor._one(
        "SELECT COUNT(DISTINCT q.unit_id) AS n FROM tutor_questions q JOIN tutor_reviews r "
        "ON r.question_id = q.id WHERE q.exam = ?", (exam["code"],))["n"]
    return {
        "exam": exam, "day": day, "estimated": estimated, "days_left": days_left,
        "reserve": reserve, "unseen": unseen, "per_day": per_day, "due": stats["due"],
        "new_today": new_today, "pace": pace, "finish": finish,
        "on_track": (not unseen) or (pace >= per_day * 0.9 and pace > 0),
        "units_total": units_total, "units_touched": units_touched,
    }


def _targets() -> list[dict]:
    return [e for e in tutor.exams(only_active=True) if e["target"]]


def has_sessions() -> bool:
    """יש תוכנית מפגשים: היא התוכנית, והיעד היומי של שאלות כבר לא רלוונטי."""
    return bool(tutor._one("SELECT 1 AS x FROM tutor_plan_sessions "
                           "WHERE state IN ('planned', 'active') LIMIT 1"))


def plan_text() -> str:
    if has_sessions():                                # הלימוד מתנהל במפגשים: הם התוכנית
        from app import tutor_sessions
        return tutor_sessions.plan_text()
    lines = ["🗓 תוכנית הלימודים"]
    total_new = total_due = 0
    waiting = []
    for exam in _targets():
        p = plan(exam)
        if p is None:
            waiting.append(exam["name"])
            continue
        total_new += max(0, p["per_day"] - p["new_today"])
        total_due += p["due"]
        head = (f"\n🎯 {exam['name']} — בעוד {p['days_left']} ימים"
                + (" (הערכה)" if p["estimated"] else ""))
        lines.append(head)
        if p["days_left"] <= 0:
            lines.append("    מועד הבחינה עבר או היום. עדכן מועד חדש אם צריך.")
            continue
        if not p["unseen"]:
            lines.append("    עברת על כל השאלות. מכאן: חזרות וסימולציות.")
        else:
            lines.append(
                f"    יעד יומי: {p['per_day']} שאלות חדשות "
                f"(נשארו {p['unseen']}, ו-{p['reserve']} ימים אחרונים לסימולציות)")
            lines.append(f"    היום: {p['new_today']}/{p['per_day']} חדשות"
                         f" · {p['due']} חזרות ממתינות")
            if p["pace"] == 0:
                lines.append("    עוד לא התחלת לתרגל השבוע.")
            elif p["on_track"]:
                lines.append(f"    בקצב: {p['pace']:.0f} ביום בשבוע האחרון. ✅")
            else:
                when = f" — בקצב הזה תסיים ב-{p['finish']:%d/%m}" if p["finish"] else ""
                lines.append(f"    מאחור: {p['pace']:.0f} ביום בשבוע האחרון, "
                             f"צריך {p['per_day']}{when}. ⚠️")
        lines.append(f"    כיסוי: נגעת ב-{p['units_touched']} מתוך {p['units_total']} יחידות")
    if waiting:
        lines.append("\nממתינות לחומר (אין עדיין תוכנית): " + ", ".join(waiting))
    load = total_new + total_due
    if load:
        minutes = round(load * MINUTES_PER_QUESTION)
        lines.append(f"\nסה\"כ להיום: {total_new} חדשות + {total_due} חזרות"
                     f" ≈ {minutes} דקות.")
    if len(lines) == 1:
        return "אין עדיין בחינת יעד עם חומר ותאריך — אין ממה לבנות תוכנית."
    return "\n".join(lines)


def today_target_line() -> str:
    """לבריף הבוקר."""
    if has_sessions():                                # המפגש של היום, לא יעד של שאלות
        from app import tutor_sessions
        today = tutor._today()
        rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state IN ('planned', 'active') "
                           "ORDER BY day, slot")
        mine = [r for r in rows if r["day"] == today.isoformat()]
        if mine:
            start = tutor_sessions.slot_window(today, mine[0]["slot"])[0]
            more = f" ועוד {len(mine) - 1}" if len(mine) > 1 else ""
            return f"היום מפגש ב-{start:%H:%M}: {mine[0]['title']}{more}"
        return f"המפגש הבא: {tutor_sessions._day_label(rows[0]['day'])} · {rows[0]['title']}"
    new = due = 0
    for exam in _targets():
        p = plan(exam)
        if p and p["days_left"] > 0:
            new += p["per_day"]
            due += p["due"]
    if not new and not due:
        return ""
    return (f"יעד היום: {new} שאלות חדשות + {due} חזרות "
            f"(≈ {round((new + due) * MINUTES_PER_QUESTION)} דק')")


# ================================================================ מדד מוכנות

def readiness(exam: dict) -> Optional[dict]:
    code = exam["code"]
    total = tutor._one("SELECT COUNT(*) AS n FROM tutor_questions WHERE exam = ? "
                       "AND kind = 'mcq' AND active = 1", (code,))["n"]
    if not total:
        return None
    seen = tutor._one(
        "SELECT COUNT(*) AS n FROM tutor_questions q JOIN tutor_reviews r "
        "ON r.question_id = q.id WHERE q.exam = ? AND q.kind = 'mcq' AND q.active = 1",
        (code,))["n"]
    attempts = tutor._rows(
        "SELECT a.grade, q.unit_id FROM tutor_attempts a JOIN tutor_questions q "
        "ON q.id = a.question_id WHERE q.exam = ? AND q.kind = 'mcq' "
        "ORDER BY a.id DESC LIMIT 200", (code,))
    recent = attempts[:60]
    accuracy = (sum(1 for a in recent if a["grade"] >= 3) / len(recent)
                if len(recent) >= 10 else None)
    coverage = seen / total
    guess = 1 / tutor.option_count(exam)
    predicted = (round(100 * (coverage * accuracy + (1 - coverage) * guess))
                 if accuracy is not None else None)
    sims = tutor._rows(
        "SELECT correct, total, source FROM tutor_sims WHERE exam = ? "
        "AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 3", (code,))
    sim_avg = (round(sum(100 * s["correct"] / s["total"] for s in sims) / len(sims))
               if sims else None)
    groups = lesson_groups(code)
    per: dict = {}
    for a in attempts:
        g = per.setdefault(groups.get(a["unit_id"], "חומר נוסף"), [0, 0])
        g[1] += 1
        g[0] += a["grade"] >= 3
    weak = sorted(((ok / n, name, n) for name, (ok, n) in per.items() if n >= 4))[:3]
    all_lessons = {g for g in groups.values() if g.startswith("שיעור")}
    untouched = len(all_lessons - set(per))
    return {"coverage": coverage, "accuracy": accuracy, "predicted": predicted,
            "sim_avg": sim_avg, "sims": len(sims), "attempts": len(recent),
            "official": any((s["source"] or "").startswith("past_exam") for s in sims),
            "weak": [(name, round(100 * r)) for r, name, n in weak if r < 0.75],
            "untouched": untouched, "passing": exam.get("pass_score") or 60}


def readiness_text(exam_text: str = "") -> str:
    exam = tutor.resolve_exam(exam_text) if exam_text else None
    chosen = [exam] if exam else _targets()
    lines = ["📊 מדד מוכנות"]
    for e in chosen:
        r = readiness(e)
        lines.append(f"\n🎯 {e['name']}")
        if r is None:
            lines.append("    ממתין לחומר.")
            continue
        best = r["sim_avg"] if r["sim_avg"] is not None else r["predicted"]
        if best is None:
            lines.append(f"    עוד אין מספיק נתונים ({r['attempts']} תשובות, צריך 10).")
        else:
            verdict = ("מוכן" if best >= r["passing"] + 10 else
                       "גבולי" if best >= r["passing"] else "עוד לא")
            lines.append(f"    ציון צפוי: ~{best} — {verdict} (עובר: {r['passing']})")
        if r["sim_avg"] is not None:
            kind = "כולל בחינת עבר רשמית" if r["official"] else "משאלות המאגר"
            lines.append(f"    סימולציות ({r['sims']} אחרונות, {kind}): ממוצע {r['sim_avg']}")
        if r["accuracy"] is not None:
            lines.append(f"    תרגול: דיוק {round(100 * r['accuracy'])}% · "
                         f"כיסוי {round(100 * r['coverage'])}% מהשאלות")
        if r["weak"]:
            lines.append("    הכי חלש: " + ", ".join(f"{n} ({p}%)" for n, p in r["weak"]))
        if r["untouched"]:
            lines.append(f"    שיעורים שעוד לא תרגלת: {r['untouched']}")
    lines.append("\nההערכה גסה: היא מניחה ניחוש על חומר שלא תרגלת, ונשענת בעיקר על "
                 "שאלות שניקול כתבה. סימולציה על בחינת עבר רשמית היא המדד האמין.")
    return "\n".join(lines)


# ================================================================ כלים ופקודות

async def study_sim(exam: str = "") -> str:
    result = await start_sim(tutor._owner, exam)
    if result == "":
        tutor._question_sent.add(tutor._owner)
        return ("הסימולציה התחילה והשאלה הראשונה נשלחה לרון עם כפתורים. "
                "אל תוסיף דבר.")
    return result


async def study_plan() -> str:
    if has_sessions():
        from app import tutor_sessions
        return await tutor_sessions.show_plan(tutor._owner)
    return plan_text()


async def study_readiness(exam: str = "") -> str:
    return readiness_text(exam)


async def quick(chat_id: int, t: str) -> Optional[str]:
    """פקודות בלי המודל. t כבר בלי סימני פיסוק. None = לא פקודה שלנו."""
    if re.search(r"^סימולציה|^מבחן (מלא|לדוגמה)|(תעשי|תני|תתחילי) (לי )?סימולציה", t):
        return await start_sim(chat_id, t)
    if "מוכנות" in t or re.search(r"כמה אני מוכן|מה הציון הצפוי", t):
        return readiness_text(t)
    if (("תוכנית" in t or "תכנית" in t) and "לימוד" in t) or \
            re.search(r"(מה|מהו) היעד|יעד (להיום|יומי|היום)", t):
        if has_sessions():
            from app import tutor_sessions
            return await tutor_sessions.show_plan(chat_id, tutor.resolve_exam(t))
        return plan_text()
    return None


READ_EXECUTORS = {
    "study_sim": study_sim,
    "study_plan": study_plan,
    "study_readiness": study_readiness,
}
READ = set(READ_EXECUTORS)

TOOLS = [
    tutor._fn("study_sim", (
        "מתחיל סימולציה: מבחן מלא בתנאי בחינה (מספר שאלות וזמן אמיתיים, בלי משוב "
        "עד ההגשה). 'סימולציה בכלכלה', 'מבחן מלא'. נשלח לבד עם כפתורים."), {
        "exam": tutor._EXAM,
    }),
    tutor._fn("study_plan", (
        "תוכנית הלימודים: המפגשים הקרובים, וכמה מפגשים ושעות נשארו בכל קורס ומתי הוא "
        "מסתיים ביחס לבחינה. 'מה היעד להיום', 'אני עומד בקצב?', 'אספיק שלוש בחינות?'. "
        "מספרי מפגשים, שעות ותאריכי סיום נלקחים רק מכאן, לא מהערכה.")),
    tutor._fn("study_readiness", (
        "מדד מוכנות: ציון צפוי לכל בחינה, דיוק, כיסוי ושיעורים חלשים. "
        "'כמה אני מוכן', 'מה הציון הצפוי שלי'."), {
        "exam": tutor._EXAM,
    }),
]


def register() -> None:
    init_tables()
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)
