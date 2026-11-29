"""EV tools: deterministic calculators and catalogue search (the agent around them: test_crew.py)."""

import pytest

from ev_research import repository as repo
from ev_research import tools

CATALOG = [
    {"make": "Volkswagen", "model": "ID.3", "variant": "Pro S", "release_year": 2024, "usable_battery_kwh": 77.0,
     "consumption_kwh_100km": 16.0, "est_range_km": 481, "dc_max_kw": 175.0, "ac_max_kw": 11.0,
     "charging_curve": [{"percentage": 0, "power": 150}, {"percentage": 50, "power": 150}, {"percentage": 80, "power": 75}]},
    {"make": "Kia", "model": "EV6", "variant": "Long Range", "release_year": 2024, "usable_battery_kwh": 80.0,
     "consumption_kwh_100km": 17.8, "est_range_km": 449, "dc_max_kw": 263.0, "ac_max_kw": 11.0, "charging_curve": []},
    {"make": "Dacia", "model": "Spring", "variant": "", "release_year": 2024, "usable_battery_kwh": 25.0,
     "consumption_kwh_100km": 15.2, "est_range_km": 164, "dc_max_kw": 34.0, "ac_max_kw": 7.0, "charging_curve": []},
]


@pytest.fixture(autouse=True)
def catalog(monkeypatch):
    async def rows():
        return CATALOG
    monkeypatch.setattr(repo, "catalog_rows", rows)


def test_running_costs_are_exact():
    out = tools.running_costs(16.0, 15000, 0.3618, ice_l_100km=7.0, fuel_eur_l=1.964)
    assert out["ev"] == {"kwh_per_year": 2400, "cost_per_year": 868.32, "cost_per_month": 72.36, "cost_per_100km": 5.79}
    assert out["fuel_car"]["cost_per_year"] == 2062.2 and out["ev_saves_per_year"] == 1193.88


def test_charging_minutes_follow_the_curve_and_the_charger():
    curve = CATALOG[0]["charging_curve"]
    fast = tools.charging_minutes(77.0, curve, 10, 80)
    slow = tools.charging_minutes(77.0, curve, 10, 80, charger_kw=50)
    assert 20 < fast < 35 and slow > fast                     # 150 kW to 50 %, tapering to 75 kW at 80 %
    assert tools.charging_minutes(25.0, [], 10, 80, dc_max_kw=34) == round(25 * 0.70 / 34 * 60)
    assert tools.charging_minutes(77.0, curve, 80, 10) is None


async def test_search_catalog_filters_and_ranks():
    out = await tools.search_catalog(min_dc_kw=100, sort_by="dc_power")
    assert [r["vehicle"] for r in out["results"]] == ["Kia EV6 Long Range", "Volkswagen ID.3 Pro S"]
    assert (await tools.search_catalog(make="VW"))["matches"] == 1
    assert "Open EV Data" in out["source"] and "estimate" in out["note"]


async def test_charging_time_tool_uses_the_catalogue():
    out = await tools.charging_time("VW", "ID.3", 10, 80)
    assert out["found"] and out["method"] == "along the car's charging curve" and out["minutes"] > 0
    assert (await tools.charging_time("Tesla", "Model 3"))["found"] is False
