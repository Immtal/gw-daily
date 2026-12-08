"""arXiv 的休假日历。

arXiv 会在美东假日暂停公告（例如感恩节、圣诞），这些日期官方列在
https://info.arxiv.org/help/availability.html 的 "2026/2027 Holidays" 里。

作用：节假日当天不做"等待新公告"，直接显示"节假日无公告"，避免无意义轮询。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from common import DATA_DIR, http_get, load_json, log, utc_now_iso, write_json

URL = "https://info.arxiv.org/help/availability.html"
CACHE = DATA_DIR / "holidays.json"
MAX_AGE_DAYS = 30


def _parse(html: str) -> list[str]:
    # 页面上的假日以 "2026-12-25" 这种形式列出，且整页只有这类日期
    found = re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", html)
    return sorted(set(found))


def sync_holidays(force: bool = False) -> list[str]:
    """拉取并缓存假日列表；缓存 30 天内不重复请求。"""
    cached = load_json(CACHE, {}) or {}
    dates = cached.get("dates") or []
    fetched = cached.get("fetched_at")
    if not force and dates and fetched:
        try:
            age = datetime.utcnow() - datetime.strptime(fetched[:10], "%Y-%m-%d")
            if age < timedelta(days=MAX_AGE_DAYS):
                return dates
        except ValueError:
            pass
    try:
        resp = http_get(URL, timeout=60)
        dates = _parse(resp.text)
    except Exception as exc:
        log.warning("假日日历更新失败（沿用旧数据）：%s", exc)
        return dates
    if dates:
        write_json(CACHE, {"fetched_at": utc_now_iso(), "dates": dates})
        log.info("假日日历已更新：%d 个日期", len(dates))
    return dates


def is_holiday(day: date) -> bool:
    return day.isoformat() in set(sync_holidays())


def holiday_set() -> set[str]:
    return set(sync_holidays())
