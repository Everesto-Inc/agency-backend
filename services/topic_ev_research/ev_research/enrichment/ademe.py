"""ADEME Car Labelling (official, Licence Ouverte 2.0): body type per model, for the models it lists.

The dataset is old (~2022 models), so it is only used for body type — a car's body doesn't change; its price
and the bonus amounts in that file are out of date and never used.
"""
import csv
import io
import time
from collections.abc import Callable
from datetime import UTC, datetime

import httpx

from agency_platform.catalog.facts import SourceKind
from agency_platform.enrichment import Candidate, FieldSpec, LookupRequest
from ev_research.kb import brand_key, model_in

COLUMN = {"body_type": "Carrosserie"}     # field → ADEME column (only fields that don't age)
_TTL_S = 24 * 3600


def parse(data: bytes) -> list[dict[str, str]]:
    """Pure: the electric rows of the CSV (';'-separated, UTF-8 with BOM)."""
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), delimiter=";")
    return [r for r in rows if (r.get("Energie") or "").upper() == "ELECTRIC"]


def matching(rows: list[dict[str, str]], make: str, model: str) -> list[dict[str, str]]:
    """Pure: rows of this make whose model label (or commercial description) contains every word of the model."""
    bk = brand_key(make)
    return [r for r in rows if brand_key(r.get("Marque", "")) == bk
            and (model_in(model, r.get("Libellé modèle", "")) or model_in(model, r.get("Description Commerciale", "")))]


class AdemeSource:
    id = "ademe"

    def __init__(self, http: httpx.AsyncClient, csv_url: str, page_url: str, user_agent: str,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._http, self._csv, self._page, self._ua, self._clock = http, csv_url, page_url, user_agent, clock
        self._rows: list[dict[str, str]] | None = None
        self._loaded = 0.0

    async def _all(self) -> list[dict[str, str]]:
        if self._rows is None or time.monotonic() - self._loaded > _TTL_S:
            r = await self._http.get(self._csv, headers={"User-Agent": self._ua}, timeout=60, follow_redirects=True)
            r.raise_for_status()
            self._rows, self._loaded = parse(r.content), time.monotonic()
        return self._rows

    async def fetch(self, req: LookupRequest, _spec: FieldSpec) -> list[Candidate]:
        column = COLUMN.get(req.field)
        make, model = req.hints.get("make", ""), req.hints.get("model", "")
        if column is None or not make or not model:
            return []
        out: dict[str, Candidate] = {}
        for r in matching(await self._all(), make, model):
            value = (r.get(column) or "").strip()
            if value and value not in out:
                quote = (f"ADEME Car Labelling — {r.get('Marque')} {r.get('Libellé modèle')} "
                         f"({r.get('Description Commerciale')}): {column} {value}")
                out[value] = Candidate(value=value, quote=quote, source_kind=SourceKind.OFFICIAL,
                                       source_name="ADEME Car Labelling",
                                       source_url=f"{self._page}#{req.entity}|{value}", retrieved_at=self._clock())
        return list(out.values())

