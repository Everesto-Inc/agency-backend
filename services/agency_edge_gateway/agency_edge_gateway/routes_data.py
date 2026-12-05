"""Admin → Data: catalogue facts filled by data enrichment (docs/systems/enrichment.md).

    GET  /api/v1/admin/data/review                 facts waiting for review (oldest first)
    POST /api/v1/admin/data/facts/{id}/review      {decision: verified | rejected}
    GET  /api/v1/admin/data/facts?domain&entity     every fact of one thing, the current one marked
    GET  /api/v1/admin/data/queue                  what the enrichment queue holds, by status
    POST /api/v1/admin/data/enqueue                {domain, entity, field} — look it up at the next run
"""
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, Field

from agency_platform.auth.deps import AdminUser
from agency_platform.catalog import Fact, FactStatus, current_values, entity_key
from agency_platform.db import get_db
from agency_platform.errors import NotFoundError
from agency_platform.repositories import CatalogFactRepository, EnrichmentQueueRepository
from agency_platform.service import openapi

data_router = APIRouter(tags=["Admin: data"], responses=openapi.ADMIN)
DOMAIN = r"^[a-z][a-z_]{1,31}$"
FIELD = r"^[a-z][a-z0-9_]{1,63}$"


class FactOut(BaseModel):
    id: int | None = None
    domain: str
    entity: str
    field: str
    value: Any
    unit: str | None = None
    source_kind: str
    source_name: str
    source_url: str
    quote: str = Field(description="The exact text the value came from")
    retrieved_at: datetime
    valid_until: datetime
    status: str = Field(description="verified · needs_review · rejected")
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    current: bool = Field(False, description="This is the value the assistants use now")


class ReviewBody(BaseModel):
    decision: Literal["verified", "rejected"]


class ReviewResult(BaseModel):
    id: int
    status: str


class EnqueueBody(BaseModel):
    domain: str = Field(..., pattern=DOMAIN, examples=["ev"])
    entity: str = Field(..., min_length=2, max_length=190, examples=["Kia|EV3"],
                        description="parts separated by '|' (make|model); normalised like the catalogue")
    field: str = Field(..., pattern=FIELD, examples=["price_fr"])


class Enqueued(BaseModel):
    domain: str
    entity: str
    field: str


class QueueCounts(BaseModel):
    counts: dict[str, int] = Field(description="queued · running · done · failed")


def _out(f: Fact, current: bool = False) -> FactOut:
    return FactOut(id=f.id, domain=f.domain, entity=f.entity, field=f.field, value=f.value, unit=f.unit,
                   source_kind=f.source_kind.value, source_name=f.source_name, source_url=f.source_url, quote=f.quote,
                   retrieved_at=f.retrieved_at, valid_until=f.valid_until, status=f.status.value,
                   reviewed_by=f.reviewed_by, reviewed_at=f.reviewed_at, current=current)


@data_router.get("/review", summary="Facts waiting for review")
async def review_list(_: AdminUser, domain: Annotated[str | None, Query(pattern=DOMAIN)] = None,
                      limit: Annotated[int, Query(ge=1, le=500)] = 50) -> list[FactOut]:
    """Each with its source, the exact quote and the link — approve what the quote proves, reject the rest."""
    return [_out(f) for f in await CatalogFactRepository(get_db()).needs_review(domain, limit)]


@data_router.post("/facts/{fact_id}/review", summary="Approve or reject a fact", responses=openapi.errors(404))
async def review_fact(body: ReviewBody, admin: AdminUser, fact_id: Annotated[int, Path(ge=1)]) -> ReviewResult:
    """Approved facts are used by the assistants right away; rejected ones are kept so the same source isn't
    trusted again when the next run fetches it."""
    if not await CatalogFactRepository(get_db()).review(fact_id, FactStatus(body.decision), admin.email):
        raise NotFoundError("Fact not found")
    return ReviewResult(id=fact_id, status=body.decision)


@data_router.get("/facts", summary="Every fact of one thing")
async def facts_of(_: AdminUser, domain: Annotated[str, Query(pattern=DOMAIN)],
                   entity: Annotated[str, Query(min_length=2, max_length=190)]) -> list[FactOut]:
    key = entity_key(*entity.split("|"))
    facts = await CatalogFactRepository(get_db()).facts(domain, [key])
    current = {f.id for f in current_values(facts, datetime.now(UTC)).values()}
    return [_out(f, f.id in current) for f in sorted(facts, key=lambda f: (f.field, f.status.value, f.source_name))]


@data_router.get("/queue", summary="The enrichment queue, by status")
async def queue_counts(_: AdminUser) -> QueueCounts:
    return QueueCounts(counts=await EnrichmentQueueRepository(get_db()).counts())


@data_router.post("/enqueue", status_code=202, summary="Look a fact up at the next enrichment run")
async def enqueue(body: EnqueueBody, _: AdminUser) -> Enqueued:
    key = entity_key(*body.entity.split("|"))
    await EnrichmentQueueRepository(get_db()).enqueue(body.domain, key, body.field, "manual")
    return Enqueued(domain=body.domain, entity=key, field=body.field)
