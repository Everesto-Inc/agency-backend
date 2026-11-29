"""The EV tool agent as a CrewAI agent: one agent, the EV tools, the answer.

The model decides which tool to call; every fact and number comes from a tool (catalogue, official prices,
calculators, verified specs). The tools are the same async functions as before (ev_research.tools); their
OpenAI-style specs (TOOL_SPECS) become the CrewAI argument schemas — one definition, two uses.
"""
import asyncio
from typing import Any

from crewai import Agent, Crew, Process, Task

from agency_platform.agents.base import RunContext
from agency_platform.agents.crewai_bridge import args_model, bridge_tool, gateway_llm
from ev_research import tools as ev_tools
from ev_research.sources import FactSources

MAX_ROUNDS = ev_tools.MAX_STEPS + 1          # tool rounds, then the answer


def _safe(text: str) -> str:
    """CrewAI fills {placeholders} in agent/task texts: neutralise braces in anything we didn't write as one."""
    return text.replace("{", "(").replace("}", ")")


def ev_tool_list(ctx: RunContext, sources: FactSources, loop: asyncio.AbstractEventLoop,
                 trace: list[dict[str, Any]]) -> list[Any]:
    fns = ev_tools.toolbox(sources, ctx)
    specs = ev_tools.TOOL_SPECS + ([ev_tools.SKILL_FILE_SPEC] if "read_skill_file" in fns else [])
    out = []
    for spec in specs:
        f = spec["function"]
        out.append(bridge_tool(f["name"], f["description"], args_model(f["name"], f["parameters"]), fns[f["name"]],
                               loop, trace=trace))
    return out


async def answer_with_tools(question: str, ctx: RunContext, sources: FactSources, system: str,
                            history: list[dict[str, str]]) -> dict[str, Any]:
    trace: list[dict[str, Any]] = []
    agent = Agent(
        role="EV data analyst",
        goal="Answer the question about electric cars from our data and calculators only",
        backstory=_safe(system),
        llm=gateway_llm(ctx, "tool_use", temperature=0.2),
        tools=ev_tool_list(ctx, sources, asyncio.get_running_loop(), trace),
        allow_delegation=False,
        max_iter=MAX_ROUNDS,
        verbose=False,
    )
    earlier = "\n".join(f"{m['role']}: {m['content'][:1500]}" for m in history)
    task = Task(
        description=_safe((f"Earlier conversation:\n{earlier}\n\n" if earlier else "") + f"Question: {question}"),
        expected_output="The answer in Markdown, using only what the tools returned",
        agent=agent,
    )
    out = await Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False).kickoff_async()
    return {"answer": str(getattr(out, "raw", out) or "").strip(), "trace": trace}
