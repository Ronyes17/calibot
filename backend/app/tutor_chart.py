"""
תרשימים: עקומות ביקוש והיצע, עקומת תמורה, עלויות, קו שוק ההון וכדומה.

"תרשים של ביקוש והיצע": המודל מתאר את התרשים כנתונים (צירים, עקומות
כרשימת נקודות, נקודות מסומנות), והציור עצמו נעשה כאן בקוד — כך הקווים
מדויקים ולא "מצוירים" בידי המודל. התמונה נשלחת עם מקרא והסבר קצר.

הציור ב-PyMuPDF, שכבר מותקן לקריאת החוברות, בלי תלות חדשה. על התרשים
עצמו יש סימונים קצרים (P, Q, D, S); השמות המלאים בעברית מופיעים בכיתוב.
"""

import logging
import math
import re
from pathlib import Path
from typing import Optional

from app import tutor

logger = logging.getLogger(__name__)

W, H = 760, 560                         # גודל הדף בנקודות
LEFT, RIGHT, TOP, BOTTOM = 70, 60, 36, 62
COLORS = [(0.11, 0.37, 0.80), (0.84, 0.24, 0.20), (0.13, 0.55, 0.30),
          (0.60, 0.33, 0.73), (0.90, 0.53, 0.10), (0.25, 0.25, 0.25)]
GREY = (0.45, 0.45, 0.45)
MAX_CURVES, MAX_POINTS, MAX_MARKS = 6, 60, 6
HEBREW = re.compile(r"[\u0590-\u05FF]")
FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansHebrew-Regular.ttf",
    "C:/Windows/Fonts/arial.ttf",
]

PROMPT = (
    "רון לומד לבחינת הרישוי בנושא {exam} וביקש תרשים: {topic}.\n"
    "תארי את התרשים כ-JSON בלבד, בלי טקסט נוסף, במבנה:\n"
    '{{"title": "כותרת קצרה בעברית", '
    '"x": {{"label": "Q", "name": "כמות"}}, "y": {{"label": "P", "name": "מחיר"}}, '
    '"numbers": false, '
    '"curves": [{{"label": "D", "name": "ביקוש", "points": [[0, 10], [10, 0]], '
    '"dashed": false}}], '
    '"marks": [{{"x": 5, "y": 5, "label": "E", "name": "שיווי משקל"}}], '
    '"note": "שתיים-שלוש שורות בעברית: מה רואים בתרשים ומה חשוב לזכור"}}\n'
    "כללים: label הוא סימון קצר באותיות לטיניות או ספרות (עד 4 תווים), כמקובל "
    "בספרי הלימוד; name הוא השם בעברית. קו ישר — שתי נקודות; קו עקום — 10 עד 15 "
    "נקודות לפי סדר ציר ה-x, מחושבות מנוסחה ולא מנוחשות. נקודה מסומנת חייבת לשבת "
    "בדיוק על העקומות שהיא שייכת להן. numbers=true רק כשהמספרים על הצירים הם "
    "חלק מהעניין (דוגמה מספרית); בתרשים עקרוני false. עקומה שזזה: ציירי את "
    "המצב הקודם עם dashed=true ואת החדש רגיל (למשל D1 ו-D2). עד {curves} עקומות. "
    "היצמדי לחומר הקורס כשהוא נתון; אל תמציאי נתונים שסותרים אותו.\n\n"
    "חומר הקורס:\n{context}"
)


# ================================================================ בדיקת המפרט

def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and abs(f) < 1e12 else None


def _label(v, limit: int = 8) -> str:
    return str(v or "").strip()[:limit]


def _named(item: dict) -> dict:
    """סימון + שם. סימון ארוך מדי הוא בעצם שם: עובר למקרא ומקבל אות."""
    full = str(item.get("label") or "").strip()
    name = _label(item.get("name"), 60)
    if len(full) > 8:
        return {"label": "", "name": name or full[:60]}
    return {"label": full, "name": name}


def clean(spec) -> Optional[dict]:
    """מנקה את מה שהמודל החזיר. None = אי אפשר לצייר מזה."""
    if not isinstance(spec, dict):
        return None
    curves = []
    for c in (spec.get("curves") or [])[:MAX_CURVES]:
        if not isinstance(c, dict):
            continue
        pts = []
        for p in (c.get("points") or [])[:MAX_POINTS]:
            if isinstance(p, (list, tuple)) and len(p) == 2:
                x, y = _num(p[0]), _num(p[1])
                if x is not None and y is not None:
                    pts.append((x, y))
        if len(pts) >= 2:
            curves.append({**_named(c), "points": pts, "dashed": bool(c.get("dashed"))})
    if not curves:
        return None
    marks = []
    for m in (spec.get("marks") or [])[:MAX_MARKS]:
        if isinstance(m, dict):
            x, y = _num(m.get("x")), _num(m.get("y"))
            if x is not None and y is not None:
                marks.append({"x": x, "y": y, **_named(m)})

    def axis(a, default):
        named = _named(a if isinstance(a, dict) else {"label": a})
        return {"label": named["label"] or default, "name": named["name"]}

    return {"title": _label(spec.get("title"), 80), "x": axis(spec.get("x"), "x"),
            "y": axis(spec.get("y"), "y"), "numbers": bool(spec.get("numbers")),
            "curves": curves, "marks": marks, "note": _label(spec.get("note"), 500)}


# ================================================================ ציור

def _font_path() -> Optional[str]:
    return next((p for p in FONT_PATHS if Path(p).exists()), None)


def visual(text: str) -> str:
    """עברית בסדר תצוגה (הציור כותב משמאל לימין); מספרים ולטינית נשארים כסדרם."""
    if not HEBREW.search(text):
        return text
    flipped = text[::-1].translate(str.maketrans("()[]", ")(]["))
    return re.sub(r"[A-Za-z0-9][A-Za-z0-9.,%+\-=/*^]*",
                  lambda m: m.group(0)[::-1], flipped)


def _ticks(lo: float, hi: float) -> list[float]:
    span = hi - lo
    if span <= 0:
        return []
    step = 10 ** math.floor(math.log10(span / 5))
    for mult in (1, 2, 5, 10):
        if span / (step * mult) <= 6:
            step *= mult
            break
    first = math.ceil(lo / step - 1e-9) * step
    return [round(first + i * step, 10) for i in range(int((hi - first) / step + 1e-9) + 1)]


def smooth(pts: list, per_segment: int = 8) -> list:
    """עקומה חלקה דרך הנקודות (Catmull-Rom). קו של שתי נקודות נשאר ישר."""
    if len(pts) < 3:
        return pts
    out = []
    for i in range(len(pts) - 1):
        p0, p1, p2 = pts[max(i - 1, 0)], pts[i], pts[i + 1]
        p3 = pts[min(i + 2, len(pts) - 1)]
        for k in range(per_segment):
            t = k / per_segment
            out.append(tuple(
                0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t
                       + (3 * b - a - 3 * c + d) * t ** 3)
                for a, b, c, d in zip(p0, p1, p2, p3)))
    return out + [pts[-1]]


def _fmt(v: float) -> str:
    return f"{v:,.0f}" if abs(v - round(v)) < 1e-9 else f"{v:,.2f}".rstrip("0").rstrip(".")


def render(spec: dict) -> tuple[bytes, list[str]]:
    """
    מצייר את התרשים. מחזיר (PNG, שורות מקרא לכיתוב).
    סימון בעברית מצויר רק כשיש בשרת גופן עברי; אחרת הוא מוחלף באות, והשם
    המלא מופיע במקרא.
    """
    import fitz
    font_file = _font_path()
    font = fitz.Font(fontfile=font_file) if font_file else fitz.Font("helv")
    used = {i["label"] for i in (spec["x"], spec["y"], *spec["curves"], *spec["marks"])}
    legend, letters = [], (ch for ch in "ABCDEFGHJKLMNRTUVW" if ch not in used)

    def tag(item: dict, kind: str = "") -> str:
        label = item["label"]
        if not label or (HEBREW.search(label) and not font_file):
            if not item["name"] and label:
                item["name"] = label
            label = next(letters)
        if item["name"]:
            legend.append(f"{kind}{label} — {item['name']}")
        return label

    x_label, y_label = tag(spec["x"], "ציר אופקי: "), tag(spec["y"], "ציר אנכי: ")

    xs = [p[0] for c in spec["curves"] for p in c["points"]] + [m["x"] for m in spec["marks"]]
    ys = [p[1] for c in spec["curves"] for p in c["points"]] + [m["y"] for m in spec["marks"]]
    x0, x1 = min(0.0, min(xs)), max(xs)
    y0, y1 = min(0.0, min(ys)), max(ys)
    x1 += (x1 - x0) * 0.08 or 1.0
    y1 += (y1 - y0) * 0.08 or 1.0

    def px(x: float, y: float):
        return fitz.Point(LEFT + (x - x0) / (x1 - x0) * (W - LEFT - RIGHT),
                          H - BOTTOM - (y - y0) / (y1 - y0) * (H - TOP - BOTTOM))

    doc = fitz.open()
    page = doc.new_page(width=W, height=H)
    page.draw_rect(page.rect, color=None, fill=(1, 1, 1))

    def text(point, s: str, size: float = 13, color=(0, 0, 0), align: str = "left"):
        s = visual(s)
        width = font.text_length(s, fontsize=size)
        x = point.x - (width if align == "right" else width / 2 if align == "center" else 0)
        x = min(max(x, 4), W - width - 4)
        kwargs = {"fontfile": font_file, "fontname": "F0"} if font_file else {"fontname": "helv"}
        page.insert_text(fitz.Point(x, point.y), s, fontsize=size, color=color, **kwargs)

    # צירים
    origin, x_end, y_end = px(0 if x0 <= 0 else x0, 0 if y0 <= 0 else y0), None, None
    x_end = fitz.Point(W - RIGHT + 24, origin.y)
    y_end = fitz.Point(origin.x, TOP - 14)
    for end, wing in ((x_end, (-8, 4)), (y_end, (4, 8))):
        page.draw_line(origin, end, color=(0, 0, 0), width=1.4)
        page.draw_line(end, fitz.Point(end.x + wing[0], end.y + wing[1]), width=1.4)
        page.draw_line(end, fitz.Point(end.x + (wing[0] if end is x_end else -wing[0]),
                                       end.y + (-wing[1] if end is x_end else wing[1])),
                       width=1.4)
    text(fitz.Point(x_end.x + 6, x_end.y + 20), x_label, 15, align="right")
    text(fitz.Point(y_end.x - 10, y_end.y + 6), y_label, 15, align="right")
    if x0 < 0:
        page.draw_line(px(x0, 0), origin, width=1.4)
    if y0 < 0:
        page.draw_line(px(0, y0), origin, width=1.4)

    def clear(v: float, taken_values: list, span: float) -> bool:
        return all(abs(v - t) > span * 0.05 for t in taken_values)

    if spec["numbers"]:
        for v in _ticks(x0, x1):
            p = px(v, 0 if y0 <= 0 else y0)
            if p.x < x_end.x - 20 and clear(v, [m["x"] for m in spec["marks"]], x1 - x0):
                page.draw_line(p, fitz.Point(p.x, p.y + 5), width=1)
                text(fitz.Point(p.x, p.y + 20), _fmt(v), 11, GREY, "center")
        for v in _ticks(y0, y1):
            p = px(0 if x0 <= 0 else x0, v)
            if p.y > y_end.y + 20 and abs(v) > 1e-12 \
                    and clear(v, [m["y"] for m in spec["marks"]], y1 - y0):
                page.draw_line(p, fitz.Point(p.x - 5, p.y), width=1)
                text(fitz.Point(p.x - 9, p.y + 4), _fmt(v), 11, GREY, "right")

    # נקודות מסומנות: קווי עזר לצירים
    for m in spec["marks"]:
        p = px(m["x"], m["y"])
        for foot in (fitz.Point(p.x, origin.y), fitz.Point(origin.x, p.y)):
            if abs(foot.x - p.x) + abs(foot.y - p.y) > 3:
                page.draw_line(p, foot, color=GREY, width=0.8, dashes="[4 4] 0")
        if spec["numbers"]:
            text(fitz.Point(p.x, origin.y + 20), _fmt(m["x"]), 11, (0, 0, 0), "center")
            text(fitz.Point(origin.x - 9, p.y + 4), _fmt(m["y"]), 11, (0, 0, 0), "right")

    # עקומות, והסימון בקצה של כל אחת
    taken = []
    for i, c in enumerate(spec["curves"]):
        color = COLORS[i % len(COLORS)]
        pts = [px(*p) for p in smooth(c["points"])]
        shape = page.new_shape()
        shape.draw_polyline(pts)
        shape.finish(color=color, width=2.4, closePath=False, fill=None,
                     dashes="[7 5] 0" if c["dashed"] else None, lineJoin=1, lineCap=1)
        shape.commit()
        end = max(pts, key=lambda p: p.x)
        spot = fitz.Point(end.x + 7, min(end.y + 4, origin.y - 8))
        while any(abs(spot.y - t.y) < 15 and abs(spot.x - t.x) < 40 for t in taken):
            spot = fitz.Point(spot.x, spot.y - 15)
        taken.append(spot)
        text(spot, tag(c), 14, color)

    for m in spec["marks"]:
        p = px(m["x"], m["y"])
        page.draw_circle(p, 4, color=(0, 0, 0), fill=(0, 0, 0))
        text(fitz.Point(p.x + 8, p.y - 8), tag(m), 14)

    png = page.get_pixmap(dpi=150).tobytes("png")
    doc.close()
    return png, legend


# ================================================================ שליחה ופקודות

async def _send_photo(chat_id: int, png: bytes, caption: str) -> bool:
    import httpx
    from app.services import telegram as tg
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{tg.TELEGRAM_API_BASE}/sendPhoto",
                data={"chat_id": str(chat_id), "caption": caption[:1024]},
                files={"photo": ("chart.png", png, "image/png")})
        return bool(resp.json().get("ok"))
    except Exception as exc:
        logger.warning("שליחת תרשים נכשלה: %s", exc)
        return False


async def send_chart(chat_id: int, topic: str, exam: Optional[dict] = None) -> str:
    """מכין ושולח תרשים. מחזיר "" כשנשלח, אחרת הסבר."""
    from app import tutor_teach
    code = exam["code"] if exam else ""
    hits = tutor.search_content(topic, code, limit=3)
    context = "\n\n---\n".join(f"[{h['title']}]\n{h['content'][:2500]}" for h in hits)
    code = hits[0]["exam"] if hits else code
    raw = await tutor._llm(PROMPT.format(
        exam=tutor_teach._exam_name(code or None), topic=topic, curves=MAX_CURVES,
        context=context or "(הנושא לא נמצא בחומר שנקלט; ציירי לפי הידע המקובל בתחום)"),
        max_tokens=2500)
    if not raw:
        return "המודל עמוס כרגע. נסה שוב בעוד דקה."
    spec = clean(tutor._parse_json(raw))
    if spec is None:
        return "לא הצלחתי להכין תרשים לנושא הזה. נסה לנסח אחרת, למשל 'תרשים של ביקוש והיצע'."
    try:
        png, legend = render(spec)
    except Exception as exc:
        logger.exception("ציור תרשים נכשל")
        return f"ציור התרשים נכשל: {exc}"
    lines = ["📈 " + (spec["title"] or topic), *legend]
    if spec["note"]:
        lines += ["", spec["note"]]
    if not hits:
        lines += ["", "(הנושא לא נמצא בחומר הקורס שנקלט — תרשים כללי, כדאי להשוות לשיעור.)"]
    caption = "\n".join(lines)
    if not await _send_photo(chat_id, png, caption):
        return "התרשים הוכן אבל השליחה לטלגרם נכשלה. נסה שוב."
    from app import db
    db.add_message(chat_id, "assistant", "[תרשים] " + caption[:800])
    return ""


CHART_RE = r"^(תרשים|גרף|תציירי( לי)?|ציירי( לי)?|תראי לי (תרשים|גרף))\s*(של|על|את)?\s*"


async def quick(chat_id: int, t: str) -> Optional[str]:
    if not re.search(CHART_RE, t):
        return None
    from app import tutor_teach
    topic, exam = tutor_teach._topic_of(t, CHART_RE)
    if not topic:
        return "תרשים של מה? למשל: 'תרשים של ביקוש והיצע' או 'גרף של עקומת התמורה'."
    return await send_chart(chat_id, topic, exam)


async def study_chart(topic: str, exam: str = "") -> str:
    from app import tutor_teach
    e = tutor.resolve_exam(exam) if exam else None
    return tutor_teach._quiet(await send_chart(tutor._owner, topic, e), "התרשים נשלח.")


READ_EXECUTORS = {"study_chart": study_chart}
READ = set(READ_EXECUTORS)

TOOLS = [
    tutor._fn("study_chart", (
        "מצייר ושולח תרשים של עקומות בנושא מהבחינות: ביקוש והיצע, עקומת תמורה, "
        "עלויות, קו שוק ההון וכדומה. 'תציירי לי את X', 'איך נראה הגרף של X'."), {
        "topic": {"type": "string", "description": "מה לצייר"}, "exam": tutor._EXAM},
        ["topic"]),
]


def register() -> None:
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)
