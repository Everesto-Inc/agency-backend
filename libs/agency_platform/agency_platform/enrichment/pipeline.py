"""The enrichment pipeline (Template Method): queue item → field spec → sources in order → verifier chain →
approval rule → fact store. Depends only on small protocols (Dependency Inversion), so stores and sources are
swappable — the real MySQL repositories in production, in-memory fakes in tests.

Per item:  for each source (spec order, then web): candidates → verify → approve → save
           stop at the first VERIFIED fact; a fact waiting for review lets the next source try to confirm it.
"""
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

from agency_platform.catalog.facts import Fact, FactStatus
from agency_platform.enrichment.approval import RULES
from agency_platform.enrichment.model import Candidate, LookupRequest
from agency_platform.enrichment.sources import FactSource
from agency_platform.enrichment.spec import FieldSpec
from agency_platform.enrichment.verify import DEFAULT_CHAIN, Verifier, verify
from agency_platform.repositories.enrichment_queue import QueueItem

logger = logging.getLogger(__name__)


class FactStore(Protocol):
    async def save(self, f: Fact) -> int: ...
    async def facts(self, domain: str, entities: Sequence[str], fields: Sequence[str] | None = None) -> list[Fact]: ...
    async def review(self, fact_id: int, status: FactStatus, by: str) -> bool: ...


class QueueStore(Protocol):
    async def claim(self, limit: int, domain: str | None = None) -> list[QueueItem]: ...
    async def finish(self, item_id: int, ok: bool, error: str | None = None) -> None: ...
    async def release_stale(self, older_than_minutes: int = 30) -> int: ...


Hints = Callable[[str], dict[str, str]]
OnReject = Callable[[LookupRequest, Candidate, str], Awaitable[None]]


def split_hints(entity: str) -> dict[str, str]:
    """Default: 'kia|ev3' → {'make': 'kia', 'model': 'ev3'} (more parts: part3, part4…)."""
    names = ["make", "model"]
    return {(names[i] if i < len(names) else f"part{i + 1}"): p for i, p in enumerate(entity.split("|"))}


async def _no_reject(req: LookupRequest, c: Candidate, reason: str) -> None:  # NOSONAR python:S7503 — async interface: the caller awaits it
    return None


@dataclass
class ItemResult:
    entity: str
    field: str
    saved: list[FactStatus] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def verified(self) -> bool:
        return FactStatus.VERIFIED in self.saved


@dataclass
class RunReport:
    items: list[ItemResult] = field(default_factory=list)

    @property
    def verified(self) -> int:
        return sum(1 for i in self.items if i.verified)

    @property
    def needs_review(self) -> int:
        return sum(1 for i in self.items if not i.verified and FactStatus.NEEDS_REVIEW in i.saved)

    @property
    def failed(self) -> int:
        return sum(1 for i in self.items if not i.saved)


class EnrichmentPipeline:
    def __init__(self, domain: str, specs: Mapping[str, FieldSpec], sources: Mapping[str, FactSource],
                 facts: FactStore, queue: QueueStore, *, hints: Hints = split_hints,
                 chain: Sequence[Verifier] = DEFAULT_CHAIN, on_reject: OnReject = _no_reject,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), reviewer: str = "system") -> None:
        self.domain, self._specs, self._sources = domain, specs, sources
        self._facts, self._queue, self._hints, self._chain = facts, queue, hints, chain
        self._on_reject, self._clock, self._reviewer = on_reject, clock, reviewer

    async def run(self, limit: int) -> RunReport:
        """Process up to `limit` queued items of this domain."""
        await self._queue.release_stale()
        report = RunReport()
        for item in await self._queue.claim(limit, domain=self.domain):
            result = await self.enrich(item)
            report.items.append(result)
            await self._queue.finish(item.id, ok=bool(result.saved), error=result.error)
        return report

    async def enrich(self, item: QueueItem) -> ItemResult:
        result = ItemResult(item.entity, item.field)
        spec = self._specs.get(item.field)
        if spec is None:
            result.error = f"no field spec for '{item.field}'"
            return result
        req = LookupRequest(self.domain, item.entity, item.field, self._hints(item.entity))
        for source_id in spec.source_order():
            source = self._sources.get(source_id)
            if source is None:
                result.rejected.append(f"{source_id}: source not configured")
                continue
            try:
                candidates = await source.fetch(req, spec)
            except Exception as exc:                 # one broken source never stops the others
                logger.warning("enrichment source failed", extra={"source": source_id, "field": item.field},
                               exc_info=True)
                result.rejected.append(f"{source_id}: {type(exc).__name__}")
                continue
            for c in candidates:
                await self._consider(req, spec, c, result)
                if result.verified:
                    return result
        if not result.saved:
            result.error = "; ".join(result.rejected)[:500] or "no source had a value"
        return result

    async def _consider(self, req: LookupRequest, spec: FieldSpec, c: Candidate, result: ItemResult) -> None:
        verdict = verify(c, spec, self._chain)
        if not verdict.ok:
            result.rejected.append(f"{c.source_name}: {verdict.reason}")
            await self._on_reject(req, c, verdict.reason)
            return
        c = verdict.candidate
        stored = await self._facts.facts(self.domain, [req.entity], [req.field])
        decision = RULES[spec.approval].decide(c, stored)
        await self._facts.save(self._to_fact(req, spec, c, decision.status))
        for fact_id in decision.promote:
            await self._facts.review(fact_id, FactStatus.VERIFIED, f"{self._reviewer}: {decision.why}")
        result.saved.append(decision.status)

    def _to_fact(self, req: LookupRequest, spec: FieldSpec, c: Candidate, status: FactStatus) -> Fact:
        return Fact(domain=self.domain, entity=req.entity, field=req.field, value=c.value, unit=c.unit or spec.unit,
                    source_kind=c.source_kind, source_name=c.source_name, source_url=c.source_url,
                    quote=c.quote[:1000], retrieved_at=c.retrieved_at,
                    valid_until=c.retrieved_at + timedelta(days=spec.valid_days), status=status)
