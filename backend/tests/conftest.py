"""הגדרות משותפות לבדיקות."""
import pytest


@pytest.fixture(autouse=True)
def _no_lesson_reserve(monkeypatch):
    """
    ביום לימוד, בשעות שלפני המפגש, הקליטה מושהית כדי לשמור את המכסה לשיעור.
    בבדיקות זה היה הופך אותן לתלויות ביום ובשעה שבהם הן רצות, אז ההשהיה
    כבויה כברירת מחדל; הבדיקה שלה מפעילה את הפונקציה האמיתית במפורש.
    """
    from app import tutor_rg
    monkeypatch.setattr(tutor_rg, "REAL_RESERVE", tutor_rg.reserve_until, raising=False)
    monkeypatch.setattr(tutor_rg, "reserve_until", lambda: None)


LEGACY_SIZES = {"TEACH_MIN": 6, "TEACH_CHARS": 1500, "MCQ_MIN": 1.5,
                "PRACTICE_CAP": 10 ** 6, "WARMUP_SPLIT": 10}


@pytest.fixture(autouse=True)
def _legacy_session_sizes(request, monkeypatch):
    """
    הבדיקות הוותיקות של תוכנית המפגשים בנויות על הערכת הזמנים הראשונה (כמה יחידות
    נכנסות במפגש). הן בודקות את ההתנהגות, לא את המספרים, אז הן רצות עם הערכים
    האלה; בדיקה עם @pytest.mark.real_sizes רצה עם ההערכה הנוכחית.
    """
    if request.node.get_closest_marker("real_sizes"):
        return
    from app import tutor_sessions
    for name, value in LEGACY_SIZES.items():
        monkeypatch.setattr(tutor_sessions, name, value)


def pytest_configure(config):
    config.addinivalue_line("markers", "real_sizes: run with the current session-size estimate")
    config.addinivalue_line("markers", "full_plan: plan includes weak-spot and simulation sessions")


@pytest.fixture(autouse=True)
def _plain_plan(request, monkeypatch):
    """בדיקות ותיקות: בלי מפגשי חולשות וסימולציות בתוכנית (@pytest.mark.full_plan מפעיל)."""
    if request.node.get_closest_marker("full_plan"):
        return
    from app import tutor_sessions
    monkeypatch.setattr(tutor_sessions, "WEAK_EVERY", 0)
    monkeypatch.setattr(tutor_sessions, "SIMS_PER_COURSE", 0)
