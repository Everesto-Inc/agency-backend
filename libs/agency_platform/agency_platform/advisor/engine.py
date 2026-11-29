"""The guided advisor (State machine, pure): which form to show next, how answers filter the candidates, and the
shortlist. No I/O here — the gateway loads candidates, the profile and the session, and saves them.

    must-know questions (not in the profile) ──▶ refining questions picked from the data ──▶ result
    'skip' at any point → defaults for what's missing (shown as assumptions) → result
"""
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from agency_platform.advisor.config import DomainConfig, Option, Question
from agency_platform.advisor.picker import pick
from agency_platform.advisor.rules import keep, matches
from agency_platform.catalog.demand import category

Source = Literal["form", "profile", "default"]


@dataclass
class Session:
    id: str
    domain: str
    answers: dict[str, str] = field(default_factory=dict)        # question key → option id
    sources: dict[str, str] = field(default_factory=dict)        # question key → form | profile | default
    asked_refine: list[str] = field(default_factory=list)
    skipped: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Session":
        return cls(**{k: d[k] for k in ("id", "domain", "answers", "sources", "asked_refine", "skipped") if k in d})


@dataclass(frozen=True)
class FormQuestion:
    key: str
    label: str
    help: str
    options: list[dict[str, Any]]          # {"id", "label", "cars"?}


@dataclass(frozen=True)
class Form:
    title: str
    intro: str
    questions: list[FormQuestion]
    stage: Literal["must_know", "refine"]
    candidates_left: int


@dataclass(frozen=True)
class Choice:
    entity: str
    name: str
    facts: dict[str, Any]
    unknown: list[str]                     # fields we filtered on but don't know yet for this car
    annual_energy_eur: float | None
    why: list[str]


@dataclass(frozen=True)
class Result:
    candidates_left: int
    shortlist: list[Choice]
    answers: list[dict[str, str]]          # {"question", "answer", "source"}
    assumptions: list[str]
    demand_category: str


class Advisor:
    def __init__(self, domain: str, cfg: DomainConfig) -> None:
        self.domain, self.cfg = domain, cfg
        self._questions = {q.key: q for q in [*cfg.must_know, *cfg.refine]}

    # ------------------------------------------------------------------ session
    def start(self, session_id: str, profile: Mapping[str, Any]) -> Session:
        """Pre-answer must-know questions the user already answered (profile values with an 'option')."""
        s = Session(session_id, self.domain)
        for q in self.cfg.must_know:
            saved = profile.get(q.key)
            if isinstance(saved, Mapping) and q.option(str(saved.get("option"))) and not saved.get("default"):
                s.answers[q.key], s.sources[q.key] = str(saved["option"]), "profile"
        return s

    def answer(self, s: Session, answers: Mapping[str, str]) -> list[str]:
        """Record answers; returns problems (unknown question / option). Nothing is recorded if any is wrong."""
        problems = []
        for key, option_id in answers.items():
            q = self._questions.get(key)
            if q is None:
                problems.append(f"unknown question '{key}'")
            elif q.option(option_id) is None:
                problems.append(f"'{option_id}' is not an option of '{key}'")
        if problems:
            return problems
        for key, option_id in answers.items():
            s.answers[key], s.sources[key] = option_id, "form"
            if key in {q.key for q in self.cfg.refine} and key not in s.asked_refine:
                s.asked_refine.append(key)
        return []

    def skip(self, s: Session) -> None:
        s.skipped = True
        for q in self.cfg.must_know:
            if q.key not in s.answers:
                unknown = next((o for o in q.options if o.unknown), None)
                if unknown:
                    s.answers[q.key], s.sources[q.key] = unknown.id, "default"

    def profile_values(self, s: Session, keys: Sequence[str]) -> tuple[dict[str, Any], dict[str, Any]]:
        """What to save in the profile: (given answers, defaults) — {key: {"option", "value"[, "default"]}}."""
        given, defaults = {}, {}
        for key in keys:
            q, oid = self._questions.get(key), s.answers.get(key)
            o = q.option(oid) if q and oid else None
            if o is None:
                continue
            if o.unknown:
                defaults[key] = {"option": o.id, "value": q.default, "default": True}
            else:
                given[key] = {"option": o.id, "value": o.value}
        return given, defaults

    # ------------------------------------------------------------------ steps
    def remaining(self, s: Session, candidates: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        out = list(candidates)
        for key, oid in s.answers.items():
            q = self._questions.get(key)
            o = q.option(oid) if q else None
            if q and o and q.field and not o.rule.empty:
                out = keep(out, q.field, o.rule)
        return out

    def next_form(self, s: Session, candidates: Sequence[Mapping[str, Any]]) -> Form | None:
        """The next form, or None when it's time for the result."""
        left = self.remaining(s, candidates)
        missing = [q for q in self.cfg.must_know if q.key not in s.answers]
        if missing and not s.skipped:
            return Form(self.cfg.title, self.cfg.intro, [self._form_q(q, q.options) for q in missing], "must_know",
                        len(left))
        if s.skipped or len(left) <= self.cfg.stop_at or len(s.asked_refine) >= self.cfg.max_refine:
            return None
        p = pick(self.cfg.refine, left, set(s.asked_refine), self.cfg.min_coverage)
        if p is None:
            return None
        return Form(self.cfg.title, f"{len(left)} cars fit so far — one question to narrow it down.",
                    [self._form_q(p.question, p.options, p.counts)], "refine", len(left))

    @staticmethod
    def _form_q(q: Question, options: Sequence[Option], counts: Mapping[str, int] | None = None) -> FormQuestion:
        return FormQuestion(q.key, q.label, q.help,
                            [{"id": o.id, "label": o.label, **({"cars": counts[o.id]} if counts and o.id in counts else {})}
                             for o in options])

    # ------------------------------------------------------------------ result
    def result(self, s: Session, candidates: Sequence[Mapping[str, Any]], context: Mapping[str, Any]) -> Result:
        left = self.remaining(s, candidates)
        filtered = [(q, q.option(s.answers[q.key])) for q in self._questions.values()
                    if q.key in s.answers and q.field and not q.option(s.answers[q.key]).rule.empty]
        km, km_note = self._km(s)
        price = context.get("electricity_price_eur_kwh")
        choices = []
        for c in left:
            unknown = [q.field for q, o in filtered if matches(o.rule, c.get(q.field)) is None]
            energy = (round(c["consumption_kwh_100km"] * km / 100 * price) if price and km and
                      c.get("consumption_kwh_100km") else None)
            why = [o.label for q, o in filtered if matches(o.rule, c.get(q.field)) is True]
            choices.append(Choice(c["entity"], c.get("name") or c["entity"], {k: v for k, v in c.items()
                                  if k not in ("entity", "name")}, unknown, energy, why))
        choices.sort(key=lambda ch: (len(ch.unknown), -(ch.facts.get("range_km") or 0),
                                     ch.facts.get("price_fr") or float("inf")))
        assumptions = [km_note] if km_note else []
        if price:
            assumptions.append(f"Electricity {price:.4f} €/kWh ({context.get('electricity_source') or 'official'}); "
                               "public charging costs more and is not included.")
        if any(ch.unknown for ch in choices[: self.cfg.shortlist]):
            assumptions.append("Some values aren't known yet for some cars — they are being looked up; those cars "
                               "were kept rather than hidden.")
        return Result(len(left), choices[: self.cfg.shortlist], self._answer_list(s), assumptions,
                      self.demand_label(s))

    def _km(self, s: Session) -> tuple[float | None, str]:
        q = self._questions.get("km_per_year")
        o = q.option(s.answers.get("km_per_year", "")) if q else None
        if q is None or o is None:
            return None, ""
        if o.unknown:
            return float(q.default), q.default_note or f"Assumed {q.default:,} km per year."
        v = o.value
        if isinstance(v, Mapping):
            lo, hi = v.get("min"), v.get("max")
            mid = (lo + hi) / 2 if lo is not None and hi is not None else (lo or hi)
            return float(mid), f"Costs use {mid:,.0f} km per year (the middle of your range {o.label})."
        return float(v), ""

    def _answer_list(self, s: Session) -> list[dict[str, str]]:
        out = []
        for key, oid in s.answers.items():
            q = self._questions.get(key)
            o = q.option(oid) if q else None
            if q and o:
                out.append({"question": q.label, "answer": o.label, "source": s.sources.get(key, "form")})
        return out

    def demand_label(self, s: Session) -> str:
        """Anonymous category of what was looked for: domain · country · each filtering answer (not 'any')."""
        parts = [self.cfg.country]
        for q in [*self.cfg.must_know, *self.cfg.refine]:
            o = q.option(s.answers.get(q.key, "")) if q.key in s.answers else None
            if o and not o.unknown and not o.rule.empty:
                parts.append(f"{q.key}={o.id}")
        return category(self.domain, parts)
