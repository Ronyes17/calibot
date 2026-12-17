"""תוכנית אימונים מצילומי מסך, וליווי האימון."""
import asyncio
import json
from datetime import datetime, timedelta

from app import tutor, vision, workout
from tests.test_tutor_sessions import fresh   # noqa: F401

run = asyncio.run

SCHEDULE = {"type": "schedule", "days": [
    {"weekday": "Thursday", "name": "Chest & Triceps", "minutes": 39, "rest": False},
    {"weekday": "Friday", "rest": True}, {"weekday": "Saturday", "rest": True},
    {"weekday": "Sunday", "name": "Back, Biceps & Shoulders", "minutes": 45, "rest": False},
    {"weekday": "Monday", "rest": True},
    {"weekday": "Tuesday", "name": "Legs", "minutes": 46, "rest": False}]}
CHEST = {"type": "workout", "title": None, "exercises": [
    {"name": "Bench Press", "full": "Bench Press", "sets": 3, "reps": 12, "equipment": ["Barbell", "Bench"]},
    {"name": "Neutral-Grip Dumbb…", "full": None, "sets": 3, "reps": 12, "equipment": ["Dumbbell"]},
    {"name": "חתוך", "sets": None, "reps": 12}]}
PHOTO = {"photo": [{"file_id": "f"}], "caption": "אימון"}


class FakeCal:
    def __init__(self):
        self.events, self.n, self._op = {}, 0, None

    def events_(self):
        return self

    def insert(self, calendarId, body):
        self._op = ("insert", body); return self

    def delete(self, calendarId, eventId):
        self._op = ("delete", eventId); return self

    def execute(self):
        op, arg = self._op
        if op == "insert":
            self.n += 1
            self.events[f"e{self.n}"] = arg
            return {"id": f"e{self.n}"}
        self.events.pop(arg)


class Service:
    def __init__(self, cal):
        self.cal = cal

    def events(self):
        return self.cal


def setup(monkeypatch, replies):
    queue = list(replies)

    async def download(file_id):
        return b"jpg"

    async def call(parts, **kw):
        r = queue.pop(0)
        return r if isinstance(r, (str, type(None))) else json.dumps(r, ensure_ascii=False)
    monkeypatch.setattr(vision, "_download_photo", download)
    monkeypatch.setattr(vision, "vertex_call", call)


def press(data):
    run(workout.handle_callback({"id": "c", "data": data, "message": {"chat": {"id": 1}, "message_id": 5}}))


def last(fx):
    return [p for m, p in fx["sent"] if m == "sendMessage"][-1]


def load(fx, monkeypatch):
    setup(monkeypatch, [SCHEDULE, CHEST])
    run(workout.ingest_photo(1, PHOTO))
    run(workout.ingest_photo(1, {"photo": [{"file_id": "f"}]}))
    names = [r["name"] for r in tutor._rows("SELECT DISTINCT name FROM workout_days ORDER BY weekday")]
    press(f"wk:p:{names.index('Chest & Triceps')}")


def test_photo_is_taken_only_with_caption_or_open_window(fresh):
    assert workout.wants(PHOTO)
    assert not workout.wants({"photo": [{"file_id": "f"}]})
    assert not workout.wants({"text": "אימון"})
    assert "שלח עכשיו" in run(workout.quick(1, "קליטת אימונים"))
    assert workout.wants({"photo": [{"file_id": "f"}]})
    fresh["clock"]["now"] += timedelta(minutes=20)
    assert not workout.wants({"photo": [{"file_id": "f"}]})


def test_schedule_then_workout_is_saved_under_the_chosen_name(fresh, monkeypatch):
    setup(monkeypatch, [SCHEDULE, CHEST])
    text = run(workout.ingest_photo(1, PHOTO))
    assert "יום חמישי: Chest & Triceps" in text and "יום שישי: מנוחה" in text
    assert "Legs" in text.split("עכשיו שלח")[1]
    assert run(workout.ingest_photo(1, {"photo": [{"file_id": "f"}]})) == ""
    ask = last(fresh)
    assert "לאיזה אימון" in ask["text"] and len(ask["reply_markup"]["inline_keyboard"]) == 3
    assert workout.plan("Chest & Triceps") is None
    names = [r["name"] for r in tutor._rows("SELECT DISTINCT name FROM workout_days ORDER BY weekday")]
    press(f"wk:p:{names.index('Chest & Triceps')}")
    saved = workout.plan("Chest & Triceps")
    assert [e["name"] for e in saved] == ["Bench Press", "Neutral-Grip Dumbb…"]     # שורה בלי מספרים נזרקת
    assert "שמות שנחתכו" in last(fresh)["text"] and "נשאר לצלם" in last(fresh)["text"]
    week = workout.week_text()
    assert "יום ראשון: Back, Biceps & Shoulders · 45 דק' · התרגילים עוד לא נקלטו" in week
    assert "יום חמישי: Chest & Triceps · 39 דק' · 2 תרגילים, 6 סטים" in week
    assert "יום שני: מנוחה" in week
    assert "תרגיל 2 הוא Neutral-Grip Dumbbell Press" in run(
        workout.quick(1, "תרגיל 2 בChest & Triceps: Neutral-Grip Dumbbell Press"))


def test_unreadable_photo_changes_nothing(fresh, monkeypatch):
    setup(monkeypatch, [{"type": "other"}, None, {"type": "workout", "exercises": []}])
    for _ in range(3):
        assert "לא" in run(workout.ingest_photo(1, PHOTO))
    assert tutor._one("SELECT COUNT(*) AS n FROM workout_plans")["n"] == 0
    assert "עוד לא קלטתי" in workout.week_text()


def test_run_logs_sets_and_weights_and_remembers_them(fresh, monkeypatch):
    load(fresh, monkeypatch)
    fresh["clock"]["now"] = datetime(2026, 12, 17, 18, 0, tzinfo=tutor.TZ)            # חמישי
    assert "Bench Press: 3 × 12" in run(workout.quick(1, "אימון היום"))
    assert run(workout.quick(1, "האימון של מחר")) == "מחר יום מנוחה."
    assert run(workout.quick(1, "התחל אימון")) == ""
    assert "תרגיל 1 מתוך 2: Bench Press" in last(fresh)["text"] and "סט 1 מתוך 3" in last(fresh)["text"]
    assert "רשמתי 40 ק\"ג" in run(workout.quick(1, "40"))
    press("wk:d:0:0"); press("wk:d:0:0")                                              # לחיצה כפולה
    assert "סט 2 מתוך 3" in last(fresh)["text"] and "משקל: 40 ק\"ג" in last(fresh)["text"]
    run(workout.quick(1, "42.5 קג"))
    press("wk:d:0:1"); press("wk:d:0:2")
    assert "תרגיל 2 מתוך 2" in last(fresh)["text"]
    press("wk:s:1:0")                                                                 # דילוג
    assert "3 סטים מתוך 6" in last(fresh)["text"]
    rows = tutor._rows("SELECT set_no, weight FROM workout_log ORDER BY id")
    assert [(r["set_no"], r["weight"]) for r in rows] == [(1, 40.0), (2, 42.5), (3, 42.5)]
    assert "בפעם הקודמת 42.5 ק\"ג" in run(workout.quick(1, "אימון היום"))
    assert run(workout.quick(1, "40")) is None                                         # אין אימון פתוח: מספר הוא לא משקל


def test_rest_day_stale_run_and_unrelated_text(fresh, monkeypatch):
    load(fresh, monkeypatch)
    fresh["clock"]["now"] = datetime(2026, 12, 18, 10, 0, tzinfo=tutor.TZ)            # שישי
    assert "יום מנוחה" in run(workout.quick(1, "התחל אימון"))
    fresh["clock"]["now"] = datetime(2026, 12, 17, 18, 0, tzinfo=tutor.TZ)
    run(workout.quick(1, "התחל אימון"))
    fresh["clock"]["now"] += timedelta(hours=4)
    assert run(workout.quick(1, "55")) is None                                         # אימון שנשכח פתוח
    assert run(workout.quick(1, "מה שלומך")) is None
    assert run(workout.quick(1, "סיימתי אימון")) == "אין אימון פתוח."


def test_time_puts_weekly_events_in_the_calendar_and_replaces_old_ones(fresh, monkeypatch):
    cal = FakeCal()
    monkeypatch.setattr(workout, "_calendar", lambda: Service(cal))
    assert "אחרי שאקלוט" in run(workout.quick(1, "אימונים בין 19 ל-20"))
    assert not cal.events
    fresh["clock"]["now"] = datetime(2026, 12, 18, 10, 0, tzinfo=tutor.TZ)            # שישי
    load(fresh, monkeypatch)
    assert len(cal.events) == 3
    chest = next(e for e in cal.events.values() if "Chest" in e["summary"])
    assert chest["start"]["dateTime"] == "2026-12-24T19:00:00" and chest["end"]["dateTime"] == "2026-12-24T20:00:00"
    assert chest["recurrence"] == ["RRULE:FREQ=WEEKLY"] and "Bench Press: 3 × 12" in chest["description"]
    reply = run(workout.quick(1, "שעת אימון 18:30"))
    assert "18:30 עד 19:30" in reply and "3 אימונים שבועיים" in reply
    assert len(cal.events) == 3 and all(e["start"]["dateTime"].endswith("T18:30:00") for e in cal.events.values())
    assert "שעות האימון: 18:30–19:30" in workout.week_text()
    assert "לא הבנתי" in run(workout.quick(1, "אימונים בין 20 ל-19"))
    assert run(workout.quick(1, "האימונים שלי")) == workout.week_text()


def test_own_days_and_a_different_hour_on_friday(fresh, monkeypatch):
    cal = FakeCal()
    monkeypatch.setattr(workout, "_calendar", lambda: Service(cal))
    assert "קודם צריך לקלוט" in run(workout.quick(1, "אימונים בימים שני, רביעי ושישי"))
    fresh["clock"]["now"] = datetime(2026, 12, 17, 23, 0, tzinfo=tutor.TZ)            # חמישי
    load(fresh, monkeypatch)
    reply = run(workout.quick(1, "אימונים בימים שני, רביעי ושישי"))
    assert "יום שני: Back, Biceps & Shoulders" in reply and "יום רביעי: Legs" in reply \
        and "יום שישי: Chest & Triceps" in reply
    run(workout.quick(1, "אימונים בין 19 ל-20"))
    assert "יום שישי נקבע ל-16:00 עד 17:00" in run(workout.quick(1, "אימון שישי בין 16 ל-17"))
    starts = {e["summary"]: e["start"]["dateTime"] for e in cal.events.values()}
    assert starts == {"🏋️ אימון: Back, Biceps & Shoulders": "2026-12-21T19:00:00",
                      "🏋️ אימון: Legs": "2026-12-23T19:00:00",
                      "🏋️ אימון: Chest & Triceps": "2026-12-18T16:00:00"}
    assert "יום שישי 16:00–17:00" in workout.week_text() and "יום חמישי: מנוחה" in workout.week_text()
    assert "יום שני: Legs" in run(workout.quick(1, "יום שני: legs"))                    # החלפה ביד
    assert "לא מצאתי" in run(workout.quick(1, "יום שני: יוגה"))
    setup(monkeypatch, [SCHEDULE])
    assert "קבעת בעצמך" in run(workout.ingest_photo(1, PHOTO))                         # צילום חדש לא דורס
    assert workout.day_plan(3) is None
    assert "ביקשת 2 ימים" in run(workout.quick(1, "ימי אימון שני ורביעי"))
