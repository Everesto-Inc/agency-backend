"""catalog_facts: catalogue values with their proof. Selection logic lives in agency_platform.catalog.facts."""
import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from agency_platform.catalog.facts import Fact, FactStatus, SourceKind, current_values
from agency_platform.db import Database, placeholders

_COLS = """id, domain, entity, field, value, unit, source_kind, source_name, source_url, quote, retrieved_at,
           valid_until, status, reviewed_by, reviewed_at"""


def _fact(r: dict[str, Any]) -> Fact:
    return Fact(domain=r["domain"], entity=r["entity"], field=r["field"], value=r["value"], unit=r.get("unit"),
                source_kind=SourceKind(r["source_kind"]), source_name=r["source_name"], source_url=r["source_url"],
                quote=r.get("quote") or "", retrieved_at=r["retrieved_at"], valid_until=r["valid_until"],
                status=FactStatus(r["status"]), id=r["id"], reviewed_by=r.get("reviewed_by"),
                reviewed_at=r.get("reviewed_at"))


class CatalogFactRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def save(self, f: Fact) -> int:
        """Insert, or refresh the same source's fact (same domain, entity, field, source URL).
        A refresh never resurrects a fact an admin rejected."""
        await self._db.execute(
            """INSERT INTO catalog_facts (domain, entity, field, value, unit, source_kind, source_name, source_url,
                      quote, retrieved_at, valid_until, status)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) AS new
                ON DUPLICATE KEY UPDATE
                    value = new.value, unit = new.unit, source_kind = new.source_kind, source_name = new.source_name,
                    quote = new.quote, retrieved_at = new.retrieved_at, valid_until = new.valid_until,
                    status = IF(catalog_facts.status = 'rejected', 'rejected', new.status)""",
            (f.domain, f.entity, f.field, json.dumps(f.value), f.unit, f.source_kind.value, f.source_name[:120],
             f.source_url[:500], f.quote[:1000], f.retrieved_at, f.valid_until, f.status.value))
        return int(await self._db.fetchval(
            "SELECT id FROM catalog_facts WHERE domain = %s AND entity = %s AND field = %s AND source_url = %s",
            (f.domain, f.entity, f.field, f.source_url[:500])) or 0)

    async def facts(self, domain: str, entities: Sequence[str], fields: Sequence[str] | None = None) -> list[Fact]:
        """Every stored fact (any status) for these entities — and fields, if given."""
        if not entities:
            return []
        sql = f"SELECT {_COLS} FROM catalog_facts WHERE domain = %s AND entity IN ({placeholders(len(entities))})"
        args: list[Any] = [domain, *entities]
        if fields:
            sql += f" AND field IN ({placeholders(len(fields))})"
            args += list(fields)
        return [_fact(r) for r in await self._db.fetch(sql, tuple(args))]

    async def current(self, domain: str, entities: Sequence[str], fields: Sequence[str] | None,
                      now: datetime) -> dict[tuple[str, str], Fact]:
        """The value to use per (entity, field): verified, unexpired, most trusted, newest."""
        return current_values(await self.facts(domain, entities, fields), now)

    async def needs_review(self, domain: str | None = None, limit: int = 50) -> list[Fact]:
        sql = f"SELECT {_COLS} FROM catalog_facts WHERE status = 'needs_review'"
        args: tuple[Any, ...] = ()
        if domain:
            sql += " AND domain = %s"
            args = (domain,)
        return [_fact(r) for r in await self._db.fetch(sql + " ORDER BY created_at LIMIT %s", (*args, limit))]

    async def review(self, fact_id: int, status: FactStatus, by: str) -> bool:
        if status is FactStatus.NEEDS_REVIEW:
            raise ValueError("a review decides: verified or rejected")
        return await self._db.execute(
            """UPDATE catalog_facts SET status = %s, reviewed_by = %s, reviewed_at = UTC_TIMESTAMP(6)
               WHERE id = %s""", (status.value, by[:255], fact_id)) == 1

    async def missing(self, domain: str, entities: Sequence[str], fields: Sequence[str],
                      now: datetime) -> list[tuple[str, str]]:
        """(entity, field) pairs with no usable value — what enrichment should look up."""
        have = await self.current(domain, entities, fields, now)
        return [(e, f) for e in entities for f in fields if (e, f) not in have]
