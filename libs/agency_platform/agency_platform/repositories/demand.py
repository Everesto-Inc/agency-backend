"""demand_stats: anonymous weekly counts of what people look for (no user id)."""
from datetime import UTC, datetime
from typing import Any

from agency_platform.catalog.demand import week_start
from agency_platform.db import Database


class DemandStatsRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def bump(self, domain: str, category: str, at: datetime | None = None) -> None:
        await self._db.execute(
            """INSERT INTO demand_stats (week, domain, category, count) VALUES (%s, %s, %s, 1)
               ON DUPLICATE KEY UPDATE count = count + 1""",
            (week_start(at or datetime.now(UTC)), domain, category[:200]))

    async def top(self, domain: str, weeks: int = 4, limit: int = 20) -> list[dict[str, Any]]:
        """Most-asked categories over the last `weeks` weeks."""
        return await self._db.fetch(
            """SELECT category, SUM(count) AS count FROM demand_stats
               WHERE domain = %s AND week >= UTC_DATE() - INTERVAL %s WEEK
               GROUP BY category ORDER BY count DESC, category LIMIT %s""",
            (domain, weeks, limit))
