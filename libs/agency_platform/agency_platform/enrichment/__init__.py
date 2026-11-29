"""Data enrichment: fill missing catalogue facts with proof (docs/systems/enrichment.md).

    spec       FieldSpec / EnrichmentConfig — per field: sources, web lookup, approval, validity (Registry)
    sources    FactSource protocol, WebLookupSource (+ SafePageFetcher, LlmValueExtractor)        (Strategy)
    verify     NormalizeValue → WithinRange → QuoteSupportsValue → QuoteOnPage       (Chain of Responsibility)
    approval   auto · official_or_maker · two_sources_agree · never                                 (Strategy)
    pipeline   EnrichmentPipeline: queue → spec → sources → verify → approve → store         (Template Method)
"""
from agency_platform.enrichment.model import Candidate, LookupRequest, Verdict
from agency_platform.enrichment.pipeline import EnrichmentPipeline, ItemResult, RunReport, split_hints
from agency_platform.enrichment.sources import (
    Extracted,
    FactSource,
    LlmValueExtractor,
    SafePageFetcher,
    WebLookupSource,
)
from agency_platform.enrichment.spec import EnrichmentConfig, FieldSpec, WebLookup
from agency_platform.enrichment.verify import DEFAULT_CHAIN, verify

__all__ = ["DEFAULT_CHAIN", "Candidate", "EnrichmentConfig", "EnrichmentPipeline", "Extracted", "FactSource",
           "FieldSpec", "ItemResult", "LlmValueExtractor", "LookupRequest", "RunReport", "SafePageFetcher",
           "Verdict", "WebLookup", "WebLookupSource", "split_hints", "verify"]
