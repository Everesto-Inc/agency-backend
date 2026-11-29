"""Shared CrewAI plumbing for the CrewAI services (EV Helper, Product Finder) — import it only where crewai is installed.

    install_file_locks()   CrewAI's internal locks on a /tmp file, never on our Redis (its user is ACL-restricted:
                           CrewAI's Redis lock needs CLIENT SETNAME and crashed every crew before its first call)
    gateway_llm()          a CrewAI LLM bound to a model-gateway *task* with the run's call token
    bridge_tool()          a CrewAI tool around one of our async functions: CrewAI calls tools synchronously in its
                           worker thread (kickoff_async); the call is handed back to the service's event loop (shared
                           HTTP / Redis clients) and awaited — results go back as JSON, every call is traced
    args_model()           a pydantic argument schema from an OpenAI-style JSON schema (reuse existing tool specs)
"""
import asyncio
import json
import os
import tempfile
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from hashlib import md5
from typing import Any, Literal

import portalocker
from crewai import LLM
from crewai.tools import BaseTool
from crewai_core.lock_store import set_lock_backend
from pydantic import BaseModel, ConfigDict, Field, create_model

from agency_platform.agents.base import RunContext


@contextmanager
def _file_lock(name: str, *, timeout: float = 120) -> Iterator[None]:
    path = os.path.join(tempfile.gettempdir(), f"crewai-{md5(name.encode(), usedforsecurity=False).hexdigest()}.lock")
    with portalocker.Lock(path, timeout=timeout):
        yield


def install_file_locks() -> None:
    set_lock_backend(_file_lock)


install_file_locks()


def gateway_llm(ctx: RunContext, task: str, temperature: float = 0.2) -> LLM:
    cfg = ctx.llm.openai_compat(task=task)
    return LLM(model=f"openai/{cfg.model}", base_url=cfg.base_url, api_key=cfg.api_key, temperature=temperature)


class _BridgeTool(BaseTool):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    fn: Callable[..., Awaitable[Any]] = Field(exclude=True)
    loop: Any = Field(exclude=True)
    timeout_s: float = Field(90, exclude=True)
    trace: Any = Field(None, exclude=True)   # the caller's list, appended to (a typed list would be copied)

    def _run(self, **kwargs: Any) -> str:
        args = {k: v for k, v in kwargs.items() if v is not None}
        future = asyncio.run_coroutine_threadsafe(self.fn(**args), self.loop)
        try:
            result = future.result(timeout=self.timeout_s)
        except TimeoutError:
            future.cancel()
            result = {"error": "the tool took too long"}
        except TypeError as exc:                              # the model passed arguments the tool doesn't take
            result = {"error": f"bad arguments: {exc}"}
        except Exception as exc:                              # never crash the crew: tell the model, keep going
            result = {"error": type(exc).__name__}
        if self.trace is not None:
            self.trace.append({"tool": self.name, "args": args,
                               "ok": not (isinstance(result, Mapping) and "error" in result)})
        return json.dumps(result, ensure_ascii=False, default=str)


def bridge_tool(name: str, description: str, args_schema: type[BaseModel], fn: Callable[..., Awaitable[Any]],
                loop: asyncio.AbstractEventLoop, *, timeout_s: float = 90,
                trace: list[dict[str, Any]] | None = None) -> BaseTool:
    return _BridgeTool(name=name, description=description, args_schema=args_schema, fn=fn, loop=loop,
                       timeout_s=timeout_s, trace=trace)


_JSON_TYPES: dict[str, Any] = {"string": str, "number": float, "integer": int, "boolean": bool}


def args_model(name: str, schema: Mapping[str, Any]) -> type[BaseModel]:
    """Pure: {"properties": {...}, "required": [...]} → a pydantic model (enums become Literal)."""
    required = set(schema.get("required", []))
    fields: dict[str, Any] = {}
    for prop, spec in (schema.get("properties") or {}).items():
        typ: Any = Literal[tuple(spec["enum"])] if spec.get("enum") else _JSON_TYPES.get(spec.get("type", ""), Any)
        desc = spec.get("description", "")
        fields[prop] = (typ, Field(..., description=desc)) if prop in required else \
            (typ | None, Field(None, description=desc))
    return create_model(f"{name.title().replace('_', '')}Args", **fields)
