"""The advisor's I/O around the pure engine (agency_platform.advisor): session in Redis, the user's profile,
candidates per domain, demand stats, and 'look this up' for values the shortlist is missing.

Candidate providers are registered per domain (Open/Closed: a new domain = one provider + its config)."""
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agency_platform.advisor import Advisor, Form, Result, Session
from agency_platform.cache import rkey
from agency_platform.config.registry import advisor
from agency_platform.errors import BadRequestError, NotFoundError

SESSION_TTL_S = 24 * 3600
LOOKUP_FIELDS = {"price_fr", "body_type", "factory_country", "seats"}

Provider = Callable[[Any, datetime], Awaitable[tuple[list[dict[str, Any]], dict[str, Any]]]]


async def ev_candidates(db: Any, now: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from agency_platform.repositories import EvCandidateRepository
    repo = EvCandidateRepository(db)
    country = advisor().domains["ev"].country
    price, source = await repo.electricity_price(country)
    fuel, fuel_source = await repo.fuel_prices(country)
    return await repo.candidates(now, since_year=now.year - 4), {
        "electricity_price_eur_kwh": price, "electricity_source": source,
        **{f"{k}_price_eur_l": v for k, v in fuel.items()}, "fuel_source": fuel_source}

PROVIDERS: dict[str, Provider] = {"ev": ev_candidates}


@dataclass
class Step:
    session: Session
    form: Form | None = None
    result: Result | None = None


class AdvisorService:
    def __init__(self, *, redis: Any, db: Any, prefs: Any, demand: Any, queue: Any,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._redis, self._db, self._prefs, self._demand, self._queue, self._clock = redis, db, prefs, demand, queue, clock

    @staticmethod
    def engine(domain: str) -> Advisor:
        cfg = advisor().domains.get(domain)
        if cfg is None or domain not in PROVIDERS:
            raise NotFoundError(f"No advisor for '{domain}'", available=sorted(set(advisor().domains) & set(PROVIDERS)))
        return Advisor(domain, cfg)

    def _key(self, user_id: str, sid: str) -> str:
        return rkey(f"advisor:{user_id}:{sid}")

    async def _load(self, user_id: str, domain: str, sid: str) -> tuple[Session, dict[str, Any]]:
        raw = await self._redis.get(self._key(user_id, sid))
        if not raw:
            raise NotFoundError("Advisor session not found or expired — start a new one")
        data = json.loads(raw)
        if data["session"]["domain"] != domain:
            raise NotFoundError("Advisor session not found")
        return Session.from_dict(data["session"]), data.get("meta", {})

    async def _save(self, user_id: str, s: Session, meta: Mapping[str, Any]) -> None:
        await self._redis.set(self._key(user_id, s.id), json.dumps({"session": s.to_dict(), "meta": dict(meta)}),
                              ex=SESSION_TTL_S)

    async def start(self, user_id: str, domain: str) -> Step:
        engine = self.engine(domain)
        profile = {k: p.value for k, p in (await self._prefs.get(user_id, domain)).items()}
        s = engine.start(uuid.uuid4().hex, profile)
        return await self._step(user_id, engine, s, {})

    async def get(self, user_id: str, domain: str, sid: str) -> Step:
        s, meta = await self._load(user_id, domain, sid)
        return await self._step(user_id, self.engine(domain), s, meta)

    async def answer(self, user_id: str, domain: str, sid: str, answers: Mapping[str, str], skip: bool) -> Step:
        engine = self.engine(domain)
        s, meta = await self._load(user_id, domain, sid)
        if problems := engine.answer(s, answers):
            raise BadRequestError("Some answers don't fit the questions", problems=problems)
        if skip:
            engine.skip(s)
        given, defaults = engine.profile_values(s, [k for k, src in s.sources.items() if src in ("form", "default")])
        await self._prefs.set_many(user_id, domain, given, "form")
        await self._prefs.set_many(user_id, domain, defaults, "default")
        return await self._step(user_id, engine, s, meta)

    async def _step(self, user_id: str, engine: Advisor, s: Session, meta: dict[str, Any]) -> Step:
        now = self._clock()
        candidates, context = await PROVIDERS[engine.domain](self._db, now)
        form = engine.next_form(s, candidates)
        if form is not None:
            await self._save(user_id, s, meta)
            return Step(s, form=form)
        result = engine.result(s, candidates, context)
        if not meta.get("counted"):                        # once per session: anonymous demand + look-ups
            await self._demand.bump(engine.domain, result.demand_category, now)
            for choice in result.shortlist:
                for field in set(choice.unknown) & LOOKUP_FIELDS:
                    await self._queue.enqueue(engine.domain, choice.entity, field, "user_need")
            meta["counted"] = True
        await self._save(user_id, s, meta)
        return Step(s, result=result)
