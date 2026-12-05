"""Which refining question to ask next — chosen from the data (Strategy: information gain).

For each question not asked yet: count how many remaining candidates each option would keep (known values only).
A question is worth asking only if enough candidates have a known value (min_coverage) and it really splits them
(at least two options with candidates). Score = entropy of the split × coverage: an even split of well-known data
wins. Options no candidate matches are hidden ("Sporty" isn't offered when no sporty car is left).
"""
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agency_platform.advisor.config import Option, Question
from agency_platform.advisor.rules import matches


@dataclass(frozen=True)
class Pick:
    question: Question
    options: list[Option]              # the options worth showing (with candidates, + the "any" option)
    counts: dict[str, int]             # option id → candidates it keeps (known values)
    score: float


def split(question: Question, candidates: Sequence[Mapping[str, Any]]) -> tuple[dict[str, int], int]:
    """Pure: per filtering option, how many candidates it keeps (known values); and how many have a value."""
    field = question.field or ""
    known = sum(1 for c in candidates if c.get(field) is not None)
    counts = {o.id: sum(1 for c in candidates if matches(o.rule, c.get(field)) is True)
              for o in question.options if not o.rule.empty}
    return counts, known


def entropy(counts: Sequence[int]) -> float:
    total = sum(counts)
    return -sum((n / total) * math.log2(n / total) for n in counts if n) if total else 0.0


def pick(questions: Sequence[Question], candidates: Sequence[Mapping[str, Any]], asked: set[str],
         min_coverage: float) -> Pick | None:
    """Pure: the most informative question still worth asking, or None."""
    if len(candidates) < 2:
        return None
    best: Pick | None = None
    for q in questions:
        if q.key in asked or not q.field:
            continue
        p = _score(q, candidates, min_coverage)
        if p is not None and (best is None or p.score > best.score):
            best = p
    return best


def _score(q: Question, candidates: Sequence[Mapping[str, Any]], min_coverage: float) -> Pick | None:
    """Pure: how well one question splits the candidates (None = too few known values, or it splits nothing)."""
    counts, known = split(q, candidates)
    coverage = known / len(candidates)
    useful = [n for n in counts.values() if n]
    if coverage < min_coverage or len(useful) < 2 or max(useful) == len(candidates):
        return None
    shown = [o for o in q.options if o.rule.empty or counts.get(o.id)]
    return Pick(q, shown, counts, round(entropy(list(counts.values())) * coverage, 4))
