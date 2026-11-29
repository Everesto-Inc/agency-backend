"""Demand categories: what people look for, as anonymous labels ('ev · budget <30k · FR · SUV')."""
from collections.abc import Iterable
from datetime import date, datetime, timedelta

SEPARATOR = " · "


def week_start(day: date | datetime) -> date:
    """Pure: the Monday of the ISO week."""
    d = day.date() if isinstance(day, datetime) else day
    return d - timedelta(days=d.weekday())


def category(domain: str, parts: Iterable[str]) -> str:
    """Pure: a canonical label — domain first, then the non-empty parts in the given order, max 200 chars."""
    clean = [" ".join(p.split()) for p in parts if p and p.strip()]
    return SEPARATOR.join([domain, *clean])[:200]
