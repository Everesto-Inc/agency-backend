"""Wikidata (open data, CC0): body type (the model's 'subclass of' classes) and factory country ('location of
creation' → its country). Coverage is partial — e.g. factories supplying Europe are often missing — so factory
country from here is always reviewed (approval: never) and body type needs a second source to agree.
"""
import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from agency_platform.catalog.facts import SourceKind
from agency_platform.enrichment import Candidate, FieldSpec, LookupRequest
from agency_platform.enrichment.verify import fold
from ev_research.kb import brand_key, model_in

FIELDS = {"body_type", "factory_country"}

SPARQL = """SELECT ?item ?itemLabel ?typeLabel ?mfrLabel ?classLabel ?locLabel ?countryLabel WHERE {{
  VALUES ?item {{ {ids} }}
  OPTIONAL {{ ?item wdt:P31 ?type }}
  OPTIONAL {{ ?item wdt:P176 ?mfr }}
  OPTIONAL {{ ?item wdt:P279 ?class }}
  OPTIONAL {{ ?item wdt:P1071 ?loc . OPTIONAL {{ ?loc wdt:P17 ?country }} }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
}}"""


def best_item(rows: list[dict[str, Any]], make: str, model: str) -> tuple[str, list[dict[str, str]]] | None:
    """Pure: the Wikidata car model matching make + model, with its result rows (flattened SPARQL bindings)."""
    by_item: dict[str, list[dict[str, str]]] = {}
    for r in rows:
        flat = {k: v.get("value", "") for k, v in r.items()}
        by_item.setdefault(flat["item"].rsplit("/", 1)[-1], []).append(flat)
    bk = brand_key(make)
    for qid, rs in by_item.items():
        label = rs[0].get("itemLabel", "")
        is_car = any("car" in fold(x.get("typeLabel", "")) or "automobile" in fold(x.get("typeLabel", "")) for x in rs)
        maker_ok = any(bk and (bk in brand_key(x.get("mfrLabel", "")) or brand_key(x.get("mfrLabel", "")) in bk)
                       for x in rs if x.get("mfrLabel")) or brand_key(label.split(" ")[0]) == bk
        if is_car and maker_ok and model_in(model, label):
            return qid, rs
    return None


def candidates(field: str, qid: str, rows: list[dict[str, str]], spec: FieldSpec, now: datetime) -> list[Candidate]:
    """Pure: the candidates one Wikidata item gives for a field."""
    label = rows[0].get("itemLabel", qid)
    url = f"https://www.wikidata.org/wiki/{qid}"
    out: dict[str, Candidate] = {}
    if field == "body_type":
        words = {fold(w) for ws in spec.choices.values() for w in ws} | {fold(k) for k in spec.choices}
        for cls in {r.get("classLabel", "") for r in rows}:
            if cls and fold(cls) in words:
                out[cls] = Candidate(cls, f"Wikidata {qid} ({label}): subclass of {cls}", SourceKind.OPEN_DATA,
                                     "Wikidata", f"{url}#P279|{cls}", now)
    elif field == "factory_country":
        for r in rows:
            country, loc = r.get("countryLabel", ""), r.get("locLabel", "")
            if country and country not in out:
                out[country] = Candidate(country, f"Wikidata {qid} ({label}): location of creation {loc}, {country}",
                                         SourceKind.OPEN_DATA, "Wikidata", f"{url}#P1071|{country}", now)
    return list(out.values())


class WikidataSource:
    """Polite by design: one lookup per car (both fields share it), at most one request per `min_interval_s`,
    and a 429 'too many requests' waits the time Wikidata asks for (capped) and retries once."""
    id = "wikidata"

    def __init__(self, http: httpx.AsyncClient, api_url: str, sparql_url: str, user_agent: str,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), min_interval_s: float = 1.0,
                 sleep: Callable[[float], Any] = asyncio.sleep) -> None:
        self._http, self._api, self._sparql, self._ua, self._clock = http, api_url, sparql_url, user_agent, clock
        self._interval, self._sleep = min_interval_s, sleep
        self._last = 0.0
        self._cache: dict[tuple[str, str], tuple[str, list[dict[str, str]]] | None] = {}

    async def _get(self, url: str, params: dict[str, Any], accept: str = "application/json") -> Any:
        for attempt in (1, 2):
            wait = self._interval - (time.monotonic() - self._last)
            if wait > 0:
                await self._sleep(wait)
            self._last = time.monotonic()
            r = await self._http.get(url, params=params, headers={"User-Agent": self._ua, "Accept": accept},
                                     timeout=60)
            if r.status_code == 429 and attempt == 1:
                await self._sleep(min(float(r.headers.get("retry-after", "5") or 5), 30.0))
                continue
            r.raise_for_status()
            return r.json()
        return {}

    async def _item(self, make: str, model: str) -> tuple[str, list[dict[str, str]]] | None:
        key = (brand_key(make), model.lower())
        if key not in self._cache:
            found = await self._get(self._api, {"action": "wbsearchentities", "search": f"{make} {model}",
                                                "language": "en", "type": "item", "limit": 7, "format": "json"})
            ids = [x["id"] for x in found.get("search", []) if x.get("id", "").startswith("Q")]
            best = None
            if ids:
                data = await self._get(self._sparql, {"format": "json", "query": SPARQL.format(
                    ids=" ".join(f"wd:{i}" for i in ids))}, "application/sparql-results+json")
                best = best_item(data.get("results", {}).get("bindings", []), make, model)
            self._cache[key] = best
        return self._cache[key]

    async def fetch(self, req: LookupRequest, spec: FieldSpec) -> list[Candidate]:
        make, model = req.hints.get("make", ""), req.hints.get("model", "")
        if req.field not in FIELDS or not make or not model:
            return []
        best = await self._item(make, model)
        return candidates(req.field, *best, spec, self._clock()) if best else []
