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


class Question(BaseModel):
    key: str = Field(..., pattern=r"^[a-z0-9_]{1,64}$")
    label: str
    help: str = ""
    field: str | None = Field(None, description="candidate field the rules filter on (None = used for costs only)")
    options: list[Option] = Field(..., min_length=2)
    default: Any = Field(None, description="value used for 'I don't know' (shown as an assumption)")
    default_note: str = ""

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


class AdvisorFile(BaseModel):
    domains: dict[str, DomainConfig] = Field(default_factory=dict)
