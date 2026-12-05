"""
חיפוש ברשת — דרך DuckDuckGo (חבילת ddgs), בלי מפתח ובלי הרשמה.
הספרייה סינכרונית, אז רצים ב-thread כדי לא לחסום את לולאת האירועים.
"""

import asyncio
import logging

logger = logging.getLogger(__name__)

MAX_RESULTS = 5


def _search_sync(query: str) -> list[dict]:
    from ddgs import DDGS
    with DDGS() as ddgs:
        return [
            {"title": r.get("title", ""),
             "snippet": r.get("body", "")[:300],
             "url": r.get("href", "")}
            for r in ddgs.text(query, region="il-he", max_results=MAX_RESULTS)
        ]


_recent: dict = {}                      # כתובת -> מתי חזרה מחיפוש


def recent_urls() -> set:
    """כתובות שחזרו מחיפוש בחצי השעה האחרונה: אותן מותר לפתוח ולסכם."""
    import time
    now = time.time()
    for url in [u for u, t in _recent.items() if now - t > 1800]:
        del _recent[url]
    return set(_recent)


async def search(query: str) -> list[dict]:
    try:
        import time
        results = await asyncio.to_thread(_search_sync, query)
        for r in results:
            if r.get("url"):
                _recent[r["url"]] = time.time()
        return results
    except ImportError:
        logger.error("ddgs לא מותקן — אין חיפוש ברשת")
        return [{"title": "שגיאה", "snippet": "חיפוש ברשת לא מותקן בשרת.", "url": ""}]
    except Exception as exc:
        logger.error("חיפוש ברשת נכשל: %s", exc)
        return []
