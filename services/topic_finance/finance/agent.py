"""TopicAgent: AutoGen team events -> platform AgentEvents."""
from collections.abc import AsyncIterator
from typing import Any

from autogen_agentchat.base import TaskResult
from autogen_agentchat.messages import TextMessage, ToolCallExecutionEvent, ToolCallRequestEvent
from fastapi import FastAPI

from agency_platform.agents.base import AgentEvent, RunContext, TopicAgent
from agency_platform.agents.sessions import with_history
from agency_platform.cache import get_redis
from finance.market import MarketData, YFinanceMarketData
from finance.params import params
from finance.team import COMPLIANCE, STRATEGIST, ClientFactory, build_team, gateway_client
from finance.tools import FinanceTools


def _pct(v: Any) -> str:
    return f"{v:+.1f} %" if isinstance(v, int | float) else "–"


def data_only_answer(collected: list[dict[str, Any]]) -> str:
    """Pure: the tool results as a table — every number comes from a tool, nothing from a model."""
    quotes, funds, risk = (_by_symbol(collected, t) for t in ("get_quote", "get_fundamentals", "get_risk_return"))
    symbols = list(dict.fromkeys([*quotes, *funds, *risk]))
    if not symbols:
        return ("I can compare specific stocks or funds with real market data, but I can't tell you what to buy. "
                "Name one or more (e.g. *Amundi MSCI World vs S&P 500 ETF*) and I'll compare return, risk and costs.")
    lines = ["I can't recommend what to buy, but here is the verified market data to compare:", "",
             "| Symbol | Name | Price | Return | Volatility | Max drawdown | Fees |", "|---|---|---|---|---|---|---|"]
    lines += [_row(s, quotes.get(s, {}), funds.get(s, {}), risk.get(s, {})) for s in symbols]
    return "\n".join(lines)


def _by_symbol(collected: list[dict[str, Any]], tool: str) -> dict[str, dict[str, Any]]:
    return {c["result"]["symbol"]: c["result"] for c in collected if c["tool"] == tool}


def _row(s: str, q: dict[str, Any], f: dict[str, Any], r: dict[str, Any]) -> str:
    """Pure: one symbol's table row (– where a tool gave nothing)."""
    price = f"{q['price']:,.2f} {q.get('currency') or ''}".strip() if q.get("price") is not None else "–"
    fee = f"{f['expense_ratio']:.2f} %" if isinstance(f.get("expense_ratio"), int | float) else "–"
    period = f" ({r['period']})" if r.get("period") else ""
    return (f"| {s} | {f.get('name') or '–'} | {price} | {_pct(r.get('total_return_pct'))}{period} | "
            f"{_pct(r.get('annualised_volatility_pct'))} | {_pct(r.get('max_drawdown_pct'))} | {fee} |")


class FinanceAgent(TopicAgent):
    topic = "finance"
    framework = "autogen"

    def __init__(self, market: MarketData | None = None, client_factory: ClientFactory = gateway_client) -> None:
        self._market = market
        self._client_factory = client_factory

    async def startup(self, app: FastAPI) -> None:
        if self._market is None:
            self._market = YFinanceMarketData(get_redis())

    async def run(self, prompt: str, ctx: RunContext) -> AsyncIterator[AgentEvent]:
        assert self._market is not None
        tools = FinanceTools(self._market)
        team = build_team(ctx, tools, self._client_factory)
        task = with_history(prompt, ctx.history, summary=ctx.summary)

        state: dict[str, Any] = {"analysis": None, "approved": False}
        async for msg in team.run_stream(task=task):
            if isinstance(msg, TaskResult):
                break
            for ev in _events(msg, state):
                yield ev
        analysis, approved = state["analysis"], state["approved"]

        yield AgentEvent.artifact("market_data", {"tool_results": tools.collected, "compliance_approved": approved})
        cfg = params().team
        if analysis is None:
            yield AgentEvent.error("The analysis team could not produce an answer.", code="NO_ANALYSIS")
            return
        if cfg.require_compliance_approval and not approved:
            # Never a dead end: the unapproved text is withheld, the verified data is still shown (numbers from tools).
            yield AgentEvent.status("Compliance did not approve the analysis; showing the verified data only",
                                    agent=COMPLIANCE)
            yield AgentEvent.answer(f"{data_only_answer(tools.collected)}\n\n---\n_{cfg.disclaimer}_")
            return
        yield AgentEvent.answer(f"{analysis}\n\n---\n_{cfg.disclaimer}_")


def _events(msg: Any, state: dict[str, Any]) -> list[AgentEvent]:
    """One team message → platform events; the strategist's draft and the compliance verdict go into state."""
    if isinstance(msg, ToolCallRequestEvent):
        return [AgentEvent(type="tool_call", content=c.name, data={"arguments": c.arguments}) for c in msg.content]
    if isinstance(msg, ToolCallExecutionEvent):
        return [AgentEvent(type="tool_result", content=r.name, data={"is_error": bool(getattr(r, "is_error", False))})
                for r in msg.content]
    if not isinstance(msg, TextMessage):
        return []
    if msg.source == STRATEGIST:
        state["analysis"] = msg.content
        return [AgentEvent.status("Strategist drafted the analysis", agent=STRATEGIST)]
    if msg.source == COMPLIANCE:
        state["approved"] = approved = msg.content.strip().upper().startswith("APPROVED")
        return [AgentEvent.status("Compliance approved" if approved else "Compliance requested a revision",
                                  agent=COMPLIANCE, verdict=msg.content[:200])]
    if msg.source != "user":
        return [AgentEvent.status(f"{msg.source} reported data", agent=msg.source)]
    return []
