"""The EV tool agent as a real CrewAI agent against a fake OpenAI-compatible model server: it calls our EV tool
(CrewAI's worker thread → the service's event loop and back), sees the catalogue result, answers from it."""
import json
import os
import socket
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault("CONFIG_DIR", str(ROOT / "config"))
os.environ.setdefault("PROMPTS_DIR", str(ROOT / "prompts"))
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

import pytest
import uvicorn
from fastapi import FastAPI, Request
from pydantic import ValidationError
from test_tools import CATALOG

from agency_platform.llm.client import OpenAICompatConfig
from agency_platform.testing import FakeLLM, fake_context
from ev_research import crew
from ev_research import repository as repo

SEEN: list[dict] = []


def fake_model() -> FastAPI:
    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def complete(request: Request):
        body = await request.json()
        SEEN.append(body)
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        base = {"id": f"c{len(SEEN)}", "object": "chat.completion", "created": 0, "model": body["model"], "usage": usage}
        results = [m for m in body["messages"] if m.get("role") == "tool"]
        if not results:
            call = {"id": "call_1", "type": "function", "function": {
                "name": "search_catalog", "arguments": json.dumps({"min_dc_kw": 200, "sort_by": "dc_power"})}}
            return {**base, "choices": [{"index": 0, "finish_reason": "tool_calls",
                                         "message": {"role": "assistant", "content": None, "tool_calls": [call]}}]}
        found = json.loads(results[-1]["content"])["results"][0]["vehicle"]
        return {**base, "choices": [{"index": 0, "finish_reason": "stop",
                                     "message": {"role": "assistant", "content": f"Fastest charging: {found} (Open EV Data)."}}]}
    return app


def serve() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(fake_model(), host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}/v1"


class LocalLLM(FakeLLM):
    def __init__(self, base_url: str):
        super().__init__({})
        self._base = base_url

    def openai_compat(self, *, task=None, tier=None):
        return OpenAICompatConfig(self._base, "test-token", f"task-{task}")


@pytest.fixture(autouse=True)
def catalog(monkeypatch):
    async def rows():
        return CATALOG
    monkeypatch.setattr(repo, "catalog_rows", rows)


async def test_the_ev_agent_calls_our_tools_and_answers_from_their_results():
    ctx = fake_context("ev_research", LocalLLM(serve()), ROOT / "prompts")
    out = await crew.answer_with_tools("which EV charges fastest?", ctx, sources=None, system="Answer from tools only.",
                                       history=[{"role": "user", "content": "I live in {Germany}"}])
    assert out["answer"] == "Fastest charging: Kia EV6 Long Range (Open EV Data)."
    assert out["trace"] == [{"tool": "search_catalog", "args": {"min_dc_kw": 200.0, "sort_by": "dc_power"}, "ok": True}]
    tools = [t["function"]["name"] for t in next(b for b in SEEN if b.get("tools"))["tools"]]
    assert tools == ["search_catalog", "car_specs", "energy_prices", "running_costs", "charging_time"]
    assert SEEN[0]["model"] == "task-tool_use"
    assert "(Germany)" in json.dumps(SEEN[0]["messages"])                 # braces neutralised for CrewAI


def test_tool_specs_become_argument_schemas():
    from agency_platform.agents.crewai_bridge import args_model
    from ev_research import tools
    spec = next(s["function"] for s in tools.TOOL_SPECS if s["function"]["name"] == "running_costs")
    model = args_model("running_costs", spec["parameters"])
    ok = model(country_code="FR", consumption_kwh_100km=16.0, compare_fuel="diesel")
    assert ok.km_per_year is None and ok.compare_fuel == "diesel"
    with pytest.raises(ValidationError):
        model(country_code="FR")                                           # required field missing
    with pytest.raises(ValidationError):
        model(country_code="FR", consumption_kwh_100km=16.0, compare_fuel="hydrogen")   # not in the enum
