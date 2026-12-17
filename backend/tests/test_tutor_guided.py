"""דירוג ביטחון, 'עכשיו תסביר אתה', ופתרון מודרך."""
import asyncio
import json

from app import tutor, tutor_guided as guided
from tests.test_tutor_sessions import course, fresh   # noqa: F401

run = asyncio.run


def _llm(monkeypatch, reply):
    calls = []

    async def fake(prompt, max_tokens=4000):
        calls.append(prompt)
        return reply if isinstance(reply, (str, type(None))) else json.dumps(reply, ensure_ascii=False)
    monkeypatch.setattr(tutor, "_llm", fake)
    return calls


def steps(n):
    return [{"title": f"צעד {k + 1}", "work": f"חישוב {k + 1}"} for k in range(n)]


def numeric_question(unit_id):
    tutor._exec(
        "INSERT INTO tutor_questions (exam, unit_id, topic, kind, origin, stem, options, correct, "
        "explanation, verified, created_at) VALUES ('economics', ?, 'ריבית', 'mcq', 'generated', "
        "'הפקדת 1000 שקלים בריבית 5% לשנתיים. כמה יהיה בסוף?', ?, 1, '1000 * 1.05 ** 2 = 1102.5', 'calc', 'x')",
        (unit_id, json.dumps(["1100", "1102.5", "1050", "1000"])))
    return tutor._one("SELECT MAX(id) AS id FROM tutor_questions")["id"]


def test_confidence_changes_grade_and_note():
    assert guided.apply_confidence(True, 5, "sure") == (5, "")
    grade, note = guided.apply_confidence(True, 5, "guess")
    assert grade == 3 and "ניחשת" in note
    assert guided.apply_confidence(True, 5, "unsure")[0] == 3
    grade, note = guided.apply_confidence(False, 0, "sure")
    assert grade == 0 and "בטוח" in note
    assert guided.apply_confidence(False, 0, "guess") == (0, "")
    assert guided.apply_confidence(True, 5, None) == (5, "")
    assert guided.apply_confidence(True, 5, "whatever") == (5, "")       # ערך לא מוכר: מתעלמים


def test_confidence_is_saved_and_calibration_counts(fresh):
    ids = course(n_units=1)
    qs = [r["id"] for r in tutor._rows("SELECT id FROM tutor_questions WHERE unit_id = ?", (ids[0],))]
    tutor.record_attempt(qs[0], 5); guided.save_confidence(qs[0], "sure")
    tutor.record_attempt(qs[1], 0); guided.save_confidence(qs[1], "sure")
    tutor.record_attempt(qs[0], 3); guided.save_confidence(qs[0], "guess")
    tutor.record_attempt(qs[1], 5); guided.save_confidence(qs[1], "junk")   # לא נשמר
    cal = guided.calibration()
    assert cal["sure"] == {"n": 2, "ok": 1}
    assert cal["guess"] == {"n": 1, "ok": 1}
    assert cal["unsure"] == {"n": 0, "ok": 0}


def test_guided_keeps_only_twins_whose_answer_matches_the_expression(fresh, monkeypatch):
    qid = numeric_question(course(n_units=1)[0])
    calls = _llm(monkeypatch, {"steps": steps(3), "twins": [
        {"question": "2000 בריבית 10% לשנה", "steps": steps(3), "expr": "2000 * 1.1", "answer": 2200, "unit": "שקלים"},
        {"question": "תשובה שלא תואמת", "steps": steps(3), "expr": "2 * 3", "answer": 7},
        {"question": "ביטוי לא חוקי", "steps": steps(3), "expr": "__import__('os')", "answer": 1},
        {"question": "500 לשנתיים ב-10%", "steps": steps(3), "expr": "500 * 1.1 ** 2", "answer": 605, "unit": "שקלים"}]})
    out = run(guided.guided(qid))
    assert len(out["steps"]) == 3
    assert [t["question"] for t in out["twins"]] == ["2000 בריבית 10% לשנה", "500 לשנתיים ב-10%"]
    assert len(out["twins"][0]["steps"]) == 2 and out["twins"][0]["hidden"] == 1    # חסר רק האחרון
    assert len(out["twins"][1]["steps"]) == 1 and out["twins"][1]["hidden"] == 2    # נשאר רק הראשון
    assert "answer" not in out["twins"][0]                                          # התשובה לא נשלחת לדף
    run(guided.guided(qid))
    assert len(calls) == 1                                                          # נשמר: בלי קריאה שנייה


def test_guided_check_accepts_rounding_and_shows_the_rest(fresh, monkeypatch):
    qid = numeric_question(course(n_units=1)[0])
    _llm(monkeypatch, {"steps": steps(3), "twins": [
        {"question": "א", "steps": steps(3), "expr": "1000 * 1.05 ** 2", "answer": 1102.5, "unit": "שקלים"},
        {"question": "ב", "steps": steps(4), "expr": "0.05 * 2", "answer": 0.1, "unit": ""}]})
    r = run(guided.guided_check(qid, 0, "יצא לי 1,102.5 שקלים"))
    assert r["right"] and r["answer"] == "1,102.5" and len(r["rest"]) == 1
    assert run(guided.guided_check(qid, 0, "1103"))["right"]              # עיגול
    assert not run(guided.guided_check(qid, 0, "1200"))["right"]
    r = run(guided.guided_check(qid, 1, "10%"))                           # 0.1 שנכתב כאחוזים
    assert r["right"] and len(r["rest"]) == 3
    assert run(guided.guided_check(qid, 0, "לא יודע")) == {"error": "choice"}
    assert run(guided.guided_check(qid, 5, "1")) == {"error": "stale"}


def test_guided_refuses_non_numeric_and_bad_model_output(fresh, monkeypatch):
    ids = course(n_units=1)
    words = tutor._one("SELECT id FROM tutor_questions WHERE unit_id = ?", (ids[0],))["id"]
    tutor._exec("UPDATE tutor_questions SET stem = 'מהו ביקוש?', explanation = 'הגדרה' WHERE id = ?", (words,))
    calls = _llm(monkeypatch, {"steps": steps(3), "twins": []})
    assert run(guided.guided(words)) == {"error": "busy"} and not calls   # לא שאלת חישוב: בלי קריאה למודל
    qid = numeric_question(ids[0])
    _llm(monkeypatch, "לא JSON")
    assert run(guided.guided(qid)) == {"error": "busy"}
    _llm(monkeypatch, {"steps": []})
    assert run(guided.guided(qid)) == {"error": "busy"}
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_guided")["n"] == 0  # כישלון לא נשמר


def test_teach_back_scores_against_the_material(fresh, monkeypatch):
    live = {"exam": "economics", "topic": "ביקוש", "context": "חומר על עקומת הביקוש"}
    calls = _llm(monkeypatch, {"score": 140, "right": ["א", "ב", "ג", "ד"], "missing": ["ה"], "wrong": [],
                               "tip": "לחזור על תזוזה"})
    assert run(guided.teach_back(live, "קצר")) == {"error": "choice"} and not calls
    out = run(guided.teach_back(live, "כשהמחיר עולה הכמות המבוקשת יורדת וזו תנועה על העקומה"))
    assert out["score"] == 100 and len(out["right"]) == 3 and out["missing"] == ["ה"]
    assert "חומר על עקומת הביקוש" in calls[0] and "תנועה על העקומה" in calls[0]
    assert tutor._one("SELECT score FROM tutor_teachbacks")["score"] == 100
    _llm(monkeypatch, None)
    assert run(guided.teach_back(live, "הסבר ארוך מספיק כדי להיבדק מול החומר")) == {"error": "busy"}


def test_guided_check_takes_the_final_number_of_a_longer_answer(fresh, monkeypatch):
    qid = numeric_question(course(n_units=1)[0])
    _llm(monkeypatch, {"steps": steps(3), "twins": [
        {"question": "א", "steps": steps(3), "expr": "500 / 100", "answer": 5, "unit": "יחידות"}]})
    assert run(guided.guided_check(qid, 0, "2 ו-5"))["right"]             # כתב גם תוצאת ביניים
    assert not run(guided.guided_check(qid, 0, "5 ו-2"))["right"]
    assert run(guided.guided_check(qid, 0, "5"))["right"]
