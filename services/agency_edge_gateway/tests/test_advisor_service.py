"""Advisor on the gateway: session in Redis, profile saved, demand counted once, unknown values queued for lookup."""
from datetime import UTC, datetime

import fakeredis.aioredis
import pytest

from agency_edge_gateway import advisor_service as svc
from agency_edge_gateway import routes_advisor as ra
from agency_platform.errors import BadRequestError, NotFoundError
from agency_platform.repositories.preferences import Preference

NOW = datetime(2026, 11, 29, tzinfo=UTC)
CARS = ([{"entity": f"m|s{i}", "name": f"SUV {i}", "body_type": "suv", "factory_country": "DE", "price_fr": 30000 + i,
          "range_km": 400 + i, "dc_kw": 120, "consumption_kwh_100km": 16.0} for i in range(6)]
        + [{"entity": "m|x", "name": "SUV X", "body_type": "suv", "factory_country": None, "price_fr": None,
            "range_km": 600, "dc_kw": 200, "consumption_kwh_100km": 17.0}]
        + [{"entity": f"m|f{i}", "name": f"Family {i}", "body_type": "family", "factory_country": "FR",
            "price_fr": 25000, "range_km": 350, "dc_kw": 80, "consumption_kwh_100km": 14.0} for i in range(5)])


class Prefs:
    def __init__(self, saved=None):
        self.saved = dict(saved or {})
        self.writes = []

    async def get(self, user_id, domain):
        return {k: Preference(k, v, "form", NOW) for k, v in self.saved.items()}

    async def set_many(self, user_id, domain, values, source):
        if values:
            self.writes.append((dict(values), source))


class Demand:
    def __init__(self):
        self.bumps = []

    async def bump(self, domain, category, at=None):
        self.bumps.append(category)


class Queue:
    def __init__(self):
        self.items = []

    async def enqueue(self, domain, entity, field, reason):
        self.items.append((entity, field, reason))


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    async def fake(db, now):
        return CARS, {"electricity_price_eur_kwh": 0.25, "electricity_source": "Eurostat"}
    monkeypatch.setitem(svc.PROVIDERS, "ev", fake)


def service(prefs=None):
    s = svc.AdvisorService(redis=fakeredis.aioredis.FakeRedis(decode_responses=True), db=None, prefs=prefs or Prefs(),
                           demand=Demand(), queue=Queue(), clock=lambda: NOW)
    return s


async def test_full_flow_saves_the_profile_counts_demand_once_and_queues_lookups():
    s = service()
    step = await s.start("u1", "ev")
    assert step.form.stage == "must_know" and len(step.form.questions) == 3
    sid = step.session.id
    step = await s.answer("u1", "ev", sid, {"budget": "b30_40", "km_per_year": "unknown", "home_charging": "home"}, False)
    assert step.form.stage == "refine" and step.form.questions[0].key == "body_type"
    assert s._prefs.writes == [({"budget": {"option": "b30_40", "value": {"min": 30000, "max": 40000}},
                                 "home_charging": {"option": "home", "value": "home"}}, "form"),
                               ({"km_per_year": {"option": "unknown", "value": 13000, "default": True}}, "default")]
    step = await s.answer("u1", "ev", sid, {"body_type": "suv"}, False)
    r = step.result
    assert r.candidates_left == 7 and r.shortlist[0].name == "SUV 5"                 # known values first
    assert s._demand.bumps == ["ev · FR · budget=b30_40 · body_type=suv"]
    again = await s.get("u1", "ev", sid)                                             # reload: same result,
    assert again.result.candidates_left == 7 and len(s._demand.bumps) == 1           # demand not counted twice
    full = await svc.AdvisorService(redis=s._redis, db=None, prefs=Prefs(), demand=s._demand, queue=s._queue,
                                    clock=lambda: NOW).get("u1", "ev", sid)
    assert full.result is not None


async def test_unknown_values_of_the_shortlist_are_queued_for_lookup():
    s = service()
    step = await s.start("u1", "ev")
    step = await s.answer("u1", "ev", step.session.id, {"budget": "b30_40", "km_per_year": "k8_15",
                                                         "home_charging": "home", "body_type": "suv", "range": "r500"},
                          False)
    assert [c.name for c in step.result.shortlist] == ["SUV X"]
    assert s._queue.items == [("m|x", "price_fr", "user_need")]                      # the price it filtered on


async def test_profile_skips_questions_and_skip_goes_straight_to_the_result():
    s = service(Prefs({"budget": {"option": "b20_30", "value": {"min": 20000, "max": 30000}}}))
    step = await s.start("u1", "ev")
    assert [q.key for q in step.form.questions] == ["km_per_year", "home_charging"]
    step = await s.answer("u1", "ev", step.session.id, {}, True)
    assert step.result is not None and any("13,000 km" in a for a in step.result.assumptions)


async def test_bad_answers_unknown_domain_and_foreign_sessions():
    s = service()
    step = await s.start("u1", "ev")
    with pytest.raises(BadRequestError):
        await s.answer("u1", "ev", step.session.id, {"budget": "a lot"}, False)
    with pytest.raises(NotFoundError):
        await s.get("someone-else", "ev", step.session.id)                          # sessions are per user
    with pytest.raises(NotFoundError):
        await s.start("u1", "spaceships")


async def test_forgetting_one_answer_needs_its_domain():
    user = type("U", (), {"id": "00000000-0000-0000-0000-0000000000aa"})()
    with pytest.raises(BadRequestError, match="needs its domain"):
        await ra.forget(user, domain=None, key="budget")
