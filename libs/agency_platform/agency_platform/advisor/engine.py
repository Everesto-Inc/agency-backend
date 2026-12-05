"""The guided advisor (State machine, pure): which form to show next, how answers filter the candidates, and the
shortlist. No I/O here — the gateway loads candidates, the profile and the session, and saves them.

    must-know forms, step by step (not in the profile) ──▶ refining questions picked from the data ──▶ result
    'skip' at any point → defaults for what's missing (shown as assumptions) → result

The result also compares with the car driven today ("your switch in numbers", `SwitchConfig`): fuel today vs
home charging, savings, exhaust CO₂ avoided, what the longest trip and a night at home look like for each car.
"""
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from agency_platform.advisor.config import DomainConfig, Option, Question, SwitchConfig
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
    when: dict[str, list[str]] | None = None   # show only once another answer in this form is one of these


@dataclass(frozen=True)
class Form:
    title: str
    intro: str
    questions: list[FormQuestion]
    stage: Literal["must_know", "refine"]
    candidates_left: int
    step: int = 1                          # must-know: which form, of `steps`
    steps: int = 1


@dataclass(frozen=True)
class Trip:
    km: int
    stops: int                             # fast-charging stops on the way (0 = no stop)
    minutes_per_stop: int | None           # 10→80 % at the car's fast-charging power (estimate)


@dataclass(frozen=True)
class Choice:
    entity: str
    name: str
    facts: dict[str, Any]
    unknown: list[str]                     # fields we filtered on but don't know yet for this car
    annual_energy_eur: float | None
    why: list[str]
    annual_saving_eur: float | None = None     # fuel today − home charging
    trip: Trip | None = None                   # the user's longest trip in this car
    overnight_km: dict[str, int] | None = None  # km added by one night at home: {"socket", "wallbox"}


@dataclass(frozen=True)
class Switch:
    """The car driven today vs going electric (same for every car of the shortlist)."""
    current: str                           # the answer's label, e.g. "Diesel"
    fuel: str | None                       # petrol | diesel | None (no car today)
    annual_fuel_eur: float | None
    litres_per_year: float | None
    co2_avoided_kg: float | None           # exhaust CO₂ of the fuel no longer burned
    years: int
    typical_day: str = ""                  # the answer's label, e.g. "30–80 km"
    insights: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Result:
    candidates_left: int
    shortlist: list[Choice]
    answers: list[dict[str, str]]          # {"question", "answer", "source"}
    assumptions: list[str]
    demand_category: str
    switch: Switch | None = None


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
        for q in self.cfg.must_know:                      # in order: a condition is settled before what depends on it
            if q.key not in s.answers and self._needed(s, q) is True:
                unknown = next((o for o in q.options if o.unknown), None)
                if unknown:
                    s.answers[q.key], s.sources[q.key] = unknown.id, "default"

    @staticmethod
    def _needed(s: Session, q: Question) -> bool | None:
        """True = ask it · False = its condition was answered otherwise (never ask) · None = condition not answered."""
        state: bool | None = True
        for other, ids in (q.when or {}).items():
            if other not in s.answers:
                state = None
            elif s.answers[other] not in ids:
                return False
        return state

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

    def _must_know_form(self, s: Session, missing: list[Question], left: int) -> Form:
        """The earliest step's unanswered must-know questions as one form."""
        step = min(q.step for q in missing)
        here = [q for q in missing if q.step == step]
        keys = {q.key for q in here}
        # a conditional question rides along only if what it depends on is in this same form
        here = [q for q in here if self._needed(s, q) is True or all(k in keys or k in s.answers for k in q.when or {})]
        title, intro = self.cfg.title, self.cfg.intro
        if self.cfg.steps:
            title, intro = self.cfg.steps[step - 1].title, self.cfg.steps[step - 1].intro or intro
        return Form(title, intro, [self._form_q(q, q.options) for q in here], "must_know", left,
                    step, max(len(self.cfg.steps), 1))

    def next_form(self, s: Session, candidates: Sequence[Mapping[str, Any]]) -> Form | None:
        """The next form, or None when it's time for the result."""
        left = self.remaining(s, candidates)
        missing = [q for q in self.cfg.must_know if q.key not in s.answers and self._needed(s, q) is not False]
        if missing and not s.skipped:
            return self._must_know_form(s, missing, len(left))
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
                             for o in options], q.when)

    # ------------------------------------------------------------------ result
    def result(self, s: Session, candidates: Sequence[Mapping[str, Any]], context: Mapping[str, Any]) -> Result:
        left = self.remaining(s, candidates)
        filtered = [(q, q.option(s.answers[q.key])) for q in self._questions.values()
                    if q.key in s.answers and q.field and not q.option(s.answers[q.key]).rule.empty]
        km, km_note = self._km(s)
        price = context.get("electricity_price_eur_kwh")
        assumptions = [km_note] if km_note else []
        switch, switch_notes = self._switch(s, km, context)
        sw = self.cfg.switch
        trip_km = self._value(s, sw.longest_trip) if sw else None
        choices = [_choice(c, filtered, km, price, switch, sw, trip_km) for c in left]
        choices.sort(key=lambda ch: (len(ch.unknown), -(ch.facts.get("range_km") or 0),
                                     ch.facts.get("price_fr") or float("inf")))
        shortlist = choices[: self.cfg.shortlist]
        if price:
            assumptions.append(f"Electricity {price:.4f} €/kWh ({context.get('electricity_source') or 'official'}); "
                               "public charging costs more and is not included.")
        assumptions += switch_notes
        assumptions += _switch_assumptions(sw, shortlist)
        assumptions += self._answer_assumptions(s)
        if any(ch.unknown for ch in shortlist):
            assumptions.append("Some values aren't known yet for some cars — they are being looked up; those cars "
                               "were kept rather than hidden.")
        return Result(len(left), shortlist, self._answer_list(s), assumptions, self.demand_label(s), switch)

    def _answer_assumptions(self, s: Session) -> list[str]:
        """The assumption text of every answered question that has one (not for 'I don't know')."""
        out = []
        for q in self._questions.values():
            o = q.option(s.answers.get(q.key, "")) if q.key in s.answers else None
            if q.assumption and o and not o.unknown:
                out.append(q.assumption)
        return out

    def _chosen(self, s: Session, key: str) -> tuple[Question | None, Option | None]:
        q = self._questions.get(key)
        return q, (q.option(s.answers.get(key, "")) if q else None)

    def _value(self, s: Session, key: str) -> Any:
        """The answer's value (a {min, max} range → its middle); None if not answered or 'I don't know'."""
        _, o = self._chosen(s, key)
        if o is None or o.unknown:
            return None
        v = o.value
        if isinstance(v, Mapping) and ("min" in v or "max" in v):
            lo, hi = v.get("min"), v.get("max")
            if lo is not None and hi is not None:
                return (lo + hi) / 2
            return lo if lo is not None else hi
        return v

    def _switch(self, s: Session, km: float | None, context: Mapping[str, Any]) -> tuple[Switch | None, list[str]]:
        """Fuel today: the monthly spend the user gave, else km × typical consumption × the official fuel price."""
        sw = self.cfg.switch
        q, o = self._chosen(s, sw.current_car) if sw else (None, None)
        if sw is None or q is None or o is None:
            return None, []
        notes: list[str] = []
        insights = [x.insight for x in (self._chosen(s, k)[1] for k in self._questions) if x and x.insight]
        car = o.value if isinstance(o.value, Mapping) else {}
        fuel, l100 = car.get("fuel"), car.get("l_100km")
        _, day = self._chosen(s, sw.typical_day)
        if not fuel:                                       # no car today (or not sure): nothing to compare with
            return Switch(o.label, None, None, None, None, sw.years, day.label if day else "", insights), notes
        annual, litres, note = _annual_fuel(self._value(s, sw.fuel_spend), km, l100, o.label,
                                            context.get(f"{fuel}_price_eur_l"), context.get("fuel_source"))
        co2, co2_note = _co2(sw, fuel, litres)
        notes += [n for n in (note, co2_note) if n]
        return Switch(o.label, fuel, annual, round(litres) if litres else None, co2, sw.years,
                      day.label if day else "", insights), notes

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


def _trip(sw: SwitchConfig, car: Mapping[str, Any], km: float) -> Trip | None:
    """Stops on a long motorway trip: leave at 100 %, stop at 10 %, charge to 80 % (estimate, see the assumptions)."""
    rng, cons, dc = car.get("range_km"), car.get("consumption_kwh_100km"), car.get("dc_kw")
    if not rng:
        return None
    real = rng * sw.motorway_share_of_range
    first, leg = real * 0.9, real * 0.7
    stops = 0 if km <= first else math.ceil((km - first) / leg)
    minutes = None
    if cons and dc:                                       # battery ≈ official range × consumption
        battery = rng * cons / 100
        minutes = max(5, int(5 * round(0.7 * battery / (dc * sw.fast_charge_avg_share) * 60 / 5)))
    return Trip(int(km), stops, minutes)


def _choice(c: Mapping[str, Any], filtered: Sequence[tuple[Question, Option]], km: float | None, price: Any,
            switch: Switch | None, sw: Any, trip_km: Any) -> Choice:
    """One candidate car → what the result shows for it (fit, unknowns, energy cost, saving, trips, nights)."""
    unknown = [q.field for q, o in filtered if matches(o.rule, c.get(q.field)) is None]
    why = [o.label for q, o in filtered if matches(o.rule, c.get(q.field)) is True]
    cons = c.get("consumption_kwh_100km")
    energy = round(cons * km / 100 * price) if price and km and cons else None
    saving = None
    if switch and switch.annual_fuel_eur is not None and energy is not None:
        saving = round(switch.annual_fuel_eur - energy)
    trip = _trip(sw, c, trip_km) if sw and isinstance(trip_km, (int, float)) else None
    night = None
    if sw and cons:
        night = {"socket": round(sw.socket_kw * sw.night_hours / cons * 100),
                 "wallbox": round(sw.wallbox_kw * sw.night_hours / cons * 100)}
    facts = {k: v for k, v in c.items() if k not in ("entity", "name")}
    return Choice(c["entity"], c.get("name") or c["entity"], facts, unknown, energy, why, saving, trip, night)


def _switch_assumptions(sw: Any, shortlist: Sequence[Choice]) -> list[str]:
    """How trips and overnight charging were estimated — only when the shortlist shows them."""
    out = []
    if sw and any(ch.trip for ch in shortlist):
        out.append(f"Trips: motorway range ≈ {sw.motorway_share_of_range:.0%} of the official range, "
                   f"leave at 100 %, stop at 10 %, charge to 80 % at ≈ {sw.fast_charge_avg_share:.0%} of "
                   "the car's peak fast-charging power — an estimate, weather and speed change it.")
    if sw and any(ch.overnight_km for ch in shortlist):
        out.append(f"A night at home = {sw.night_hours:g} h on a standard socket ({sw.socket_kw:g} kW) "
                   f"or a wallbox ({sw.wallbox_kw:g} kW), at the car's official consumption.")
    return out


def _annual_fuel(spend: Any, km: float | None, l100: Any, car_label: str, fuel_price: Any,
                 fuel_source: Any) -> tuple[int | None, float | None, str]:
    """Fuel today per year: the monthly spend the user gave, else km × typical consumption × the fuel price.
    → (euros per year, litres per year, how it was computed)."""
    if isinstance(spend, (int, float)):
        annual = round(spend * 12)
        litres = annual / fuel_price if fuel_price else None
        return annual, litres, f"Fuel today: {spend:,.0f} € a month (the middle of your answer) × 12."
    if km and l100 and fuel_price:
        litres = km * l100 / 100
        note = (f"Fuel today: {l100:g} L/100 km (a typical {car_label.lower()} car) × {km:,.0f} km × "
                f"{fuel_price:.3f} €/L ({fuel_source or 'official'}).")
        return round(litres * fuel_price), litres, note
    return None, None, ""


def _co2(sw: SwitchConfig, fuel: str, litres: float | None) -> tuple[int | None, str]:
    """Pure: exhaust CO₂ avoided per year (kg) and how it was computed."""
    co2 = round(litres * sw.co2_kg_per_l[fuel]) if litres and fuel in sw.co2_kg_per_l else None
    if not co2:
        return co2, ""
    return co2, (f"CO₂ avoided = exhaust CO₂ of the fuel no longer burned ({sw.co2_kg_per_l[fuel]:g} kg per "
                 f"litre of {fuel}); making the battery and the electricity are not counted.")
