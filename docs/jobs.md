# Jobs & schedules

> **For:** anyone who changes or debugs what the jobs do. **Read first:** [Architecture](architecture.md).
> **How the cluster runs them** (Argo CD Sync hooks and waves, CronJob settings, kubectl, pausing, troubleshooting):
> [agency-backend-gitops docs → Jobs](/catalog/default/resource/agency-backend-gitops/docs/jobs/).
> In Backstage: agency-backend-gitops → **CD tab → Scheduled jobs** shows every job's schedule, last runs and logs.

The agency has **six long-running services** (they answer requests) and **nine jobs** (they start, do one piece of
work and stop). Services serve users; jobs keep the system healthy behind the scenes: they set up the database,
create the built-in accounts, check answer quality, delete old personal data and keep the EV data fresh.

## 1. The big picture

**Services** (the request path, details in [Architecture](architecture.md)):

```mermaid
flowchart LR
  U([Users · web app]) --> EG["edge gateway<br/>public API · login · /chat"]
  EG --> T["assistants<br/>EV Helper · Product Finder · Finance Analyst"]
  T --> MG["model gateway<br/>the only one with the LLM key"]
  EG & T & MG --> D[("MySQL · Redis")]
```

**Jobs**, grouped by family. Each family uses one image and touches the same things:

```mermaid
flowchart LR
  subgraph SETUP["① Setup · every Sync"]
    direction TB
    J1[agency-migrate] ~~~ J2[agency-eval-user] ~~~ J3[agency-admins]
  end
  subgraph QUAL["② Quality · CronJobs"]
    direction TB
    C1[quality-online-judge] ~~~ C2[quality-drift] ~~~ C3[quality-retention] ~~~ C4[agency-experiments]
  end
  subgraph EVD["③ EV data · CronJobs"]
    direction TB
    C5[ev-kb-refresh] ~~~ C6[ev-enrichment]
  end
  DB[("MySQL HeatWave")]
  EG["edge gateway"]
  MG["model gateway"]
  S3[("bucket<br/>dev-agency-media")]
  WEB([open data · web])

  SETUP -->|"tables · built-in accounts"| DB
  QUAL -->|"ask the assistants<br/>as the eval account"| EG
  QUAL -->|"judge calls"| MG
  QUAL -->|"scores · deletes old data"| DB
  QUAL -->|"datasets · old pictures"| S3
  EVD -->|"prices · specs · facts"| DB
  EVD -->|"cheap-model lookups"| MG
  EVD -->|"downloads · search"| WEB

  classDef setup fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
  classDef qual fill:#ede9fe,stroke:#7c3aed,color:#4c1d95
  classDef ev fill:#dcfce7,stroke:#16a34a,color:#14532d
  class J1,J2,J3 setup
  class C1,C2,C3,C4 qual
  class C5,C6 ev
```

Three images run every job: the **edge gateway** image (① setup, it contains the migrations and the account CLI),
the **quality worker** image (② quality) and the **EV Helper** image (③ EV data). A job uses the same
code as the services, so there is never a second copy of a rule.

## 2. All nine at a glance

| # | Name | Kind | When (UTC) | What it does, in one line | Image |
|---|---|---|---|---|---|
| 1 | `agency-migrate` | Job | every Sync, first (wave −2) | creates / changes database tables from `migrations/*.sql` | edge gateway |
| 2 | `agency-eval-user` | Job | every Sync (wave −1) | makes sure the **evaluation service account** exists | edge gateway |
| 3 | `agency-admins` | Job | every Sync (wave −1) | turns the `ADMIN<n>_EMAIL` secrets into **admin accounts** | edge gateway |
| 4 | `quality-online-judge` | CronJob | hourly at :05 | an AI judge scores a 5 % sample of real answers | quality worker |
| 5 | `quality-drift` | CronJob | hourly at :20 | compares the last 24 h with the 7 days before; flags quality / cost drift | quality worker |
| 6 | `quality-retention` | CronJob | daily 03:30 | deletes old question text, pictures and logs (privacy) | quality worker |
| 7 | `agency-experiments` | CronJob | every 2 min | runs config tests queued in Admin → Experiments | quality worker |
| 8 | `ev-kb-refresh` | CronJob | Mondays 04:15 | reloads electricity + fuel prices and EV specs from open data | EV Helper |
| 9 | `ev-enrichment` | CronJob | daily 02:40 | looks up missing EV facts on the web, for an admin to review | EV Helper |

### A day in the life

```mermaid
gantt
  title One day (UTC) — when each job runs
  todayMarker off
  dateFormat HH:mm
  axisFormat %H:%M
  section Daily
  ev-enrichment        :02:40, 20m
  quality-retention    :03:30, 10m
  ev-kb-refresh (Mon)  :04:15, 15m
  section Hourly (shown once)
  quality-online-judge :05:05, 10m
  quality-drift        :05:20, 5m
  section Every 2 min
  agency-experiments (exits at once if nothing is queued) :00:00, 24h
```

## 3. How they run (short)

- **Setup jobs (1–3)** run on **every Argo CD Sync**, before the new version rolls out: secret → migrations → accounts
  → services. If one fails, the rollout doesn't happen and the old version keeps serving. That's why all three are
  **idempotent**.
- **CronJobs (4–9)** run on their schedule, never overlapping (`concurrencyPolicy: Forbid`), and reach the services by
  their in-cluster names (`http://edge-gateway:8000`, `http://model-gateway:8000`).

Details and settings: [CD docs → Jobs](/catalog/default/resource/agency-backend-gitops/docs/jobs/).

## 4. Each job in detail

### 1 · `agency-migrate`: database tables

| | |
|---|---|
| **Runs** | `python -m agency_platform.db.migrate /app/migrations` |
| **Does** | applies `migrations/NNNN_*.sql` in order and records each in `schema_migrations` |
| **As** | MySQL user `agency-admn` (`MIGRATE_DATABASE_URL`), the only user allowed to change tables. The running app uses `agency-alim`, which can only read and write rows |
| **Safe to re-run** | yes: a named lock (`GET_LOCK`) stops two runs racing; "already exists" errors are tolerated; a version is recorded only when all its statements succeeded |
| **If it fails** | the Sync stops, the old version keeps serving. Read its log, fix the migration **forward** (new file), push, Sync |
| **Example** | `0019_user_question_limit.sql` added `users.daily_question_limit` for the daily question limit |

!!! warning "MySQL can't roll back table changes"
    Each `ALTER` / `CREATE` commits on its own. A migration that fails halfway leaves the first half applied. So
    migrations are written to be re-runnable (`IF NOT EXISTS`), and we never edit a migration that has already
    run: we add a new one.

### 2 · `agency-eval-user`: the evaluation service account

| | |
|---|---|
| **Runs** | `python -m agency_edge_gateway.cli create-service-user $EVAL_USER_EMAIL` |
| **Does** | creates the account the quality jobs log in with: role `service`, plan `internal`. It is not limited by the daily question limit and can use every assistant |
| **Why** | the judge and experiments ask the assistants real questions through the normal API, so they go through the same auth, guardrails and routing as a user. A separate account keeps their usage out of customers' numbers |
| **Secrets** | `EVAL_USER_EMAIL`, `EVAL_USER_PASSWORD` (Infisical) |
| **If it fails** | usually the database isn't reachable; jobs 4 and 7 will then fail to log in |

### 3 · `agency-admins`: admin accounts from Infisical

| | |
|---|---|
| **Runs** | for n = 1…9: if `ADMIN<n>_EMAIL` exists → `cli create-admin` with `ADMIN<n>_PASSWORD` |
| **Does** | makes each listed email an admin (role `admin`, plan `pro`). An existing admin **keeps** their password |
| **Add an admin** | add the two secrets in Infisical → Sync. No code or YAML change, and the email never lands in the public gitops repo |
| **Details** | [Accounts & admins](accounts.md) |

### 4 · `quality-online-judge`: is the AI still answering well?

```mermaid
flowchart LR
  R[assistants answer users] -->|"~5 % of successful runs<br/>marked eval_sampled"| AR[(agent_runs)]
  AR -->|"not judged yet<br/>(max 200 per run)"| J[judge: LLM scores 1–5<br/>with a rubric]
  J --> ER[(eval_results)]
  ER --> D[Admin → Quality · Grafana · drift job]
```

| | |
|---|---|
| **Runs** | `python -m quality online`, hourly at :05 |
| **Does** | an LLM **judge** reads question + answer and scores it (1–5) against the topic's rubric; saves the score |
| **Config** | `config/evals.yaml → online.sample_rate: 0.05`, `max_judged_per_job: 200` |
| **Costs** | judge calls go through the model gateway and are counted like every LLM call |
| **If it fails** | nothing breaks for users; scores just arrive later. The next hour catches up |

### 5 · `quality-drift`: did something get worse?

Compares the **last 24 h** with the **7 days before**, per assistant, and needs at least 20 runs to give a verdict:

| Signal | Flagged when |
|---|---|
| mean judge score | drops by ≥ 0.4 |
| thumbs-down rate | rises by ≥ 10 points |
| error / timeout rate | rises by ≥ 5 points |
| cost per answer | rises by ≥ 30 % |
| model-tier mix | shifts (Jensen–Shannon divergence ≥ 0.10) |

It prints `ok` / `FLAGGED …` / `insufficient data` per assistant, and posts to a webhook if `ALERT_WEBHOOK_URL`
is set (Slack / Teams format). Thresholds: `config/evals.yaml → drift`. **Typical causes of a flag:** a prompt
change, a model fallback (provider outage), a new guardrail refusing too much.

### 6 · `quality-retention`: personal data is not kept forever

| What | Kept for | Then |
|---|---|---|
| question + answer **text** (`agent_runs`) | 30 days | text erased; tokens, cost and status stay (usage history, billing) |
| pictures users sent (bucket + rows) | 30 days | deleted |
| per-call LLM ledger (`llm_calls`) | 180 days | deleted (daily totals in `usage_daily` stay) |
| judge scores (`eval_results`) | 365 days | deleted |
| expired refresh tokens | 7 days after expiry | deleted |
| guardrail events | 90 days | deleted |

Config: `config/privacy.yaml → retention` (hot-reloaded). This is why old chats show *"Question text removed after
the retention period"*. **If it fails**, nothing breaks; the data is simply kept a day longer, and the next run
catches up.

### 7 · `agency-experiments`: test a config change before it goes live

```mermaid
sequenceDiagram
  actor A as Admin
  participant E as edge gateway
  participant X as agency-experiments (every 2 min)
  participant T as assistants
  participant J as judge
  A->>E: Admin → Experiments: dataset × draft config → Start
  E->>E: config_tests row = queued
  X->>E: claim the next queued test
  loop each case in the dataset
    X->>T: same question twice: LIVE config, and DRAFT (draft header)
    X->>J: check + judge both answers (judge always uses LIVE)
    X->>E: save progress (stops if the admin cancels)
  end
  A->>E: compare side by side → publish the draft or not
```

Runs as the evaluation account. Datasets and reports are stored in the bucket (`S3_*`); without a bucket it prints
"nothing to do". With nothing queued, a run takes seconds, which is why every 2 minutes is cheap.

### 8 · `ev-kb-refresh`: the EV Helper's own knowledge base

| Data | Source | Table |
|---|---|---|
| household electricity price, all taxes | Eurostat `nrg_pc_204` (twice a year) | `country_level_info` |
| petrol 95 + diesel price, all taxes | EU Weekly Oil Bulletin | `country_level_info` |
| EV specs: usable battery, consumption, AC/DC charging power, charging curve | Open EV Data (MIT) | `ev_catalog` |

Runs `python -m ev_research.kb` weekly (it also runs once when the EV Helper first starts). The EV Helper and the
**guided advisor** read these tables *first*, so most questions need no web search, and the advisor's "your switch
in numbers" uses these fuel and electricity prices. **A source that fails keeps its last good data**: one broken
website never empties the table.

### 9 · `ev-enrichment`: fill the gaps, with a human in the loop

```mermaid
flowchart LR
  Q["nightly: queue missing fields<br/>of the newest catalogue cars"] --> B["batch of 20:<br/>web search + cheap model reads the page"]
  B --> F[(catalog facts<br/>status needs_review)]
  F --> AD["Admin → Data: approve / reject"]
  AD -->|approved| USE[used by the assistants at once]
```

Runs `python -m ev_research.enrichment nightly`. Model calls are billed to the inactive **system enrichment
account** (migration 0018), so they appear in Admin → Usage under their own name and never in a user's quota.
Fields and batch size: `config/agents/ev_research.yaml → enrichment`. Nothing found online is trusted
automatically: an admin reviews it first. More: [Data enrichment](systems/enrichment.md).

## 5. Operating the jobs

Run one now, re-run the setup jobs, pause a CronJob, read logs, and which log to read for which symptom:
[CD docs → Jobs → Operating](/catalog/default/resource/agency-backend-gitops/docs/jobs/#operating).

## 6. Adding a new job

1. Put the logic in the service's package as a CLI command (`python -m <package> <cmd>`), pure functions + tests,
   and **idempotent**.
2. Add a CronJob to `agency-backend-gitops/apps/dev/cronjobs.yaml` (copy an existing one — see the
   [CD docs](/catalog/default/resource/agency-backend-gitops/docs/jobs/)), with `concurrencyPolicy: Forbid`.
3. Add it to the tables on this page.
4. Push → Sync. It appears in Backstage's CD tab automatically (label `everesto.live/app: agency-backend`).
