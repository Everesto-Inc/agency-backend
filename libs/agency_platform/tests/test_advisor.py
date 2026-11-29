"""Guided advisor engine: config, filter rules, question picker, the flow, the result (pure, no I/O)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault("CONFIG_DIR", str(ROOT / "config"))
os.environ.setdefault("PROMPTS_DIR", str(ROOT / "prompts"))

import pytest
from pydantic import ValidationError

from agency_platform.advisor import Advisor, Question, Rule, pick
from agency_platform.advisor.rules import keep, matches
from agency_platform.config.registry import advisor

EV = advisor().domains["ev"]


def car(i, body=None, factory=None, price=None, range_km=400, dc=100, cons=15.0):
    return {"entity": f"make|m{i}", "name": f"Make M{i}", "body_type": body, "factory_country": factory,
            "price_fr": price, "range_km": range_km, "dc_kw": dc, "consumption_kwh_100km": cons}


# 12 cars: 6 SUVs (4 from Europe, 2 China), 4 family (Europe), 2 city — some values unknown
CARS = ([car(i, "suv", "DE", 35000 + i * 1000, 450 + i) for i in range(4)]
        + [car(4, "suv", "CN", 29000, 420), car(5, "suv", None, None, 500)]
        + [car(6 + i, "family", "FR", 28000 + i * 1000, 380 + i) for i in range(4)]
        + [car(10, "city", "FR", 22000, 300, 50), car(11, "city", "CN", 19000, 250, 50)])


# ------------------------------------------------------------------ config + rules
def test_config_is_validated():
    assert [q.key for q in EV.must_know] == ["budget", "km_per_year", "home_charging"]
    with pytest.raises(ValidationError, match="unique"):
        Question(key="x", label="x", field="f", options=[{"id": "a", "label": "A"}, {"id": "a", "label": "B"}])
    with pytest.raises(ValidationError, match="need a field"):
        Question(key="x", label="x", options=[{"id": "a", "label": "A", "rule": {"gte": 1}}, {"id": "b", "label": "B"}])
    with pytest.raises(ValidationError, match="needs a default"):
        Question(key="x", label="x", options=[{"id": "a", "label": "A"}, {"id": "u", "label": "?", "unknown": True}])


def test_rules_keep_unknown_values():
    r = Rule(lte=30000)
    assert matches(r, 25000) is True and matches(r, 35000) is False and matches(r, None) is None
    assert matches(Rule(**{"in": ["suv"]}), "suv") is True and matches(Rule(), "anything") is True
    assert len(keep(CARS, "price_fr", r)) == 7                  # 6 cars ≤ 30k + 1 with no price (kept)


# ------------------------------------------------------------------ picker
def test_picker_asks_what_splits_the_cars_and_hides_useless_options():
    p = pick(EV.refine, CARS, set(), 0.5)
    assert p.question.key == "body_type"                         # SUV/family/city split best
    assert {o.id for o in p.options} == {"city", "family", "suv", "any"}   # no sporty or van car → not offered
    assert p.counts["suv"] == 6
    only_suvs = [c for c in CARS if c["body_type"] == "suv"]
    assert pick(EV.refine, only_suvs, set(), 0.5).question.key != "body_type"   # all SUVs: never asked again
    assert pick(EV.refine, CARS, {"body_type", "made_in", "range", "fast_charging"}, 0.5) is None
    unknown_factories = [{**c, "factory_country": None} for c in CARS]
    assert pick(EV.refine, unknown_factories, {"body_type"}, 0.5).question.key != "made_in"   # no data → not asked


# ------------------------------------------------------------------ flow
def test_profile_answers_are_not_asked_again():
    a = Advisor("ev", EV)
    s = a.start("s1", {"budget": {"option": "b20_30", "value": {"min": 20000, "max": 30000}},
                       "km_per_year": {"option": "unknown", "value": 13000, "default": True}})
    assert s.answers == {"budget": "b20_30"} and s.sources == {"budget": "profile"}
    form = a.next_form(s, CARS)
    assert form.stage == "must_know" and [q.key for q in form.questions] == ["km_per_year", "home_charging"]


def test_must_know_then_refine_then_result():
    a = Advisor("ev", EV)
    s = a.start("s1", {})
    assert a.next_form(s, CARS).stage == "must_know"
    assert a.answer(s, {"budget": "b30_40", "km_per_year": "k15_25", "home_charging": "home"}) == []
    form = a.next_form(s, CARS)                                  # all 12 cars ≤ 40k (or unknown) > stop_at 8
    assert form.stage == "refine" and form.questions[0].key == "body_type" and form.candidates_left == 12
    a.answer(s, {"body_type": "suv"})
    assert a.next_form(s, CARS) is None                          # 6 SUVs left ≤ 8 → result
    r = a.result(s, CARS, {"electricity_price_eur_kwh": 0.2516, "electricity_source": "Eurostat"})
    assert r.candidates_left == 6
    assert [c.name for c in r.shortlist] == ["Make M3", "Make M2", "Make M1"]   # known values first, longest range
    assert r.shortlist[0].annual_energy_eur == round(15.0 * 20000 / 100 * 0.2516)
    assert r.shortlist[0].why == ["€30,000–40,000", "SUV"]
    assert any("20,000 km" in x for x in r.assumptions) and any("0.2516" in x for x in r.assumptions)
    assert r.demand_category == "ev · FR · budget=b30_40 · body_type=suv"


def test_unknown_values_rank_last_but_are_not_hidden():
    a = Advisor("ev", EV)
    s = a.start("s1", {})
    a.answer(s, {"budget": "b30_40", "km_per_year": "k8_15", "home_charging": "home", "body_type": "suv"})
    r = a.result(s, CARS, {})
    names = [c.name for c in Advisor("ev", EV.model_copy(update={"shortlist": 10})).result(s, CARS, {}).shortlist]
    assert names[-1] == "Make M5" and r.candidates_left == 6         # no price: kept, ranked last
    assert r.shortlist[0].annual_energy_eur is None                   # no electricity price → no cost, no guess


def test_skip_uses_defaults_and_says_so():
    a = Advisor("ev", EV)
    s = a.start("s1", {})
    a.skip(s)
    assert a.next_form(s, CARS) is None
    r = a.result(s, CARS, {"electricity_price_eur_kwh": 0.25})
    assert any("13,000 km" in x and "French average" in x for x in r.assumptions)
    given, defaults = a.profile_values(s, list(s.answers))
    assert given == {} and defaults["km_per_year"] == {"option": "unknown", "value": 13000, "default": True}


def test_wrong_answers_are_refused_whole():
    a = Advisor("ev", EV)
    s = a.start("s1", {})
    problems = a.answer(s, {"budget": "b30_40", "km_per_year": "lots", "colour": "red"})
    assert problems == ["'lots' is not an option of 'km_per_year'", "unknown question 'colour'"]
    assert s.answers == {}
