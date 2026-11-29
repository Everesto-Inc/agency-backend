# Data enrichment

Fills **missing catalogue facts** (price in France, body type, seats, factory country, French bonus eligibility…)
so the guided advisor and the assistants can filter and compare on real data.

!!! warning "The one rule"
    A value enters the database **only with proof**: the source page or dataset, the exact quote, the date — and
    our code checks the value is really in that quote/page. Never from a model's memory.

**Status:** S2 (data), S3 (engine) and S4 (EV fields, ADEME + Wikidata + maker sites, nightly CronJob
`ev-enrichment`, Admin review API) built. See the [plan](../plan.md).

## How it works

```mermaid
flowchart TD
  T1([⏰ nightly CronJob<br/>most-asked models first]):::io --> Q
  T2([💬 a user needed a missing field<br/>chat answered with ~, queues it]):::io --> Q
  Q[("📥 enrichment queue<br/>model × field")]:::data --> SPEC["⚙️ field spec (config)<br/>sources in order · allowed sites<br/>auto-approve rule · valid days"]:::code
  SPEC --> S1["① open / official data<br/>Wikidata · official lists · Open EV Data"]:::code
  S1 -->|found| V
  S1 -->|nothing| S2["② web lookup (fixed steps, no agent)<br/>search only the allowed sites → read page<br/>🔍 cheap model: value + exact quote"]:::agent
  S2 --> V{"⚙️ verifier chain<br/>value in the quote? quote on the page?<br/>right type / unit / range?"}:::code
  V -->|fails| X([discarded · Guardrails event]):::stop
  V -->|passes| A{"⚙️ auto-approve rule<br/>e.g. two sources agree,<br/>or the maker's own site"}:::code
  A -->|yes| OK([✓ verified → used in answers]):::ok
  A -->|no| RV([👀 needs review → Admin → Data]):::warn
  OK --> F[("catalogue facts<br/>value · source · quote · date · valid until")]:::data
  RV --> F

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
  classDef data fill:#e2e8f0,stroke:#475569,color:#0f172a
  classDef ok fill:#dcfce7,stroke:#16a34a,color:#14532d
  classDef warn fill:#fef9c3,stroke:#ca8a04,color:#713f12
  classDef stop fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
```

## Sources per field (EV, France first)

What the sources really contain (checked 2026-11-29), and how each field uses them:

| Source | Kind | What it really has | Used for |
|---|---|---|---|
| **ADEME Car Labelling** (French environment agency, Licence Ouverte 2.0) | official | body type, list price, bonus — but only ~39 EV models from about 2022 (Zoe, Corsa-e, EV6…; no EV3, Renault 5, Model Y, ID.3, MG4) | **body type only** — prices and bonus amounts in it are out of date |
| **Wikidata** (CC0) | open data | body class for some models ("supermini", "compact car", "crossover"), factory location for some — incomplete (e.g. Model Y: Fremont, Berlin, Texas — not Shanghai) | body type; factory country **as a hint, always reviewed** |
| **Maker sites** (33 French maker domains, web lookup) | maker | current price, seats, body, factory | price in France, seats, everything else as fallback |
| French bonus eligibility | — | **no current official open data found** | not filled yet |

| Field | Sources in order | Approval | Valid |
|---|---|---|---|
| `body_type` (city · family · suv · sporty · van) | ADEME → Wikidata → maker sites | two sources agree | 2 years |
| `seats` | maker sites | maker site | 2 years |
| `price_fr` (EUR, lowest new list price) | maker sites | maker site | 30 days |
| `factory_country` (ISO code) | Wikidata → maker sites | **always reviewed** (it changes the real price) | 1 year |

Model calls of the web lookup are billed to an **inactive system account** (`enrichment@system.agency.internal`,
migration 0018) — visible in Admin → Usage, unable to log in.

## Configuration

`config/agents/ev_research.yaml → enrichment` (fields, choices with the words that mean them, sites, approval,
validity) and `enrichment_sources` (ADEME / Wikidata addresses). Example:

```yaml
enrichment:
  batch: 20                 # queue items per run
  nightly_entities: 50      # newest catalogue models queued per night
  fields:
    price_fr:
      description: "the lowest new list price in France (prix catalogue, TTC), before any bonus"
      type: money
      unit: EUR
      min: 8000
      max: 300000
      web: {search_hint: "prix", max_pages: 2, sites: {renault.fr: maker, kia.com: maker, …}}
      approval: official_or_maker
      valid_days: 30
```

## Running it

| How | What |
|---|---|
| CronJob `ev-enrichment` (02:40 nightly) | `python -m ev_research.enrichment nightly`: queue the missing fields of the 50 newest models, run a batch |
| by hand | `python -m ev_research.enrichment run --limit 20`: run what is queued (e.g. after "look this up") |
| Admin API `/api/v1/admin/data/…` | review queue, approve / reject with the quote, facts per model, queue counts, "look this up" |

## Design

Code: `libs/agency_platform/agency_platform/enrichment/` (engine) · `catalog/` (fact model) · `repositories/`.

| Part | Responsibility | Pattern |
|---|---|---|
| `FieldSpec` / `EnrichmentConfig` | per field: type, choices, unit, range, sources in order, web lookup sites, approval rule, validity | Registry (from config, validated) |
| `FactSource` protocol → `WebLookupSource` (S3), `WikidataSource`, `OfficialListSource` (S4) | fetch candidates (value + quote + URL) | Strategy |
| `WebLookupSource` = `Search` + `PageFetcher` + `ValueExtractor` | search only allowed sites → read page → cheap model returns value + exact quote | composition, each part replaceable |
| verifier chain: `NormalizeValue` → `WithinRange` → `QuoteSupportsValue` → `QuoteOnPage` | accept or reject a candidate, with a reason | Chain of Responsibility |
| approval: `auto` · `official_or_maker` · `two_sources_agree` (promotes the waiting fact) · `never` | verified now, or needs review | Strategy |
| `EnrichmentPipeline` | queue → spec → sources in order → verify → approve → store; stops at the first verified fact | Template Method · depends on protocols only |
| `CatalogFactRepository` · `EnrichmentQueueRepository` | all SQL (static statements) | Repository |

**Why the web lookup is not a CrewAI agent:** filling one known field ("Kia EV3 — price in France") is a fixed job.
Fixed steps with one cheap extraction call are cheaper, predictable and testable; agents stay for open questions.

## Data (planned, S2)

```text
catalog_facts      domain · entity · field · value · unit · source kind/name/url · quote · retrieved at ·
                   valid until · status (verified | needs_review | rejected) · reviewed by/at
enrichment_queue   domain · entity · field · reason (nightly | user_need) · status · attempts · last error
```

The current value of a field = the newest **verified**, **unexpired** fact, preferring official > open data > maker >
web.
