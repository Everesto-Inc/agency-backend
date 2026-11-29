"""The CrewAI part: one research agent with tools, bound to the model gateway's task-tool_use (mid tier).

The agent decides each step — search reviews/guides to discover candidates, search shops, read pages, search again —
and writes the answer. Our code does the rest: fetching (SSRF-safe), price extraction + verification on the page,
currency conversion, budgets. CrewAI runs the crew in a worker thread (kickoff_async) and calls tools synchronously;
each tool hands its coroutine back to the service's event loop (shared HTTP / Redis clients) and waits for it.
"""
import asyncio
from datetime import UTC, datetime
from typing import Protocol

from crewai import Agent, Crew, Process, Task
from crewai.tools import BaseTool
from pydantic import BaseModel, Field

from agency_platform.agents.base import RunContext
from agency_platform.agents.crewai_bridge import bridge_tool, gateway_llm
from product_finder.params import params
from product_finder.research import Research


class Crews(Protocol):
    async def research(self, question: str, research: Research, ctx: RunContext) -> str: ...


# ------------------------------------------------------------------ tools (sync for CrewAI → our async code)
class _SearchArgs(BaseModel):
    query: str = Field(..., description="What to search, e.g. 'best leather folio iPad Pro 13 M4 review' or a model name")
    shops_only: bool = Field(False, description="true = only the country's main online shops (for prices)")
    country: str = Field("", description="ISO country code if the shopper named one (FR, DE, US...), else empty")


class _ReadArgs(BaseModel):
    url: str = Field(..., description="A page address from the search results")


class _FxArgs(BaseModel):
    amount: float
    from_currency: str = Field(..., description="ISO 4217, e.g. USD")
    to_currency: str = Field(..., description="ISO 4217, e.g. EUR")


def research_tools(research: Research, loop: asyncio.AbstractEventLoop) -> list[BaseTool]:
    t = params().research.tool_timeout_s
    return [
        bridge_tool("search_web", "Search the web: reviews, buying guides and comparisons to discover products, or "
                    "shops (shops_only=true) to find offers. Returns titles, addresses and snippets.",
                    _SearchArgs, research.search_web, loop, timeout_s=t),
        bridge_tool("read_page", "Read one page: its text, and the shop's offer with a price verified on the page "
                    "(offer.price_verified_on_page). Review pages have text but no offer.",
                    _ReadArgs, research.read_page, loop, timeout_s=t),
        bridge_tool("convert_currency", "Convert an amount between currencies (ECB rate, for comparison only).",
                    _FxArgs, research.convert_currency, loop, timeout_s=t),
    ]


class CrewAICrews:
    async def research(self, question: str, research: Research, ctx: RunContext) -> str:
        cfg = params().research
        p_role, p_task = ctx.prompt("research_role"), ctx.prompt("research_task")
        agent = Agent(
            role="Product Research Specialist",
            goal="Find the products that fit the shopper's request and their best current prices, with proof",
            backstory=p_role.system,
            llm=gateway_llm(ctx, "tool_use"),
            tools=research_tools(research, asyncio.get_running_loop()),
            allow_delegation=False,
            max_iter=cfg.max_iterations,
            verbose=False,
        )
        task = Task(
            description=p_task.system.format(
                request=question.replace("{", "(").replace("}", ")"),
                default_country=research.default_country,
                today=datetime.now(UTC).date().isoformat(),
                max_pages=cfg.max_pages,
                max_searches=cfg.max_searches,
            ) + ctx.skill_instructions().replace("{", "(").replace("}", ")"),
            expected_output="The answer for the shopper in Markdown",
            agent=agent,
        )
        out = await Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False).kickoff_async()
        return str(getattr(out, "raw", out) or "").strip()
