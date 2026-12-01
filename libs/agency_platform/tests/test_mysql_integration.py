"""Runs the real migrations and every repository query against a real MySQL.

Skipped unless AGENCY_TEST_DATABASE_URL points at a disposable database, e.g.

    docker compose up -d --wait mysql
    cd libs/agency_platform && AGENCY_TEST_DATABASE_URL=mysql://agency:localdev@127.0.0.1:33069/agency_test \
        uv run --extra test pytest tests/test_mysql_integration.py

Never point it at a database you care about: it creates and deletes data.
"""
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agency_platform.auth.accounts import AccountRepository, RefreshTokenStore
from agency_platform.config.schemas import RetentionConfig
from agency_platform.db.database import connect
from agency_platform.db.migrate import migrate
from agency_platform.errors import ConflictError, UnauthorizedError
from agency_platform.repositories import (
    CALL_COLUMNS,
    AdminMetrics,
    EvalRepository,
    LlmCallRepository,
    RetentionRepository,
    RunRepository,
    RunResult,
    UsageRepository,
)
from agency_platform.repositories.usage import since

URL = os.environ.get("AGENCY_TEST_DATABASE_URL")
ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.skipif(not URL, reason="AGENCY_TEST_DATABASE_URL not set (see module docstring)")


@pytest.fixture
async def db():
    await migrate(ROOT / "migrations", URL)
    assert await migrate(ROOT / "migrations", URL) == []  # idempotent
    database = await connect(URL, max_size=4)
    yield database
    await database.close()


def _call(request_id: str, user_id: str | None, client: str = "ev_research", **over) -> tuple:
    row = {
        "request_id": request_id, "user_id": user_id, "client_id": client, "task": "synthesis",
        "prompt_ref": "ev_research/synthesize@2.0~b", "requested_model": "task-synthesis", "route_source": "task",
        "route_reason": "task synthesis", "tier": "mid", "model": "gemini-flash", "attempt": 1, "status": "success",
        "error_type": None, "prompt_tokens": 100, "completion_tokens": 50, "cost_usd": 0.0012, "latency_ms": 800,
        "streamed": False, "cached": False, "canary": False, "pii_redactions": 0,
        "started_at": datetime.now(UTC) - timedelta(seconds=1),
    } | over
    return tuple(row[c] for c in CALL_COLUMNS)


async def test_full_lifecycle(db):
    accounts = AccountRepository(db)
    email = f"it-{uuid.uuid4().hex[:8]}@example.test"
    acct = await accounts.create(email, "correct horse battery", plan="pro")
    with pytest.raises(ConflictError):
        await accounts.create(email.upper(), "correct horse battery", plan="pro")
    assert (await accounts.authenticate(email, "correct horse battery")).id == acct.id
    expires = datetime.now(UTC) + timedelta(days=30)
    updated = await accounts.set_plan(acct.id, "free", expires)
    assert updated and updated.plan == "free" and abs((updated.plan_expires_at - expires).total_seconds()) < 1
    assert await accounts.set_plan(str(uuid.uuid4()), "free", None) is None

    # refresh tokens: rotation + reuse detection that sticks
    tokens = RefreshTokenStore(db, ttl_days=1)
    t1 = await tokens.issue(acct.id)
    uid, t2 = await tokens.rotate(t1)
    assert uid == acct.id
    with pytest.raises(UnauthorizedError, match="reuse"):
        await tokens.rotate(t1)
    with pytest.raises(UnauthorizedError):  # family revoked -> the fresh token is dead too
        await tokens.rotate(t2)

    # a run, its usage and feedback
    runs = RunRepository(db)
    rid = f"it-{uuid.uuid4().hex}"
    await runs.start(request_id=rid, user_id=acct.id, topic="ev_research", session_id="s1", prompt="q?",
                     prompt_fingerprint="fp")
    await runs.start(request_id=rid, user_id=acct.id, topic="ev_research", session_id="s1", prompt="q?",
                     prompt_fingerprint="fp")  # idempotent
    await runs.finish(rid, RunResult("success", None, 900, 100, 50, 0.0012, 1, 3, "ans", False, True))
    await runs.count_daily_run(user_id=acct.id, topic="ev_research", success=True, cached=False)
    await runs.count_daily_run(user_id=acct.id, topic="ev_research", success=True, cached=True)
    await LlmCallRepository(db).insert_batch(
        [_call(rid, acct.id), _call(rid, acct.id, attempt=2, model="gemini-flash-lite", canary=True)],
        [(acct.id, "ev_research", datetime.now(UTC).date(), 2, 200, 100, 0.0024)],
    )
    assert await runs.set_feedback(request_id=rid, user_id=acct.id, topic="ev_research", score=-1, comment="wrong")
    assert await runs.set_feedback(request_id=rid, user_id=acct.id, topic="ev_research", score=-1, comment="wrong")  # same value still "found"
    assert not await runs.set_feedback(request_id=rid, user_id=str(uuid.uuid4()), topic="ev_research", score=1, comment=None)
    await runs.propose_eval_case(request_id=rid, label="negative", comment="wrong")
    await runs.propose_eval_case(request_id=rid, label="positive", comment="ok now")  # candidate -> updated
    assert len(await runs.list_for_user(acct.id, topic=None, limit=10)) == 1
    assert (await runs.recent(topic="ev_research", status="success", limit=5))
    assert len(await runs.llm_calls(rid)) == 2

    usage = UsageRepository(db)
    per_topic = await usage.by_topic(from_day=since(1), user_id=acct.id)
    assert per_topic["ev_research"]["runs"] == 2 and per_topic["ev_research"]["cached_runs"] == 1
    assert per_topic["ev_research"]["total_tokens"] == 300 and per_topic["ev_research"]["llm_calls"] == 2
    assert (await usage.daily_series(from_day=since(1), user_id=acct.id, topic="ev_research"))[0]["runs"] == 2
    top = await usage.top_users(from_day=since(1), limit=500)
    assert next(u for u in top if u["user_id"] == acct.id)["topics"]["ev_research"]["runs"] == 2

    # dashboard queries (calendar ranges)
    today = datetime.now(UTC).date()
    month_start = today.replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    assert today.strftime("%Y-%m") in await usage.months(acct.id)
    in_month = await usage.by_topic(from_day=month_start, to_day=next_month, user_id=acct.id)
    assert in_month["ev_research"]["runs"] == 2
    assert await usage.by_topic(from_day=next_month, to_day=next_month, user_id=acct.id) == {}
    assert await usage.active_users(from_day=month_start, to_day=next_month) >= 1
    start = datetime.combine(month_start, datetime.min.time(), tzinfo=UTC)
    end = datetime.combine(next_month, datetime.min.time(), tzinfo=UTC)
    stats = await runs.stats(start=start, end=end, user_id=acct.id)
    assert stats["runs"] == 1 and stats["successful"] == 1 and stats["negative_feedback"] == 1
    assert len(await runs.list_for_user(acct.id, topic=None, limit=10, start=start, end=end)) == 1
    models = await AdminMetrics(db).models_between(start, end)
    assert next(m for m in models if m["model"] == "gemini-flash")["total_tokens"] >= 150
    counts = await AdminMetrics(db).user_counts(month_start, next_month)
    assert counts["total"] >= 1 and counts["new_signups"] >= 1 and counts["by_plan"]

    # quality
    evals = EvalRepository(db)
    pending = await evals.pending_online(1000)
    assert any(p["request_id"] == rid for p in pending)
    assert await evals.save_online_result(topic="ev_research", request_id=rid, passed=True, judge_score=4.25,
                                          scores={"groundedness": 4}, rationale="ok", cost_usd=0.0012, latency_ms=900)
    assert not await evals.save_online_result(topic="ev_research", request_id=rid, passed=False, judge_score=1,
                                              scores={}, rationale="dup", cost_usd=0, latency_ms=1)
    assert all(p["request_id"] != rid for p in await evals.pending_online(1000))
    run_id = await evals.save_offline_run(
        {"topic": "ev_research", "cases": 1, "pass_rate": 1.0, "mean_judge_score": 4.5, "mean_cost_usd": 0.001,
         "p95_latency_ms": 900, "git_sha": "abc", "label": "it"},
        True,
        [{"case_id": "c1", "request_id": None, "passed": True, "judge_score": 4.5, "scores": {"relevance": 5},
          "failures": [], "rationale": "fine", "cost_usd": 0.001, "latency_ms": 900}],
    )
    assert run_id > 0
    assert any(r["id"] == run_id for r in await evals.latest_offline("ev_research"))
    assert (await evals.online_scores("ev_research"))[0]["score_24h"] is not None
    now = datetime.now(UTC)
    stats = await evals.window_stats("ev_research", now - timedelta(hours=1), now + timedelta(minutes=1))
    assert stats["runs"] >= 1 and stats["tiers"].get("mid")
    await evals.save_drift(topic="ev_research", window_start=now - timedelta(hours=24), window_end=now,
                           metrics={"error_rate": {"current": 0.1}}, flagged=["error_rate"])
    assert (await evals.latest_drift("ev_research"))[0]["flagged"] == ["error_rate"]
    cases = await evals.list_cases(topic="ev_research", status="candidate", label="positive", limit=100)
    case = next(c for c in cases if c["source_request_id"] == rid)
    assert case["comment"] == "ok now"
    assert (await evals.update_case(case["id"], status="approved", checks={"must_contain": ["kWh"]}))["checks"] == {"must_contain": ["kWh"]}
    assert any(c["id"] == case["id"] for c in await evals.approved_cases())
    assert await evals.mark_exported([case["id"]]) == 1

    # admin analytics (exercise every query shape incl. percentiles)
    metrics = AdminMetrics(db)
    models = await metrics.models("24h")
    flash = next(m for m in models if m["model"] == "gemini-flash")
    assert flash["p95_ms"] == 800 and flash["attempts"] >= 1
    assert await metrics.routing("24h")
    assert next(t for t in await metrics.topics("24h") if t["topic"] == "ev_research")["runs"] >= 1
    assert any(e["prompt_ref"].endswith("~b") for e in await metrics.experiments("ev_research", "24h"))
    assert any(c["canary"] for c in await metrics.canaries("24h"))

    # retention with tiny windows touches nothing recent; export + erase
    out = await RetentionRepository(db, chunk=2).apply(RetentionConfig(
        run_text_days=30, llm_calls_days=180, eval_results_days=365, expired_refresh_tokens_days=7))
    assert set(out) == {"agent_runs_text", "eval_cases_text", "llm_calls", "eval_results", "refresh_tokens",
                        "guardrail_events", "interrupted_runs"}
    exported = await accounts.export(acct.id)
    assert exported["account"]["email"] == email and len(exported["runs"]) == 1
    await accounts.erase(acct.id)
    assert await accounts.get(acct.id) is None
    assert len(await runs.llm_calls(rid)) == 2  # ledger kept...
    assert await db.fetchval("SELECT COUNT(*) AS n FROM llm_calls WHERE request_id = %s AND user_id IS NOT NULL",
                             (rid,)) == 0  # ...but anonymised


# ------------------------------------------------------------------ S2: facts, queue, profile, demand
async def test_catalog_facts_store_refresh_review_and_select(db):
    from agency_platform.catalog import Fact, FactStatus, SourceKind
    from agency_platform.repositories import CatalogFactRepository

    repo = CatalogFactRepository(db)
    ent = f"test|{uuid.uuid4().hex[:8]}"
    now = datetime.now(UTC)
    web = Fact("ev", ent, "body_type", "crossover", SourceKind.WEB, "blog", "https://blog.example/a", now,
               now + timedelta(days=30), FactStatus.VERIFIED, quote="a compact crossover")
    wiki = Fact("ev", ent, "body_type", "SUV", SourceKind.OPEN_DATA, "Wikidata", "https://www.wikidata.org/x",
                now - timedelta(days=5), now + timedelta(days=300), FactStatus.VERIFIED)
    review = Fact("ev", ent, "factory_country", "KR", SourceKind.MAKER, "kia.com", "https://kia.example/ev3", now,
                  now + timedelta(days=180), FactStatus.NEEDS_REVIEW, quote="built in Gwangmyeong, Korea")
    ids = [await repo.save(f) for f in (web, wiki, review)]
    assert all(ids)
    cur = await repo.current("ev", [ent], None, now)
    assert cur[(ent, "body_type")].value == "SUV"                     # open data beats the newer web value
    assert (ent, "factory_country") not in cur                          # not reviewed yet
    assert await repo.missing("ev", [ent], ["body_type", "factory_country", "seats"], now) == \
        [(ent, "factory_country"), (ent, "seats")]
    assert [f.id for f in await repo.needs_review("ev") if f.entity == ent] == [ids[2]]
    assert await repo.review(ids[2], FactStatus.VERIFIED, "admin@example.com")
    assert (await repo.current("ev", [ent], ["factory_country"], now))[(ent, "factory_country")].value == "KR"
    # a rejected fact stays rejected when the same source is fetched again
    await repo.review(ids[0], FactStatus.REJECTED, "admin@example.com")
    await repo.save(web)
    again = [f for f in await repo.facts("ev", [ent], ["body_type"]) if f.source_url == web.source_url]
    assert [f.status for f in again] == [FactStatus.REJECTED]


async def test_enrichment_queue_is_idempotent_prioritised_and_claimable(db):
    from agency_platform.repositories import EnrichmentQueueRepository

    q = EnrichmentQueueRepository(db)
    ent = f"test|{uuid.uuid4().hex[:8]}"
    await q.enqueue("ev", ent, "price_fr", "nightly")
    await q.enqueue("ev", ent, "price_fr", "nightly")                      # no duplicate
    await q.enqueue("ev", ent, "seats", "nightly")
    await q.enqueue("ev", ent, "seats", "user_need")                       # same item, higher priority
    claimed = [i for i in await q.claim(100, domain="ev") if i.entity == ent]
    assert [(i.field, i.reason, i.attempts) for i in claimed] == [("seats", "user_need", 1), ("price_fr", "nightly", 1)]
    assert [i for i in await q.claim(100, domain="ev") if i.entity == ent] == []   # nothing left to claim
    await q.enqueue("ev", ent, "seats", "nightly")                         # running → left alone
    await q.finish(claimed[0].id, ok=True)
    await q.finish(claimed[1].id, ok=False, error="maker site blocked")
    await q.enqueue("ev", ent, "price_fr", "expired")                      # finished → queued again
    again = [i for i in await q.claim(100, domain="ev") if i.entity == ent]
    assert [(i.field, i.attempts) for i in again] == [("price_fr", 2)]
    await q.finish(again[0].id, ok=True)


async def test_profile_upsert_never_overwrites_an_answer_with_a_default_and_is_erased_with_the_account(db):
    from agency_platform.repositories import PreferenceRepository

    accounts = AccountRepository(db)
    user = await accounts.create(f"pref-{uuid.uuid4().hex[:8]}@example.com", "a-long-password-123", plan="free")
    prefs = PreferenceRepository(db)
    await prefs.set_many(user.id, "ev", {"km_per_year": {"min": 15000, "max": 25000}, "home_charging": "none"}, "form")
    await prefs.set_many(user.id, "ev", {"km_per_year": 13000, "budget": "<30k"}, "default")
    got = await prefs.get(user.id, "ev")
    assert got["km_per_year"].value == {"min": 15000, "max": 25000} and got["km_per_year"].source == "form"
    assert got["budget"].value == "<30k" and got["budget"].source == "default"
    await prefs.set_many(user.id, "ev", {"budget": "30-40k"}, "chat")             # the user changed their mind
    assert (await prefs.get(user.id, "ev"))["budget"].value == "30-40k"
    assert [p["pref_key"] for p in (await accounts.export(user.id))["preferences"]] == \
        ["budget", "home_charging", "km_per_year"]
    assert await prefs.delete(user.id, "ev", ["budget"]) == 1
    await accounts.erase(user.id)
    assert await prefs.get(user.id, "ev") == {}                                    # gone with the account


async def test_demand_counts_are_weekly_and_anonymous(db):
    from agency_platform.repositories import DemandStatsRepository

    d = DemandStatsRepository(db)
    cat = f"ev · test {uuid.uuid4().hex[:6]} · SUV"
    for _ in range(3):
        await d.bump("ev", cat)
    await d.bump("ev", cat, at=datetime.now(UTC) - timedelta(weeks=10))           # too old for the top list
    top = {r["category"]: int(r["count"]) for r in await d.top("ev", weeks=4, limit=500)}
    assert top[cat] == 3


async def test_enrichment_pipeline_runs_on_the_real_queue_and_fact_store(db):
    from agency_platform.catalog import SourceKind
    from agency_platform.enrichment import Candidate, EnrichmentPipeline, FieldSpec
    from agency_platform.repositories import CatalogFactRepository, EnrichmentQueueRepository

    class Open:
        id = "open"

        async def fetch(self, req, spec):
            return [Candidate("SUV", "body style: SUV", SourceKind.OPEN_DATA, "Wikidata",
                              f"https://www.wikidata.org/{req.entity}", datetime.now(UTC))]

    class Maker:
        id = "web"

        async def fetch(self, req, spec):
            return [Candidate("crossover", "a compact crossover", SourceKind.MAKER, "kia.com",
                              f"https://kia.example/{req.entity}", datetime.now(UTC),
                              page_text="The EV3 is a compact crossover.")]

    spec = FieldSpec(description="body style", type="choice", choices={"suv": ["SUV", "crossover"]},
                     sources=["open"], web={"sites": {"kia.example": "maker"}}, approval="two_sources_agree",
                     valid_days=365)
    ent = f"test|{uuid.uuid4().hex[:8]}"
    queue, facts = EnrichmentQueueRepository(db), CatalogFactRepository(db)
    await queue.enqueue("ev_it", ent, "body_type", "user_need")
    report = await EnrichmentPipeline("ev_it", {"body_type": spec}, {"open": Open(), "web": Maker()},
                                      facts, queue).run(5)
    assert report.verified == 1
    stored = await facts.facts("ev_it", [ent], ["body_type"])
    assert sorted(f.status.value for f in stored) == ["verified", "verified"]     # the first was promoted
    assert (await facts.current("ev_it", [ent], ["body_type"], datetime.now(UTC)))[(ent, "body_type")].value == "suv"
    assert await queue.claim(5, domain="ev_it") == []                              # finished, not re-claimed


async def test_the_enrichment_system_account_exists_and_cannot_log_in(db):
    from agency_platform.enrichment import SYSTEM_USER_ID

    row = await db.fetchrow("SELECT email, role, plan, is_active, hashed_password FROM users WHERE id = %s",
                            (SYSTEM_USER_ID,))
    assert row["role"] == "service" and row["plan"] == "internal" and not row["is_active"]
    with pytest.raises(UnauthorizedError):
        await AccountRepository(db).authenticate(row["email"], "anything")


async def test_ev_candidates_join_catalogue_facts_and_electricity_price(db):
    from agency_platform.catalog import Fact, FactStatus, SourceKind, entity_key
    from agency_platform.repositories import CatalogFactRepository, EvCandidateRepository, PreferenceRepository

    tag = uuid.uuid4().hex[:6]
    make = f"Testmake{tag}"
    for i, (variant, year, rng, dc, cons) in enumerate([("Standard", 2024, 410, 128, 16.5), ("Long Range", 2025, 560, 175, 15.2),
                                                        ("Old", 2015, 150, 50, 18.0)]):
        await db.execute(
            """INSERT INTO ev_catalog (source, source_id, make, model, variant, release_year, usable_battery_kwh,
                                       consumption_kwh_100km, est_range_km, dc_max_kw)
               VALUES ('test', %s, %s, 'EV9X', %s, %s, 60, %s, %s, %s)""", (f"{tag}-{i}", make, variant, year, cons, rng, dc))
    ent = entity_key(make, "EV9X")
    now = datetime.now(UTC)
    await CatalogFactRepository(db).save(Fact("ev", ent, "price_fr", 41990, SourceKind.MAKER, "maker", "https://m.example/p",
                                              now, now + timedelta(days=30), FactStatus.VERIFIED, quote="41 990 €"))
    await CatalogFactRepository(db).save(Fact("ev", ent, "factory_country", "KR", SourceKind.OPEN_DATA, "Wikidata",
                                              "https://w.example/q", now, now + timedelta(days=30),
                                              FactStatus.NEEDS_REVIEW, quote="Korea"))
    await db.execute("""INSERT INTO country_level_info (country_code, metric, value, currency, source)
                        VALUES ('ZZ', 'electricity_price_per_kwh', 0.2516, 'EUR', 'Eurostat')
                        ON DUPLICATE KEY UPDATE value = 0.2516""")
    repo = EvCandidateRepository(db)
    [c] = [c for c in await repo.candidates(now, since_year=2020) if c["entity"] == ent]
    assert (c["year"], c["range_km"], c["dc_kw"], c["consumption_kwh_100km"]) == (2025, 560, 175.0, 15.2)
    assert c["price_fr"] == 41990 and c["factory_country"] is None          # not reviewed → not used
    assert c["name"] == f"{make} EV9X"
    assert await repo.electricity_price("ZZ") == (0.2516, "Eurostat")
    accounts = AccountRepository(db)
    user = await accounts.create(f"adv-{tag}@example.com", "a-long-password-123", plan="free")
    prefs = PreferenceRepository(db)
    await prefs.set_many(user.id, "ev", {"budget": {"option": "b30_40"}}, "form")
    await prefs.set_many(user.id, "general", {"country": "FR"}, "chat")
    assert [(d, p.key) for d, p in await prefs.all(user.id)] == [("ev", "budget"), ("general", "country")]
    await accounts.erase(user.id)


async def test_sign_up_profile_is_atomic_editable_listed_and_erased(db):
    from agency_platform.auth.profiles import ProfileFields, ProfileIn, ProfileRepository
    accounts, profiles = AccountRepository(db), ProfileRepository(db)
    fields = {"first_name": "Nguyễn", "last_name": "O'Neil", "date_of_birth": "1996-04-12", "occupation": "student",
              "organization": "Sorbonne", "country": "FR", "use_cases": ["ev", "finance"]}
    email = f"it-{uuid.uuid4().hex[:8]}@example.test"
    acct = await accounts.create(email, "correct horse battery", plan="none", profile=ProfileIn(**fields, accept_terms=True))
    got = await profiles.get(acct.id)
    assert got and got.first_name == "Nguyễn" and got.use_cases == ["ev", "finance"] and got.terms_accepted_at

    # a duplicate email: no second account and no orphan profile (one transaction)
    before = await db.fetchval("SELECT COUNT(*) AS n FROM user_profiles")
    with pytest.raises(ConflictError):
        await accounts.create(email, "correct horse battery", plan="none", profile=ProfileIn(**fields, accept_terms=True))
    assert await db.fetchval("SELECT COUNT(*) AS n FROM user_profiles") == before

    edited = await profiles.update(acct.id, ProfileFields(**fields | {"occupation": "other", "occupation_other": "Pilot",
                                                                      "use_cases": []}))
    assert edited and edited.occupation_other == "Pilot" and edited.use_cases == []
    assert (await profiles.create(acct.id, ProfileIn(**fields, accept_terms=True))).occupation == "other"  # no-op

    listed = {r["email"]: r for r in await accounts.list_accounts("none", 500)}
    assert listed[email]["first_name"] == "Nguyễn" and listed[email]["occupation"] == "other"
    assert (await accounts.export(acct.id))["profile"]["last_name"] == "O'Neil"

    await accounts.erase(acct.id)                                             # ON DELETE CASCADE
    assert await profiles.get(acct.id) is None
