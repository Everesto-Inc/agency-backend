"""Data enrichment engine: field specs, verifier chain, approval rules, web lookup, pipeline (no network, no DB)."""
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault("CONFIG_DIR", str(ROOT / "config"))
os.environ.setdefault("PROMPTS_DIR", str(ROOT / "prompts"))

import pytest
from pydantic import ValidationError

from agency_platform.catalog import Fact, FactStatus, SourceKind
from agency_platform.config.prompts import PromptStore
from agency_platform.enrichment import (
    Candidate,
    EnrichmentPipeline,
    Extracted,
    FieldSpec,
    LlmValueExtractor,
    LookupRequest,
    WebLookupSource,
    split_hints,
    verify,
)
from agency_platform.enrichment.approval import RULES
from agency_platform.repositories.enrichment_queue import QueueItem
from agency_platform.testing import FakeLLM
from agency_platform.tools.pages import page_title, visible_text

NOW = datetime(2026, 11, 29, 12, tzinfo=UTC)

BODY = FieldSpec(description="body style", type="choice", sources=["open"], approval="two_sources_agree",
                 choices={"suv": ["SUV", "crossover", "sport utility vehicle"], "hatchback": ["hatchback", "berline"]},
                 web={"sites": {"kia.com": "maker"}, "search_hint": "body style"}, valid_days=365)
PRICE = FieldSpec(description="list price in France", type="money", unit="EUR", min=5000, max=300000,
                  approval="official_or_maker", web={"sites": {"kia.com": "maker", "blog.example": "web"},
                                                     "search_hint": "prix"}, valid_days=30)
SEATS = FieldSpec(description="seats", type="int", min=1, max=9, sources=["open"], approval="auto", valid_days=365)


def cand(value, quote, kind=SourceKind.WEB, url="https://blog.example/a", page=None):
    return Candidate(value, quote, kind, url.split("/")[2], url, NOW, page_text=page)


# ------------------------------------------------------------------ specs
def test_specs_refuse_inconsistent_config():
    with pytest.raises(ValidationError, match="choices"):
        FieldSpec(description="x", type="choice", sources=["a"], valid_days=1)
    with pytest.raises(ValidationError, match="unit"):
        FieldSpec(description="x", type="money", sources=["a"], valid_days=1)
    with pytest.raises(ValidationError, match="at least one source"):
        FieldSpec(description="x", type="int", valid_days=1)
    assert BODY.source_order() == ["open", "web"] and PRICE.source_order() == ["web"]


# ------------------------------------------------------------------ verifier chain
def test_values_are_normalised_by_type():
    assert verify(cand("Crossover", "a compact crossover with 5 seats"), BODY).candidate.value == "suv"
    assert verify(cand("35 990 €", "Prix : 35 990 € TTC"), PRICE).candidate.value == 35990.0
    assert verify(cand("5", "5 seats"), SEATS).candidate.value == 5
    v = verify(cand("van", "a big van"), BODY)
    assert not v.ok and "not one of the choices" in v.reason


def test_the_quote_must_say_the_value_and_be_on_the_page():
    page = "Kia EV3 — Prix : 35 990 € TTC. Autonomie 600 km."
    assert verify(cand(35990, "Prix : 35 990 € TTC", page=page), PRICE).ok
    wrong_number = verify(cand(29990, "Prix : 35 990 € TTC", page=page), PRICE)          # hallucinated value
    assert not wrong_number.ok and "doesn't contain" in wrong_number.reason
    invented_quote = verify(cand(29990, "Prix : 29 990 € TTC", page=page), PRICE)        # invented quote
    assert not invented_quote.ok and "not on the page" in invented_quote.reason
    assert not verify(cand(35990, "", page=page), PRICE).ok                               # no quote at all
    assert "outside" in verify(cand(99, "only 99 €"), PRICE).reason                       # nonsense range


def test_choice_words_are_matched_as_words():
    assert verify(cand("SUV", "The EV3 is an SUV."), BODY).ok
    assert not verify(cand("SUV", "SUVs are popular; this one is a hatchback"), BODY).ok   # 'SUVs' ≠ the word 'SUV'


# ------------------------------------------------------------------ approval rules
def stored(value, url, status=FactStatus.NEEDS_REVIEW, id_=1):
    return Fact("ev", "kia|ev3", "body_type", value, SourceKind.WEB, "x", url, NOW, NOW + timedelta(days=9), status,
                id=id_)


def test_approval_rules():
    c = cand("suv", "an SUV", url="https://kia.com/ev3")
    assert RULES["auto"].decide(c, []).status is FactStatus.VERIFIED
    assert RULES["never"].decide(c, []).status is FactStatus.NEEDS_REVIEW
    assert RULES["official_or_maker"].decide(cand(1, "1", SourceKind.MAKER), []).status is FactStatus.VERIFIED
    assert RULES["official_or_maker"].decide(cand(1, "1", SourceKind.WEB), []).status is FactStatus.NEEDS_REVIEW
    two = RULES["two_sources_agree"]
    assert two.decide(c, []).status is FactStatus.NEEDS_REVIEW
    agree = two.decide(c, [stored("suv", "https://wiki.example/1", id_=7)])
    assert agree.status is FactStatus.VERIFIED and agree.promote == [7]
    assert two.decide(c, [stored("suv", "https://kia.com/ev3")]).status is FactStatus.NEEDS_REVIEW    # same source
    assert two.decide(c, [stored("suv", "https://w/1", FactStatus.REJECTED)]).status is FactStatus.NEEDS_REVIEW


# ------------------------------------------------------------------ web lookup
class FakeSearch:
    def __init__(self, urls):
        self.urls, self.calls = urls, []

    async def search(self, query, *, max_results=5, include_domains=None, **kw):
        self.calls.append((query, include_domains))
        return [type("R", (), {"url": u})() for u in self.urls]


class FakeFetcher:
    def __init__(self, pages):
        self.pages = pages

    async def fetch(self, url):
        return (url, self.pages[url]) if url in self.pages else None


class FakeExtractor:
    async def extract(self, req, spec, page_text, url):
        return Extracted(found="35 990" in page_text, value="35 990 €", quote="Prix : 35 990 € TTC")


PAGE = "<html><head><title>Kia EV3</title><script>x=1</script></head><body><p>Kia EV3</p><p>Prix : 35 990 € TTC</p></body></html>"


async def test_web_lookup_reads_only_allowed_sites_and_keeps_the_page_for_checking():
    search = FakeSearch(["https://www.kia.com/fr/ev3", "https://evil.example/ev3", "https://blog.example/x"])
    src = WebLookupSource(search, FakeFetcher({"https://www.kia.com/fr/ev3": PAGE}), FakeExtractor(), clock=lambda: NOW)
    got = await src.fetch(LookupRequest("ev", "kia|ev3", "price_fr", {"make": "Kia", "model": "EV3"}), PRICE)
    assert search.calls == [("Kia EV3 prix", ["kia.com", "blog.example"])]
    assert len(got) == 1 and got[0].source_kind is SourceKind.MAKER and got[0].source_name == "kia.com"
    assert "<script>" not in got[0].page_text and "Prix : 35 990 € TTC" in got[0].page_text
    assert verify(got[0], PRICE).ok


async def test_llm_extractor_shows_the_field_and_fences_the_page():
    llm = FakeLLM({"extraction": {"found": True, "value": "SUV", "quote": "an SUV"}})
    ex = await LlmValueExtractor(llm, PromptStore(ROOT / "prompts")).extract(
        LookupRequest("ev", "kia|ev3", "body_type", {"make": "Kia", "model": "EV3"}), BODY, "It is an SUV.", "https://kia.com")
    assert ex.found and ex.value == "SUV"
    system, user = llm.calls[0]["messages"]
    assert "Kia EV3" in system["content"] and "suv (SUV, crossover" in system["content"]
    assert "It is an SUV." in user["content"] and "kia.com" in user["content"]


def test_pages_helpers():
    assert visible_text(PAGE) == "Kia EV3 Prix : 35 990 € TTC" and page_title(PAGE) == "Kia EV3"
    assert visible_text("<p>broken <b>html") == "broken html"


# ------------------------------------------------------------------ pipeline
class MemFacts:
    def __init__(self):
        self.rows: list[Fact] = []
        self.reviews: list[tuple[int, FactStatus, str]] = []

    async def save(self, f):
        f = Fact(**{**f.__dict__, "id": len(self.rows) + 1})
        self.rows.append(f)
        return f.id

    async def facts(self, domain, entities, fields=None):
        return [f for f in self.rows if f.entity in entities and (not fields or f.field in fields)]

    async def review(self, fact_id, status, by):
        self.reviews.append((fact_id, status, by))
        return True


class MemQueue:
    def __init__(self, items):
        self.items, self.finished = items, []

    async def claim(self, limit, domain=None):
        out, self.items = self.items[:limit], self.items[limit:]
        return out

    async def finish(self, item_id, ok, error=None):
        self.finished.append((item_id, ok, error))

    async def release_stale(self, older_than_minutes=30):
        return 0


class ListSource:
    def __init__(self, id_, candidates=None, boom=False):
        self.id, self.candidates, self.boom, self.calls = id_, candidates or [], boom, 0

    async def fetch(self, req, spec):
        self.calls += 1
        if self.boom:
            raise RuntimeError("down")
        return self.candidates


def item(i, field, entity="kia|ev3"):
    return QueueItem(i, "ev", entity, field, "nightly", 1)


async def test_pipeline_stops_at_the_first_verified_fact():
    facts, queue = MemFacts(), MemQueue([item(1, "seats")])
    first = ListSource("open", [cand(5, "5 seats", SourceKind.OPEN_DATA, "https://wikidata.org/Q1")])
    report = await EnrichmentPipeline("ev", {"seats": SEATS}, {"open": first}, facts, queue).run(10)
    assert report.verified == 1 and queue.finished == [(1, True, None)]
    f = facts.rows[0]
    assert (f.value, f.status, f.valid_until - f.retrieved_at) == (5, FactStatus.VERIFIED, timedelta(days=365))


async def test_pipeline_confirms_a_waiting_fact_with_a_second_source():
    facts, queue = MemFacts(), MemQueue([item(1, "body_type")])
    open_data = ListSource("open", [cand("SUV", "body style: SUV", SourceKind.OPEN_DATA, "https://wikidata.org/Q2")])
    web = ListSource("web", [cand("crossover", "a compact crossover", SourceKind.MAKER, "https://kia.com/ev3")])
    report = await EnrichmentPipeline("ev", {"body_type": BODY}, {"open": open_data, "web": web}, facts, queue).run(10)
    assert [f.status for f in facts.rows] == [FactStatus.NEEDS_REVIEW, FactStatus.VERIFIED]   # second agrees
    assert facts.reviews == [(1, FactStatus.VERIFIED, "system: two sources agree")]           # first promoted
    assert report.verified == 1 and web.calls == 1


async def test_pipeline_rejects_bad_candidates_reports_why_and_survives_broken_sources():
    rejected = []

    async def on_reject(req, c, reason):
        rejected.append((c.source_name, reason))
    facts, queue = MemFacts(), MemQueue([item(1, "price_fr"), item(2, "unknown_field")])
    web = ListSource("web", [cand(29990, "Prix : 35 990 € TTC", SourceKind.MAKER, "https://kia.com/ev3",
                                  page="Prix : 35 990 € TTC")])
    report = await EnrichmentPipeline("ev", {"price_fr": PRICE}, {"web": web}, facts, queue,
                                      on_reject=on_reject).run(10)
    assert facts.rows == [] and report.failed == 2
    assert rejected == [("kia.com", "the quote doesn't contain the value")]
    assert queue.finished[0][1] is False and "kia.com: the quote doesn't contain the value" in queue.finished[0][2]
    assert queue.finished[1] == (2, False, "no field spec for 'unknown_field'")
    broken = MemQueue([item(3, "seats")])
    good = ListSource("web", [])
    report = await EnrichmentPipeline("ev", {"seats": SEATS.model_copy(update={"sources": ["open"]})},
                                      {"open": ListSource("open", boom=True), "web": good}, MemFacts(), broken).run(5)
    assert broken.finished == [(3, False, "open: RuntimeError")]


def test_entity_hints():
    assert split_hints("kia|ev3") == {"make": "kia", "model": "ev3"}
    assert split_hints("renault|5|e-tech") == {"make": "renault", "model": "5", "part3": "e-tech"}
