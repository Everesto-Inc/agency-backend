"""EV catalogue enrichment: ADEME + Wikidata sources, runner wiring, the configured fields (no network, no DB)."""
import os
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault("CONFIG_DIR", str(ROOT / "config"))
os.environ.setdefault("PROMPTS_DIR", str(ROOT / "prompts"))

import httpx

from agency_platform.catalog import FactStatus, SourceKind
from agency_platform.config.prompts import PromptStore
from agency_platform.enrichment import LookupRequest, verify
from agency_platform.repositories.enrichment_queue import QueueItem
from agency_platform.testing import FakeLLM
from ev_research.enrichment import ademe
from ev_research.enrichment.ademe import AdemeSource
from ev_research.enrichment.runner import build_pipeline, catalogue_entities, queue_nightly
from ev_research.enrichment.wikidata import WikidataSource, best_item
from ev_research.params import params

NOW = datetime(2026, 11, 29, tzinfo=UTC)
SPECS = params().enrichment.fields
SRC = params().enrichment_sources

CSV = ("﻿Marque;Libellé modèle;Modèle;Description Commerciale;Energie;Carrosserie;Prix véhicule\n"
       "KIA;EV6;EV6;EV6 77,4kWh 229ch;ELECTRIC;TS TERRAINS/CHEMINS;48990\n"
       "KIA;EV6;EV6;EV6 GT 77,4kWh;ELECTRIC;TS TERRAINS/CHEMINS;66990\n"
       "KIA;NIRO;NIRO;NIRO 1.6 GDI HEV;HYBRIDE;TS TERRAINS/CHEMINS;30000\n"
       "B.M.W.;SERIE X;IX3;iX3 Impressive;ELECTRIC;TS TERRAINS/CHEMINS;70000\n"
       "RENAULT;ZOE;ZOE;ZOE R135;ELECTRIC;BERLINE;32000\n").encode()


def wd(item, label, type_, mfr=None, cls=None, loc=None, country=None):
    row = {"item": {"value": f"http://www.wikidata.org/entity/{item}"}, "itemLabel": {"value": label},
           "typeLabel": {"value": type_}}
    for k, v in {"mfrLabel": mfr, "classLabel": cls, "locLabel": loc, "countryLabel": country}.items():
        if v:
            row[k] = {"value": v}
    return row


EV6_ROWS = [wd("Q1", "Kia EV6", "car model", "Kia", "crossover", "Hwaseong Plant", "South Korea"),
            wd("Q1", "Kia EV6", "car model", "Kia", "electric car", "Hwaseong Plant", "South Korea"),
            wd("Q9", "Kia EV6 GT", "racing car", "Kia")]


class Transport:
    """Serves ADEME + Wikidata like the real APIs; counts calls; can answer 429 once."""
    def __init__(self, throttle_once=False):
        self.calls, self.throttle_once, self.agents = [], throttle_once, set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.host)
        self.agents.add(request.headers.get("user-agent"))
        if request.url.host == "data.ademe.fr":
            return httpx.Response(200, content=CSV)
        if self.throttle_once:
            self.throttle_once = False
            return httpx.Response(429, headers={"retry-after": "2"})
        if request.url.host == "www.wikidata.org":
            return httpx.Response(200, json={"search": [{"id": "Q1"}, {"id": "Q9"}]})
        if request.url.host == "query.wikidata.org":
            return httpx.Response(200, json={"results": {"bindings": EV6_ROWS}})
        return httpx.Response(404)


def req(field, make="Kia", model="EV6"):
    return LookupRequest("ev", f"{make}|{model}".lower(), field, {"make": make, "model": model})


# ------------------------------------------------------------------ ADEME
def test_ademe_keeps_electric_rows_and_matches_brand_aliases():
    rows = ademe.parse(CSV)
    assert [r["Libellé modèle"] for r in rows] == ["EV6", "EV6", "SERIE X", "ZOE"]      # the hybrid is gone
    assert [r["Description Commerciale"] for r in ademe.matching(rows, "BMW", "iX3")] == ["iX3 Impressive"]
    assert ademe.matching(rows, "Kia", "EV3") == []


async def test_ademe_source_gives_body_type_only_with_its_proof():
    src = AdemeSource(httpx.AsyncClient(transport=httpx.MockTransport(Transport())), SRC.ademe_csv, SRC.ademe_page,
                      SRC.user_agent, clock=lambda: NOW)
    [c] = await src.fetch(req("body_type"), SPECS["body_type"])                # two EV6 rows, one body type
    assert (c.value, c.source_kind) == ("TS TERRAINS/CHEMINS", SourceKind.OFFICIAL)
    assert verify(c, SPECS["body_type"]).candidate.value == "suv"
    assert await src.fetch(req("price_fr"), SPECS["price_fr"]) == []             # 2022 prices: never used


# ------------------------------------------------------------------ Wikidata
def test_wikidata_picks_the_car_model_of_the_right_maker():
    qid, rows = best_item(EV6_ROWS, "Kia", "EV6")
    assert qid == "Q1" and len(rows) == 2
    assert best_item(EV6_ROWS, "Hyundai", "EV6") is None


async def test_wikidata_source_is_polite_and_reads_body_type_and_factory_country():
    sleeps = []

    async def sleep(s):
        sleeps.append(s)
    t = Transport(throttle_once=True)
    src = WikidataSource(httpx.AsyncClient(transport=httpx.MockTransport(t)), SRC.wikidata_api, SRC.wikidata_sparql,
                         SRC.user_agent, clock=lambda: NOW, min_interval_s=0, sleep=sleep)
    body = await src.fetch(req("body_type"), SPECS["body_type"])
    country = await src.fetch(req("factory_country"), SPECS["factory_country"])
    assert [c.value for c in body] == ["crossover"]                                 # 'electric car' is not a body
    assert verify(body[0], SPECS["body_type"]).candidate.value == "suv"
    assert [verify(c, SPECS["factory_country"]).candidate.value for c in country] == ["KR"]
    assert sleeps == [2.0]                                                         # waited as Wikidata asked
    assert t.calls.count("query.wikidata.org") == 1                                # both fields: one lookup
    assert t.agents == {SRC.user_agent}
    assert await src.fetch(req("seats"), SPECS["seats"]) == []


# ------------------------------------------------------------------ runner
def test_catalogue_entities_newest_first_one_per_model():
    rows = [{"make": "Kia", "model": "EV6", "release_year": 2021}, {"make": "Kia", "model": "EV3", "release_year": 2024},
            {"make": "Kia", "model": "EV6", "release_year": 2024}, {"make": "", "model": "X"}]
    assert catalogue_entities(rows) == {"kia|ev3": {"make": "Kia", "model": "EV3"},
                                        "kia|ev6": {"make": "Kia", "model": "EV6"}}


class MemFacts:
    def __init__(self):
        self.rows, self.reviews = [], []

    async def save(self, f):
        from agency_platform.catalog import Fact
        f = Fact(**{**f.__dict__, "id": len(self.rows) + 1})
        self.rows.append(f)
        return f.id

    async def facts(self, domain, entities, fields=None):
        return [f for f in self.rows if f.entity in entities and (not fields or f.field in fields)]

    async def review(self, fact_id, status, by):
        self.reviews.append((fact_id, status, by))
        return True

    async def missing(self, domain, entities, fields, now):
        return [(e, f) for e in entities for f in fields]


class MemQueue:
    def __init__(self):
        self.items, self.finished = [], []

    async def enqueue(self, domain, entity, field, reason):
        self.items.append(QueueItem(len(self.items) + 1, domain, entity, field, reason, 0))

    async def claim(self, limit, domain=None):
        out, self.items = self.items[:limit], self.items[limit:]
        return out

    async def finish(self, item_id, ok, error=None):
        self.finished.append((item_id, ok, error))

    async def release_stale(self, older_than_minutes=30):
        return 0


async def test_every_configured_source_exists_and_the_ev6_body_type_is_verified_end_to_end():
    facts, queue = MemFacts(), MemQueue()
    entities = {"kia|ev6": {"make": "Kia", "model": "EV6"}}
    assert await queue_nightly(entities, ["body_type"], facts, queue, 10, NOW) == 1

    class NoSearch:
        async def search(self, *a, **k):
            raise AssertionError("not needed: two open sources already agree")
    http = httpx.AsyncClient(transport=httpx.MockTransport(Transport()))
    pipeline = build_pipeline(specs=SPECS, http=http, llm=FakeLLM({}), prompts=PromptStore(ROOT / "prompts"),
                              search=NoSearch(), sources_cfg=SRC, facts=facts, queue=queue, entities=entities)
    assert set(pipeline._sources) >= {s for spec in SPECS.values() for s in spec.source_order()}
    report = await pipeline.run(10)
    assert report.verified == 1 and queue.finished == [(1, True, None)]
    assert [(f.source_name, f.value, f.status) for f in facts.rows] == [
        ("ADEME Car Labelling", "suv", FactStatus.NEEDS_REVIEW),          # first source alone: waits
        ("Wikidata", "suv", FactStatus.VERIFIED)]                          # second agrees → both verified
    assert facts.reviews == [(1, FactStatus.VERIFIED, "enrichment: two sources agree")]
