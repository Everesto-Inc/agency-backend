"""Catalogue facts and demand categories — pure logic (the SQL is tested in test_mysql_integration.py)."""
from datetime import UTC, date, datetime, timedelta

import pytest

from agency_platform.catalog import (
    Fact,
    FactStatus,
    SourceKind,
    category,
    current,
    current_values,
    entity_key,
    week_start,
)

NOW = datetime(2026, 11, 29, 12, tzinfo=UTC)


def fact(value, kind=SourceKind.WEB, status=FactStatus.VERIFIED, days_old=1, valid_days=30, entity="kia|ev3",
         field="body_type", url=None):
    got = NOW - timedelta(days=days_old)
    return Fact("ev", entity, field, value, kind, kind.value, url or f"https://{kind.value}.example/{value}", got,
                got + timedelta(days=valid_days), status)


def test_entity_key_has_one_spelling_per_thing():
    assert entity_key("Kia", "EV3  GT-Line") == "kia|ev3 gt-line"
    assert entity_key("Citroën", "ë-C3") == entity_key("CITROEN", "e-C3") == "citroen|e-c3"
    assert entity_key("Renault", "", "5 E-Tech") == "renault|5 e-tech"
    with pytest.raises(ValueError):
        entity_key("", "  ")


def test_current_prefers_trusted_verified_unexpired_facts():
    web_new = fact("crossover", SourceKind.WEB, days_old=1)
    open_old = fact("SUV", SourceKind.OPEN_DATA, days_old=200, valid_days=365)
    assert current([web_new, open_old], NOW) is open_old                      # more trusted beats newer
    maker_a = fact("SUV", SourceKind.MAKER, days_old=10)
    maker_b = fact("compact SUV", SourceKind.MAKER, days_old=2)
    assert current([maker_a, maker_b], NOW) is maker_b                         # same trust → newest
    assert current([fact("SUV", status=FactStatus.NEEDS_REVIEW)], NOW) is None  # not reviewed → not used
    assert current([fact("SUV", status=FactStatus.REJECTED)], NOW) is None
    assert current([fact("SUV", days_old=40, valid_days=30)], NOW) is None     # expired
    assert current([], NOW) is None


def test_current_values_groups_by_entity_and_field():
    facts = [fact("SUV", entity="kia|ev3"), fact(5, entity="kia|ev3", field="seats"),
             fact("hatchback", entity="renault|5"), fact("x", entity="renault|5", field="seats",
                                                           status=FactStatus.NEEDS_REVIEW)]
    got = current_values(facts, NOW)
    assert {k: f.value for k, f in got.items()} == {("kia|ev3", "body_type"): "SUV", ("kia|ev3", "seats"): 5,
                                                    ("renault|5", "body_type"): "hatchback"}


def test_demand_labels_and_weeks():
    assert category("ev", ["budget <30k", "", " FR ", "SUV"]) == "ev · budget <30k · FR · SUV"
    assert len(category("ev", ["x" * 300])) == 200
    assert week_start(date(2026, 11, 29)) == date(2026, 11, 23)                # Sunday → that week's Monday
    assert week_start(datetime(2026, 11, 23, 23, tzinfo=UTC)) == date(2026, 11, 23)
