"""
FSRS-4.5 — תזמון החזרות של השאלות והכרטיסיות.

לכל פריט שני מספרים: יציבות (בעוד כמה ימים הסיכוי לזכור יורד ל-90%)
וקושי (1 עד 10). אחרי כל תשובה מחשבים מה היה הסיכוי לזכור ברגע התשובה,
ולפיו כמה היציבות גדלה: הצלחה כשכמעט שכחת מחזקת יותר מהצלחה יום אחרי.

הפרמטרים הם ברירת המחדל של האלגוריתם (לא מותאמים אישית; התאמה דורשת
מאות חזרות). הנוסחאות: github.com/open-spaced-repetition/fsrs4anki/wiki
"""

import math
from datetime import date
from typing import Optional

W = [0.4872, 1.4003, 3.7145, 13.8206, 5.1618, 1.2298, 0.8975, 0.031, 1.6474,
     0.1367, 1.0461, 2.1072, 0.0793, 0.3246, 1.587, 0.2272, 2.8755]
DECAY, FACTOR = -0.5, 19 / 81
RETENTION = 0.9                 # הסיכוי לזכור שאליו מכוונים בכל חזרה
AGAIN, HARD, GOOD = 1, 2, 3


def rating(grade: int) -> int:
    """הציונים של ניקול: 0 טעות, 3 נכון בקושי / אחרי רמז / חלקי, 5 נכון."""
    return AGAIN if grade < 3 else HARD if grade < 5 else GOOD


def retrievability(days: float, stability: float) -> float:
    return (1 + FACTOR * max(days, 0) / stability) ** DECAY


def interval(stability: float, retention: float = RETENTION) -> int:
    return max(1, round(stability / FACTOR * (retention ** (1 / DECAY) - 1)))


def _clamp(d: float) -> float:
    return min(10.0, max(1.0, d))


def _first_difficulty(r: int) -> float:
    return _clamp(W[4] - (r - 3) * W[5])


def from_sm2(ease: float, interval_days: int) -> tuple[float, float]:
    """מצב התחלתי לפריט שתוזמן עד עכשיו ב-SM-2: (יציבות, קושי)."""
    return float(max(interval_days, 1)), _clamp(5 + (2.5 - ease) * 10 / 3)


def review(stability: Optional[float], difficulty: Optional[float],
           days: float, grade: int) -> tuple[float, float]:
    """
    (יציבות, קושי) אחרי תשובה. stability=None = פעם ראשונה.
    days = ימים מאז החזרה הקודמת.
    """
    r = rating(grade)
    if not stability or not difficulty:
        return W[r - 1], _first_difficulty(r)
    recall = retrievability(days, stability)
    new_d = _clamp(W[7] * _first_difficulty(3) + (1 - W[7]) * (difficulty - W[6] * (r - 3)))
    if r == AGAIN:
        new_s = min(stability, W[11] * difficulty ** -W[12]
                    * ((stability + 1) ** W[13] - 1) * math.exp(W[14] * (1 - recall)))
    else:
        growth = (math.exp(W[8]) * (11 - difficulty) * stability ** -W[9]
                  * (math.exp(W[10] * (1 - recall)) - 1) * (W[15] if r == HARD else 1))
        new_s = stability * (1 + growth)
    return max(new_s, 0.1), new_d


def schedule(row: dict, grade: int, today: date) -> dict:
    """
    row: שורה מ-tutor_reviews / tutor_cards (או {} לפריט חדש).
    מחזיר את השדות המעודכנים: stability, difficulty, interval_days, reps, last_review.
    """
    stability, difficulty = row.get("stability"), row.get("difficulty")
    if not stability and row.get("reps"):                 # נשאר מ-SM-2
        stability, difficulty = from_sm2(row.get("ease") or 2.5,
                                         row.get("interval_days") or 1)
    last = row.get("last_review")
    if last:
        days = (today - date.fromisoformat(last)).days
    else:                                                 # אין תאריך: לפי המרווח שנקבע
        days = row.get("interval_days") or 0
    stability, difficulty = review(stability, difficulty, days, grade)
    lapse = grade < 3
    return {
        "stability": stability, "difficulty": difficulty,
        "interval_days": 1 if lapse else interval(stability),
        "reps": 0 if lapse else (row.get("reps") or 0) + 1,
        "last_review": today.isoformat(),
    }
