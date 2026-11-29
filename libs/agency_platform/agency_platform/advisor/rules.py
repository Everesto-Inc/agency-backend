"""Candidate filtering (Specification): an answer's Rule applied to one candidate field.

matches() → True / False / None. None = the candidate has no value for the field yet: it is KEPT (missing data
must not hide a car) and the result says the value is unknown.
"""
from collections.abc import Iterable, Mapping
from typing import Any

from agency_platform.advisor.config import Rule


def matches(rule: Rule, value: Any) -> bool | None:
    if rule.empty:
        return True
    if value is None:
        return None
    if rule.in_ is not None and str(value) not in rule.in_:
        return False
    if rule.gte is not None and not (isinstance(value, int | float) and value >= rule.gte):
        return False
    return not (rule.lte is not None and not (isinstance(value, int | float) and value <= rule.lte))


def keep(candidates: Iterable[Mapping[str, Any]], field: str, rule: Rule) -> list[Mapping[str, Any]]:
    """Pure: candidates the rule doesn't exclude (unknown values kept)."""
    return [c for c in candidates if matches(rule, c.get(field)) is not False]
