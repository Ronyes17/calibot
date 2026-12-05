"""תרשימים: ניקוי המפרט, ציור ופקודה. בלי רשת."""
import asyncio
import json

import pytest

from app import db, tutor, tutor_chart, tutor_rg

SPEC = {"title": "ביקוש והיצע", "x": {"label": "Q", "name": "כמות"},
        "y": {"label": "P", "name": "מחיר"}, "numbers": True,
        "curves": [{"label": "D", "name": "ביקוש", "points": [[0, 10], [10, 0]]},
                   {"label": "S", "name": "היצע", "points": [[0, 2], [10, 12]]}],
        "marks": [{"x": 4, "y": 6, "label": "E", "name": "שיווי משקל"}],
        "note": "המחיר נקבע במפגש העקומות."}


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db(); tutor.init_tables(); tutor_rg.init_tables()
    monkeypatch.setattr(tutor, "_owner", 1)
    photos = []

    async def fake_photo(chat_id, png, caption):
        photos.append((png, caption))
        return True
    monkeypatch.setattr(tutor_chart, "_send_photo", fake_photo)
    return photos


def test_clean_drops_garbage_and_keeps_the_drawable_part():
    assert tutor_chart.clean("not a dict") is None
    assert tutor_chart.clean({"curves": [{"points": [[1, 2]]}]}) is None
    spec = tutor_chart.clean({"curves": [
        {"label": "D", "points": [[0, 10], ["x", 3], [10, 0], [1, float("inf")]]},
        {"label": "bad", "points": "nope"},
        {"label": "עקומת התמורה הארוכה", "points": [[0, 1], [1, 0]]}],
        "marks": [{"x": "a", "y": 1}, {"x": 1, "y": 1, "label": "E"}]})
    assert [c["points"] for c in spec["curves"]][0] == [(0.0, 10.0), (10.0, 0.0)]
    assert len(spec["curves"]) == 2 and len(spec["marks"]) == 1
    assert spec["curves"][1] == {"label": "", "name": "עקומת התמורה הארוכה",
                                 "points": [(0.0, 1.0), (1.0, 0.0)], "dashed": False}
    assert spec["x"]["label"] == "x" and spec["numbers"] is False


def test_render_produces_png_and_legend(monkeypatch):
    png, legend = tutor_chart.render(tutor_chart.clean(SPEC))
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 5000
    assert legend == ["ציר אופקי: Q — כמות", "ציר אנכי: P — מחיר", "D — ביקוש",
                      "S — היצע", "E — שיווי משקל"]
    # בלי גופן עברי בשרת: סימון בעברית מוחלף באות שעוד לא בשימוש, והשם במקרא
    monkeypatch.setattr(tutor_chart, "_font_path", lambda: None)
    spec = tutor_chart.clean({"curves": [{"label": "ביקוש", "points": [[0, 5], [5, 0]]},
                                         {"label": "A", "points": [[0, 0], [5, 5]]}]})
    png, legend = tutor_chart.render(spec)
    assert png[:4] == b"\x89PNG" and legend == ["B — ביקוש"]


def test_helpers():
    assert tutor_chart.visual("Q") == "Q"
    assert tutor_chart.visual("מחיר 12.5") == "12.5 ריחמ"
    assert tutor_chart._ticks(0, 10.8) == [0, 2, 4, 6, 8, 10]
    assert tutor_chart.smooth([(0, 0), (1, 1)]) == [(0, 0), (1, 1)]
    curve = tutor_chart.smooth([(0, 0), (1, 1), (2, 0)])
    assert len(curve) == 17 and curve[0] == (0, 0) and curve[8] == (1, 1) and curve[-1] == (2, 0)


def test_chart_command(fresh, monkeypatch):
    tutor.save_unit("economics", "יחידה 2 – ביקוש והיצע", "transcript",
                    "עקומת הביקוש יורדת ועקומת ההיצע עולה. " * 10)
    prompts, replies = [], [json.dumps(SPEC, ensure_ascii=False), "לא JSON", None]

    async def fake_llm(prompt, max_tokens=4000):
        prompts.append(prompt)
        return replies.pop(0)
    monkeypatch.setattr(tutor, "_llm", fake_llm)

    assert asyncio.run(tutor.quick(1, "תרשים של ביקוש והיצע")) == ""
    png, caption = fresh[0]
    assert png[:4] == b"\x89PNG"
    assert caption.startswith("📈 ביקוש והיצע") and "D — ביקוש" in caption
    assert "המחיר נקבע" in caption and "תרשים כללי" not in caption
    assert "עקומת הביקוש יורדת" in prompts[0]
    assert tutor.last_assistant(1).startswith("[תרשים]")

    assert "לא הצלחתי" in asyncio.run(tutor.quick(1, "תציירי לי ביקוש והיצע"))
    assert "עמוס" in asyncio.run(tutor.quick(1, "גרף של ביקוש והיצע"))
    assert "תרשים של מה" in asyncio.run(tutor.quick(1, "תרשים"))
    assert len(fresh) == 1
