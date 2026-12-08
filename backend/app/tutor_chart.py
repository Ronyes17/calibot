"""
תרשימים: עקומות ביקוש והיצע, עקומת תמורה, עלויות, קו שוק ההון וכדומה.

"תרשים של ביקוש והיצע": המודל מתאר את התרשים כנתונים (צירים, עקומות
כרשימת נקודות, נקודות מסומנות), והציור עצמו נעשה כאן בקוד — כך הקווים
מדויקים ולא "מצוירים" בידי המודל. התמונה נשלחת עם מקרא והסבר קצר.

הציור ב-PyMuPDF, שכבר מותקן לקריאת החוברות, בלי תלות חדשה. על התרשים
עצמו יש סימונים קצרים (P, Q, D, S); השמות המלאים בעברית מופיעים בכיתוב.

טבלאות — "טבלה של מאזן לדוגמה": מאזן, דוח רווח והפסד, פקודת יומן, לוח
סילוקין. אותו רעיון: המודל מחזיר כותרות ושורות, והקוד מצייר טבלה מימין
לשמאל. הגופן העברי (DejaVu Sans) מגיע עם הקוד בתיקיית assets.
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
    str(Path(__file__).parent / "assets" / "DejaVuSans.ttf"),     # מגיע עם הקוד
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


MAX_IMAGE_PX = 2600                     # טלגרם דוחה תמונות ענקיות; טבלה רחבה מקבלת רזולוציה נמוכה יותר


def _png(page) -> bytes:
    side = max(page.rect.width, page.rect.height)
    dpi = int(min(150, max(60, MAX_IMAGE_PX * 72 / side)))
    return page.get_pixmap(dpi=dpi).tobytes("png")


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
    # רצף לטיני/מספרי חוזר לסדרו; סימן בקצה שלו (המקף ב"ל-6") שייך לעברית שסביבו
    return re.sub(r"%?[A-Za-z0-9](?:[A-Za-z0-9.,%+\-=/*^]*[A-Za-z0-9%])?",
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
    # תרשים שנבנה בשלבים: הצירים נקבעים לפי התרשים המלא, כדי שלא יקפצו משלב לשלב
    extent = spec.get("extent") or {}
    xs, ys = xs + list(extent.get("xs") or []), ys + list(extent.get("ys") or [])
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

    png = _png(page)
    doc.close()
    return png, legend


# ================================================================ טבלאות

MAX_COLS, MAX_ROWS, CELL_CHARS = 7, 32, 46
TOTAL = re.compile(r"^\s*(סה\"כ|סה״כ|סך הכל|סך הכול|סיכום|יתרה|רווח נקי|total)", re.I)
NUMERIC = re.compile(r"^[\s()₪$%\-–+.,\d]+$")

TABLE_PROMPT = (
    "רון לומד לבחינת הרישוי בנושא {exam} וביקש טבלה: {topic}.\n"
    "החזירי JSON בלבד, בלי טקסט נוסף, במבנה:\n"
    '{{"title": "כותרת קצרה", "columns": ["סעיף", "חובה", "זכות"], '
    '"rows": [["מזומן", "1,000", ""], ["סה\"כ", "1,000", "1,000"]], '
    '"note": "שתיים-שלוש שורות: מה רואים בטבלה ומה חשוב לזכור"}}\n'
    "כללים: עד {cols} עמודות ועד {rows} שורות. העמודה הראשונה היא שם הסעיף. "
    "מספרים כמחרוזות עם פסיקים; מספר שלילי בסוגריים. שורת סיכום מתחילה במילה "
    'סה"כ. שורה שהיא כותרת של קבוצה (למשל "נכסים שוטפים"): שם בעמודה הראשונה '
    "ושאר התאים ריקים. הסכומים חייבים להתאזן ולהסתכם נכון — חשבי לפני שאת "
    "כותבת. היצמדי לחומר הקורס כשהוא נתון.\n\nחומר הקורס:\n{context}"
)


def clean_table(spec) -> Optional[dict]:
    if not isinstance(spec, dict):
        return None
    cols = [_label(c, CELL_CHARS) for c in (spec.get("columns") or [])][:MAX_COLS]
    rows = []
    for r in (spec.get("rows") or [])[:MAX_ROWS]:
        if isinstance(r, (list, tuple)) and any(str(c or "").strip() for c in r):
            cells = [_label(c, CELL_CHARS) for c in r][:len(cols) or MAX_COLS]
            rows.append(cells)
    if not rows:
        return None
    width = max(len(cols), max(len(r) for r in rows))
    if width < 2:
        return None
    cols = cols + [""] * (width - len(cols)) if cols else []
    rows = [r + [""] * (width - len(r)) for r in rows]
    return {"title": _label(spec.get("title"), 80), "columns": cols, "rows": rows,
            "note": _label(spec.get("note"), 500)}


def render_table(spec: dict) -> bytes:
    """טבלה מימין לשמאל: העמודה הראשונה בצד ימין, מספרים מיושרים לשמאל התא."""
    import fitz
    font_file = _font_path()
    font = fitz.Font(fontfile=font_file) if font_file else fitz.Font("helv")
    kwargs = {"fontfile": font_file, "fontname": "F0"} if font_file else {"fontname": "helv"}
    size, pad, row_h, margin = 13, 12, 30, 24
    title_h = 44 if spec["title"] else 0
    lines = ([spec["columns"]] if spec["columns"] else []) + spec["rows"]
    n = len(lines[0])

    def shown(cell: str) -> str:
        return visual(cell)

    widths = [max(font.text_length(shown(line[i]), fontsize=size) for line in lines) + 2 * pad
              for i in range(n)]
    widths[0] = max(widths[0], 150)
    widths = [max(w, 80) for w in widths]
    table_w = sum(widths)
    page_w, page_h = table_w + 2 * margin, title_h + len(lines) * row_h + 2 * margin
    doc = fitz.open()
    page = doc.new_page(width=page_w, height=page_h)
    page.draw_rect(page.rect, color=None, fill=(1, 1, 1))

    def put(x_right: float, x_left: float, baseline: float, cell: str,
            align: str, color=(0, 0, 0), fsize: float = size):
        s = shown(cell)
        w = font.text_length(s, fontsize=fsize)
        x = x_right - pad - w if align == "right" else x_left + pad
        page.insert_text(fitz.Point(x, baseline), s, fontsize=fsize, color=color, **kwargs)

    if spec["title"]:
        s = shown(spec["title"])
        w = font.text_length(s, fontsize=16)
        page.insert_text(fitz.Point((page_w - w) / 2, margin + 20), s, fontsize=16, **kwargs)

    right, top = page_w - margin, margin + title_h
    edges = [right]                                    # גבולות העמודות, מימין לשמאל
    for w in widths:
        edges.append(edges[-1] - w)
    for r, line in enumerate(lines):
        y = top + r * row_h
        header = bool(spec["columns"]) and r == 0
        total = bool(TOTAL.match(line[0]))
        group = not header and not any(c.strip() for c in line[1:])
        if header or total or group:
            fill = (0.86, 0.90, 0.96) if header else (0.94, 0.94, 0.94)
            page.draw_rect(fitz.Rect(edges[-1], y, right, y + row_h), color=None, fill=fill)
        for i, cell in enumerate(line):
            if not cell:
                continue
            numeric = bool(NUMERIC.match(cell)) and i > 0
            put(edges[i], edges[i + 1], y + row_h - 10, cell,
                "left" if numeric else "right",
                (0.10, 0.20, 0.45) if header else (0, 0, 0))
        if total:
            page.draw_line(fitz.Point(edges[-1], y), fitz.Point(right, y), width=1.3)
    for r in range(len(lines) + 1):
        y = top + r * row_h
        page.draw_line(fitz.Point(edges[-1], y), fitz.Point(right, y),
                       color=(0.70, 0.70, 0.70), width=0.6)
    for x in edges:
        page.draw_line(fitz.Point(x, top), fitz.Point(x, top + len(lines) * row_h),
                       color=(0.70, 0.70, 0.70), width=0.6)
    page.draw_rect(fitz.Rect(edges[-1], top, right, top + len(lines) * row_h),
                   color=(0.25, 0.25, 0.25), width=1.1)
    png = _png(page)
    doc.close()
    return png


def table_as_text(spec: dict) -> str:
    """גיבוי כשאי אפשר לצייר (אין גופן עברי): שורה לכל שורת טבלה."""
    lines = [spec["title"]] if spec["title"] else []
    if spec["columns"]:
        lines.append(" | ".join(spec["columns"]))
    lines += [" | ".join(r) for r in spec["rows"]]
    return "\n".join(lines)


async def send_table_spec(chat_id: int, spec: dict, extra: str = "") -> bool:
    """מצייר ושולח טבלה שכבר נוקתה. False = לא נשלחה תמונה."""
    caption = "\n".join(x for x in ("📊 " + (spec["title"] or "טבלה"), spec["note"], extra) if x)
    if not _font_path():
        return False
    try:
        png = render_table(spec)
    except Exception:
        logger.exception("ציור טבלה נכשל")
        return False
    return await _send_photo(chat_id, png, caption)


async def send_table(chat_id: int, topic: str, exam: Optional[dict] = None) -> str:
    from app import db, features, tutor_teach
    code = exam["code"] if exam else ""
    hits = tutor.search_content(topic, code, limit=3)
    context = "\n\n---\n".join(f"[{h['title']}]\n{h['content'][:2500]}" for h in hits)
    code = hits[0]["exam"] if hits else code
    raw = await tutor._llm(TABLE_PROMPT.format(
        exam=tutor_teach._exam_name(code or None), topic=topic, cols=MAX_COLS, rows=MAX_ROWS,
        context=context or "(הנושא לא נמצא בחומר שנקלט; בני לפי הידע המקובל בתחום)"),
        max_tokens=3000)
    if not raw:
        return "המודל עמוס כרגע. נסה שוב בעוד דקה."
    spec = clean_table(tutor._parse_json(raw))
    if spec is None:
        return "לא הצלחתי להכין טבלה לנושא הזה. נסה לנסח אחרת, למשל 'טבלה של מאזן לדוגמה'."
    extra = "" if hits else "(הנושא לא נמצא בחומר הקורס שנקלט — דוגמה כללית.)"
    if not await send_table_spec(chat_id, spec, extra):
        await features.send_long(chat_id, "📊 " + table_as_text(spec)
                                 + ("\n\n" + spec["note"] if spec["note"] else ""))
    db.add_message(chat_id, "assistant", "[טבלה] " + table_as_text(spec)[:800])
    return ""


# ================================================================ תרשים זרימה

MAX_STEPS, STEP_CHARS = 7, 60


def clean_flow(spec) -> Optional[dict]:
    if not isinstance(spec, dict):
        return None
    steps = [_label(s, STEP_CHARS) for s in (spec.get("steps") or []) if str(s or "").strip()]
    steps = steps[:MAX_STEPS]
    if len(steps) < 2:
        return None
    return {"title": _label(spec.get("title"), 80), "steps": steps,
            "note": _label(spec.get("note"), 500)}


def render_flow(spec: dict) -> bytes:
    """שלבים בתיבות, מלמעלה למטה, עם חץ בין שלב לשלב."""
    import fitz
    font_file = _font_path()
    font = fitz.Font(fontfile=font_file) if font_file else fitz.Font("helv")
    kwargs = {"fontfile": font_file, "fontname": "F0"} if font_file else {"fontname": "helv"}
    size, box_h, gap, margin = 15, 46, 34, 28
    shown = [visual(s) for s in spec["steps"]]
    box_w = max(260, max(font.text_length(s, fontsize=size) for s in shown) + 48)
    title_h = 46 if spec["title"] else 0
    page_w = box_w + 2 * margin
    page_h = title_h + len(shown) * box_h + (len(shown) - 1) * gap + 2 * margin
    doc = fitz.open()
    page = doc.new_page(width=page_w, height=page_h)
    page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
    if spec["title"]:
        t = visual(spec["title"])
        w = font.text_length(t, fontsize=16)
        page.insert_text(fitz.Point(max((page_w - w) / 2, 4), margin + 20), t,
                         fontsize=16, **kwargs)
    cx = page_w / 2
    for i, s in enumerate(shown):
        top = margin + title_h + i * (box_h + gap)
        color = COLORS[i % len(COLORS)]
        fill = tuple(1 - (1 - c) * 0.14 for c in color)
        page.draw_rect(fitz.Rect(margin, top, margin + box_w, top + box_h),
                       color=color, fill=fill, width=1.4, radius=0.25)
        w = font.text_length(s, fontsize=size)
        page.insert_text(fitz.Point(cx - w / 2, top + box_h / 2 + 5), s,
                         fontsize=size, **kwargs)
        if i < len(shown) - 1:
            y0, y1 = top + box_h + 4, top + box_h + gap - 4
            page.draw_line(fitz.Point(cx, y0), fitz.Point(cx, y1), color=GREY, width=1.6)
            page.draw_line(fitz.Point(cx, y1), fitz.Point(cx - 6, y1 - 8), color=GREY, width=1.6)
            page.draw_line(fitz.Point(cx, y1), fitz.Point(cx + 6, y1 - 8), color=GREY, width=1.6)
    png = _png(page)
    doc.close()
    return png


# ================================================================ המחשה מצורפת להסבר

def clean_visual(data) -> Optional[tuple[str, dict]]:
    """(סוג, מפרט נקי) מתוך מה שהמודל צירף להסבר. None = לא ניתן לציור."""
    if not isinstance(data, dict):
        return None
    kind = str(data.get("type") or "").lower()
    order = {"chart": ["chart"], "table": ["table"], "flow": ["flow"]}.get(
        kind, ["chart" if "curves" in data else "", "table" if "rows" in data else "",
               "flow" if "steps" in data else ""])
    cleaners = {"chart": clean, "table": clean_table, "flow": clean_flow}
    for name in order + ["chart", "table", "flow"]:
        spec = cleaners[name](data) if name else None
        if spec:
            return name, spec
    return None


async def send_visual(chat_id: int, kind: str, spec: dict) -> bool:
    """מצייר ושולח המחשה. בלי גופן עברי טבלה וזרימה נשלחות כטקסט."""
    from app import features
    title = spec.get("title") or ""
    if kind == "chart":
        png, legend = render(spec)
        caption = "\n".join(["📈 " + (title or "תרשים"), *legend])
        return await _send_photo(chat_id, png, caption)
    if kind == "table":
        if await send_table_spec(chat_id, spec):
            return True
        await features.send_long(chat_id, "📊 " + table_as_text(spec))
        return False
    if _font_path():
        return await _send_photo(chat_id, render_flow(spec), "🔁 " + (title or "תהליך"))
    await features.send_long(chat_id, "🔁 " + (title + "\n" if title else "")
                             + "\n↓\n".join(spec["steps"]))
    return False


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


TABLE_RE = r"^(טבלה|טבלת|תראי לי טבלה|תכיני( לי)? טבלה)\s*(של|על|את)?\s*"


async def quick(chat_id: int, t: str) -> Optional[str]:
    from app import tutor_teach
    if re.search(TABLE_RE, t):
        topic, exam = tutor_teach._topic_of(t, TABLE_RE)
        if not topic:
            return "טבלה של מה? למשל: 'טבלה של מאזן לדוגמה' או 'טבלה של פקודת יומן לרכישת מלאי'."
        return await send_table(chat_id, topic, exam)
    if not re.search(CHART_RE, t):
        return None
    topic, exam = tutor_teach._topic_of(t, CHART_RE)
    if not topic:
        return "תרשים של מה? למשל: 'תרשים של ביקוש והיצע' או 'גרף של עקומת התמורה'."
    return await send_chart(chat_id, topic, exam)


async def study_chart(topic: str, exam: str = "") -> str:
    from app import tutor_teach
    e = tutor.resolve_exam(exam) if exam else None
    return tutor_teach._quiet(await send_chart(tutor._owner, topic, e), "התרשים נשלח.")


async def study_table(topic: str, exam: str = "") -> str:
    from app import tutor_teach
    e = tutor.resolve_exam(exam) if exam else None
    return tutor_teach._quiet(await send_table(tutor._owner, topic, e), "הטבלה נשלחה.")


READ_EXECUTORS = {"study_chart": study_chart, "study_table": study_table}
READ = set(READ_EXECUTORS)

TOOLS = [
    tutor._fn("study_chart", (
        "מצייר ושולח תרשים של עקומות בנושא מהבחינות: ביקוש והיצע, עקומת תמורה, "
        "עלויות, קו שוק ההון וכדומה. 'תציירי לי את X', 'איך נראה הגרף של X'."), {
        "topic": {"type": "string", "description": "מה לצייר"}, "exam": tutor._EXAM},
        ["topic"]),
    tutor._fn("study_table", (
        "מכין ושולח טבלה כתמונה: מאזן, דוח רווח והפסד, פקודת יומן, לוח סילוקין, "
        "השוואה בין מושגים. 'תראי לי מאזן לדוגמה', 'טבלה של X'."), {
        "topic": {"type": "string", "description": "איזו טבלה"}, "exam": tutor._EXAM},
        ["topic"]),
]


def register() -> None:
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)
