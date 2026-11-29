"""enrichment_queue: what still needs looking up — one row per (domain, entity, field)."""
import uuid
from dataclasses import dataclass

from agency_platform.db import Database

PRIORITY = {"user_need": 100, "manual": 80, "expired": 50, "nightly": 10}


@dataclass(frozen=True)
class QueueItem:
    id: int
    domain: str
    entity: str
    field: str
    reason: str
    attempts: int


class EnrichmentQueueRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def enqueue(self, domain: str, entity: str, field: str, reason: str) -> None:
        """Idempotent. A finished item is queued again; a waiting one keeps its place but gets the higher
        priority; a running one is left alone."""
        priority = PRIORITY.get(reason, 0)
        await self._db.execute(
            """INSERT INTO enrichment_queue (domain, entity, field, reason, priority) VALUES (%s, %s, %s, %s, %s) AS new
               ON DUPLICATE KEY UPDATE
                 reason = IF(enrichment_queue.status = 'running', enrichment_queue.reason, new.reason),
                 priority = IF(enrichment_queue.status = 'running', enrichment_queue.priority,
                               GREATEST(IF(enrichment_queue.status = 'queued', enrichment_queue.priority, 0),
                                        new.priority)),
                 requested_at = IF(enrichment_queue.status IN ('done', 'failed'), UTC_TIMESTAMP(6),
                                   enrichment_queue.requested_at),
                 status = IF(enrichment_queue.status = 'running', 'running', 'queued')""",
            (domain, entity[:190], field, reason, priority))

    async def claim(self, limit: int, domain: str | None = None) -> list[QueueItem]:
        """Take up to `limit` waiting items (highest priority, oldest first) — safe with several workers."""
        token = uuid.uuid4().hex
        await self._db.execute(   # one static statement: a NULL domain means "any domain"
            """UPDATE enrichment_queue SET status = 'running', claim_token = %s, claimed_at = UTC_TIMESTAMP(6),
                      attempts = attempts + 1
               WHERE status = 'queued' AND (%s IS NULL OR domain = %s)
               ORDER BY priority DESC, requested_at LIMIT %s""",
            (token, domain, domain, limit))
        rows = await self._db.fetch(
            "SELECT id, domain, entity, field, reason, attempts FROM enrichment_queue WHERE claim_token = %s "
            "AND status = 'running' ORDER BY priority DESC, requested_at", (token,))
        return [QueueItem(**r) for r in rows]

    async def finish(self, item_id: int, ok: bool, error: str | None = None) -> None:
        await self._db.execute(
            """UPDATE enrichment_queue SET status = %s, last_error = %s, finished_at = UTC_TIMESTAMP(6),
                      claim_token = NULL
               WHERE id = %s""", ("done" if ok else "failed", (error or "")[:500] or None, item_id))

    async def release_stale(self, older_than_minutes: int = 30) -> int:
        """Items a crashed worker left 'running' go back to the queue."""
        return await self._db.execute(
            """UPDATE enrichment_queue SET status = 'queued', claim_token = NULL
               WHERE status = 'running' AND claimed_at < UTC_TIMESTAMP(6) - INTERVAL %s MINUTE""",
            (older_than_minutes,))

    async def counts(self) -> dict[str, int]:
        rows = await self._db.fetch("SELECT status, COUNT(*) AS n FROM enrichment_queue GROUP BY status")
        return {r["status"]: int(r["n"]) for r in rows}
