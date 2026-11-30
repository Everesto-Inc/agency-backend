"""Admin → Data routes: review queue, approve/reject, facts of one item with the current value marked, queue."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from agency_edge_gateway import routes_data as rd
from agency_platform.catalog import Fact, FactStatus, SourceKind
from agency_platform.errors import NotFoundError

ADMIN = SimpleNamespace(id="a1", email="admin@example.com")
NOW = datetime.now(UTC)


def fact(i, value, kind, status, field="body_type"):
    return Fact("ev", "kia|ev6", field, value, kind, kind.value, f"https://{kind.value}.example/{i}", NOW,
                NOW + timedelta(days=30), status, quote=f"says {value}", id=i)


class Facts:
    rows = [fact(1, "suv", SourceKind.OFFICIAL, FactStatus.VERIFIED), fact(2, "suv", SourceKind.WEB, FactStatus.VERIFIED),
            fact(3, "KR", SourceKind.OPEN_DATA, FactStatus.NEEDS_REVIEW, "factory_country")]
    reviewed: list = []

    def __init__(self, _db):
        pass

    async def needs_review(self, domain, limit):
        return [f for f in Facts.rows if f.status is FactStatus.NEEDS_REVIEW][:limit]

    async def review(self, fact_id, status, by):
        Facts.reviewed.append((fact_id, status, by))
        return any(f.id == fact_id for f in Facts.rows)

    async def facts(self, domain, entities):
        return [f for f in Facts.rows if f.entity in entities]


class Queue:
    enqueued: list = []

    def __init__(self, _db):
        pass

    async def counts(self):
        return {"queued": 3, "done": 10}

    async def enqueue(self, domain, entity, field, reason):
        Queue.enqueued.append((domain, entity, field, reason))


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    monkeypatch.setattr(rd, "CatalogFactRepository", Facts)
    monkeypatch.setattr(rd, "EnrichmentQueueRepository", Queue)
    monkeypatch.setattr(rd, "get_db", lambda: None)
    Facts.reviewed, Queue.enqueued = [], []


async def test_review_list_and_decisions():
    [waiting] = await rd.review_list(ADMIN, domain="ev", limit=50)
    assert (waiting.id, waiting.value, waiting.quote) == (3, "KR", "says KR")
    out = await rd.review_fact(rd.ReviewBody(decision="verified"), ADMIN, fact_id=3)
    assert out.status == "verified" and Facts.reviewed == [(3, FactStatus.VERIFIED, "admin@example.com")]
    with pytest.raises(NotFoundError):
        await rd.review_fact(rd.ReviewBody(decision="rejected"), ADMIN, fact_id=99)


async def test_facts_of_one_item_mark_the_value_in_use():
    got = await rd.facts_of(ADMIN, domain="ev", entity="Kia|EV6")          # normalised like the catalogue
    current = {(f.field, f.id) for f in got if f.current}
    assert current == {("body_type", 1)}                                    # official beats web; KR not reviewed


async def test_queue_and_manual_lookup():
    assert (await rd.queue_counts(ADMIN)).counts == {"queued": 3, "done": 10}
    out = await rd.enqueue(rd.EnqueueBody(domain="ev", entity="Kia|EV3", field="price_fr"), ADMIN)
    assert out.entity == "kia|ev3" and Queue.enqueued == [("ev", "kia|ev3", "price_fr", "manual")]
