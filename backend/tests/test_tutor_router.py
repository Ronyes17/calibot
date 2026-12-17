"""גמישות בניסוח: הודעה חופשית מתורגמת לפקודה קיימת."""
import asyncio
from datetime import timedelta

from app import tutor, tutor_router as router, workout
from tests.test_tutor_sessions import fresh   # noqa: F401

run = asyncio.run


def model(monkeypatch, answer):
    calls = []

    async def llm(prompt, max_tokens=4000):
        calls.append(prompt)
        return answer
    monkeypatch.setattr(tutor, "_llm", llm)
    return calls


def past_exam(n=1):
    for i in range(n):
        tutor.save_unit("economics", f"בחינת עבר — e{i}", "past_exam", f"מבחן בכלכלה {i} " + "x " * 200)


def count():
    return tutor._one("SELECT COUNT(*) AS n FROM tutor_units WHERE kind = 'past_exam'")["n"]


def test_every_catalog_command_is_a_real_command(fresh):
    fill = {"<קורס>": "כלכלה", "<מספר>": "5", "<ימים>": "שני ורביעי", "<יום>": "שני",
            "<HH:MM>": "19:00", "<שם האימון>": "Legs"}
    for command, _ in router.CATALOG:
        text = command
        for k, v in fill.items():
            text = text.replace(k, v)
        text = text.replace("19:00-19:00", "09:00-13:00").replace("19:00 ל-19:00", "19:00 ל-20:00")
        reply = run(workout.quick(1, text))
        if reply is None:
            reply = run(tutor.quick(1, text))
        assert reply is not None, text                 # ניסוח שברשימה חייב להיות פקודה שקיימת


def test_free_wording_runs_the_matching_command(fresh, monkeypatch):
    calls = model(monkeypatch, "בחינות עבר פירוט")
    assert run(router.route(1, "תראי לי אילו מבחנים ישנים יש לך ומה יש בכל אחד")) == "עוד לא נקלטו בחינות עבר."
    assert "תראי לי אילו מבחנים" in calls[0] and "- בחינות עבר פירוט:" in calls[0]
    model(monkeypatch, "none")
    assert run(router.route(1, "מה ההבדל בין ביקוש להיצע בבחינה")) is None
    model(monkeypatch, "פקודה שלא קיימת בכלל")
    assert run(router.route(1, "תעשי משהו עם הלימודים")) is None
    model(monkeypatch, "מחקי בחינת עבר <מספר>")
    assert run(router.route(1, "תמחקי את המבחן ההוא")) is None       # חסר פרמטר: לא מנחשים
    calls = model(monkeypatch, "תוכנית לימודים")
    assert run(router.route(1, "מה נשמע")) is None and not calls     # לא קשור: המודל לא נשאל
    assert run(router.route(1, "לימודים " + "ארוך " * 60)) is None and not calls


def test_short_answer_to_her_question_is_understood(fresh, monkeypatch):
    past_exam(3)
    asked = run(tutor.quick(1, "מחקי בחינות עבר"))
    assert "איזו בחינה" in asked
    tutor_rg = __import__("app.tutor_rg", fromlist=["x"])
    tutor_rg.kv_set("delete_exam_asked", "")           # בלי הקיצור הייעודי: רק הנתב
    router.remember(1, asked)
    calls = model(monkeypatch, "מחקי את כל בחינות העבר")
    reply = run(router.route(1, "את כולן בבקשה"))
    assert "נמחקו 3 בחינות עבר" in reply and count() == 0
    assert "איזו בחינה" in calls[0]                                  # השאלה שלה נמסרה למודל כהקשר


def test_delete_never_runs_on_a_guess(fresh, monkeypatch):
    past_exam(2)
    model(monkeypatch, "מחקי את כל בחינות העבר")
    assert run(router.route(1, "מה עם בחינות העבר")) is None          # רון לא ביקש למחוק
    assert count() == 2
    router.remember(1, "📝 בחינות עבר של הרשות: 2 נקלטו. רוצה לראות פירוט?")
    assert run(router.route(1, "כן")) is None                        # השאלה שלה לא הייתה על מחיקה
    assert count() == 2
    reply = run(router.route(1, "תעיפי את כל המבחנים הישנים"))
    assert "נמחקו 2 בחינות עבר" in reply
    past_exam(1)
    router.remember(1, "איזו בחינה? למחיקת כולן כתוב 'כולן'.")
    fresh["clock"]["now"] += timedelta(minutes=10)
    assert run(router.route(1, "כולן")) is None and count() == 1     # השאלה כבר ישנה
