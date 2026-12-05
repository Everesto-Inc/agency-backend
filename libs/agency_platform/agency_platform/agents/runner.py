"""TopicRunner: the uniform LLMOps envelope around every agent run.

    preflight()  -> entitlement (subscription), rate limit, daily token/cost
                    quota, per-topic request and token budgets. Runs BEFORE the
                    response starts so failures map to proper HTTP statuses.
    stream()     -> response cache (identical first-turn questions), else runs
                    the agent in a producer task with a hard timeout, relaying
                    events (with SSE heartbeats); then records the run
                    (agent_runs, PII-redacted), real usage (aggregated by the
                    model gateway per request id), per-user/per-topic daily
                    rollups, metrics, online-eval sampling and session memory --
                    even if the client disconnects.
"""
import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

import httpx
from pydantic import BaseModel

from agency_platform.agents.base import AgentEvent, RunContext, TopicAgent
from agency_platform.agents.response_cache import CachedAnswer, ResponseCache
from agency_platform.agents.sessions import SessionStore, messages_to_fold, turns_from_runs
from agency_platform.auth.deps import AuthenticatedUser
from agency_platform.billing.usage import RateLimiter, UsageMeter
from agency_platform.config.drafts import current_draft
from agency_platform.config.prompts import PromptStore
from agency_platform.config.registry import evals, guardrails, privacy, scope, topics
from agency_platform.config.schemas import TopicConfig
from agency_platform.config.settings import PlatformSettings
from agency_platform.errors import AppError, BadRequestError, RateLimitedError, ServiceUnavailableError
from agency_platform.llm.call_token import CallClaims, mint_call_token
from agency_platform.llm.client import ModelGatewayClient
from agency_platform.observability.metrics import AGENT_RUN_LATENCY, AGENT_RUNS, CACHE_EVENTS, QUOTA_REJECTIONS
from agency_platform.repositories import ConversationRepository, RunRepository, RunResult
from agency_platform.security.content import clean_user_prompt
from agency_platform.security.guardrails import guardrail
from agency_platform.security.injection import check
from agency_platform.security.pii import redact
from agency_platform.skills import LoadedSkill, skill_library
from agency_platform.tools.vision import MARKER

logger = logging.getLogger(__name__)
_RNG = secrets.SystemRandom()  # OS randomness — used for the online-eval sample

HEARTBEAT = AgentEvent(type="status", content="", data={"heartbeat": True})
OUT_OF_SCOPE = "OUT_OF_SCOPE"   # an agent's "not my kind of question" → the runner answers directly instead
_END = object()
_MAX_STORED_ANSWER = 20_000


@dataclass(frozen=True)
class RunRequest:
    user: AuthenticatedUser
    prompt: str
    session_id: str
    request_id: str
    direct: bool = False       # triage: a short answer is enough → one short call, no agent workflow
    out_of_scope: bool = False  # triage: outside config/scope.yaml → polite refusal, no agent workflow
    skills: list[str] = field(default_factory=list)  # triage: skills this question needs (validated when loaded)


class _InjectionVerdict(BaseModel):
    injection: bool = False
    reason: str = ""


@dataclass
class _Outcome:
    status: str = "success"
    error_code: str | None = None
    error_message: str | None = None
    cache_hit: bool = False


class TopicRunner:
    def __init__(
        self,
        agent: TopicAgent,
        settings: PlatformSettings,
        *,
        runs: RunRepository,
        meter: UsageMeter,
        limiter: RateLimiter,
        sessions: SessionStore,
        prompts: PromptStore,
        http: httpx.AsyncClient,
        cache: ResponseCache | None = None,
        heartbeat_s: float = 15.0,
        conversations: ConversationRepository | None = None,
    ) -> None:
        self.agent = agent
        self._settings = settings
        self._runs = runs
        self._meter = meter
        self._limiter = limiter
        self._sessions = sessions
        self._prompts = prompts
        self._http = http
        self._cache = cache
        self._heartbeat_s = heartbeat_s
        self._conversations = conversations   # running chat summary (memory layer 2); None = off
        self._background: set[asyncio.Task] = set()

    @property
    def topic(self) -> str:
        return self.agent.topic

    def topic_config(self) -> TopicConfig:
        cfg = topics().topics.get(self.topic)
        if cfg is None or not cfg.enabled:
            raise ServiceUnavailableError(f"Topic '{self.topic}' is disabled")
        return cfg

    # ------------------------------------------------------------------ preflight
    async def preflight(self, user: AuthenticatedUser, prompt: str) -> str:
        cfg = self.topic_config()
        try:
            cleaned = clean_user_prompt(prompt, cfg.max_prompt_chars)
        except AppError as exc:
            await guardrail("input_rejected", "blocked", topic=self.topic, detail=exc.message[:120], user_id=user.id)
            raise
        try:
            user.require_topic(self.topic)
            plan = user.plan_config
            await self._limiter.hit(f"user:{user.id}", plan.requests_per_minute, 60)
            await self._meter.check_question_quota(user.id, user.question_limit)
            await self._meter.check_daily_quota(user.id, user.plan, plan)
            await self._meter.check_topic_quota(user.id, self.topic, plan)
            await self._meter.check_topic_tokens(user.id, self.topic, plan)
        except (RateLimitedError, AppError) as exc:
            QUOTA_REJECTIONS.labels(self.topic, exc.code).inc()
            kind = {"RATE_LIMITED": "rate_limit", "QUOTA_EXCEEDED": "quota"}.get(exc.code, "plan")
            await guardrail(kind, "blocked", topic=self.topic, detail=exc.code, user_id=user.id)
            raise
        return await self._screen(user, cleaned)

    async def _screen(self, user: AuthenticatedUser, text: str) -> str:
        """Injection tripwire on what the user controls: the question, and each picture's text (config/guardrails.yaml)."""
        cfg = guardrails().injection
        if cfg.mode == "off":
            return text
        block = cfg.mode == "block"
        question, marker, pictures = text.partition(MARKER)
        found = check(question)
        if found.is_attempt(cfg.threshold):
            await guardrail("injection", "blocked" if block else "flagged", topic=self.topic,
                            detail=f"{found.detail} (question, score {found.score})", user_id=user.id)
            if block:
                raise BadRequestError("This message looks like an attempt to change the assistant's instructions, "
                                      "so it was not run. Please rephrase your question.")
        if not marker:
            return text
        lines = [await self._screen_picture_line(user, line, cfg.threshold, block) for line in pictures.split("\n")]
        return question + marker + "\n".join(lines)

    async def _screen_picture_line(self, user: AuthenticatedUser, line: str, threshold: float, block: bool) -> str:
        """One line of text read from a picture: flagged / withheld when it looks like instructions."""
        pic = check(line)
        if not (line.strip() and pic.is_attempt(threshold)):
            return line
        await guardrail("injection", "blocked" if block else "flagged", topic=self.topic,
                        detail=f"{pic.detail} (text in a picture, score {pic.score})", user_id=user.id)
        if block:
            return line.split(":", 1)[0] + ": (the text in this picture was withheld: it looked like instructions)"
        return line

    async def _direct(self, ctx: RunContext, req: RunRequest, kind: str = "direct") -> str:
        p = self._prompts.get("edge", kind, subject=ctx.user.id)
        allowed = [t for name, t in topics().enabled().items() if req.user.plan_config.allows_topic(name)]
        assistants = "\n".join(f"- {t.display_name}: {t.description}" for t in allowed) or "- (none in this plan yet)"
        if kind == "out_of_scope":
            sc = scope()
            domains = "\n".join(f"- {d.label}: {d.covers}" for d in sc.domains)
            system = p.system.format(reply_style=sc.reply_style, domains=domains)
        else:
            system = p.system.format(assistants=assistants)
        recent = [{"role": m["role"], "content": m["content"][:500]} for m in ctx.history[-4:]
                  if m.get("role") in ("user", "assistant")]
        result = await ctx.llm.chat(
            [{"role": "system", "content": system}, *recent,
             {"role": "user", "content": req.prompt[:1000]}],
            task="direct", prompt=p,
        )
        return result.content.strip() or "Hi! Ask me about electric cars, products and prices, or stocks."

    async def _model_flags_injection(self, ctx: RunContext, question: str) -> bool:
        """Second opinion from a cheap model for borderline questions (guardrails.yaml injection.llm_check)."""
        try:
            p = self._prompts.get("guardrails", "injection_check", subject=ctx.user.id)
            verdict = await ctx.llm.structured(
                [{"role": "system", "content": p.system}, {"role": "user", "content": question[:4000]}],
                _InjectionVerdict, task="compliance_review", prompt=p, max_escalations=0,
            )
            return verdict.injection
        except Exception:
            logger.warning("injection model check failed", exc_info=True)
            return False

    # ------------------------------------------------------------------ stream
    async def stream(self, req: RunRequest) -> AsyncIterator[AgentEvent]:
        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        producer = asyncio.create_task(self._produce(req, queue))
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=self._heartbeat_s)
                except TimeoutError:
                    yield HEARTBEAT
                    continue
                if item is _END:
                    break
                yield item
        finally:
            if not producer.done():
                producer.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await producer

    async def collect(self, req: RunRequest) -> dict:
        """Non-streaming mode: run to completion and return one JSON document."""
        answer: list[str] = []
        artifacts: dict[str, object] = {}
        steps: list[str] = []
        errors: list[dict] = []
        usage: dict = {}
        status, cache_hit = "success", False
        async for ev in self.stream(req):
            if ev.type == "token":
                answer.append(ev.content)
            elif ev.type == "artifact":
                artifacts[ev.content] = ev.data.get("payload")
            elif ev.type == "status" and ev.content:
                steps.append(ev.content)
            elif ev.type == "error":
                errors.append({"code": ev.data.get("code"), "message": ev.content})
            elif ev.type == "usage":
                usage = ev.data
            elif ev.type == "done":
                status = ev.data.get("status", status)
                cache_hit = ev.data.get("cache_hit", False)
        return {
            "request_id": req.request_id,
            "session_id": req.session_id,
            "topic": self.topic,
            "status": status,
            "cache_hit": cache_hit,
            "answer": "".join(answer),
            "artifacts": artifacts,
            "steps": steps,
            "errors": errors,
            "usage": usage,
        }

    async def _produce(self, req: RunRequest, queue: asyncio.Queue) -> None:
        cfg = self.topic_config()
        started = time.perf_counter()
        outcome = _Outcome()
        answer_parts: list[str] = []
        fingerprint = self._prompts.fingerprint(self.topic, req.user.id)

        async def emit(ev: AgentEvent) -> None:
            await queue.put(ev)

        ctx: RunContext | None = None
        summary: str | None = None
        summary_upto: datetime | None = None
        try:
            skills = await self._load_skills(req)
            await self._record_start(req, fingerprint, skills)
            # a different instruction set → its own answer-cache entries
            cache_fp = "+".join([fingerprint, *(s.ref.label for s in skills)])
            history = await self._memory(req)
            summary, summary_upto = await self._summary(req)
            cache_key = self._cache_key(req, cfg, cache_fp, history)
            if cache_key and await self._serve_cached(cache_key, emit, answer_parts, outcome):
                return
            ctx = self._build_context(req, cfg, history, summary)
            ctx.skills = skills
            if await self._short_path(ctx, req, skills, emit, answer_parts):
                return
            await self._model_injection_check(ctx, req)
            await self._run_agent(req, ctx, cfg, cache_key, emit, answer_parts, outcome)
        except TimeoutError:
            outcome.status, outcome.error_code = "timeout", "TIMEOUT"
            outcome.error_message = f"Run exceeded {cfg.run_timeout_s}s"
            await emit(AgentEvent.error(f"Run exceeded {cfg.run_timeout_s}s and was stopped", code="TIMEOUT"))
        except asyncio.CancelledError:
            outcome.status, outcome.error_code = "cancelled", "CLIENT_DISCONNECTED"
            raise
        except AppError as exc:
            outcome.status, outcome.error_code, outcome.error_message = "error", exc.code, exc.message
            await emit(AgentEvent.error(exc.message, code=exc.code))
        except Exception as exc:
            logger.exception("agent run failed", extra={"topic": self.topic})
            outcome.status, outcome.error_code = "error", "AGENT_ERROR"
            outcome.error_message = f"{type(exc).__name__}: {exc}"[:500]   # admins only (Admin → Runs)
            await emit(AgentEvent.error("The agent failed unexpectedly. Please try again."))
        finally:
            await self._after_run(req, queue, emit, outcome, started, answer_parts, ctx, summary, summary_upto)

    def _cache_key(self, req: RunRequest, cfg: TopicConfig, cache_fp: str, history: list) -> str | None:
        """Answer-cache key — only for a first message (no chat history) when the topic caches answers."""
        cacheable = self._cache is not None and cfg.response_cache_ttl_s > 0 and not history
        if not cacheable:
            return None
        return self._cache.key(self.topic, cache_fp, req.user.plan_config.max_tier, req.prompt)  # type: ignore[union-attr]

    async def _serve_cached(self, cache_key: str, emit: Callable[[AgentEvent], Awaitable[None]],
                            answer_parts: list[str], outcome: _Outcome) -> bool:
        """A recent identical request's answer, replayed (True), or a counted miss (False)."""
        hit = await self._cache.get(cache_key)  # type: ignore[union-attr]
        if not hit:
            CACHE_EVENTS.labels("response", self.topic, "miss").inc()
            return False
        outcome.cache_hit = True
        CACHE_EVENTS.labels("response", self.topic, "hit").inc()
        await emit(AgentEvent.status("Answered from a recent identical request", cache_hit=True))
        for name, payload in hit.artifacts.items():
            await emit(AgentEvent.artifact(name, payload))
        answer_parts.append(hit.answer)
        await emit(AgentEvent.answer(hit.answer, cache_hit=True))
        return True

    async def _short_path(self, ctx: RunContext, req: RunRequest, skills: list[LoadedSkill],
                          emit: Callable[[AgentEvent], Awaitable[None]], answer_parts: list[str]) -> bool:
        """Triage answers without the agent: out of scope, or a direct one-call answer (True = answered)."""
        if skills and not (req.direct or req.out_of_scope):
            await emit(AgentEvent.status("Using skill " + ", ".join(s.ref.label for s in skills),
                                         step="skills", skills=[s.ref.label for s in skills]))
            return False
        if req.out_of_scope:                 # input guardrail: outside what we talk about
            await guardrail("scope", "blocked", topic=self.topic, detail="triage: outside config/scope.yaml")
            text = await self._direct(ctx, req, kind="out_of_scope")
        elif req.direct:                     # triage: one cheap call, still remembered like any answer
            text = await self._direct(ctx, req)
        else:
            return False
        answer_parts.append(text)
        await emit(AgentEvent.answer(text))
        return True

    async def _model_injection_check(self, ctx: RunContext, req: RunRequest) -> None:
        """Borderline tripwire scores get a second opinion from the model (config/guardrails.yaml llm_check)."""
        inj = guardrails().injection
        if not inj.llm_check or inj.mode == "off":
            return
        question = req.prompt.partition(MARKER)[0]
        found = check(question)
        if not (inj.threshold / 2 <= found.score < inj.threshold) or not await self._model_flags_injection(ctx, question):
            return
        await guardrail("injection", "blocked" if inj.mode == "block" else "flagged", topic=self.topic,
                        detail=f"{found.detail} + model check (score {found.score})")
        if inj.mode == "block":
            raise BadRequestError("This message looks like an attempt to change the assistant's "
                                  "instructions, so it was not run. Please rephrase your question.")

    async def _run_agent(self, req: RunRequest, ctx: RunContext, cfg: TopicConfig, cache_key: str | None,
                         emit: Callable[[AgentEvent], Awaitable[None]], answer_parts: list[str],
                         outcome: _Outcome) -> None:
        """Stream the agent's events (within the run timeout); cache a clean answer."""
        artifacts: dict[str, object] = {}
        saw_error = False
        async with asyncio.timeout(cfg.run_timeout_s):
            async for ev in self.agent.run(req.prompt, ctx):
                if ev.type == "token":
                    answer_parts.append(ev.content)
                elif ev.type == "artifact":
                    artifacts[ev.content] = ev.data.get("payload")
                elif ev.type == "error":
                    if await self._answer_out_of_scope(ev, ctx, req, emit, answer_parts):
                        continue
                    saw_error = True
                    outcome.error_code = ev.data.get("code", "AGENT_ERROR")
                    outcome.error_message = ev.content
                await emit(ev)
        if saw_error and not answer_parts:
            outcome.status = "error"
        elif cache_key and not saw_error and answer_parts:
            await self._cache.put(  # type: ignore[union-attr]
                cache_key, CachedAnswer("".join(answer_parts), artifacts), cfg.response_cache_ttl_s
            )

    async def _answer_out_of_scope(self, ev: AgentEvent, ctx: RunContext, req: RunRequest,
                                   emit: Callable[[AgentEvent], Awaitable[None]], answer_parts: list[str]) -> bool:
        """Not this assistant's kind of question ("who are you?" with the EV chip selected): a short direct
        answer instead of a dead end (True = answered)."""
        if ev.data.get("code") != OUT_OF_SCOPE or answer_parts:
            return False
        text = await self._direct(ctx, req)
        answer_parts.append(text)
        await emit(AgentEvent.answer(text))
        return True

    async def _after_run(self, req: RunRequest, queue: asyncio.Queue, emit: Callable[[AgentEvent], Awaitable[None]],
                         outcome: _Outcome, started: float, answer_parts: list[str], ctx: RunContext | None,
                         summary: str | None, summary_upto: datetime | None) -> None:
        """Always: account the run, close the stream; after a success, refresh the chat summary in the background."""
        latency_s = time.perf_counter() - started
        usage: dict = {}
        try:
            # Shield bookkeeping so a client disconnect can't skip accounting.
            usage = await asyncio.shield(self._finalise(req, outcome, latency_s, "".join(answer_parts)))
        except Exception:
            logger.exception("run finalisation failed", extra={"topic": self.topic})
        if outcome.status != "cancelled":
            await emit(AgentEvent(type="usage", data=usage))
            await emit(AgentEvent(type="done", data={
                "status": outcome.status, "latency_ms": int(latency_s * 1000), "cache_hit": outcome.cache_hit,
                "request_id": req.request_id,
            }))
            await queue.put(_END)
        if outcome.status == "success" and ctx is not None and self._conversations is not None:
            # after the answer, never before it: fold older messages into the chat's summary (cheap model)
            task = asyncio.create_task(self._update_summary(req, ctx, summary, summary_upto))
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    async def _memory(self, req: RunRequest) -> list[dict[str, str]]:
        """The chat's memory: Redis (fast, 24 h); when empty, the chat's stored turns from MySQL, put back into Redis."""
        history = await self._sessions.history(req.user.id, req.session_id)
        if history:
            return history
        try:
            runs = await self._runs.chat_runs(user_id=req.user.id, session_id=req.session_id,
                                              exclude_request_id=req.request_id, limit=self._sessions.max_turns // 2)
        except Exception:
            logger.warning("chat memory reload failed", extra={"topic": self.topic}, exc_info=True)
            return []
        history = turns_from_runs(runs)
        if history:
            await self._sessions.append(req.user.id, req.session_id, *history)
        return history

    async def _summary(self, req: RunRequest) -> tuple[str | None, datetime | None]:
        if self._conversations is None:
            return None, None
        try:
            return await self._conversations.summary(req.user.id, req.session_id)
        except Exception:
            logger.warning("chat summary read failed", extra={"topic": self.topic}, exc_info=True)
            return None, None

    async def _update_summary(self, req: RunRequest, ctx: RunContext, previous: str | None,
                              upto: datetime | None) -> None:
        """Fold the older messages not yet summarized into the running summary (low tier, ≤ 300 tokens)."""
        try:
            fold = messages_to_fold(await self._sessions.history(req.user.id, req.session_id), upto)
            if not fold:
                return
            text = await self._write_summary(ctx, previous, fold)
            if text:
                await self._conversations.set_summary(  # type: ignore[union-attr]
                    req.user.id, req.session_id, text, datetime.fromisoformat(fold[-1]["at"]))
        except Exception:
            logger.warning("chat summary update failed", extra={"topic": self.topic}, exc_info=True)

    async def _write_summary(self, ctx: RunContext, previous: str | None, fold: list[dict[str, str]]) -> str:
        p = self._prompts.get("memory", "conversation_summary", subject=ctx.user.id)
        lines = "\n".join(f"{m['role']} ({m.get('topic') or 'assistant'}): {m['content'][:1500]}" for m in fold)
        result = await ctx.llm.chat(
            [{"role": "system", "content": p.system},
             {"role": "user", "content": f"Current summary:\n{previous or '(none yet)'}\n\nNew messages:\n{lines}"}],
            task="summarization", prompt=p,
        )
        return result.content.strip()

    def _build_context(self, req: RunRequest, cfg: TopicConfig, history: list[dict[str, str]],
                       summary: str | None = None) -> RunContext:
        secret = self._settings.model_gateway_client_secret
        if secret is None:
            raise ServiceUnavailableError("MODEL_GATEWAY_CLIENT_SECRET is not configured")
        draft = current_draft()
        token = mint_call_token(
            CallClaims(
                client_id=self.topic,
                user_id=req.user.id,
                plan=req.user.plan,
                request_id=req.request_id,
                session_id=req.session_id,
                config_draft=draft.id if draft else None,
            ),
            secret.get_secret_value(),
            ttl_s=cfg.run_timeout_s + 60,
        )
        return RunContext(
            request_id=req.request_id,
            session_id=req.session_id,
            topic=self.topic,
            user=req.user,
            llm=ModelGatewayClient(self._settings.model_gateway_url, token, self._http),
            http=self._http,
            prompts=self._prompts,
            history=history,
            summary=summary,
        )

    @staticmethod
    def _store_text(text: str) -> str:
        pii = privacy().pii
        return redact(text, pii.entities)[0] if pii.redact_in_storage else text

    async def _record_start(self, req: RunRequest, fingerprint: str, skills: list[LoadedSkill] | None = None) -> None:
        await self._runs.start(
            request_id=req.request_id,
            user_id=req.user.id,
            topic=self.topic,
            session_id=req.session_id,
            prompt=self._store_text(req.prompt),
            prompt_fingerprint=fingerprint,
            skills=", ".join(s.ref.label for s in skills or [])[:300] or None,
        )

    async def _load_skills(self, req: RunRequest) -> list[LoadedSkill]:
        """The skills triage picked, if enabled for this assistant. A failure never blocks the answer."""
        if not req.skills or req.direct or req.out_of_scope:
            return []
        try:
            return await skill_library().load(self.topic, req.skills)
        except Exception:
            logger.warning("skills could not be loaded; answering without them", exc_info=True)
            return []

    async def _finalise(self, req: RunRequest, outcome: _Outcome, latency_s: float, answer: str) -> dict:
        AGENT_RUNS.labels(self.topic, outcome.status).inc()
        AGENT_RUN_LATENCY.labels(self.topic).observe(latency_s)
        usage = await self._meter.run_usage(req.request_id)
        success = outcome.status == "success"
        # OS randomness (secrets): not needed for a 5 % sample, but no predictable PRNG anywhere in the platform
        sampled = success and not outcome.cache_hit and _RNG.random() < evals().online.sample_rate
        try:
            await self._runs.finish(req.request_id, RunResult(
                status=outcome.status,
                error_code=outcome.error_code,
                error_message=outcome.error_message,
                latency_ms=int(latency_s * 1000),
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                cost_usd=usage.cost_usd,
                llm_calls=usage.llm_calls,
                answer_chars=len(answer),
                answer=self._store_text(answer[:_MAX_STORED_ANSWER]) if answer else None,
                cache_hit=outcome.cache_hit,
                eval_sampled=sampled,
            ))
            await self._runs.count_daily_run(
                user_id=req.user.id, topic=self.topic, success=success, cached=outcome.cache_hit
            )
            if success:
                await self._meter.count_topic_request(req.user.id, self.topic)
                await self._sessions.append(  # one memory per chat, shared by every assistant
                    req.user.id,
                    req.session_id,
                    {"role": "user", "content": req.prompt, "topic": self.topic},
                    {"role": "assistant", "content": answer[:8000], "topic": self.topic},
                )
        except Exception:
            logger.exception("failed to finalise run record", extra={"topic": self.topic})
        return {
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
            "total_tokens": usage.total_tokens,
            "cost_usd": round(usage.cost_usd, 6),
            "llm_calls": usage.llm_calls,
            # which models answered (most calls first) — shown under the answer
            "models": [{"model": m, "calls": n} for m, n in sorted(usage.models.items(), key=lambda x: (-x[1], x[0]))],
        }
