# Data (MySQL & Redis)

## MySQL

Local: MySQL 8.4 in compose (started with HeatWave's defaults: primary key required, UTC, utf8mb4).
Production: OCI HeatWave MySQL. Schema = `migrations/NNNN_*.sql`, applied by the `migrate` job — and, for a
fresh database, the CREATE-only **`migrations/baseline.sql`** (see *Schema: migrations and the baseline* below).

| Table | One row per | Written by |
|---|---|---|
| `users` | account (email, role, plan, plan expiry) | edge |
| `refresh_tokens` | issued refresh token (hashed), with its session family | edge |
| `agent_runs` | question answered by a topic (status, tokens, cost, latency, PII-redacted prompt/answer, feedback) | topic services |
| `conversations` | chat history: one row per conversation (id = chat `session_id`, title, pinned, turns) — its messages are that session's `agent_runs` | edge (`/chat`) |
| `llm_calls` | LLM attempt (model, tier, why, tokens, cost, latency, cache/canary) | model gateway |
| `usage_daily` | user × topic × day (runs, calls, tokens, cost) — billing / dashboards | gateway + topics |
| `country_level_info`, `ev_model_specs`, `ev_research_runs` | verified EV facts (cached) and the EV audit log | EV Helper |
| `product_offers` | verified offer seen (price history) | Product Finder |
| `eval_cases`, `eval_runs`, `eval_results`, `drift_reports` | evaluation data | quality worker, feedback |
| `images` | stored picture (web or upload): object key in the bucket, owner, chat | edge, EV Helper |
| `guardrail_events` | blocked / flagged input or output (kind, action, detail) | every service |
| `settings_versions`, `settings_drafts` | live config override per section · draft waiting to be applied | Admin → Settings |
| `eval_datasets`, `config_tests` | uploaded test set (versioned, in the bucket) · a draft tested on a dataset | Admin → Experiments |
| `ev_catalog` | EV variant from Open EV Data (battery, range, AC/DC, charging curve) | EV knowledge base job |
| `skill_versions`, `skill_files`, `skills` | installed skill version · its files · which version is active for which assistant | Admin → Skills |
| `catalog_facts` | one verified fact about a catalogue entity, with source, quote and review status | data enrichment |
| `enrichment_queue` | one value to look up (entity × field), with priority and claim | advisor, nightly job |
| `user_profiles` | the person behind an account (1:1): name, date of birth, occupation, optional details, terms accepted | sign-up, Account → Profile |
| `user_preferences` | one saved answer ("About you") per user × domain × key | advisor, account |
| `demand_stats` | anonymous weekly count per category of what people looked for | advisor |

### How the tables relate

Read it in five groups. Solid lines are **real foreign keys** (the database enforces them; deleting a user deletes
their rows — *ON DELETE CASCADE*, that's how "delete my account" erases everything). Dotted lines are **logical
links** by id (no foreign key on purpose: these tables are written by other services or kept after the user is gone).

```mermaid
erDiagram
  users ||--o{ refresh_tokens : "user_id (FK, cascade)"
  users ||--o{ conversations : "user_id (FK, cascade)"
  users ||--o{ agent_runs : "user_id (FK, cascade)"
  users ||--o{ usage_daily : "user_id (FK, cascade)"
  users ||--o{ ev_research_runs : "user_id (FK, cascade)"
  users ||--o{ user_preferences : "user_id (FK, cascade)"
  users ||--o| user_profiles : "user_id (PK + FK, cascade)"
  conversations ||..o{ agent_runs : "id = session_id (logical)"
  agent_runs ||..o{ llm_calls : "request_id (logical)"
  agent_runs ||..o{ images : "request_id / session_id (logical)"
  agent_runs ||..o{ guardrail_events : "request_id (logical)"
  agent_runs ||..o| eval_cases : "source_request_id (from 👍/👎)"
  agent_runs ||..o| eval_results : "request_id (online judging)"

  users {
    char36 id PK
    varchar email UK
    varchar hashed_password
    varchar role "user | admin | service"
    varchar plan "none | free | pro | internal"
    datetime plan_expires_at
    bool is_active
    int daily_question_limit "null = default (20)"
  }
  user_profiles {
    char36 user_id PK,FK
    varchar first_name
    varchar last_name
    date date_of_birth
    varchar occupation "student | software_it | … | other"
    varchar occupation_other
    varchar organization
    char2 country
    json use_cases
    varchar referral
    datetime terms_accepted_at
  }
  refresh_tokens {
    bigint id PK
    char36 user_id FK
    char64 token_hash UK
    char36 family_id "rotation family"
    datetime expires_at
    datetime revoked_at
  }
  conversations {
    varchar id PK "= chat session_id"
    char36 user_id PK, FK
    varchar title
    bool pinned
    int turns
    text summary
  }
  agent_runs {
    varchar request_id PK
    char36 user_id FK
    varchar topic
    varchar session_id
    mediumtext prompt "PII-redacted, nulled after 30 days"
    mediumtext answer
    varchar status
    decimal cost_usd
    smallint feedback_score
  }
  llm_calls {
    bigint id PK
    varchar request_id
    varchar client_id "edge | topic | quality"
    varchar model
    varchar tier
    decimal cost_usd
    int latency_ms
  }
  usage_daily {
    char36 user_id PK, FK
    varchar topic PK
    date day PK
    int runs
    decimal cost_usd
  }
  user_preferences {
    char36 user_id FK
    varchar domain
    varchar pref_key
    json value
    varchar source "form | chat | account | default"
  }
```

```mermaid
erDiagram
  eval_runs ||--o{ eval_results : "eval_run_id (FK, cascade) — offline"
  eval_cases ||..o{ eval_results : "case_id (logical)"
  eval_datasets ||--o{ config_tests : "dataset_id"
  settings_drafts ||..o{ config_tests : "draft_id — test a draft before applying"
  settings_drafts ||..o{ settings_versions : "applied → one version per section"
  skill_versions ||--o{ skill_files : "version_id (FK, cascade)"
  skills }o--|| skill_versions : "active_version_id (FK)"

  eval_runs {
    bigint id PK
    varchar kind
    varchar topic
    decimal pass_rate
    bool gate_passed
  }
  eval_results {
    bigint id PK
    varchar kind "offline | online"
    bigint eval_run_id FK
    varchar request_id
    bool passed
    decimal judge_score
  }
  eval_cases {
    bigint id PK
    varchar topic
    varchar source_request_id UK
    varchar label
    varchar status
    json checks
  }
  settings_drafts {
    bigint id PK
    json content
    json based_on
    varchar status
  }
  settings_versions {
    bigint id PK
    varchar name
    json content
    varchar author
  }
  skill_versions {
    bigint id PK
    varchar name
    int version
    char40 commit_sha
  }
  skills {
    varchar name PK
    bigint active_version_id FK
    bool enabled
    json assistants
  }
```

```mermaid
erDiagram
  ev_catalog ||..o{ catalog_facts : "make|model = entity (logical)"
  catalog_facts ||..o| enrichment_queue : "entity × field to (re)verify"
  user_preferences ||..o{ demand_stats : "anonymised: no user id"
  country_level_info {
    varchar country_code
    varchar metric "electricity / petrol / diesel price"
    decimal value
    bool official
  }
  ev_catalog {
    bigint id PK
    varchar make
    varchar model
    decimal usable_battery_kwh
    int est_range_km
    decimal dc_max_kw
    json charging_curve
  }
  catalog_facts {
    bigint id PK
    varchar domain
    varchar entity "kia|ev3"
    varchar field
    json value
    varchar source_url
    varchar quote
    varchar status "verified | needs_review | rejected"
  }
  enrichment_queue {
    bigint id PK
    varchar entity
    varchar field
    varchar reason
    int priority
    varchar status
    char32 claim_token
  }
  demand_stats {
    date week
    varchar domain
    varchar category
    int count
  }
```

**Why logical links and not foreign keys everywhere?** `llm_calls` is written by the model gateway, `agent_runs`
by the topic services — each service owns its tables and must not fail because another one's row isn't there yet.
Usage and quality data must also outlive a deleted conversation (costs are still real). Personal data hangs off `users`
with real foreign keys, so deleting a user deletes it with them; the rest is removed by the account-deletion code.

Rules:

- **All SQL lives in repositories** (`libs/agency_platform/agency_platform/repositories/`, `auth/accounts.py`,
  and each topic's `repository.py`). Routes and agents call repositories — never SQL.
- Migrations are **forward-only and re-runnable** (MySQL DDL isn't transactional). Never edit an applied
  migration; add `NNNN_next.sql`.

### Schema: migrations and the baseline

```mermaid
flowchart TD
  J[agency-migrate Job · every Sync] --> Q{database empty?}
  Q -->|"yes (new environment)"| B["baseline.sql in one step<br/>29 × CREATE TABLE + seed rows"]
  B --> R["record 0001 … 0020 as applied<br/>(each file's checksum)"]
  Q -->|"no (dev today)"| N[apply only the numbered files not yet applied]
  R --> N
  N --> C{an applied file was edited?}
  C -->|yes| X[stop: Sync fails, old version keeps running]
  C -->|no| OK[done]
```

| | |
|---|---|
| **`baseline.sql`** | the whole schema as **CREATE TABLE only** (no ALTER), tables ordered so every foreign key points at a table above it, plus seed rows (the system enrichment account). The header `-- baseline: 0020_user_profiles` names the last migration folded in |
| **Generated, never hand-written** | `scripts/schema_baseline.py` runs every migration on an empty scratch MySQL and writes what MySQL itself reports (`SHOW CREATE TABLE`). Hand-merging ALTERs is how schemas drift |
| **Proven equal** | `tests/test_schema_baseline.py` builds one database from the migrations and one from the baseline and compares every table, the seed rows and the recorded checksums (needs two empty MySQL databases; the file checks run in CI) |
| **History is never rewritten** | an existing database never gets the baseline, and an applied file that changes still stops the run (checksum) — dev keeps its data |
| **New change** | add `NNNN_next.sql` as usual (it runs after the baseline on a new database). From time to time regenerate the baseline so new environments stay CREATE-only |
- Timestamps are UTC (`DATETIME(6)`), money is `DECIMAL`, ids are UUID strings.

## Chat memory

The full picture with diagrams: **[Chat memory](memory.md)**.

What an assistant remembers of the current chat: the last messages, word for word (EV / Finance / Product Finder
read the last 4). **One memory per chat**, shared by every assistant — switching assistant keeps the context.

| Copy | Where | Kept |
|---|---|---|
| fast | Redis `sess:<user>:<chat>` (last 20 messages) | 24 h after the last message |
| durable | MySQL `agent_runs` of that chat (PII-redacted) | text 30 days (`config/privacy.yaml`) |

When Redis has nothing (expired, restarted), the runner reloads the chat's last answered turns from MySQL and puts
them back into Redis — reopening an old chat continues with context. Deleting a chat erases both.

**Long chats** — the older part of a chat (beyond the last 4 messages) is kept as a short **running summary**
(`conversations.summary`, ≤ 8 bullets): after an answer, in the background, the cheap model (task `summarization`,
low tier) folds the older messages into it once 6 of them are not summarized yet (≈ every 3 questions). Every
assistant gets "summary + last 4 messages + question". The prompt is `prompts/memory.yaml` (editable, versioned).

## Redis

Everything in Redis expires or can be rebuilt — losing it loses no permanent data.

| Key pattern | What |
|---|---|
| `usage:tok:<user>:<day>`, `usage:cost:…`, `usage:topic:…`, `usage:req:<topic>:…` | live daily usage + quota counters |
| `usage:run:<request_id>` | tokens/cost of one run (read when the run finishes) |
| `rl:<key>:<window>` | rate limits (per user, login, register) |
| `acct:<user>` | 60 s account/plan cache |
| `sess:<user>:<chat>` | chat memory: the last 20 messages, **one per chat** (shared by all assistants), 24 h — reloaded from MySQL `agent_runs` when gone |
| `rcache:<topic>:…` | response cache (identical first-turn questions) |
| `llmcache:…`, `route:judge:…` | LLM call cache, routing-judge verdicts |
| `fx:…`, `mkt:…` | exchange rates, market data |

Browse it: [redis.everesto.live](https://redis.everesto.live) (GitHub login, platform-team).

!!! note "Shared Redis"
    In the platform Redis each app gets its own user, limited to keys starting with its `REDIS_KEY_PREFIX`
    (Backstage → Create deployment → Redis). Every key is built with `rkey()` (`agency_platform/cache.py`),
    which puts `REDIS_KEY_PREFIX` in front (empty locally) — e.g. `orchid-agency-backend:usage:tok:…`.
    New Redis code must build its keys with `rkey()` too, or the shared Redis answers `NOPERM`.


## Pictures

The pictures themselves are in **OCI Object Storage** (bucket `dev-agency-media`, private, versioning off,
`oracle_infra` 03_storage). MySQL `images` (migration 0007) only says what each one is and who may see it.

| Kind | Where in the bucket | Who sees it | Deleted |
|---|---|---|---|
| **web** — EV "show me a picture of the Model Y" | `agency/web/<sha256 of the source>` | everyone (public web pictures) | never (shared, stored once) |
| **upload** — a picture the user sent with a question | `agency/uploads/<user>/<chat>/<UTC time>-<8 hex>.jpg` | only that user | with the chat · the account · after 30 days (retention) |

- **Web:** the one found with the cached specs is reused (`ev_model_specs.image_url`, no new search), otherwise one
  image search, remembered for next time. Downloaded once: public address only, ≤ 1.5 MB, no redirects.
- **Uploads:** sent only when the user presses **Send** (paste / drop / 📎 only show a preview in the browser, which
  also shrinks the picture to ≤ 1600 px). Max 4 per message, ≤ 2 MB, JPEG / PNG / WebP — the type is decided from
  the file's bytes. 60 per user per day.
- **What the assistants get:** never the picture. A cheap vision model (task `vision`, `prompts/vision.yaml`) writes
  one line per picture, appended to the question. So every assistant works unchanged, the chat memory stays
  small, and follow-up questions don't pay for the picture again.
- **Serving:** only through `GET /api/v1/images/<id>` (web: public, cached for a year · uploads: owner's Bearer
  token only). The chat shows only `/api/v1/images/<id>` pictures, never third-party links.
- **Settings:** `S3_*` in `.env.example`. Not set → no pictures in answers, uploads refused; everything else works.


## Guardrail events

MySQL `guardrail_events` (migration 0008) + Prometheus `agency_guardrail_events_total{service,kind,action}`: one
row every time a guardrail fires — quota / rate limit / plan, input rejected, injection attempt (question or text in
a picture), PII masked before an LLM call, a number not found on its source page (dropped), unsafe address,
refused upload. **Never the user's text** — only what fired, where, and short technical detail (pattern names,
counts, a domain). Admin → Guardrails reads it; kept `privacy.yaml → retention.guardrail_events_days` (90).

Injection check: `config/guardrails.yaml → injection` — `off` / `flag` (log, still answer) / `block` (refuse; in
a picture only that picture's text is withheld), `threshold`, optional `llm_check` (a cheap model's second
opinion for borderline questions).

## Settings overrides

MySQL `settings_versions` (migration 0009): Admin → Settings saves. The YAML files in `config/` stay the defaults;
a version stores only what differs. Newest version per section is live in every service within ~10 s (Redis
counter `settings:rev`, checked by each service). A value that doesn't validate is refused when saving; if one
ever didn't validate at load, the service keeps serving the file alone. Rollback = a new version with an old
one's content. Sections: plans, guardrails, memory, privacy, evals.


## Experiments: drafts, datasets, config tests

```mermaid
flowchart LR
  file[["agency-config.json<br/>(export / edit / import)"]]:::file --> draft[(settings_drafts<br/>draft #12)]:::db
  edit([Admin → Settings<br/>Save as draft]):::ui --> draft
  ds[["dataset.jsonl<br/>(upload)"]]:::file --> bucket[(bucket<br/>agency/datasets/…)]:::db
  draft --> test{{config test<br/>dataset × live vs draft}}:::job
  bucket --> test
  test --> res[(config_tests<br/>results side by side)]:::db
  res --> ui2([Admin → Experiments<br/>compare → Apply / Discard]):::ui
  ui2 -- Apply --> live[(settings_versions<br/>live in ~10 s)]:::db
  classDef file fill:#fef3c7,stroke:#d97706,color:#78350f
  classDef db fill:#e2e8f0,stroke:#475569,color:#0f172a
  classDef ui fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
  classDef job fill:#ede9fe,stroke:#7c3aed,color:#4c1d95
```

- **Drafts** (`settings_drafts`, 0010): `{section: override}`; from an imported config file or "Save as draft".
  Applying = one `settings_versions` row per changed section. Sections: plans, models, guardrails, memory, privacy,
  evals and `prompts_<topic>` for every `prompts/*.yaml`.
- **Per-request draft:** header `X-Agency-Config-Draft: <id>`, honoured only for admin / service accounts; carried
  to the model gateway as a signed call-token claim. Every config file returns file + draft **for that request
  only**; live traffic never sees it.
- **Datasets** (`eval_datasets`, 0011): JSONL in the bucket, one row per version; checked line by line on upload
  (schema, known assistant, unique ids, ≤ 500 cases, ≤ 2 MB).
- **Config tests** (`config_tests`, 0012): queued by an admin (≤ 50 cases, cost estimate shown), run by the quality
  worker (CronJob `agency-experiments`, every 2 min) as the eval account: each case live and with the draft, both
  checked and judged by the same judge (never the draft's), progress after each case, cancellable.


## EV knowledge base (Germany + France first)

The EV Helper answers from **our own data first** and searches the web only when that can't answer:

```mermaid
flowchart LR
  q([🧑 EV question]):::user --> t{{triage}}:::svc --> ev{{EV Helper}}:::svc
  ev --> c1[(① specs verified earlier<br/>ev_model_specs)]:::db
  c1 -- missing --> c2[(② Open EV Data catalogue<br/>ev_catalog · ~1,300 EVs)]:::db
  c2 -- missing --> w1[🌐 ③ web search + read page<br/>numbers checked on the page]:::web
  ev --> p1[(① official prices<br/>Eurostat · Oil Bulletin)]:::db
  p1 -- missing / stale --> w2[🌐 ② web search]:::web
  job[[⏱️ ev-kb-refresh<br/>weekly + first start]]:::job --> c2
  job --> p1
  classDef user fill:#fef3c7,stroke:#d97706,color:#78350f,stroke-width:2px
  classDef svc fill:#dbeafe,stroke:#2563eb,color:#1e3a8a,stroke-width:2px
  classDef db fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px
  classDef web fill:#fee2e2,stroke:#dc2626,color:#7f1d1d,stroke-width:2px
  classDef job fill:#ede9fe,stroke:#7c3aed,color:#4c1d95,stroke-width:2px
```

| Data | Source | Refresh | Table |
|---|---|---|---|
| Household electricity price, all taxes | **Eurostat** `nrg_pc_204` (2,500–4,999 kWh/year band) | twice a year (job weekly) | `country_level_info` (`official = 1`) |
| Petrol 95 + diesel price, all taxes | **EU Weekly Oil Bulletin** | weekly | `country_level_info` (`official = 1`) |
| EV specs: usable battery, average consumption, AC/DC power, charging curve | **Open EV Data** — MIT + attribution (credited in every answer that uses it) | weekly | `ev_catalog` |

- Countries: `config/agents/ev_research.yaml → kb.countries` (DE, FR). Both official sources cover the whole EU —
  adding a country = adding its code.
- **Range from the catalogue is an estimate** (usable battery ÷ average consumption, not WLTP) and the answer says so;
  the closest model year and the other versions are named.
- A source that fails keeps its last good data; official rows stay valid 220 days (`kb.official_staleness_days`),
  crawled ones 30.
- Not covered yet: car purchase prices, incentives, public charging prices, real consumption of petrol/diesel
  comparison cars (a disclosed 7 L/100 km assumption until then).


### EV questions without one specific car: the tool agent

The fixed EV path handles one car, two cars and EV vs petrol/diesel. **Every other EV question** (lists, "which EV
charges fastest", charging costs in a country, charging times, buying advice) goes to a **tool-using agent**: the
model chooses tools, the tools return the facts, code does the arithmetic.

| Tool | Answers with |
|---|---|
| `search_catalog(filters, sort_by)` | Open EV Data catalogue — find / rank EVs |
| `car_specs(make, model)` | verified cache → catalogue → web (numbers checked on the page) |
| `energy_prices(country)` | official electricity + fuel prices (Eurostat, Oil Bulletin), web only if missing |
| `running_costs(country, consumption, km)` | calculated yearly / monthly / per-100 km cost, optionally vs petrol/diesel |
| `charging_time(make, model, from %, to %, charger kW)` | minutes along the car's charging curve |

At most 5 model ↔ tool rounds, then it must answer; every tool call is in the run's trace. The prompt
(`prompts/ev_research.yaml → tool_agent`) forbids numbers that didn't come from a tool.
