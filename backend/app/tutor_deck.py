"""
מצגות: "מצגת על ביקוש והיצע" — שקפים מסודרים על נושא מהקורס, כקובץ PDF.

המודל מחזיר את תוכן השקפים כנתונים (כותרת, נקודות קצרות, והמחשה לכל שקף
כשיש מה להראות: תרשים עקומות, טבלה או תרשים זרימה). העיצוב והציור נעשים
כאן בקוד, באותם כלים שמציירים את התרשימים, כך שהעברית מיושרת לימין
והתרשימים מדויקים. הקובץ נפתח בכל טלפון ומחשב, ואפשר להדפיס אותו.
"""

import logging
import re
from typing import Optional

from app import tutor, tutor_chart

logger = logging.getLogger(__name__)

PAGE_W, PAGE_H = 960, 540               # 16:9
MARGIN = 54
ACCENT = (0.11, 0.37, 0.80)
INK, SOFT = (0.12, 0.14, 0.18), (0.42, 0.45, 0.50)
MIN_SLIDES, MAX_SLIDES, MAX_BULLETS = 3, 12, 6

PROMPT = (
    "הכיני מצגת לימוד לרון, שלומד לבחינת הרישוי בנושא {exam}. נושא המצגת: {topic}.\n"
    "6 עד 9 שקפים שבונים את הנושא בהדרגה: מה זה ולמה זה חשוב, הרעיונות אחד-אחד, "
    "דוגמה מספרית, טעויות נפוצות בבחינה, ושקף אחרון של 'מה לזכור'. בכל שקף כותרת "
    "קצרה ושלוש עד חמש נקודות, כל אחת משפט קצר אחד (עד 14 מילים), בלי Markdown.\n"
    "לכל שקף שיש בו מה להראות צרפי המחשה אחת (visual) שמראה בדיוק את מה שהשקף "
    "אומר, עם אותם מספרים; אחרת null. שלושה סוגים:\n"
    '{{"type": "chart", "title": "...", "x": {{"label": "Q", "name": "כמות"}}, '
    '"y": {{"label": "P", "name": "מחיר"}}, "numbers": false, "curves": [{{"label": "D", '
    '"name": "ביקוש", "points": [[0, 10], [10, 0]], "dashed": false}}], "marks": '
    '[{{"x": 5, "y": 5, "label": "E", "name": "שיווי משקל"}}]}} — label הוא סימון קצר '
    "באותיות לטיניות; קו ישר שתי נקודות, קו עקום 10 עד 15 נקודות מחושבות.\n"
    '{{"type": "table", "title": "...", "columns": ["..."], "rows": [["...", "..."]]}} — '
    "עד ארבע עמודות ושש שורות, מספרים כמחרוזות, והסכומים מסתכמים נכון.\n"
    '{{"type": "flow", "title": "...", "steps": ["...", "..."]}} — שלושה עד חמישה שלבים.\n'
    "היצמדי לחומר הקורס שלמטה ואל תוסיפי מידע שלא מופיע בו.\n"
    "החזירי JSON בלבד:\n"
    '{{"title": "כותרת המצגת", "slides": [{{"title": "...", "bullets": ["...", "..."], '
    '"visual": null}}]}}\n\nחומר הקורס:\n{context}'
)


def clean(data) -> Optional[dict]:
    """מנקה את מה שהמודל החזיר. None = אין מספיק שקפים תקינים."""
    if not isinstance(data, dict):
        return None
    slides = []
    for raw in (data.get("slides") or [])[:MAX_SLIDES]:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()[:80]
        bullets = [re.sub(r"^[\s•*\-–]+", "", str(b)).strip()[:160]
                   for b in (raw.get("bullets") or []) if str(b or "").strip()][:MAX_BULLETS]
        visual = tutor_chart.clean_visual(raw.get("visual")) if raw.get("visual") else None
        if title and (bullets or visual):
            slides.append({"title": title, "bullets": bullets, "visual": visual})
    if len(slides) < MIN_SLIDES:
        return None
    return {"title": str(data.get("title") or "").strip()[:90], "slides": slides}


def _wrap(text: str, font, size: float, width: float) -> list[str]:
    """שובר טקסט לשורות ברוחב נתון (לפי מילים)."""
    lines, current = [], ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if current and font.text_length(tutor_chart.visual(trial), fontsize=size) > width:
            lines.append(current)
            current = word
        else:
            current = trial
    return lines + ([current] if current else [])


def _visual_png(visual: tuple) -> Optional[bytes]:
    kind, spec = visual
    try:
        if kind == "chart":
            return tutor_chart.render(spec)[0]
        if kind == "table":
            return tutor_chart.render_table(spec)
        return tutor_chart.render_flow(spec)
    except Exception:
        logger.exception("ציור המחשה לשקף נכשל")
        return None


def render(deck: dict, subtitle: str = "") -> bytes:
    """מצייר את המצגת כ-PDF, שקף בכל עמוד."""
    import fitz
    font_file = tutor_chart._font_path()
    font = fitz.Font(fontfile=font_file) if font_file else fitz.Font("helv")
    kwargs = {"fontfile": font_file, "fontname": "F0"} if font_file else {"fontname": "helv"}
    doc = fitz.open()

    def put(page, text, size, y, color=INK, right=PAGE_W - MARGIN, center=False):
        shown = tutor_chart.visual(text)
        width = font.text_length(shown, fontsize=size)
        x = (PAGE_W - width) / 2 if center else right - width
        page.insert_text(fitz.Point(max(x, 8), y), shown, fontsize=size, color=color, **kwargs)

    # שקף פתיחה
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    page.draw_rect(page.rect, color=None, fill=ACCENT)
    y = PAGE_H / 2 - 20
    for line in _wrap(deck["title"] or "מצגת", font, 40, PAGE_W - 2 * MARGIN)[:3]:
        put(page, line, 40, y, color=(1, 1, 1), center=True)
        y += 54
    if subtitle:
        put(page, subtitle, 18, y + 6, color=(0.86, 0.91, 1), center=True)

    total = len(deck["slides"])
    for n, slide in enumerate(deck["slides"], 1):
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
        page.draw_rect(fitz.Rect(PAGE_W - 14, 0, PAGE_W, PAGE_H), color=None, fill=ACCENT)
        y = MARGIN + 22
        for line in _wrap(slide["title"], font, 28, PAGE_W - 2 * MARGIN - 20)[:2]:
            put(page, line, 28, y, color=ACCENT, right=PAGE_W - MARGIN)
            y += 36
        page.draw_line(fitz.Point(MARGIN, y - 14), fitz.Point(PAGE_W - MARGIN, y - 14),
                       color=(0.85, 0.87, 0.90), width=1)
        top = y + 14
        png = _visual_png(slide["visual"]) if slide["visual"] else None
        text_left = MARGIN
        if png:
            # ההמחשה בצד שמאל, הנקודות בצד ימין; בלי נקודות — ההמחשה במרכז
            box = (fitz.Rect(MARGIN, top - 8, PAGE_W / 2 - 10, PAGE_H - MARGIN)
                   if slide["bullets"] else
                   fitz.Rect(MARGIN + 120, top - 8, PAGE_W - MARGIN - 120, PAGE_H - MARGIN))
            page.insert_image(box, stream=png, keep_proportion=True)
            text_left = PAGE_W / 2 + 14
        size = 20 if len(slide["bullets"]) <= 4 else 17
        width = PAGE_W - MARGIN - 26 - text_left
        y = top + 16
        for bullet in slide["bullets"]:
            lines = _wrap(bullet, font, size, width)
            if y + len(lines) * (size + 8) > PAGE_H - MARGIN + 6:
                break
            page.draw_circle(fitz.Point(PAGE_W - MARGIN - 6, y - size * 0.32), 3.2,
                             color=ACCENT, fill=ACCENT)
            for line in lines:
                put(page, line, size, y, right=PAGE_W - MARGIN - 26)
                y += size + 8
            y += 10
        put(page, f"{n} / {total}", 11, PAGE_H - 22, color=SOFT, right=MARGIN + 40)
    pdf = doc.tobytes(deflate=True)
    doc.close()
    return pdf


async def _send_document(chat_id: int, pdf: bytes, name: str, caption: str) -> bool:
    import httpx
    from app.services import telegram as tg
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(
                f"{tg.TELEGRAM_API_BASE}/sendDocument",
                data={"chat_id": str(chat_id), "caption": caption[:1024]},
                files={"document": (name, pdf, "application/pdf")})
        return bool(resp.json().get("ok"))
    except Exception as exc:
        logger.warning("שליחת מצגת נכשלה: %s", exc)
        return False


async def _job(chat_id: int, topic: str, context: str, code: Optional[str]) -> None:
    from app import features, tutor_teach
    try:
        exam_name = tutor_teach._exam_name(code)
        deck = clean(tutor._parse_json(await tutor._llm(PROMPT.format(
            exam=exam_name, topic=topic, context=context[:14000]), max_tokens=7000)))
        if deck is None:
            await features.send_long(chat_id, (
                "לא הצלחתי להכין את המצגת כרגע (המודל עמוס או שהתשובה שלו לא הייתה "
                "תקינה). נסה שוב בעוד דקה."))
            return
        if not tutor_chart._font_path():
            await features.send_long(chat_id, "אין בשרת גופן עברי, אז אי אפשר לצייר מצגת.")
            return
        deck["title"] = deck["title"] or topic
        pdf = render(deck, subtitle=exam_name)
        name = re.sub(r"[^\w֐-׿ \-]", "", deck["title"]).strip()[:60] or "מצגת"
        visuals = sum(1 for s in deck["slides"] if s["visual"])
        caption = (f"🖥 מצגת: {deck['title']}\n{len(deck['slides'])} שקפים"
                   + (f", {visuals} מהם עם המחשה." if visuals else "."))
        if not await _send_document(chat_id, pdf, f"{name}.pdf", caption):
            await features.send_long(chat_id, "המצגת הוכנה אבל השליחה נכשלה. נסה שוב.")
    except Exception as exc:
        logger.exception("בניית מצגת נכשלה")
        await features.send_long(chat_id, f"בניית המצגת נכשלה: {exc}")


async def start_deck(chat_id: int, topic: str = "", exam: Optional[dict] = None) -> str:
    from app import tutor_teach
    code = exam["code"] if exam else ""
    if topic:
        topic, context, code = tutor_teach._context(topic, exam)
    else:
        unit = tutor_teach._current_unit(code)
        topic, context, code = ((unit["title"], unit["content"][:14000], unit["exam"])
                                if unit else ("", "", None))
    if not context:
        return ("לא מצאתי את הנושא בחומר שנקלט." if topic
                else "אין עדיין חומר להכין ממנו מצגת.")
    tutor._spawn(_job(chat_id, topic, context, code))
    return f"🖥 מכינה מצגת על «{topic}». תגיע כקובץ PDF בעוד דקה-שתיים."


DECK_RE = r"^(תכיני( לי)?|תבני( לי)?|בני( לי)?|הכיני( לי)?)?\s*(מצגת|שקפים)\s*(של|על|את|ב-?)?\s*"


async def quick(chat_id: int, t: str) -> Optional[str]:
    if not re.search(DECK_RE, t) or not re.search(r"מצגת|שקפים", t[:24]):
        return None
    from app import tutor_teach
    return await start_deck(chat_id, *tutor_teach._topic_of(t, DECK_RE))


async def study_deck(topic: str = "", exam: str = "") -> str:
    e = tutor.resolve_exam(exam) if exam else None
    return await start_deck(tutor._owner, topic, e)


READ_EXECUTORS = {"study_deck": study_deck}
READ = set(READ_EXECUTORS)

TOOLS = [
    tutor._fn("study_deck", (
        "מכין מצגת (שקפים עם נקודות ותרשימים, קובץ PDF) על נושא מהלימודים. 'תכיני לי "
        "מצגת על X', 'שקפים על X'. רץ ברקע."), {
        "topic": {"type": "string", "description": "הנושא. ריק = היחידה שרון נמצא בה"},
        "exam": tutor._EXAM}),
]


def register() -> None:
    from app import agent
    for name, fn in READ_EXECUTORS.items():
        agent.set_read_executor(name, fn)
