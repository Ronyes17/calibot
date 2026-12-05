"""
הורדה בטוחה של כתובת שהגיעה מבחוץ (מהמודל, ממייל, מדף אינטרנט).

בלי בדיקה, "תסכמי את הקישור הזה" יכול לשמש כדי לגרום לשרת לפנות לכתובות
פנימיות: localhost, הרשת הפרטית, או שירות המטא-דאטה של הענן. כאן כל כתובת
— כולל כל הפניה בדרך — נבדקת: רק http/https, ורק שרת שכל כתובות ה-IP שלו
ציבוריות. ההורדה נעצרת בתקרת הגודל.
"""

import asyncio
import ipaddress
import socket
from typing import Optional
from urllib.parse import urlparse

import httpx

MAX_REDIRECTS = 5


class Blocked(Exception):
    """הכתובת לא מותרת (לא http/https, או מובילה לרשת פנימית)."""


def _public_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    return not (addr.is_private or addr.is_loopback or addr.is_link_local
                or addr.is_multicast or addr.is_reserved or addr.is_unspecified)


def _resolve(host: str, port: int) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


async def check_url(url: str) -> None:
    """זורק Blocked כשאסור לפנות לכתובת."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise Blocked("רק קישורי http/https")
    if parsed.username or parsed.password:
        raise Blocked("קישור עם שם משתמש")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        ips = await asyncio.to_thread(_resolve, parsed.hostname, port)
    except OSError as exc:
        raise Blocked("השרת לא נמצא") from exc
    if not ips or not all(_public_ip(ip) for ip in ips):
        raise Blocked("הקישור מוביל לכתובת פנימית")


async def fetch(url: str, max_bytes: int, timeout: float = 30.0,
                headers: Optional[dict] = None) -> tuple[bytes, str, str]:
    """
    (תוכן עד max_bytes, content-type, הכתובת הסופית). זורק Blocked על כתובת
    אסורה, ו-httpx.HTTPError על כשל רשת או סטטוס שגיאה.
    """
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False,
                                 headers=headers or {}) as client:
        for _ in range(MAX_REDIRECTS + 1):
            await check_url(url)
            async with client.stream("GET", url) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    url = str(resp.url.join(resp.headers.get("location", "")))
                    continue
                resp.raise_for_status()
                chunks, size = [], 0
                async for chunk in resp.aiter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size >= max_bytes:
                        break
                return (b"".join(chunks)[:max_bytes],
                        resp.headers.get("content-type", ""), str(resp.url))
    raise Blocked("יותר מדי הפניות")
