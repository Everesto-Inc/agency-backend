# Plan — one company, many agents

The agency is **one company with several AI systems** ("agents"), all behind **one front door**:
`agency_edge_gateway`. Each system has its own docs page under **AI systems**.

!!! info "Status"
    Plan written 2026-11-29. Each segment below is built, tested and merged on its own; the status column is
    updated as segments land.

## Target architecture

```mermaid
flowchart LR
  U([User · web app]):::user -->|HTTPS| GW["🚪 agency_edge_gateway<br/>login · plans · /chat triage<br/>advisor · profile · admin"]:::gw
  GW --> EV["🚗 EV Helper<br/>CrewAI"]:::sys
  GW --> PF["🛒 Product Finder<br/>CrewAI"]:::sys
  GW --> FI["📈 Finance Analyst<br/>AutoGen"]:::sys
  GW --> AD["🧭 Guided advisor<br/>forms · question picker"]:::new
  EN["🔄 Data enrichment<br/>CronJob · open data first,<br/>then web lookup (cheap model)"]:::new
  EV & PF & FI & EN -->|every LLM call| MG["🧠 model gateway<br/>tiers · cost · cache"]:::gw
  MG --> GEM[(Gemini)]:::ext
  subgraph SHARED["shared platform data (MySQL)"]
    CF[("catalogue facts<br/>value + source + quote + expiry")]:::data
    PR[("user profile<br/>'About you'")]:::data
    DS[("demand stats<br/>anonymous counts")]:::data
  end
  AD --> PR & DS
  AD --> CF
  EV --> CF
  EN --> CF
  DS -. most-asked first .-> EN

  classDef user fill:#fef3c7,stroke:#d97706,color:#78350f
  classDef gw fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
  classDef sys fill:#dcfce7,stroke:#16a34a,color:#14532d
  classDef new fill:#fce7f3,stroke:#db2777,color:#831843
  classDef data fill:#e2e8f0,stroke:#475569,color:#0f172a
  classDef ext fill:#ffedd5,stroke:#ea580c,color:#7c2d12
```

- **Chat** (EV, Product Finder, Finance) answers free questions.
- **Guided advisor** asks a few smart questions with forms (ranges, "I don't know"), then recommends —
  for big decisions such as "should I switch to an EV?".
- **Data enrichment** fills missing catalogue facts (price, body type, seats, factory country, bonus eligibility)
  from open/official data first, the web second — never from a model's memory.

## Segments

| # | Segment | Delivers | Depends on | Status |
|---|---|---|---|---|
| S1 | **Plan + docs per AI system** | this page, a page per system | — | ✅ |
| S2 | **Data foundation** (platform) | tables + repositories: catalogue facts with provenance, user profile, demand stats, enrichment queue; pure selection logic | S1 | ✅ built (migration 0017, MySQL-tested) |
| S3 | **Enrichment engine** (platform, generic) | field specs from config, sources (open data · official lists · web via LLM), verifier chain, pipeline, review states | S2 | ✅ built (MySQL-tested) |
| S4 | **EV catalogue enrichment** | ADEME + Wikidata + maker sites for body type, seats, FR price, factory country; nightly CronJob; Admin review API (FR bonus: no current open data) | S3 | ✅ built (MySQL-tested) |
| S5 | **Guided advisor** (backend) | form schema, question picker from data, sessions, profile + demand writes, API on the gateway | S2, S4 | ✅ built (MySQL-tested) |
| S6 | **Frontend** | advisor page, "About you" in Account, Admin → Data (review queue, facts per car, queue) — forms inside chat later | S4, S5 | ✅ built (agency-frontend) |
| S7 | **EV → CrewAI** | CrewAI Flow for the steps, CrewAI agent for the tools, shared CrewAI bridge (EV + Product Finder); all EV tests pass | — | ✅ built |
| S8 | **Gateway rename** `edge_gateway` → `agency_edge_gateway` | code: package, API spec, CI, compose, docs, frontend types (Kubernetes names, secrets, client id stay `edge-gateway` / `edge` — renaming them deletes cluster objects for no visible gain) | — | ✅ built |
| S9 | **Measure** | test sets (Product Finder, advisor), page-outcome stats, baselines | S5 | |

Every segment: its own commits, tests green (unit + contract), docs updated, pushed only when asked.

## How we build

**SOLID, concretely**

| Principle | In this project |
|---|---|
| Single responsibility | a *source* fetches, a *verifier* checks, a *repository* stores, the *pipeline* only orchestrates |
| Open/closed | a new field or source = config + one new class; the pipeline doesn't change |
| Liskov | every source returns the same `Candidate`; the pipeline treats Wikidata and the web alike |
| Interface segregation | small protocols: `FactSource.fetch`, `Verifier.check`, `FactStore.save` |
| Dependency inversion | the pipeline depends on protocols; concrete sources are built by a factory from config |

**DRY:** one fact store and one verification path for every domain (EV first, shopping next); one form schema for
the advisor *and* chat questions; the price/number-on-page check (`security/grounding`) reused everywhere.

**Patterns:** Strategy (sources) · Chain of Responsibility (verifiers) · Repository (SQL in one place) ·
Registry + Factory (field specs → sources) · Template Method (pipeline steps) · Specification (catalogue filters
from answers) · State (advisor session).

**Tests:** pure logic unit-tested; adapters tested with recorded responses (no network); repositories with fakes +
the MySQL integration suite; API contract tests; one end-to-end test per flow with fakes.

## AI systems

| System | Framework | Docs |
|---|---|---|
| EV Helper | CrewAI (Flow + tool agent) | [EV Helper](systems/ev.md) |
| Product Finder | CrewAI | [Product Finder — how it decides](systems/product-finder.md) |
| Finance Analyst | AutoGen | [Finance Analyst](systems/finance.md) |
| Guided advisor | code + forms (no free chat) | [Guided advisor](systems/advisor.md) |
| Data enrichment | code + cheap model for web lookups | [Data enrichment](systems/enrichment.md) |
