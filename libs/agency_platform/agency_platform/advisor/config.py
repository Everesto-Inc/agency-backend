"""Advisor config (config/advisor.yaml): per domain, the must-know questions, the refining questions and how
each answer filters the candidates. Validated at load; questions only point at fields candidates can have."""
from typing import Any

from pydantic import BaseModel, Field, model_validator


class Rule(BaseModel):
    """How an answer filters candidates on the question's field (Specification). Empty = no filter."""
    in_: list[str] | None = Field(None, alias="in")
    gte: float | None = None
    lte: float | None = None

    model_config = {"populate_by_name": True}

    @property
    def empty(self) -> bool:
        return self.in_ is None and self.gte is None and self.lte is None


class Option(BaseModel):
    id: str = Field(..., pattern=r"^[a-z0-9_]{1,32}$")
    label: str
    value: Any = None                 # what is stored in the profile (number, choice, {"min", "max"})
    rule: Rule = Field(default_factory=Rule)
    unknown: bool = False             # "I don't know" → the question's default value, shown as an assumption
    insight: str = ""                 # what this answer means for the switch, shown in the result ("why it matters")


class Question(BaseModel):
    key: str = Field(..., pattern=r"^[a-z0-9_]{1,64}$")
    label: str
    help: str = ""
    field: str | None = Field(None, description="candidate field the rules filter on (None = used for costs only)")
    options: list[Option] = Field(..., min_length=2)
    default: Any = Field(None, description="value used for 'I don't know' (shown as an assumption)")
    default_note: str = ""
    step: int = Field(1, ge=1, description="must-know questions: which form (steps[step-1]) asks it")
    when: dict[str, list[str]] | None = Field(
        None, description="asked only when another answer is one of these options, e.g. {payment: [lease]}")
    assumption: str = Field("", description="shown in the result when this question was answered (not 'I don't know')")

    @model_validator(mode="after")
    def _ok(self) -> "Question":
        ids = [o.id for o in self.options]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.key}: option ids must be unique")
        if any(not o.rule.empty for o in self.options) and not self.field:
            raise ValueError(f"{self.key}: options with rules need a field")
        if any(o.unknown for o in self.options) and self.default is None and self.field is None:
            raise ValueError(f"{self.key}: 'I don't know' needs a default")
        return self

    def option(self, option_id: str) -> Option | None:
        return next((o for o in self.options if o.id == option_id), None)


class StepConfig(BaseModel):
    """One must-know form: a title and one line on why these questions are asked."""
    title: str
    intro: str = ""


class SwitchConfig(BaseModel):
    """'Your switch in numbers': which answers describe the car driven today and the trips, and the constants the
    estimates use. Every constant is shown in the result's assumptions."""
    current_car: str = "current_car"            # option value: {fuel: petrol|diesel, l_100km}; no value = no car today
    fuel_spend: str = "fuel_spend_month"        # option value: {min, max} € per month
    typical_day: str = "daily_km"               # option value: {min, max} km
    longest_trip: str = "longest_trip"          # option value: km
    charging: str = "home_charging"             # option value: home | work | none
    years: int = Field(5, ge=1, le=15)
    co2_kg_per_l: dict[str, float] = Field(default_factory=lambda: {"petrol": 2.31, "diesel": 2.68})
    motorway_share_of_range: float = Field(0.75, gt=0, le=1, description="real motorway range / official range")
    fast_charge_avg_share: float = Field(0.6, gt=0, le=1, description="average power 10→80 % / peak DC power")
    socket_kw: float = 2.3
    wallbox_kw: float = 7.4
    night_hours: float = 10


class DomainConfig(BaseModel):
    title: str
    intro: str = ""
    country: str = Field(..., min_length=2, max_length=2)
    must_know: list[Question] = Field(default_factory=list, description="asked first, unless the profile has them")
    refine: list[Question] = Field(default_factory=list, description="asked only when they split the candidates")
    stop_at: int = Field(8, ge=1, le=100, description="stop refining when this few candidates are left")
    max_refine: int = Field(3, ge=0, le=10)
    min_coverage: float = Field(0.5, ge=0, le=1, description="a refine question needs this share of known values")
    shortlist: int = Field(3, ge=1, le=10)
    steps: list[StepConfig] = Field(default_factory=list, description="must-know forms in order (empty = one form)")
    switch: SwitchConfig | None = Field(None, description="compare with the car driven today (None = no comparison)")

    @model_validator(mode="after")
    def _ok(self) -> "DomainConfig":
        keys = {q.key: q for q in self.must_know}
        for q in self.must_know:
            if self.steps and q.step > len(self.steps):
                raise ValueError(f"{q.key}: step {q.step} but only {len(self.steps)} steps")
            for other, ids in (q.when or {}).items():
                _check_when(q, other, ids, keys)
        return self


def _check_when(q: "Question", other: str, ids: list[str], keys: dict[str, "Question"]) -> None:
    """A 'when' condition must point at an earlier must-know question and at options it really has."""
    if other not in keys or other == q.key:
        raise ValueError(f"{q.key}: 'when' needs another must-know question, not '{other}'")
    if missing := [i for i in ids if keys[other].option(i) is None]:
        raise ValueError(f"{q.key}: 'when' options {missing} are not options of '{other}'")
    if keys[other].step > q.step:
        raise ValueError(f"{q.key}: 'when' depends on '{other}', which is asked later")


class AdvisorFile(BaseModel):
    domains: dict[str, DomainConfig] = Field(default_factory=dict)
