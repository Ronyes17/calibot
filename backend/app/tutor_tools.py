"""
כלי הסרגל של אזור הלמידה: מה שמאחורי הכפתורים בצד הדף.

נקודת קצה אחת (POST /lesson/tool, {"t": token, "op": ...}) לכל הכלים שצריכים
את השרת. כולם מוגנים באותו קישור אישי של השיעור. מה שלא צריך שרת (מחשבון
פיננסי, הגדרות קול) חי בדף בלבד.

- מחברת: רשימות לפי יחידה, נשמרות בשרת; 'סכמי' הופך אותן לסיכום.
- סימניות: 'לחזור לזה' על יחידה או שאלה.
- התקדמות, יומן טעויות, המפגשים הבאים: תצוגה של מה שניקול כבר יודעת.
- דף נוסחאות: הנוסחאות שחולצו מהקורס, עם חיפוש.
- חיפוש בחומר: שאלה חופשית, תשובה מהחומר עם הפניה ליחידה.
- לוח ציור: הציור של רון נבדק כמו פתרון בכתב יד.
"""
import base64
import json
import logging
import re
from datetime import timedelta
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exam TEXT, unit_id INTEGER, text TEXT NOT NULL, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tutor_bookmarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL, ref_id INTEGER NOT NULL, note TEXT, at TEXT NOT NULL,
    UNIQUE (kind, ref_id)
);
"""

MAX_NOTE = 4000
MAX_NOTES = 60                  # במחברת של יחידה אחת
MAX_ASK = 500
MAX_SKETCH = 2 * 1024 * 1024    # ציור מהלוח, PNG
MAX_BOOKMARKS = 200
DRAW_PER_HOUR = 20              # בדיקות ציור: כל אחת היא קריאה למודל ראייה

SUMMARY_PROMPT = (
    "אלה רשימות שרון כתב לעצמו בזמן שיעור בנושא {topic} ({exam}). סדרי אותן "
    "לסיכום קצר וברור ללמידה לבחינה: הנקודות העיקריות, מושגים ונוסחאות שהוזכרו, "
    "ומה שנראה שלא היה ברור לו. בעברית פשוטה, בלי Markdown, עד 200 מילים. אל "
    "תוסיפי מידע שלא ברשימות.\n\nהרשימות:\n{notes}"
)

ASK_PROMPT = (
    "רון לומד לבחינת רישוי בנושא {exam} ושואל: {question}\n"
    "עני בעברית פשוטה, בלי Markdown, בעד 120 מילים, רק מתוך קטעי החומר שלמטה. "
    "אם התשובה לא נמצאת בהם, כתבי 'לא מצאתי את זה בחומר' ואל תנחשי. בסוף כתבי "
    "באיזו יחידה זה מופיע.\n\nקטעי החומר:\n{context}"
)

SKETCH_PROMPT = (
    "בתמונה ציור שרון צייר על לוח בזמן שיעור בנושא {exam}. הנושא: {topic}.\n"
    "{task}\n"
    "עברי על הציור ובדקי אם הוא נכון מבחינה כלכלית או חשבונאית: הצירים, כיוון "
    "העקומות, הנקודות והתזוזות, או המבנה אם זו טבלה. כתבי בעברית פשוטה, בלי "
    "Markdown, בשלושה חלקים קצרים: מה ציירת (משפט), מה נכון, ומה לתקן ולמה. אם "
    "הציור נכון, אמרי זאת. אם אי אפשר להבין מה צויר, בקשי לצייר שוב ברור יותר."
)


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)


# ================================================================ עזר

def _unit_of(live: dict) -> tuple[Optional[int], str]:
    """היחידה של השלב הנוכחי (באזור הלמידה) או של השיעור (בשיעור חי)."""
    from app import tutor_sessions as ts
    if live.get("blocks") is not None:
        session = ts.active_session()
        if session:
            plan = ts.steps(session)
            st = plan[min(session["step"], len(plan) - 1)]
            if st.get("unit"):
                unit = tutor._one("SELECT id, title FROM tutor_units WHERE id = ?", (st["unit"],))
                if unit:
                    return unit["id"], unit["title"]
    return None, live.get("topic") or ""


def _unit_title(unit_id) -> str:
    row = tutor._one("SELECT title FROM tutor_units WHERE id = ?", (unit_id,)) if unit_id else None
    return row["title"] if row else ""


# ================================================================ מחברת

def notes(live: dict) -> dict:
    unit_id, topic = _unit_of(live)
    rows = tutor._rows("SELECT id, text, at FROM tutor_notes WHERE unit_id IS ? AND exam IS ? "
                       "ORDER BY id", (unit_id, live.get("exam")))
    units = tutor._rows(
        "SELECT n.unit_id, COUNT(*) AS n FROM tutor_notes n WHERE n.exam IS ? "
        "GROUP BY n.unit_id ORDER BY MAX(n.id) DESC LIMIT 12", (live.get("exam"),))
    return {"unit": unit_id, "topic": topic,
            "notes": [{"id": r["id"], "text": r["text"], "at": r["at"][:16]} for r in rows],
            "units": [{"unit": u["unit_id"], "title": _unit_title(u["unit_id"]) or "כללי",
                       "n": u["n"]} for u in units]}


def add_note(live: dict, text: str) -> dict:
    text = re.sub(r"[ \t]+", " ", (text or "")).strip()[:MAX_NOTE]
    if not text:
        return {"error": "empty"}
    unit_id, _ = _unit_of(live)
    count = tutor._one("SELECT COUNT(*) AS n FROM tutor_notes WHERE unit_id IS ? AND exam IS ?",
                       (unit_id, live.get("exam")))["n"]
    if count >= MAX_NOTES:
        return {"error": "full"}
    tutor._exec("INSERT INTO tutor_notes (exam, unit_id, text, at) VALUES (?, ?, ?, ?)",
                (live.get("exam"), unit_id, text, tutor._now().isoformat()))
    return notes(live)


def delete_note(live: dict, note_id) -> dict:
    if isinstance(note_id, int) and not isinstance(note_id, bool):
        tutor._exec("DELETE FROM tutor_notes WHERE id = ?", (note_id,))
    return notes(live)


async def summarize_notes(live: dict) -> dict:
    from app import tutor_teach
    unit_id, topic = _unit_of(live)
    rows = tutor._rows("SELECT text FROM tutor_notes WHERE unit_id IS ? AND exam IS ? ORDER BY id",
                       (unit_id, live.get("exam")))
    if not rows:
        return {"error": "empty"}
    reply = await tutor._llm(SUMMARY_PROMPT.format(
        topic=topic or "השיעור", exam=tutor_teach._exam_name(live.get("exam")),
        notes="\n".join("- " + r["text"] for r in rows)), max_tokens=1200)
    if not reply:
        return {"error": "busy"}
    return {"summary": tutor.fix_terms(reply.strip(), live.get("exam") or "")}


# ================================================================ סימניות

def bookmarks() -> dict:
    out = []
    for b in tutor._rows("SELECT * FROM tutor_bookmarks ORDER BY id DESC LIMIT ?", (MAX_BOOKMARKS,)):
        if b["kind"] == "unit":
            title = _unit_title(b["ref_id"])
        else:
            q = tutor._one("SELECT stem FROM tutor_questions WHERE id = ?", (b["ref_id"],))
            title = (q["stem"][:140] + ("…" if len(q["stem"]) > 140 else "")) if q else ""
        if title:
            out.append({"id": b["id"], "kind": b["kind"], "ref": b["ref_id"], "title": title,
                        "note": b["note"] or "", "at": b["at"][:10]})
    return {"bookmarks": out}


def toggle_bookmark(kind: str, ref_id, note: str = "") -> dict:
    """מוסיף סימנייה, או מסיר אותה אם כבר קיימת. מחזיר את הרשימה ואם היא מסומנת עכשיו."""
    if kind not in ("unit", "question") or not isinstance(ref_id, int) or isinstance(ref_id, bool):
        return {"error": "choice"}
    table = "tutor_units" if kind == "unit" else "tutor_questions"
    if not tutor._one(f"SELECT 1 AS x FROM {table} WHERE id = ?", (ref_id,)):
        return {"error": "stale"}
    had = tutor._one("SELECT id FROM tutor_bookmarks WHERE kind = ? AND ref_id = ?", (kind, ref_id))
    if had:
        tutor._exec("DELETE FROM tutor_bookmarks WHERE id = ?", (had["id"],))
    else:
        tutor._exec("INSERT INTO tutor_bookmarks (kind, ref_id, note, at) VALUES (?, ?, ?, ?)",
                    (kind, ref_id, (note or "")[:200], tutor._now().isoformat()))
    return {**bookmarks(), "marked": not had}


def current_marks(live: dict) -> dict:
    """מה מסומן מתוך מה שעל המסך עכשיו: היחידה, והשאלה הפתוחה אם יש."""
    unit_id, _ = _unit_of(live)
    quiz = json.loads(live.get("quiz") or "{}")
    qid = quiz.get("qid")
    return {"unit": unit_id,
            "unitMarked": bool(unit_id and tutor._one(
                "SELECT 1 AS x FROM tutor_bookmarks WHERE kind = 'unit' AND ref_id = ?", (unit_id,))),
            "question": qid,
            "questionMarked": bool(qid and tutor._one(
                "SELECT 1 AS x FROM tutor_bookmarks WHERE kind = 'question' AND ref_id = ?", (qid,)))}


# ================================================================ התקדמות

def progress() -> dict:
    from app import tutor_exam
    out = []
    for e in tutor.exams(only_active=True):
        if not e["target"]:
            continue
        s = tutor.exam_stats(e["code"])
        learned = tutor._one(
            "SELECT COUNT(*) AS n FROM tutor_plan_done d JOIN tutor_units u ON u.id = d.unit_id "
            "WHERE u.exam = ?", (e["code"],))["n"]
        day, est = tutor._exam_day(e)
        # דיוק לפי שיעור: איפה חלש
        groups = tutor_exam.lesson_groups(e["code"])
        per: dict = {}
        for r in tutor._rows(
                "SELECT q.unit_id, a.grade FROM tutor_attempts a JOIN tutor_questions q "
                "ON q.id = a.question_id WHERE q.exam = ?", (e["code"],)):
            g = groups.get(r["unit_id"], "אחר")
            per.setdefault(g, [0, 0])
            per[g][0] += 1
            per[g][1] += r["grade"] >= 3
        lessons = sorted(({"name": k, "n": v[0], "ok": round(100 * v[1] / v[0])}
                          for k, v in per.items() if v[0] >= 3), key=lambda x: x["ok"])
        out.append({"code": e["code"], "name": e["name"], "units": s["units"], "learned": learned,
                    "questions": s["questions"], "seen": s["seen"], "due": s["due"],
                    "accuracy": s["accuracy"], "weak": s["weak"][:4],
                    "exam_day": day.isoformat() if day else None, "estimated": est,
                    "days_left": (day - tutor._today()).days if day else None,
                    "lessons": lessons[:8]})
    streak = _streak()
    from app import tutor_guided
    return {"exams": out, "streak": streak, "calibration": tutor_guided.calibration()}


def _streak() -> int:
    """כמה ימים רצופים (עד היום) היה לימוד: מפגש או תשובות."""
    days = {r["d"] for r in tutor._rows(
        "SELECT DISTINCT substr(at, 1, 10) AS d FROM tutor_attempts "
        "UNION SELECT DISTINCT substr(at, 1, 10) AS d FROM tutor_plan_done")}
    n, day = 0, tutor._today()
    while day.isoformat() in days:
        n += 1
        day -= timedelta(days=1)
    return n


# ================================================================ יומן טעויות

def mistakes(exam: str = "") -> dict:
    from app import tutor_exam, tutor_teach
    rows = tutor_teach._open_mistakes(exam)
    groups: dict = {}
    out = []
    for q in rows[:40]:
        if q["exam"] not in groups:
            groups[q["exam"]] = tutor_exam.lesson_groups(q["exam"])
        last = tutor._one("SELECT at FROM tutor_attempts WHERE question_id = ? ORDER BY id DESC "
                          "LIMIT 1", (q["id"],))
        out.append({"id": q["id"], "exam": tutor_teach._exam_name(q["exam"]),
                    "lesson": groups[q["exam"]].get(q["unit_id"], ""),
                    "stem": tutor.fix_terms(q["stem"], q["exam"]),
                    "explanation": tutor.fix_terms(q.get("explanation") or "", q["exam"])[:600],
                    "kind": q["kind"], "at": (last["at"][:10] if last else "")})
    return {"mistakes": out, "total": len(rows)}


def mistake_question(live: dict, qid) -> dict:
    """'תרגל שוב': השאלה מוצגת בדף כמו בתרגול, ונענית באותה דרך."""
    from app.tutor_live import _plain
    q = tutor._one("SELECT * FROM tutor_questions WHERE id = ? AND active = 1", (qid,)) \
        if isinstance(qid, int) and not isinstance(qid, bool) else None
    if q is None:
        return {"error": "stale"}
    quiz = json.loads(live.get("quiz") or "{}")
    quiz["qid"] = q["id"]
    quiz.setdefault("seen", [])
    tutor._exec("UPDATE tutor_live SET quiz = ? WHERE token = ?", (json.dumps(quiz), live["token"]))
    return {"q": {"id": q["id"], "stem": tutor.fix_terms(_plain(q["stem"]), q["exam"]),
                  "topic": tutor.fix_terms(q.get("topic") or "", q["exam"]),
                  "options": [tutor.fix_terms(_plain(o), q["exam"]) if isinstance(o, str) else o
                              for o in json.loads(q["options"])] if q["kind"] == "mcq" else None}}


# ================================================================ המפגשים הבאים

def upcoming() -> dict:
    from app import tutor_sessions as ts
    rows = tutor._rows("SELECT * FROM tutor_plan_sessions WHERE state IN ('planned', 'active') "
                       "ORDER BY day, slot, id LIMIT 14")
    ends = {}
    for r in tutor._rows("SELECT exam, MAX(day) AS last FROM tutor_plan_sessions "
                         "WHERE state = 'planned' AND kind != 'sim' GROUP BY exam"):
        ends[r["exam"]] = r["last"]
    exams = []
    for e in tutor.exams(only_active=True):
        if not e["target"]:
            continue
        day, est = tutor._exam_day(e)
        exams.append({"name": e["name"], "finish": ends.get(e["code"]),
                      "exam_day": day.isoformat() if day else None, "estimated": est,
                      "ok": bool(day and ends.get(e["code"]) and ends[e["code"]] < day.isoformat())})
    s = ts.settings()
    return {"sessions": [{"day": r["day"], "label": ts._day_label(r["day"]),
                          "time": f"{ts.slot_window(__import__('datetime').date.fromisoformat(r['day']), r['slot'])[0]:%H:%M}",
                          "title": r["title"], "minutes": r["minutes"], "active": r["state"] == "active"}
                         for r in rows],
            "exams": exams, "schedule": ts.settings_text(), "split": s["split"]}


# ================================================================ דף נוסחאות

def formulas(exam: str = "", query: str = "") -> dict:
    q = re.sub(r"\s+", " ", (query or "")).strip()[:80]
    where, args = [], []
    if exam:
        where.append("f.exam = ?")
        args.append(exam)
    if q:
        where.append("(f.name LIKE ? OR f.formula LIKE ? OR f.use LIKE ?)")
        args += [f"%{q}%"] * 3
    rows = tutor._rows(
        "SELECT f.*, u.title AS unit FROM tutor_formulas f LEFT JOIN tutor_units u ON u.id = f.unit_id "
        + ("WHERE " + " AND ".join(where) if where else "") + " ORDER BY f.exam, f.id LIMIT 120", args)
    from app import tutor_teach
    return {"formulas": [{"id": r["id"], "exam": tutor_teach._exam_name(r["exam"]), "name": r["name"],
                          "formula": r["formula"], "use": r["use"] or "", "example": r["example"] or "",
                          "unit": r["unit"] or ""} for r in rows],
            "total": tutor._one("SELECT COUNT(*) AS n FROM tutor_formulas")["n"]}


# ================================================================ חיפוש בחומר

async def ask(live: dict, question: str) -> dict:
    from app import tutor_teach
    question = re.sub(r"\s+", " ", (question or "")).strip()[:MAX_ASK]
    if len(question) < 2:
        return {"error": "empty"}
    hits = tutor.search_content(question, live.get("exam") or "", limit=5)
    if not hits:
        return {"answer": "לא מצאתי את זה בחומר.", "sources": []}
    context = "\n\n".join(f"[{h['title']}]\n{h['content'][:2500]}" for h in hits)
    reply = await tutor._llm(ASK_PROMPT.format(
        exam=tutor_teach._exam_name(live.get("exam")), question=question, context=context),
        max_tokens=800)
    if not reply:
        return {"error": "busy"}
    return {"answer": tutor.fix_terms(reply.strip(), live.get("exam") or ""),
            "sources": [h["title"] for h in hits[:3]]}


# ================================================================ לוח ציור

_draw_log: list = []


async def check_sketch(live: dict, data_url: str, said: str = "") -> dict:
    from app import tutor_teach, vision
    now = tutor._now()
    _draw_log[:] = [t for t in _draw_log if (now - t).total_seconds() < 3600]
    if len(_draw_log) >= DRAW_PER_HOUR:
        return {"error": "limit"}
    m = re.match(r"^data:image/png;base64,([A-Za-z0-9+/=]+)$", data_url or "")
    if not m or len(m.group(1)) > MAX_SKETCH * 4 // 3:
        return {"error": "choice"}
    try:
        raw = base64.b64decode(m.group(1), validate=True)
    except Exception:
        return {"error": "choice"}
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return {"error": "choice"}
    _, topic = _unit_of(live)
    said = re.sub(r"\s+", " ", said or "").strip()[:300]
    task = f"רון כתב ליד הציור: {said}" if said else "הציור בא כתשובה להסבר של המורה."
    _draw_log.append(now)
    reply = await vision.vertex_call([
        {"text": SKETCH_PROMPT.format(exam=tutor_teach._exam_name(live.get("exam")),
                                      topic=topic or live.get("topic") or "", task=task)},
        {"inline_data": {"mime_type": "image/png", "data": m.group(1)}},
    ], max_tokens=1500, timeout=90.0)
    if not reply:
        return {"error": "busy"}
    return {"feedback": tutor.fix_terms(reply.strip(), live.get("exam") or "")}


# ================================================================ נקודת הכניסה

async def op(live: dict, payload: dict) -> dict:
    name = str(payload.get("op") or "")
    exam = live.get("exam") or ""
    if name == "notes":
        return notes(live)
    if name == "note_add":
        return add_note(live, str(payload.get("text") or ""))
    if name == "note_del":
        return delete_note(live, payload.get("id"))
    if name == "notes_sum":
        return await summarize_notes(live)
    if name == "marks":
        return {**bookmarks(), **current_marks(live)}
    if name == "mark":
        return {**toggle_bookmark(str(payload.get("kind") or ""), payload.get("id"),
                                  str(payload.get("note") or "")), **current_marks(live)}
    if name == "progress":
        return progress()
    if name == "mistakes":
        return mistakes(exam if payload.get("mine") else "")
    if name == "mistake_q":
        return mistake_question(live, payload.get("id"))
    if name == "upcoming":
        return upcoming()
    if name == "formulas":
        return formulas(exam if payload.get("mine") else "", str(payload.get("q") or ""))
    if name == "ask":
        return await ask(live, str(payload.get("q") or ""))
    if name == "answer":                              # תשובה ל'תרגל שוב', גם בשיעור חי בודד
        from app import tutor_live
        return await tutor_live.day_answer(live, payload.get("id"), payload.get("choice"),
                                           str(payload.get("text") or ""), payload.get("conf"))
    if name in ("guided", "guided_check", "teachback"):
        from app import tutor_guided
        if name == "guided":
            return await tutor_guided.guided(payload.get("id"))
        if name == "guided_check":
            return await tutor_guided.guided_check(payload.get("id"), payload.get("twin"),
                                                   str(payload.get("value") or ""))
        return await tutor_guided.teach_back(live, str(payload.get("text") or ""))
    if name == "sketch":
        return await check_sketch(live, str(payload.get("png") or ""), str(payload.get("said") or ""))
    return {"error": "choice"}
