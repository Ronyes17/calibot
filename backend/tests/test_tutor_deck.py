"""מצגות: ניקוי, ציור ופקודה. בלי רשת."""
import asyncio
import json

import pytest

from app import db, tutor, tutor_chart, tutor_deck, tutor_rg

DECK = {"title": "ביקוש והיצע", "slides": [
    {"title": "מה זה ביקוש?", "bullets": ["• הכמות שרוצים לקנות בכל מחיר.", "- כשהמחיר עולה, הכמות יורדת."],
     "visual": {"type": "chart", "title": "ביקוש", "curves": [
         {"label": "D", "name": "ביקוש", "points": [[0, 10], [10, 0]]}]}},
    {"title": "דוגמה מספרית", "bullets": ["במחיר 6 נמכרות 4 יחידות."],
     "visual": {"type": "table", "columns": ["מחיר", "ביקוש"], "rows": [["4", "6"], ["6", "4"]]}},
    {"title": "שרשרת", "bullets": [], "visual": {"type": "flow", "steps": ["הכנסה עולה", "ביקוש גדל"]}},
    {"title": "מה לזכור", "bullets": ["מחיר משנה כמות; גורם אחר מזיז את העקומה."], "visual": {"type": "chart"}},
    {"title": "", "bullets": ["בלי כותרת"]}, "זבל"]}


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db(); tutor.init_tables(); tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    sent, jobs = [], []

    async def fake_long(chat_id, text):
        sent.append(("long", text))

    async def fake_doc(chat_id, pdf, name, caption):
        sent.append(("doc", pdf, name, caption))
        return True
    from app import features
    monkeypatch.setattr(features, "send_long", fake_long)
    monkeypatch.setattr(tutor_deck, "_send_document", fake_doc)
    monkeypatch.setattr(tutor, "_spawn", lambda coro: jobs.append(coro))
    return {"sent": sent, "jobs": jobs}


def test_clean_keeps_valid_slides_and_drops_bad_visuals():
    deck = tutor_deck.clean(DECK)
    assert [s["title"] for s in deck["slides"]] == ["מה זה ביקוש?", "דוגמה מספרית", "שרשרת", "מה לזכור"]
    assert deck["slides"][0]["bullets"][0] == "הכמות שרוצים לקנות בכל מחיר."    # בלי תבליט כפול
    assert [s["visual"][0] if s["visual"] else None for s in deck["slides"]] == \
        ["chart", "table", "flow", None]
    assert tutor_deck.clean({"slides": DECK["slides"][:2]}) is None            # מעט מדי שקפים
    assert tutor_deck.clean("x") is None


def test_render_makes_a_pdf_with_one_page_per_slide():
    import fitz
    pdf = tutor_deck.render(tutor_deck.clean(DECK), subtitle="כלכלה")
    assert pdf[:5] == b"%PDF-"
    doc = fitz.open(stream=pdf, filetype="pdf")
    assert len(doc) == 5 and round(doc[0].rect.width / doc[0].rect.height, 2) == 1.78
    assert len(doc[1].get_images()) == 1 and len(doc[4].get_images()) == 0
    assert "4 / 4" in doc[4].get_text()


def test_hebrew_display_order_keeps_the_hyphen_with_the_prefix():
    assert tutor_chart.visual("מתחת ל-6 יש")[::-1] == "מתחת ל-6 יש"            # ל-6, לא ל6-
    assert tutor_chart.visual("מחיר 12.5") == "12.5 ריחמ"
    assert tutor_chart.visual("עלייה של 10% בשנה") == "הנשב 10% לש היילע"


def test_deck_command(fresh, monkeypatch):
    tutor.save_unit("economics", "יחידה 2 – ביקוש והיצע", "transcript",
                    "עקומת הביקוש יורדת ועקומת ההיצע עולה. " * 10)
    replies = [json.dumps(DECK, ensure_ascii=False), "לא JSON"]
    prompts = []

    async def fake_llm(prompt, max_tokens=4000):
        prompts.append(prompt)
        return replies.pop(0)
    monkeypatch.setattr(tutor, "_llm", fake_llm)

    assert "מכינה מצגת על «ביקוש והיצע»" in asyncio.run(tutor.quick(1, "תכיני לי מצגת על ביקוש והיצע"))
    asyncio.run(fresh["jobs"].pop())
    kind, pdf, name, caption = fresh["sent"][-1]
    assert kind == "doc" and pdf[:5] == b"%PDF-" and name == "ביקוש והיצע.pdf"
    assert "4 שקפים, 3 מהם עם המחשה" in caption and "עקומת הביקוש יורדת" in prompts[0]

    assert "מכינה מצגת" in asyncio.run(tutor.quick(1, "מצגת"))                # היחידה הנוכחית
    asyncio.run(fresh["jobs"].pop())
    assert "לא הצלחתי להכין את המצגת" in fresh["sent"][-1][1]
    assert "לא מצאתי" in asyncio.run(tutor.quick(1, "שקפים על פיזיקה קוונטית"))
    assert asyncio.run(tutor_deck.quick(1, "מה דעתך על המצגת של אתמול בעבודה")) is None
