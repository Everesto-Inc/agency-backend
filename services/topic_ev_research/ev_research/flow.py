"""EV research as a CrewAI Flow (was a LangGraph state machine — same steps, same rules).

    parse_intent (LLM, low tier) ─router─▶ retrieve (crawl+verify, cached) ─router─▶ calculate (pure Python)
                                │                                         └─▶ (failure) log_run
                                ├─▶ (general question) tool_agent — a CrewAI agent with the EV tools
                                └─▶ (not EV / failure) log_run
        calculate → synthesize (LLM, mid tier, grounded only in state) → pictures → log_run

Never guesses what changes the answer: without a stated country there are no local prices or running
costs (the answer asks for the country); every default it used (model year, km/year) is listed as an
assumption; a car price found for another market is converted to the local currency, never mixed.

Every LLM call goes through the model gateway with a *task* (not a model), so tiering, plan ceilings,
tracking and fallback are uniform. Any failure routes straight to log_run so failed runs are audited too.
The steps are plain async functions (state, deps) → update; the Flow only decides the order.
"""
import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal, TypedDict
from urllib.parse import urlsplit

from crewai.flow.flow import Flow, listen, or_, router, start
from pydantic import BaseModel, PrivateAttr

from agency_platform.agents.base import RunContext
from agency_platform.errors import AppError
from agency_platform.tools.fx import RATE_SOURCE
from agency_platform.tools.images import markdown as images_markdown
from ev_research import calc, repository
from ev_research import crew as ev_crew
from ev_research.params import params
from ev_research.sources import FactSources

Deps = Mapping[str, Any]          # ctx, sources, fx, images — what the steps need


class EVState(TypedDict, total=False):
    query: str
    comparison_mode: str
    country_code: str | None
    annual_mileage_km: int
    vehicle_a: dict[str, Any]
    vehicle_b: dict[str, Any] | None
    fuel_type: str | None
    specs_a: dict[str, Any] | None
    specs_b: dict[str, Any] | None
    electricity_price: dict[str, Any] | None
    fuel_price: dict[str, Any] | None
    cost_a: dict[str, Any] | None
    cost_b: dict[str, Any] | None
    fuel_cost: dict[str, Any] | None
    comparison: dict[str, Any] | None
    analysis: str | None
    wants_images: bool
    pictures: list[dict[str, str]]
    unavailable: list[str]
    assumptions: list[str]
    needs: list[str]
    error: str | None
    out_of_scope: bool
    question_kind: str
    tool_trace: list[dict[str, Any]]


class ParsedIntent(BaseModel):
    # car: one named EV · compare: two EVs / EV vs fuel · general: any other EV question (lists, country costs
    # without a car, charging times, buying advice…) → the tool agent · not_ev: outside EVs
    question_kind: Literal["car", "compare", "general", "not_ev"] = "car"
    comparison_mode: Literal["single", "ev_vs_ev", "ev_vs_fuel"] = "single"
    country_code: str | None = None          # null unless the user said it (this message or the conversation)
    annual_mileage_km: int | None = None
    vehicle_a_make: str | None = None
    vehicle_a_model: str | None = None
    vehicle_a_year: int | None = None
    vehicle_a_year_stated: bool = True
    vehicle_a_trim: str = ""
    vehicle_b_make: str | None = None
    vehicle_b_model: str | None = None
    vehicle_b_year: int | None = None
    fuel_type: Literal["petrol", "diesel"] | None = None
    wants_images: bool = False


def country_of(code: str | None) -> str | None:
    """Pure: a valid ISO alpha-2 code, else None (no country is better than a wrong one)."""
    code = (code or "").strip().upper()
    return code if len(code) == 2 and code.isalpha() else None


def _deps(deps: Deps) -> tuple[RunContext, FactSources]:
    return deps["ctx"], deps["sources"]


async def parse_intent(state: EVState, deps: Deps) -> dict[str, Any]:
    ctx, _ = _deps(deps)
    p = ctx.prompt("parse_intent")
    history = [{"role": m["role"], "content": m["content"]} for m in ctx.history[-4:] if m["role"] in ("user", "assistant")]
    system = p.system + (f"\n\nSummary of the earlier conversation (context only):\n{ctx.summary}" if ctx.summary else "")
    try:
        intent = await ctx.llm.structured(
            [{"role": "system", "content": system}, *history, {"role": "user", "content": state["query"]}],
            ParsedIntent,
            task="intent_parsing",
            prompt=p,
        )
    except AppError as exc:
        return {"error": f"Could not understand the request: {exc.message}"}
    if intent.question_kind == "not_ev" or (intent.vehicle_a_make or "").upper() == "UNKNOWN":
        return {"error": "This assistant answers electric-vehicle questions.", "out_of_scope": True}
    if intent.question_kind == "general" or not (intent.vehicle_a_make and intent.vehicle_a_model):
        # no single named car to look up: the tool agent picks what it needs (catalogue, prices, calculators)
        return {"question_kind": "general", "country_code": country_of(intent.country_code),
                "annual_mileage_km": intent.annual_mileage_km}
    return _named_car_state(intent)


def _named_car_state(intent: ParsedIntent) -> dict[str, Any]:
    """Pure: a question about a named car → the flow state, with every default it assumed spelled out."""
    intent.vehicle_a_year = intent.vehicle_a_year or 2025
    vehicle_b = None
    if intent.comparison_mode == "ev_vs_ev" and intent.vehicle_b_make and intent.vehicle_b_model:
        vehicle_b = {"make": intent.vehicle_b_make, "model": intent.vehicle_b_model,
                     "year": intent.vehicle_b_year or intent.vehicle_a_year, "trim": ""}
    assumptions: list[str] = []
    if intent.comparison_mode == "ev_vs_fuel" and intent.fuel_type is None:
        intent.fuel_type = "petrol"
        assumptions.append("compared with a petrol car (fuel type not given)")
    if not intent.vehicle_a_year_stated:
        assumptions.append(f"model year {intent.vehicle_a_year} (latest — year not given)")
    km = intent.annual_mileage_km or params().assumptions.default_annual_mileage_km
    if not intent.annual_mileage_km:
        assumptions.append(f"{km:,} km per year (default)")
    return {
        "comparison_mode": intent.comparison_mode,
        "country_code": country_of(intent.country_code),
        "annual_mileage_km": km,
        "assumptions": assumptions,
        "wants_images": intent.wants_images,
        "vehicle_a": {"make": intent.vehicle_a_make, "model": intent.vehicle_a_model,
                      "year": intent.vehicle_a_year, "trim": intent.vehicle_a_trim},
        "vehicle_b": vehicle_b,
        "fuel_type": intent.fuel_type,
    }


async def retrieve(state: EVState, deps: Deps) -> dict[str, Any]:
    """All lookups in parallel; each is cache-first."""
    ctx, sources = _deps(deps)
    country = state.get("country_code")
    jobs: dict[str, Any] = {"specs_a": sources.ev_specs(**state["vehicle_a"], ctx=ctx)}
    if state.get("vehicle_b"):
        jobs["specs_b"] = sources.ev_specs(**state["vehicle_b"], ctx=ctx)
    if country:  # local prices only for a country the user gave — never a default country
        jobs["electricity_price"] = sources.country_price(country, "electricity_price_per_kwh", ctx)
        if state.get("comparison_mode") == "ev_vs_fuel":
            jobs["fuel_price"] = sources.country_price(country, f"{state['fuel_type']}_price_per_liter", ctx)

    results = await asyncio.gather(*jobs.values(), return_exceptions=True)
    out: dict[str, Any] = {"unavailable": [], "needs": [] if country else ["country"],
                           "electricity_price": None, "fuel_price": None}
    for key, result in zip(jobs, results, strict=True):
        if isinstance(result, BaseException):
            msg = result.message if isinstance(result, AppError) else type(result).__name__
            if key.startswith("specs"):  # no verified specs -> nothing grounded to say
                return {"error": f"Could not retrieve {key.replace('_', ' ')}: {msg}"}
            # Prices only feed the cost comparison: answer the rest, say what's missing.
            out["unavailable"].append(f"{key.replace('_', ' ')} ({msg})")
            out[key] = None
            continue
        out[key] = result
    await _local_prices(out, deps)
    return out


async def _local_prices(out: dict[str, Any], deps: Deps) -> None:
    """A car price found in another currency → add the local amount (ECB rate); the original is always kept."""
    fx = deps.get("fx")
    local = (out.get("electricity_price") or out.get("fuel_price") or {}).get("currency")
    for key in ("specs_a", "specs_b"):
        specs = out.get(key)
        if not (fx and local and specs and specs.get("base_price") and specs.get("price_currency")):
            continue
        if specs["price_currency"].upper() == local.upper():
            continue
        try:
            amount = await fx.convert(float(specs["base_price"]), specs["price_currency"], local)
        except AppError:
            amount = None
        if amount is not None:
            out[key] = {**specs, "base_price_local": {"amount": amount, "currency": local.upper(), "rate_source": RATE_SOURCE}}


def _ev_side(specs: dict[str, Any] | None, km: float, kwh_price: float | None) -> dict[str, Any] | None:
    """Pure: one EV's yearly energy cost (efficiency stated, else derived from battery / range)."""
    if not specs or kwh_price is None:
        return None
    eff, source = specs.get("efficiency_wh_km"), "stated"
    if eff is None:
        eff, source = calc.derived_efficiency(specs.get("battery_kwh"), specs.get("range_km")), "derived (battery / range)"
    if eff is None:
        return None
    return {**calc.ev_energy_cost(km, kwh_price, eff), "efficiency_wh_km": eff, "efficiency_source": source}


def calculate(state: EVState, deps: Deps | None = None) -> dict[str, Any]:
    km = state["annual_mileage_km"]
    price = state.get("electricity_price")
    kwh_price = float(price["value"]) if price else None
    cost_a, cost_b = _ev_side(state.get("specs_a"), km, kwh_price), _ev_side(state.get("specs_b"), km, kwh_price)
    fuel = None
    if state.get("comparison_mode") == "ev_vs_fuel" and state.get("fuel_price"):
        consumption = params().assumptions.avg_ice_fuel_consumption_l_per_100km
        fuel = {**calc.fuel_cost(km, float(state["fuel_price"]["value"]), consumption),
                "assumed_consumption_l_per_100km": consumption}

    comparison = None
    if cost_a and cost_b:
        diff = round(cost_a["annual_energy_cost"] - cost_b["annual_energy_cost"], 2)
        comparison = {"annual_cost_difference": diff, "cheaper": "vehicle_a" if diff < 0 else "vehicle_b"}
    elif cost_a and fuel:
        savings = round(fuel["annual_fuel_cost"] - cost_a["annual_energy_cost"], 2)
        comparison = {"annual_savings_vs_fuel": savings, "ev_cheaper": savings > 0}
    return {"cost_a": cost_a, "cost_b": cost_b, "fuel_cost": fuel, "comparison": comparison}


GROUNDED_KEYS = ("vehicle_a", "vehicle_b", "country_code", "annual_mileage_km", "specs_a", "specs_b",
                 "electricity_price", "fuel_price", "cost_a", "cost_b", "fuel_cost", "comparison", "unavailable",
                 "assumptions", "needs")


async def synthesize(state: EVState, deps: Deps) -> dict[str, Any]:
    ctx, _ = _deps(deps)
    p = ctx.prompt("synthesize")
    grounded = {k: state.get(k) for k in GROUNDED_KEYS}
    try:
        result = await ctx.llm.chat(
            [
                {"role": "system", "content": p.system + ctx.skill_instructions()},
                {"role": "user", "content": f"User asked: {state['query']}\n\nGrounded data (the only facts you may use):\n"
                                            f"{json.dumps(grounded, indent=2, default=str)}"},
            ],
            task="synthesis",
            prompt=p,
        )
    except AppError as exc:
        return {"error": f"Could not write the answer: {exc.message}"}
    return {"analysis": result.content}


async def pictures(state: EVState, deps: Deps) -> dict[str, Any]:
    """Asked for a picture → the one cached with the specs (searched already), else image search; stored as our
    copy and appended under the answer as markdown (so it stays in the chat history)."""
    store = deps.get("images")
    if not state.get("wants_images") or store is None:
        return {}
    _, sources = _deps(deps)
    found: list[dict[str, str]] = []
    for vkey, skey in (("vehicle_a", "specs_a"), ("vehicle_b", "specs_b")):
        vehicle = state.get(vkey)
        if vehicle and (pic := await _picture(vehicle, state.get(skey) or {}, store, sources)):
            found.append(pic)
    if not found:
        note = "\n\n*I couldn't find a usable picture this time.*"
        return {"analysis": (state.get("analysis") or "") + note, "pictures": []}
    return {"analysis": f"{state.get('analysis') or ''}\n\n{images_markdown(found)}", "pictures": found}


async def _picture(vehicle: dict[str, Any], specs: dict[str, Any], store: Any,
                   sources: FactSources) -> dict[str, str] | None:
    """One car's picture: the one cached with its specs, else the first image-search hit we can store
    (remembered with the specs for next time)."""
    alt = f"{vehicle.get('year', '')} {vehicle.get('make', '')} {vehicle.get('model', '')}".strip()
    candidates = [specs["image_url"]] if specs.get("image_url") else []
    from_search = not candidates
    if from_search:
        try:
            candidates = await sources.image_candidates(vehicle["make"], vehicle["model"], vehicle["year"])
        except AppError:
            candidates = []
    for url in candidates:
        path = await store.save_from_url(url, alt=alt)
        if not path:
            continue
        if from_search:
            await repository.set_image_url(vehicle["make"], vehicle["model"], vehicle["year"],
                                           vehicle.get("trim", ""), url)
        return {"path": path, "alt": alt, "source": urlsplit(url).hostname or ""}
    return None


async def log_run(state: EVState, deps: Deps) -> dict[str, Any]:
    ctx, _ = _deps(deps)
    va = state.get("vehicle_a") or {}
    await repository.log_run(
        request_id=ctx.request_id, user_id=ctx.user.id, session_id=ctx.session_id, query=state["query"],
        parsed_model=f"{va.get('make', '')} {va.get('model', '')}".strip() or None, parsed_year=va.get("year"),
        specs_source_url=(state.get("specs_a") or {}).get("source_url"),
        tco_inputs={k: state.get(k) for k in ("annual_mileage_km", "country_code", "electricity_price", "fuel_price")},
        tco_result={k: state.get(k) for k in ("cost_a", "cost_b", "fuel_cost", "comparison")},
        final_output=state.get("analysis") or state.get("error") or "",
    )
    return {}


async def tool_agent(state: EVState, deps: Deps) -> dict[str, Any]:
    """Any EV question the fixed path doesn't cover: a CrewAI agent calls our tools (catalogue, prices, calculators,
    verified specs) and writes the answer from their results only."""
    ctx, sources = _deps(deps)
    p = ctx.prompt("tool_agent")
    known = []
    if state.get("country_code"):
        known.append(f"country: {state['country_code']}")
    if state.get("annual_mileage_km"):
        known.append(f"km per year: {state['annual_mileage_km']}")
    system = p.system + (f"\n\nKnown from the conversation: {', '.join(known)}" if known else "") + \
        (f"\n\nSummary of the earlier conversation (context only):\n{ctx.summary}" if ctx.summary else "") + \
        ctx.skill_instructions()
    history = [{"role": m["role"], "content": m["content"]} for m in ctx.history[-4:] if m["role"] in ("user", "assistant")]
    try:
        out = await ev_crew.answer_with_tools(state["query"], ctx, sources, system, history)
    except AppError as exc:
        return {"error": f"Could not answer: {exc.message}"}
    if not out["answer"]:
        return {"error": "Could not put an answer together from our data."}
    return {"analysis": out["answer"], "tool_trace": out["trace"]}


OnStep = Callable[[str, dict[str, Any]], Awaitable[None]]


async def _no_step(name: str, out: dict[str, Any]) -> None:  # NOSONAR python:S7503 — async interface: the caller awaits it
    return None


class EVFlow(Flow):
    """The order of the steps (CrewAI Flow). Each step runs its function, merges the update into the state and
    reports it (status lines in the chat); routers send failures straight to log_run."""
    _deps: Any = PrivateAttr(default=None)
    _on_step: Any = PrivateAttr(default=None)

    async def _do(self, name: str, fn: Callable[[EVState, Deps], Any]) -> None:
        res = fn(self.state, self._deps)                     # async steps, and calculate (pure, synchronous)
        out = (await res if inspect.isawaitable(res) else res) or {}
        self.state.update(out)
        await self._on_step(name, out)

    @start()
    async def parse_intent(self) -> None:
        await self._do("parse_intent", parse_intent)

    @router(parse_intent)
    def after_intent(self) -> str:
        if self.state.get("error"):
            return "to_log"
        return "to_tools" if self.state.get("question_kind") == "general" else "to_retrieve"

    @listen("to_tools")
    async def tool_agent(self) -> None:
        await self._do("tool_agent", tool_agent)

    @listen("to_retrieve")
    async def retrieve(self) -> None:
        await self._do("retrieve", retrieve)

    @router(retrieve)
    def after_retrieve(self) -> str:
        return "to_log" if self.state.get("error") else "to_calculate"

    @listen("to_calculate")
    async def calculate(self) -> None:
        await self._do("calculate", calculate)

    @listen(calculate)
    async def synthesize(self) -> None:
        await self._do("synthesize", synthesize)

    @listen(synthesize)
    async def pictures(self) -> None:
        await self._do("pictures", pictures)

    @listen(or_(pictures, tool_agent, "to_log"))
    async def log_run(self) -> None:
        await self._do("log_run", log_run)


async def run_flow(query: str, deps: Deps, on_step: OnStep = _no_step) -> dict[str, Any]:
    """One question through the flow → the final state."""
    flow = EVFlow(suppress_flow_events=True)
    flow._deps, flow._on_step = deps, on_step
    await flow.kickoff_async(inputs={"query": query})
    return {k: v for k, v in flow.state.items() if k != "id"}
