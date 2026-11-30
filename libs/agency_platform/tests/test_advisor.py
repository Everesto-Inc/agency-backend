"""Guided advisor engine: config, filter rules, question picker, the flow, the result (pure, no I/O)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault("CONFIG_DIR", str(ROOT / "config"))
os.environ.setdefault("PROMPTS_DIR", str(ROOT / "prompts"))

import pytest
from pydantic import ValidationError

from agency_platform.advisor import Advisor, DomainConfig, Question, Rule, pick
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
    assert [q.key for q in EV.must_know] == ["current_car", "fuel_spend_month", "car_age", "km_per_year", "daily_km",
                                             "longest_trip", "home_charging", "seats_needed", "payment", "budget",
                                             "budget_month"]
    assert [st.title for st in EV.steps] == ["Your car today", "How you really drive", "How you'd like to pay"]
    with pytest.raises(ValidationError, match="unique"):
        Question(key="x", label="x", field="f", options=[{"id": "a", "label": "A"}, {"id": "a", "label": "B"}])
    with pytest.raises(ValidationError, match="need a field"):
        Question(key="x", label="x", options=[{"id": "a", "label": "A", "rule": {"gte": 1}}, {"id": "b", "label": "B"}])
    with pytest.raises(ValidationError, match="needs a default"):
        Question(key="x", label="x", options=[{"id": "a", "label": "A"}, {"id": "u", "label": "?", "unknown": True}])
    two = [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]
    with pytest.raises(ValidationError, match="not options of"):
        DomainConfig(title="t", country="FR", must_know=[{"key": "p", "label": "p", "options": two},
                                                          {"key": "q", "label": "q", "options": two, "when": {"p": ["z"]}}])
    with pytest.raises(ValidationError, match="asked later"):
        DomainConfig(title="t", country="FR", steps=[{"title": "1"}, {"title": "2"}],
                     must_know=[{"key": "p", "label": "p", "options": two, "step": 2},
                                {"key": "q", "label": "q", "options": two, "when": {"p": ["a"]}}])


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
    assert pick(EV.refine, CARS, {"body_type", "made_in", "fast_charging"}, 0.5) is None
    unknown_factories = [{**c, "factory_country": None} for c in CARS]
    nxt = pick(EV.refine, unknown_factories, {"body_type"}, 0.5)
    assert nxt is None or nxt.question.key != "made_in"         # no factory data → never asked


# ------------------------------------------------------------------ flow
STEP1 = {"current_car": "diesel", "fuel_spend_month": "f150_250", "car_age": "gt10"}
STEP2 = {"km_per_year": "k15_25", "daily_km": "d30_80", "longest_trip": "gt600", "home_charging": "home",
         "seats_needed": "family"}
STEP3 = {"payment": "cash", "budget": "b30_40"}
PRICES = {"electricity_price_eur_kwh": 0.25, "electricity_source": "Eurostat", "diesel_price_eur_l": 1.8,
          "petrol_price_eur_l": 1.85, "fuel_source": "EU Weekly Oil Bulletin"}


def test_three_steps_with_questions_that_depend_on_an_answer():
    a = Advisor("ev", EV)
    s = a.start("s1", {})
    f = a.next_form(s, CARS)
    assert (f.title, f.step, f.steps) == ("Your car today", 1, 3)
    assert [q.key for q in f.questions] == ["current_car", "fuel_spend_month", "car_age"]
    assert f.questions[1].when == {"current_car": ["diesel", "petrol", "hybrid", "phev"]}   # shown once a car is picked
    a.answer(s, {"current_car": "none"})                         # no car today → fuel and age are never asked
    f = a.next_form(s, CARS)
    assert f.step == 2 and "fuel_spend_month" not in [q.key for q in f.questions]
    a.answer(s, STEP2)
    f = a.next_form(s, CARS)
    assert f.step == 3 and [q.key for q in f.questions] == ["payment", "budget", "budget_month"]
    a.answer(s, {"payment": "lease", "budget_month": "m250_400"})
    assert a.next_form(s, CARS) is None or a.next_form(s, CARS).stage == "refine"      # budget (cash) not needed
    r = a.result(s, CARS, PRICES)
    assert any("80×" in x for x in r.assumptions)               # the lease conversion is said
    assert r.switch.fuel is None and r.switch.annual_fuel_eur is None and r.shortlist[0].annual_saving_eur is None


def test_profile_answers_are_not_asked_again():
    a = Advisor("ev", EV)
    s = a.start("s1", {"current_car": {"option": "petrol", "value": {"fuel": "petrol", "l_100km": 6.8}},
                       "km_per_year": {"option": "unknown", "value": 13000, "default": True}})
    assert s.answers == {"current_car": "petrol"} and s.sources == {"current_car": "profile"}
    form = a.next_form(s, CARS)
    assert form.step == 1 and [q.key for q in form.questions] == ["fuel_spend_month", "car_age"]


def test_switch_in_numbers_from_the_monthly_spend():
    a = Advisor("ev", EV)
    s = a.start("s1", {})
    assert a.answer(s, {**STEP1, **STEP2, **STEP3}) == []
    assert a.next_form(s, CARS) is None                         # 600 km+ trips keep only the 6 cars with ≥ 400 km
    r = a.result(s, CARS, PRICES)
    sw = r.switch
    assert (sw.current, sw.fuel, sw.annual_fuel_eur, sw.years) == ("Diesel", "diesel", 2400, 5)   # €200 × 12
    assert sw.litres_per_year == round(2400 / 1.8) and sw.co2_avoided_kg == round(2400 / 1.8 * 2.68)
    assert sw.typical_day == "30–80 km"
    assert any("timing belt" in x or "big repairs" in x for x in sw.insights)          # car over 10 years
    best = r.shortlist[0]                                        # M3: 453 km, 100 kW, 15 kWh/100 km
    energy = round(15.0 * 20000 / 100 * 0.25)
    assert best.annual_energy_eur == energy and best.annual_saving_eur == 2400 - energy
    # 800 km: motorway 0.75 × 453 = 339.75 → first leg 305.8, then 237.8 each → 3 stops; 0.7 × 67.95 kWh / 60 kW
    assert (best.trip.km, best.trip.stops, best.trip.minutes_per_stop) == (800, 3, 50)
    assert best.overnight_km == {"socket": round(2.3 * 10 / 15 * 100), "wallbox": round(7.4 * 10 / 15 * 100)}
    assert any("200 € a month" in x for x in r.assumptions) and any("2.68 kg" in x for x in r.assumptions)
    assert r.candidates_left == 6 and r.shortlist[0].why == ["over 600 km", "€30,000–40,000"]
    assert r.demand_category == "ev · FR · longest_trip=gt600 · budget=b30_40"


def test_fuel_today_is_worked_out_when_the_spend_is_not_known():
    a = Advisor("ev", EV)
    s = a.start("s1", {})
    a.answer(s, {"current_car": "petrol", "fuel_spend_month": "unknown", "car_age": "a5_10", **STEP2, **STEP3,
                 "km_per_year": "k8_15"})
    r = a.result(s, CARS, PRICES)
    litres = 11500 * 6.8 / 100
    assert r.switch.annual_fuel_eur == round(litres * 1.85) and r.switch.co2_avoided_kg == round(litres * 2.31)
    assert any("6.8 L/100 km" in x and "EU Weekly Oil Bulletin" in x for x in r.assumptions)
    assert a.result(s, CARS, {}).switch.annual_fuel_eur is None           # no fuel price → no number, no guess


def test_unknown_values_rank_last_but_are_not_hidden():
    a = Advisor("ev", EV)
    s = a.start("s1", {})
    a.answer(s, {**STEP1, **STEP2, "longest_trip": "lt300", **STEP3, "body_type": "suv"})
    r = a.result(s, CARS, {})
    names = [c.name for c in Advisor("ev", EV.model_copy(update={"shortlist": 10})).result(s, CARS, {}).shortlist]
    assert names[-1] == "Make M5" and r.candidates_left == 6         # no price: kept, ranked last
    assert r.shortlist[0].annual_energy_eur is None                   # no electricity price → no cost, no guess


def test_skip_uses_defaults_and_says_so():
    a = Advisor("ev", EV)
    s = a.start("s1", {})
    a.answer(s, {"current_car": "petrol"})
    a.skip(s)
    assert a.next_form(s, CARS) is None
    assert "budget_month" not in s.answers and s.answers["budget"] == "unknown"   # payment unknown → total budget
    r = a.result(s, CARS, PRICES)
    assert any("13,000 km" in x and "French average" in x for x in r.assumptions)
    assert r.switch.annual_fuel_eur == round(13000 * 6.8 / 100 * 1.85)
    given, defaults = a.profile_values(s, list(s.answers))
    assert defaults["km_per_year"] == {"option": "unknown", "value": 13000, "default": True}
    assert given["current_car"]["option"] == "petrol"


def test_wrong_answers_are_refused_whole():
    a = Advisor("ev", EV)
    s = a.start("s1", {})
    problems = a.answer(s, {"current_car": "diesel", "km_per_year": "lots", "colour": "red"})
    assert problems == ["'lots' is not an option of 'km_per_year'", "unknown question 'colour'"]
    assert s.answers == {}
