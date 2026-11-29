"""user_preferences: the 'About you' profile — per user × domain × key, deletable by the user."""
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from agency_platform.auth.accounts import canonical_uuid
from agency_platform.db import Database

Source = Literal["form", "chat", "account", "default"]


@dataclass(frozen=True)
class Preference:
    key: str
    value: Any
    source: str
    updated_at: datetime


class PreferenceRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, user_id: str, domain: str) -> dict[str, Preference]:
        rows = await self._db.fetch(
            "SELECT pref_key, value, source, updated_at FROM user_preferences WHERE user_id = %s AND domain = %s",
            (canonical_uuid(user_id), domain))
        return {r["pref_key"]: Preference(r["pref_key"], r["value"], r["source"], r["updated_at"]) for r in rows}

    async def all(self, user_id: str) -> list[tuple[str, Preference]]:
        """Every saved answer of the user, every domain: [(domain, preference)]."""
        rows = await self._db.fetch(
            """SELECT domain, pref_key, value, source, updated_at FROM user_preferences
               WHERE user_id = %s ORDER BY domain, pref_key""", (canonical_uuid(user_id),))
        return [(r["domain"], Preference(r["pref_key"], r["value"], r["source"], r["updated_at"])) for r in rows]

    async def set_many(self, user_id: str, domain: str, values: Mapping[str, Any], source: Source) -> None:
        """Upsert several answers at once. An answer the user gave never gets overwritten by a default."""
        if not values:
            return
        uid = canonical_uuid(user_id)
        await self._db.executemany(
            """INSERT INTO user_preferences (user_id, domain, pref_key, value, source) VALUES (%s, %s, %s, %s, %s)
               AS new ON DUPLICATE KEY UPDATE
                 value = IF(new.source = 'default' AND user_preferences.source <> 'default',
                            user_preferences.value, new.value),
                 source = IF(new.source = 'default' AND user_preferences.source <> 'default',
                             user_preferences.source, new.source)""",
            [(uid, domain, k[:64], json.dumps(v), source) for k, v in values.items()])

    async def delete(self, user_id: str, domain: str | None = None, keys: Sequence[str] | None = None) -> int:
        """Everything (no domain), one domain, or some keys of one domain. Static statements only."""
        uid = canonical_uuid(user_id)
        if domain is None:
            return await self._db.execute("DELETE FROM user_preferences WHERE user_id = %s", (uid,))
        if not keys:
            return await self._db.execute(
                "DELETE FROM user_preferences WHERE user_id = %s AND domain = %s", (uid, domain))
        return await self._db.executemany(
            "DELETE FROM user_preferences WHERE user_id = %s AND domain = %s AND pref_key = %s",
            [(uid, domain, k) for k in keys])
