"""Read model for the EV advisor: one candidate per car model = the catalogue (range, charging, consumption) +
the current verified facts (price in France, body type, seats, factory country) + the official electricity price.
Read-only; the tables are filled by the EV knowledge base and data enrichment."""
from datetime import datetime
from typing import Any

from agency_platform.catalog.facts import entity_key
from agency_platform.db import Database
from agency_platform.repositories.catalog_facts import CatalogFactRepository

FACT_FIELDS = ("price_fr", "body_type", "seats", "factory_country")
_CHUNK = 400


class EvCandidateRepository:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._facts = CatalogFactRepository(db)

    async def candidates(self, now: datetime, since_year: int) -> list[dict[str, Any]]:
        """Models released since `since_year`. range_km / dc_kw = the best version, consumption = the most
        efficient one (the result says 'up to')."""
        rows = await self._db.fetch(
            """SELECT make, model, MAX(release_year) AS year, MAX(est_range_km) AS range_km, MAX(dc_max_kw) AS dc_kw,
                      MIN(consumption_kwh_100km) AS consumption_kwh_100km
               FROM ev_catalog WHERE release_year >= %s GROUP BY make, model""", (since_year,))
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            key = entity_key(r["make"], r["model"])
            out.setdefault(key, {
                "entity": key, "name": f"{r['make']} {r['model']}", "make": r["make"], "model": r["model"],
                "year": r["year"], "range_km": int(r["range_km"]) if r["range_km"] is not None else None,
                "dc_kw": float(r["dc_kw"]) if r["dc_kw"] is not None else None,
                "consumption_kwh_100km": float(r["consumption_kwh_100km"]) if r["consumption_kwh_100km"] else None,
                **dict.fromkeys(FACT_FIELDS)})
        keys = list(out)
        for i in range(0, len(keys), _CHUNK):
            current = await self._facts.current("ev", keys[i:i + _CHUNK], FACT_FIELDS, now)
            for (entity, field), fact in current.items():
                out[entity][field] = fact.value
        return list(out.values())

    async def fuel_prices(self, country: str) -> tuple[dict[str, float], str | None]:
        """Pump prices (€/L) for petrol and diesel, from the EV knowledge base (EU Weekly Oil Bulletin)."""
        rows = await self._db.fetch(
            """SELECT metric, value, source FROM country_level_info
               WHERE country_code = %s AND currency = 'EUR'
                 AND metric IN ('petrol_price_per_liter', 'diesel_price_per_liter')""", (country,))
        prices = {r["metric"].split("_", 1)[0]: float(r["value"]) for r in rows}
        return prices, next((r.get("source") for r in rows if r.get("source")), None)

    async def electricity_price(self, country: str) -> tuple[float | None, str | None]:
        row = await self._db.fetchrow(
            """SELECT value, source FROM country_level_info
               WHERE country_code = %s AND metric = 'electricity_price_per_kwh' AND currency = 'EUR'""", (country,))
        return (float(row["value"]), row.get("source")) if row else (None, None)
