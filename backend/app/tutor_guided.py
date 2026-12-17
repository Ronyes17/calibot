"""
שלושה כלי למידה באזור הלמידה:

- פתרון מודרך: לשאלת חישוב, דוגמה פתורה צעד אחר צעד, ואחריה שתי שאלות תאומות
  שבהן הצעדים נעלמים בהדרגה (קודם חסר רק האחרון, אחר כך כמעט כולם).
- "עכשיו תסביר אתה": רון מסביר את הנושא במילים שלו וניקול בודקת מול החומר.
- דירוג ביטחון: נרשם עם כל תשובה, ומשפיע על מועד החזרה ועל המשוב.
"""
import json
import logging
import re
from typing import Optional

from app import db, tutor

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_guided (
    question_id INTEGER PRIMARY KEY, body TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tutor_teachbacks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, exam TEXT, topic TEXT NOT NULL,
    score INTEGER NOT NULL, at TEXT NOT NULL
);
"""

CONFIDENCE = ("sure", "unsure", "guess")
TOLERANCE = 0.011               # סטייה מותרת בתשובה מספרית (עיגול)


def init_tables() -> None:
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)
    tutor.add_columns("tutor_attempts", {"confidence": "TEXT"})


# ================================================================ דירוג ביטחון

def apply_confidence(right: bool, grade: int, conf: Optional[str]) -> tuple[int, str]:
    """
    הציון לחזרה המרווחת וההערה למשוב. תשובה נכונה שלא היית בטוח בה נחשבת
    "חלקית" ותחזור מוקדם; טעות שהיית בטוח בה מסומנת במיוחד.
    """
    if conf not in CONFIDENCE:
        return grade, ""
    if right and conf == "guess":
        return min(grade, 3), "ענית נכון, אבל ניחשת. השאלה תחזור בקרוב כדי לוודא שזה ידע ולא מזל."
    if right and conf == "unsure":
        return min(grade, 3), "נכון, ולא היית בטוח. השאלה תחזור בקרוב כדי לחזק את זה."
    if not right and conf == "sure":
        return grade, ("היית בטוח בתשובה, והיא שגויה. אלה הטעויות שהכי כדאי לתקן: קרא את ההסבר "
                       "בתשומת לב, ונסה להבין מה גרם לך להיות בטוח.")
    return grade, ""


def save_confidence(question_id: int, conf: Optional[str]) -> None:
    if conf in CONFIDENCE:
        tutor._exec("UPDATE tutor_attempts SET confidence = ? WHERE id = "
                    "(SELECT MAX(id) FROM tutor_attempts WHERE question_id = ?)", (conf, question_id))


def calibration() -> dict:
    """כמה מהתשובות ה'בטוחות' נכונות וכמה מהניחושים: הכיול של התחושה מול המציאות."""
    out = {}
    for conf in CONFIDENCE:
        s = tutor._one("SELECT COUNT(*) AS n, SUM(grade >= 3) AS ok FROM tutor_attempts "
                       "WHERE confidence = ?", (conf,))
        out[conf] = {"n": s["n"] or 0, "ok": s["ok"] or 0}
    return out


# ================================================================ עכשיו תסביר אתה

TEACHBACK_PROMPT = (
    "את ניקול, מורה פרטית לבחינת רישוי בנושא {exam}. רון סיים ללמוד את «{topic}» ועכשיו הוא "
    "מסביר את הנושא במילים שלו, כאילו הוא מלמד תלמיד. בדקי את ההסבר שלו רק מול חומר הקורס "
    "שלמטה. החזירי JSON בלבד:\n"
    '{{"score": <0 עד 100: כמה מהרעיונות המרכזיים הוא הסביר נכון>, '
    '"right": ["<מה הוא הסביר נכון: עד 3 נקודות קצרות>"], '
    '"missing": ["<רעיון מרכזי שחסר בהסבר: עד 3>"], '
    '"wrong": ["<מה שגוי או לא מדויק, ומה הנכון: עד 3>"], '
    '"tip": "<משפט אחד: על מה לחזור>"}}\n'
    "היי הוגנת ומדויקת: אל תחמיאי על מה שלא נאמר, ואל תסמני כשגוי ניסוח לא מקצועי שהרעיון "
    "שבו נכון. אם ההסבר ריק או לא קשור לנושא, score הוא 0.\n\n"
    "חומר הקורס:\n{content}\n\nההסבר של רון:\n{said}"
)


async def teach_back(live: dict, said: str) -> dict:
    from app import tutor_teach
    said = re.sub(r"\s+", " ", said or "").strip()[:3000]
    if len(said) < 15:
        return {"error": "choice"}
    raw = await tutor._llm(TEACHBACK_PROMPT.format(
        exam=tutor_teach._exam_name(live.get("exam")), topic=live["topic"],
        content=(live.get("context") or "")[:24000], said=said), max_tokens=1500)
    data = tutor._parse_json(raw)
    if not isinstance(data, dict):
        return {"error": "busy"}
    try:
        score = max(0, min(100, int(data.get("score"))))
    except (TypeError, ValueError):
        return {"error": "busy"}

    def items(key):
        return [tutor.fix_terms(str(x).strip()[:220], live.get("exam") or "")
                for x in (data.get(key) or []) if str(x).strip()][:3]
    tutor._exec("INSERT INTO tutor_teachbacks (exam, topic, score, at) VALUES (?, ?, ?, ?)",
                (live.get("exam"), live["topic"][:200], score, tutor._now().isoformat()))
    return {"score": score, "right": items("right"), "missing": items("missing"),
            "wrong": items("wrong"), "tip": str(data.get("tip") or "").strip()[:240]}


# ================================================================ פתרון מודרך

GUIDED_PROMPT = (
    "את ניקול, מורה פרטית לבחינת רישוי בנושא {exam}. לפניך שאלת חישוב והפתרון שלה. הכיני "
    "לרון תרגול מודרך בשיטת הדוגמה הפתורה:\n"
    "1. steps: הפתרון של השאלה עצמה ב-3 עד 6 צעדים. בכל צעד: מה עושים ולמה, והחישוב עצמו.\n"
    "2. twins: שתי שאלות חדשות מאותו סוג בדיוק, באותה דרך פתרון ובאותו מספר צעדים, עם "
    "מספרים אחרים ועגולים. לכל אחת: נוסח מלא, הצעדים, והתשובה הסופית כמספר.\n"
    "כל שאלה תאומה חייבת לבקש בסופה מספר אחד בלבד (לא שתי תוצאות ולא 'בהתאמה'): אם השאלה "
    "המקורית מבקשת כמה תוצאות, נסחי את התאומה כך שתשאל רק על האחרונה שבהן. הצעד האחרון "
    "בתאומה הוא החישוב של המספר הזה.\n"
    "expr הוא ביטוי חשבוני אחד שמחשב את התשובה הסופית מהנתונים (מספרים, + - * / ** וסוגריים "
    "בלבד, בלי אחוזים ובלי מילים), כדי שאפשר יהיה לבדוק אותה.\n"
    "החזירי JSON בלבד:\n"
    '{{"steps": [{{"title": "...", "work": "..."}}], "twins": [{{"question": "...", '
    '"steps": [{{"title": "...", "work": "..."}}], "expr": "1000 * 1.05 ** 2", '
    '"answer": 1102.5, "unit": "שקלים"}}]}}\n'
    "אם זו לא שאלת חישוב, החזירי {{\"steps\": []}}.\n\n"
    "השאלה:\n{stem}\n{options}\nהתשובה הנכונה: {answer}\nההסבר: {explanation}"
)


def is_numeric(q: dict) -> bool:
    """שאלת חישוב: יש מספרים גם בשאלה וגם בפתרון."""
    solution = (q.get("explanation") or "") + " " + (q.get("answer") or "")
    return len(re.findall(r"\d", q.get("stem") or "")) >= 2 and len(re.findall(r"\d", solution)) >= 2


def _steps(raw) -> list:
    out = []
    for s in raw or []:
        if isinstance(s, dict) and str(s.get("work") or "").strip():
            out.append({"title": str(s.get("title") or "").strip()[:120],
                        "work": str(s["work"]).strip()[:500]})
    return out[:7]


def _clean(data, exam: str) -> Optional[dict]:
    if not isinstance(data, dict):
        return None
    steps = _steps(data.get("steps"))
    if len(steps) < 2:
        return None
    twins = []
    for t in data.get("twins") or []:
        if not isinstance(t, dict):
            continue
        tsteps = _steps(t.get("steps"))
        try:
            answer = float(t.get("answer"))
            checked = float(tutor.safe_eval(str(t.get("expr") or "")))
        except Exception:
            continue                                  # בלי ביטוי שאפשר לחשב אין תאומה
        if len(tsteps) < 2 or not str(t.get("question") or "").strip():
            continue
        if abs(checked - answer) > max(abs(checked) * TOLERANCE, 0.011):
            continue                                  # התשובה שנכתבה לא תואמת לחישוב: לא מציגים
        twins.append({"question": str(t["question"]).strip()[:900], "steps": tsteps,
                      "answer": checked, "unit": str(t.get("unit") or "").strip()[:20]})

    def fix(obj):
        if isinstance(obj, str):
            return tutor.fix_terms(obj, exam)
        if isinstance(obj, list):
            return [fix(x) for x in obj]
        if isinstance(obj, dict):
            return {k: fix(v) for k, v in obj.items()}
        return obj
    return fix({"steps": steps, "twins": twins[:2]})


async def build(question_id) -> Optional[dict]:
    q = tutor._one("SELECT * FROM tutor_questions WHERE id = ?", (question_id,))
    if q is None or not is_numeric(q):
        return None
    row = tutor._one("SELECT body FROM tutor_guided WHERE question_id = ?", (q["id"],))
    if row:
        return json.loads(row["body"])
    from app import tutor_teach
    options, answer = "", q.get("answer") or ""
    if q["kind"] == "mcq":
        opts = json.loads(q["options"])
        options = "\n".join(f"{i + 1}. {o}" for i, o in enumerate(opts))
        answer = opts[q["correct"]] if 0 <= (q["correct"] or 0) < len(opts) else ""
    raw = await tutor._llm(GUIDED_PROMPT.format(
        exam=tutor_teach._exam_name(q["exam"]), stem=q["stem"], options=options, answer=answer,
        explanation=q.get("explanation") or ""), max_tokens=3500)
    body = _clean(tutor._parse_json(raw), q["exam"])
    if body is None:
        return None
    tutor._exec("INSERT OR REPLACE INTO tutor_guided (question_id, body, created_at) VALUES (?, ?, ?)",
                (q["id"], json.dumps(body, ensure_ascii=False), tutor._now().isoformat()))
    return body


def _numbers(text: str) -> list:
    out = []
    for m in re.findall(r"(?:(?<![^\s(=])-)?\d[\d,]*\.?\d*", text or ""):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


async def guided(question_id) -> dict:
    """לדף: הדוגמה הפתורה, ושתי התאומות בלי התשובות. בראשונה חסר הצעד האחרון, בשנייה רק הראשון נשאר."""
    body = await build(question_id)
    if body is None:
        return {"error": "busy"}
    twins = []
    for k, t in enumerate(body["twins"]):
        shown = t["steps"][:-1] if k == 0 else t["steps"][:1]
        twins.append({"question": t["question"], "steps": shown, "hidden": len(t["steps"]) - len(shown),
                      "unit": t["unit"]})
    return {"steps": body["steps"], "twins": twins}


async def guided_check(question_id, index, value: str) -> dict:
    body = await build(question_id)
    try:
        twin = body["twins"][int(index)]
    except (TypeError, ValueError, IndexError, KeyError):
        return {"error": "stale"}
    got = _numbers(value)
    if not got:
        return {"error": "choice"}
    want = twin["answer"]

    def close(x):
        return abs(x - want) <= max(abs(want) * TOLERANCE, 0.011) or \
            abs(x - want * 100) <= max(abs(want * 100) * TOLERANCE, 0.011)  # 0.05 או 5 (אחוזים)
    right = close(got[-1]) if len(got) < 4 else any(close(x) for x in got)   # "2 ו-5": הקובע הוא האחרון
    shown = len(twin["steps"]) - 1 if int(index) == 0 else 1
    return {"right": right, "answer": f"{want:,.2f}".rstrip("0").rstrip("."), "unit": twin["unit"],
            "rest": twin["steps"][shown:]}
