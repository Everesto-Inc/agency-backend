"""EV enrichment runner — wiring only (the engine is agency_platform.enrichment).

    python -m ev_research.enrichment nightly   queue missing fields of the newest catalogue cars, then run a batch
    python -m ev_research.enrichment run       run a batch of what is already queued (e.g. admin / user needs)

CronJob ev-enrichment (nightly). Model calls (web lookups) are billed to the inactive system account
(migration 0018), so they show up in Admin → Usage under its own name.
"""
import argparse
import json
import logging
import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from agency_platform.catalog import entity_key
from agency_platform.enrichment import (
    SYSTEM_USER_ID,
    EnrichmentPipeline,
    FieldSpec,
    LlmValueExtractor,
    RunReport,
    SafePageFetcher,
    WebLookupSource,
    split_hints,
)
from agency_platform.llm.call_token import CallClaims, mint_call_token
from agency_platform.llm.client import ModelGatewayClient
from agency_platform.repositories import CatalogFactRepository, EnrichmentQueueRepository
from agency_platform.security.guardrails import guardrail
from ev_research.enrichment.ademe import AdemeSource
from ev_research.enrichment.wikidata import WikidataSource

logger = logging.getLogger(__name__)
DOMAIN = "ev"


def catalogue_entities(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, str]]:
    """Pure: catalogue rows → {entity key: {"make", "model"}}, newest models first, one per make + model."""
    ordered = sorted(rows, key=lambda r: -(r.get("release_year") or 0))
    out: dict[str, dict[str, str]] = {}
    for r in ordered:
        make, model = str(r.get("make") or "").strip(), str(r.get("model") or "").strip()
        if make and model:
            out.setdefault(entity_key(make, model), {"make": make, "model": model})
    return out


async def queue_nightly(entities: Mapping[str, Mapping[str, str]], fields: Iterable[str], facts, queue,
                        limit: int, now: datetime) -> int:
    """Queue the fields still missing (no usable value) for the first `limit` entities. Returns how many."""
    keys, names = list(entities)[:limit], list(fields)
    if not keys or not names:
        return 0
    missing = await facts.missing(DOMAIN, keys, names, now)
    for entity, field in missing:
        await queue.enqueue(DOMAIN, entity, field, "nightly")
    return len(missing)


async def _on_reject(req, candidate, reason: str) -> None:
    await guardrail("grounding", "dropped", topic="ev_research",
                    detail=f"enrichment {req.field} from {candidate.source_name}: {reason}"[:200])


def build_pipeline(*, specs: Mapping[str, FieldSpec], http: httpx.AsyncClient, llm: Any, prompts: Any, search: Any,
                   sources_cfg: Any, facts, queue, entities: Mapping[str, Mapping[str, str]]) -> EnrichmentPipeline:
    sources = {
        "ademe": AdemeSource(http, sources_cfg.ademe_csv, sources_cfg.ademe_page, sources_cfg.user_agent),
        "wikidata": WikidataSource(http, sources_cfg.wikidata_api, sources_cfg.wikidata_sparql, sources_cfg.user_agent),
        "web": WebLookupSource(search, SafePageFetcher(http), LlmValueExtractor(llm, prompts)),
    }

    def hints(entity: str) -> dict[str, str]:
        return dict(entities.get(entity) or split_hints(entity))     # original spelling for searches

    return EnrichmentPipeline(DOMAIN, specs, sources, facts, queue, hints=hints, on_reject=_on_reject,
                              reviewer="enrichment")


def summary(report: RunReport, queued: int) -> dict[str, Any]:
    return {"queued": queued, "processed": len(report.items), "verified": report.verified,
            "needs_review": report.needs_review, "failed": report.failed,
            "failures": [f"{i.entity}/{i.field}: {i.error}" for i in report.items if i.error][:20]}


async def main(argv: list[str] | None = None) -> int:
    from agency_platform.config.registry import prompt_store
    from agency_platform.db import close_db, get_db, init_db
    from agency_platform.observability.logging import configure_logging
    from agency_platform.tools.search import WebSearch
    from ev_research import repository
    from ev_research.params import params, settings

    args = argparse.ArgumentParser(prog="python -m ev_research.enrichment")
    args.add_argument("mode", choices=["nightly", "run"])
    args.add_argument("--limit", type=int, default=None, help="queue items to process (default: config batch)")
    opts = args.parse_args(argv)
    s, p = settings(), params()
    configure_logging("ev-enrichment", s.log_level, s.log_json)
    cfg = p.enrichment
    if not cfg.fields:
        print(json.dumps({"skipped": "no enrichment fields configured"}))
        return 0
    secret = s.model_gateway_client_secret
    if secret is None:
        raise SystemExit("MODEL_GATEWAY_CLIENT_SECRET is required (web lookups call the cheap model)")
    await init_db(s)
    try:
        db = get_db()
        facts, queue = CatalogFactRepository(db), EnrichmentQueueRepository(db)
        entities = catalogue_entities(await repository.catalog_rows())
        queued = 0
        if opts.mode == "nightly":
            queued = await queue_nightly(entities, cfg.fields, facts, queue, cfg.nightly_entities, datetime.now(UTC))
        async with httpx.AsyncClient(headers={"user-agent": p.enrichment_sources.user_agent}) as http:
            token = mint_call_token(CallClaims(client_id="ev_research", user_id=SYSTEM_USER_ID, plan="internal",
                                               request_id=f"enrich-{uuid.uuid4().hex}"),
                                    secret.get_secret_value(), ttl_s=3600)
            llm = ModelGatewayClient(s.model_gateway_url, token, http)
            key = s.tavily_api_key
            pipeline = build_pipeline(specs=cfg.fields, http=http, llm=llm, prompts=prompt_store(),
                                      search=WebSearch(key.get_secret_value() if key else None, http),
                                      sources_cfg=p.enrichment_sources, facts=facts, queue=queue, entities=entities)
            report = await pipeline.run(opts.limit or cfg.batch)
    finally:
        await close_db()
    out = summary(report, queued)
    logger.info("ev enrichment done", extra={"summary": json.dumps(out)[:2000]})
    print(json.dumps(out, indent=2))
    return 0
