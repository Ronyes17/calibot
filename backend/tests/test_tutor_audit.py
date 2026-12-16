"""ביקורת נכונות של השאלות מול החומר."""
import asyncio
import json

from app import tutor, tutor_audit as audit
from tests.test_tutor_sessions import course, fresh   # noqa: F401

run = asyncio.run


def _script(monkeypatch, answers):
    """answers: רשימת פונקציות (ids) -> ממצאים, אחת לכל קריאה למודל."""
    calls = []

    async def fake_llm(prompt, max_tokens=4000):
        ids = [int(x) for x in __import__("re").findall(r"שאלה (\d+):", prompt)]
        calls.append(ids)
        fn = answers[min(len(calls) - 1, len(answers) - 1)]
        return None if fn is None else json.dumps(fn(ids))
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    return calls


def ok(ids):
    return [{"id": i, "answer": 1, "grounded": True, "single": True, "clear": True, "issue": ""} for i in ids]


def test_wrong_question_is_removed_only_after_a_second_check(fresh, monkeypatch):
    ids = course(n_units=2)
    qs = tutor._rows("SELECT id FROM tutor_questions WHERE unit_id = ? ORDER BY id", (ids[0],))
    bad, flaky = qs[0]["id"], qs[1]["id"]

    def first(got):
        out = ok(got)
        for o in out:
            if o["id"] == bad:
                o.update(answer=2, issue="לפי החומר התשובה היא 2")
            if o["id"] == flaky:
                o.update(single=False, issue="נראה ששתיים נכונות")
        return out

    def second(got):                                  # בבדיקה חוזרת: הראשונה עדיין שגויה, השנייה תקינה
        out = ok(got)
        for o in out:
            if o["id"] == bad:
                o.update(answer=2, issue="התשובה המסומנת סותרת את החומר")
        return out
    calls = _script(monkeypatch, [first, second, ok, ok])
    text = run(audit.run())
    assert calls[1] == [bad, flaky]                   # רק המפוקפקות נבדקות שוב
    assert "הורדו 1" in text
    for _ in range(6):
        run(audit.run())
    active = {r["id"]: r["active"] for r in tutor._rows("SELECT id, active FROM tutor_questions")}
    assert active[bad] == 0 and active[flaky] == 1
    assert "סותרת את החומר" in tutor._one("SELECT note FROM tutor_audit WHERE question_id = ?", (bad,))["note"]
    n = len(calls)
    assert "נבדקו 0, הורדו 0, נשארו 0" in run(audit.run())
    assert len(calls) == n                            # כל שאלה נבדקת פעם אחת
    status = run(tutor.quick(1, "בדיקת שאלות"))
    assert "כלכלה:" in status and "1 הורדו" in status and "0 ממתינות" in status


def test_audit_stops_quietly_when_the_model_is_down_and_hides_the_answer(fresh, monkeypatch):
    course(n_units=1)
    prompts = []

    async def fake_llm(prompt, max_tokens=4000):
        prompts.append(prompt)
        return None
    monkeypatch.setattr(tutor, "_llm", fake_llm)
    assert "נבדקו 0" in run(audit.run())
    assert tutor._one("SELECT COUNT(*) AS n FROM tutor_audit")["n"] == 0
    assert "correct" not in prompts[0] and "התשובה הנכונה היא" not in prompts[0]
