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
