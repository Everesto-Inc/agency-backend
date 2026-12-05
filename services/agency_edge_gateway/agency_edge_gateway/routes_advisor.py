"""Guided advisor + the "About you" profile (docs/systems/advisor.md).

    POST   /api/v1/advisor/{domain}/sessions                start → the first form (or the result)
    POST   /api/v1/advisor/{domain}/sessions/{id}/answers   {answers: {question: option}, skip} → next step
    GET    /api/v1/advisor/{domain}/sessions/{id}           the current step again
    GET    /api/v1/profile                                  my saved answers, every domain
    DELETE /api/v1/profile?domain=&key=                     forget some or all of them
"""
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query, Response
from pydantic import BaseModel, Field

from agency_edge_gateway.advisor_service import AdvisorService, Step
from agency_platform.auth.deps import CurrentUser
from agency_platform.cache import get_redis
from agency_platform.db import get_db
from agency_platform.errors import BadRequestError
from agency_platform.repositories import DemandStatsRepository, EnrichmentQueueRepository, PreferenceRepository
from agency_platform.service import openapi

advisor_router = APIRouter(tags=["Advisor"], responses=openapi.AUTHED)
profile_router = APIRouter(tags=["Advisor"], responses=openapi.AUTHED)
DOMAIN = Path(..., pattern=r"^[a-z][a-z_]{1,31}$")
SID = Path(..., pattern=r"^[a-f0-9]{32}$")


class OptionOut(BaseModel):
    id: str
    label: str
    cars: int | None = Field(None, description="Refining questions: how many remaining cars this answer keeps")


class QuestionOut(BaseModel):
    key: str
    label: str
    help: str = ""
    options: list[OptionOut]
    when: dict[str, list[str]] | None = Field(
        None, description="Show this question only once another answer in the same form is one of these options")


class FormOut(BaseModel):
    title: str
    intro: str
    stage: Literal["must_know", "refine"]
    candidates_left: int
    questions: list[QuestionOut]
    step: int = Field(1, description="must-know: which form this is, of `steps`")
    steps: int = 1


class TripOut(BaseModel):
    km: int
    stops: int = Field(description="Fast-charging stops on the way (0 = none)")
    minutes_per_stop: int | None = Field(None, description="10→80 % at the car's fast-charging power")


class ChoiceOut(BaseModel):
    entity: str
    name: str
    facts: dict[str, Any] = Field(description="range_km / dc_kw = best version; price_fr = lowest list price")
    unknown: list[str] = Field(description="Values you filtered on that aren't known yet for this car")
    annual_energy_eur: float | None = Field(None, description="Home charging at the official electricity price")
    why: list[str]
    annual_saving_eur: float | None = Field(None, description="Fuel today − home charging, per year")
    trip: TripOut | None = Field(None, description="The user's longest trip in this car (estimate)")
    overnight_km: dict[str, int] | None = Field(None, description="km added by one night at home: socket, wallbox")


class SwitchOut(BaseModel):
    current: str = Field(description="What the user drives today (the answer)")
    fuel: str | None = Field(None, description="petrol · diesel · null = no car today")
    annual_fuel_eur: float | None = None
    litres_per_year: float | None = None
    co2_avoided_kg: float | None = Field(None, description="Exhaust CO₂ of the fuel no longer burned, per year")
    years: int
    typical_day: str = ""
    insights: list[str] = Field(default_factory=list, description="What the answers mean for the switch")


class ResultOut(BaseModel):
    candidates_left: int
    shortlist: list[ChoiceOut]
    answers: list[dict[str, str]]
    assumptions: list[str]
    switch: SwitchOut | None = Field(None, description="Your switch in numbers (null = nothing to compare with)")


class StepOut(BaseModel):
    session_id: str
    domain: str
    kind: Literal["form", "result"]
    form: FormOut | None = None
    result: ResultOut | None = None


class AnswerBody(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict, examples=[{"budget": "b20_30", "km_per_year": "k8_15"}])
    skip: bool = Field(False, description="Use defaults for what's still missing and show the result")


class PreferenceOut(BaseModel):
    domain: str
    key: str
    value: Any
    source: str = Field(description="form · chat · account · default")
    updated_at: datetime


def _service() -> AdvisorService:
    db = get_db()
    return AdvisorService(redis=get_redis(), db=db, prefs=PreferenceRepository(db), demand=DemandStatsRepository(db),
                          queue=EnrichmentQueueRepository(db))


def _out(step: Step) -> StepOut:
    s = step.session
    if step.form is not None:
        f = step.form
        return StepOut(session_id=s.id, domain=s.domain, kind="form", form=FormOut(
            title=f.title, intro=f.intro, stage=f.stage, candidates_left=f.candidates_left, step=f.step, steps=f.steps,
            questions=[QuestionOut(key=q.key, label=q.label, help=q.help, options=[OptionOut(**o) for o in q.options],
                                   when=q.when) for q in f.questions]))
    r = step.result
    assert r is not None
    return StepOut(session_id=s.id, domain=s.domain, kind="result", result=ResultOut(
        candidates_left=r.candidates_left, answers=r.answers, assumptions=r.assumptions,
        switch=SwitchOut(**asdict(r.switch)) if r.switch else None,
        shortlist=[ChoiceOut(entity=c.entity, name=c.name, facts=c.facts, unknown=c.unknown,
                             annual_energy_eur=c.annual_energy_eur, why=c.why, annual_saving_eur=c.annual_saving_eur,
                             trip=TripOut(**asdict(c.trip)) if c.trip else None, overnight_km=c.overnight_km)
                   for c in r.shortlist]))


@advisor_router.post("/{domain}/sessions", status_code=201, summary="Start the advisor",
                     responses=openapi.errors(404))
async def start(user: CurrentUser, domain: str = DOMAIN) -> StepOut:
    """Questions already in your profile are skipped; the first step is a form (or straight the result)."""
    return _out(await _service().start(user.id, domain))


@advisor_router.post("/{domain}/sessions/{session_id}/answers", summary="Answer and get the next step",
                     responses=openapi.errors(400, 404))
async def answer(body: AnswerBody, user: CurrentUser, domain: str = DOMAIN, session_id: str = SID) -> StepOut:
    return _out(await _service().answer(user.id, domain, session_id, body.answers, body.skip))


@advisor_router.get("/{domain}/sessions/{session_id}", summary="The current step", responses=openapi.errors(404))
async def current(user: CurrentUser, domain: str = DOMAIN, session_id: str = SID) -> StepOut:
    return _out(await _service().get(user.id, domain, session_id))


@profile_router.get("", summary="About you — my saved answers")
async def my_profile(user: CurrentUser) -> list[PreferenceOut]:
    return [PreferenceOut(domain=d, key=p.key, value=p.value, source=p.source, updated_at=p.updated_at)
            for d, p in await PreferenceRepository(get_db()).all(user.id)]


@profile_router.delete("", status_code=204, summary="Forget saved answers (all, one domain, or one key)",
                       responses=openapi.errors(400))
async def forget(user: CurrentUser, domain: Annotated[str | None, Query(pattern=r"^[a-z][a-z_]{1,31}$")] = None,
                 key: Annotated[str | None, Query(pattern=r"^[a-z0-9_]{1,64}$")] = None) -> Response:
    if key and not domain:
        raise BadRequestError("Forgetting one answer needs its domain too (e.g. ?domain=ev&key=budget)")
    await PreferenceRepository(get_db()).delete(user.id, domain, [key] if key else None)
    return Response(status_code=204)
