"""Fact sources (Strategy). Every source answers a LookupRequest with Candidates (value + quote + where from).

    FactSource         the protocol the pipeline depends on (open data, official lists… live in the domains)
    WebLookupSource    search only the field's allowed sites → read pages → extract value + exact quote
      ├─ Search        anything with .search(query, max_results, include_domains)  (agency_platform WebSearch)
      ├─ PageFetcher   address → (final address, HTML)   SafePageFetcher = SSRF-safe download
      └─ ValueExtractor page text → value + quote         LlmValueExtractor = the cheap model, task 'extraction'
"""
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from agency_platform.catalog.facts import SourceKind
from agency_platform.config.prompts import PromptStore
from agency_platform.enrichment.model import Candidate, LookupRequest
from agency_platform.enrichment.spec import FieldSpec
from agency_platform.errors import AppError
from agency_platform.security.content import UNTRUSTED_DATA_RULES, fence_untrusted
from agency_platform.security.ssrf import UnsafeURLError, safe_fetch
from agency_platform.tools.pages import visible_text

logger = logging.getLogger(__name__)

PAGE_CHARS = 12_000


class FactSource(Protocol):
    id: str

    async def fetch(self, req: LookupRequest, spec: FieldSpec) -> list[Candidate]: ...


class Search(Protocol):
    async def search(self, query: str, *, max_results: int = 5, include_domains: list[str] | None = None,
                     **kw: Any) -> list[Any]: ...


class PageFetcher(Protocol):
    async def fetch(self, url: str) -> tuple[str, str] | None: ...


class Extracted(BaseModel):
    found: bool = False
    value: str | float | int | bool | None = None
    quote: str = ""


class ValueExtractor(Protocol):
    async def extract(self, req: LookupRequest, spec: FieldSpec, page_text: str, url: str) -> Extracted: ...


def domain_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def site_kind(url: str, sites: dict[str, SourceKind]) -> SourceKind | None:
    """Pure: the kind of an allowed site (a sub-domain counts), None if not allowed."""
    d = domain_of(url)
    return next((k for s, k in sites.items() if d == s or d.endswith("." + s)), None)


class SafePageFetcher:
    def __init__(self, http: httpx.AsyncClient, timeout_s: float = 12, max_bytes: int = 1_500_000) -> None:
        self._http, self._timeout, self._max = http, timeout_s, max_bytes

    async def fetch(self, url: str) -> tuple[str, str] | None:
        try:
            page = await safe_fetch(url, client=self._http, max_bytes=self._max, timeout_s=self._timeout)
        except UnsafeURLError:
            return None
        except Exception as exc:
            logger.info("enrichment fetch failed", extra={"url": url, "error": type(exc).__name__})
            return None
        if page.status_code != 200 or "html" not in page.content_type:
            return None
        return page.url, page.text


class LlmValueExtractor:
    """The cheap model reads one page and returns the value + the exact sentence it came from."""

    def __init__(self, llm: Any, prompts: PromptStore) -> None:
        self._llm, self._prompts = llm, prompts

    async def extract(self, req: LookupRequest, spec: FieldSpec, page_text: str, url: str) -> Extracted:
        p = self._prompts.get("enrichment", "extract")
        if spec.type == "choice":
            allowed = ", ".join(f"{k} ({', '.join(w)})" if w else k for k, w in spec.choices.items())
        else:
            allowed = spec.type + (f" in {spec.unit}" if spec.unit else "")
        system = p.system.format(field=req.field, description=spec.description, allowed=allowed,
                                 item=req.label(), untrusted_rules=UNTRUSTED_DATA_RULES)
        try:
            return await self._llm.structured(
                [{"role": "system", "content": system},
                 {"role": "user", "content": fence_untrusted(page_text, url)}],
                Extracted, task="extraction", prompt=p, max_escalations=0)
        except AppError:
            return Extracted()


class WebLookupSource:
    id = "web"

    def __init__(self, search: Search, fetcher: PageFetcher, extractor: ValueExtractor,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._search, self._fetcher, self._extractor, self._clock = search, fetcher, extractor, clock

    async def fetch(self, req: LookupRequest, spec: FieldSpec) -> list[Candidate]:
        web = spec.web
        if web is None:
            return []
        query = f"{req.label()} {web.search_hint}".strip()
        try:
            results = await self._search.search(query, max_results=web.max_pages * 2,
                                                include_domains=list(web.sites))
        except AppError as exc:
            logger.info("enrichment search failed", extra={"field": req.field, "error": exc.code})
            return []
        out: list[Candidate] = []
        for url in [r.url for r in results if site_kind(r.url, web.sites)][: web.max_pages]:
            page = await self._fetcher.fetch(url)
            if page is None:
                continue
            final_url, html = page
            kind = site_kind(final_url, web.sites)
            if kind is None:                       # redirected off the allowed sites
                continue
            text = visible_text(html, PAGE_CHARS)
            ex = await self._extractor.extract(req, spec, text, final_url)
            if ex.found and ex.value is not None:
                out.append(Candidate(value=ex.value, quote=ex.quote, source_kind=kind,
                                     source_name=domain_of(final_url), source_url=final_url,
                                     retrieved_at=self._clock(), unit=spec.unit, page_text=text))
        return out
