"""Catalogue facts: a value with its proof (source, quote, date, expiry) and a review status.

Pure domain logic — no SQL, no network:
    entity_key()      one spelling per thing ('Kia', 'EV3 GT-Line' → 'kia|ev3 gt-line')
    current()         the value to use for one (entity, field): newest VERIFIED and UNEXPIRED fact,
                      the most trusted source kind first (official > open data > maker > web)
    current_values()  the same for many (entity, field) pairs at once
"""
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class SourceKind(StrEnum):
    OFFICIAL = "official"     # a government / regulator list (e.g. the French bonus list)
    OPEN_DATA = "open_data"   # Wikidata, Open EV Data
    MAKER = "maker"           # the manufacturer's own site
    WEB = "web"               # anything else found by a web lookup


class FactStatus(StrEnum):
    VERIFIED = "verified"         # used in answers
    NEEDS_REVIEW = "needs_review"  # stored, waits for Admin → Data (or a second source)
    REJECTED = "rejected"         # an admin said no — kept so it isn't fetched again blindly


# higher = more trusted when two verified facts compete
TRUST: dict[SourceKind, int] = {SourceKind.OFFICIAL: 4, SourceKind.OPEN_DATA: 3, SourceKind.MAKER: 2,
                                SourceKind.WEB: 1}


@dataclass(frozen=True)
class Fact:
    domain: str
    entity: str
    field: str
    value: Any
    source_kind: SourceKind
    source_name: str
    source_url: str
    retrieved_at: datetime
    valid_until: datetime
    status: FactStatus
    quote: str = ""
    unit: str | None = None
    id: int | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict, compare=False)

    def usable(self, now: datetime) -> bool:
        return self.status is FactStatus.VERIFIED and self.valid_until > now


def entity_key(*parts: str) -> str:
    """Pure: one spelling per thing — lowercase, accents removed, spaces squashed, parts joined by '|'."""
    def norm(p: str) -> str:
        p = unicodedata.normalize("NFKD", p).encode("ascii", "ignore").decode()
        return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 .+\-]", " ", p.lower())).strip()
    key = "|".join(norm(p) for p in parts if p and norm(p))
    if not key:
        raise ValueError("entity_key needs at least one non-empty part")
    return key[:190]


def current(facts: Iterable[Fact], now: datetime) -> Fact | None:
    """Pure: the value to use — usable facts only; most trusted source kind, then the newest."""
    usable = [f for f in facts if f.usable(now)]
    if not usable:
        return None
    return max(usable, key=lambda f: (TRUST[f.source_kind], f.retrieved_at))


def current_values(facts: Iterable[Fact], now: datetime) -> dict[tuple[str, str], Fact]:
    """Pure: current() per (entity, field)."""
    groups: dict[tuple[str, str], list[Fact]] = {}
    for f in facts:
        groups.setdefault((f.entity, f.field), []).append(f)
    return {k: c for k, fs in groups.items() if (c := current(fs, now)) is not None}
