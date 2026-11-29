# Data enrichment

Fills **missing catalogue facts** (price in France, body type, seats, factory country, French bonus eligibility…)
so the guided advisor and the assistants can filter and compare on real data.

!!! warning "The one rule"
    A value enters the database **only with proof**: the source page or dataset, the exact quote, the date — and
    our code checks the value is really in that quote/page. Never from a model's memory.

**Status:** planned — segments S2 (data), S3 (engine), S4 (EV fields). See the [plan](../plan.md).

## How it works

```mermaid
flowchart TD
  T1([⏰ nightly CronJob<br/>most-asked models first]):::io --> Q
  T2([💬 a user needed a missing field<br/>chat answered with ~, queues it]):::io --> Q
  Q[("📥 enrichment queue<br/>model × field")]:::data --> SPEC["⚙️ field spec (config)<br/>sources in order · allowed sites<br/>auto-approve rule · valid days"]:::code
  SPEC --> S1["① open / official data<br/>Wikidata · official lists · Open EV Data"]:::code
  S1 -->|found| V
  S1 -->|nothing| S2["② web lookup (CrewAI agent)<br/>search only the allowed sites<br/>read page → value + exact quote"]:::agent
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

| Field | First source | Fallback | Auto-approve | Valid |
|---|---|---|---|---|
| body type, seats | Wikidata (open, CC0) | maker's site | two sources agree | 1 year |
| factory country | Wikidata (production location) | maker's site, official FR bonus list | **never** (changes the real price) | 6 months |
| price in France | — | maker's French site (list price) | the maker's own page | 30 days |
| French bonus eligibility | the official list of eligible models | — | official list | 30 days |
| battery, range, charging | Open EV Data (already loaded) | — | open data | weekly refresh |

## Configuration (planned)

```yaml
# config/agents/ev_research.yaml → enrichment
enrichment:
  fields:
    body_type:
      sources: [wikidata]
      web_fallback: {allowed_sites: [maker sites], max_pages: 3}
      auto_approve: two_sources_agree
      valid_days: 365
    factory_country:
      sources: [wikidata]
      web_fallback: {allowed_sites: [maker sites, official FR bonus list]}
      auto_approve: never
      valid_days: 180
    price_fr:
      sources: []
      web_fallback: {allowed_sites: [renault.fr, peugeot.fr, kia.com, …], max_pages: 2}
      auto_approve: official_site
      valid_days: 30
  nightly: {models: 50, by: demand}
```

## Design

| Part | Responsibility | Pattern |
|---|---|---|
| `FieldSpec` registry | per field: sources in order, allowed sites, approval rule, validity | Registry (from config) |
| `FactSource` protocol → `WikidataSource`, `OfficialListSource`, `WebLookupSource` | fetch candidates (value + quote + URL) | Strategy · Factory |
| `Verifier` chain → quote-contains-value, page-contains-quote, type/unit/range | accept or reject a candidate, with a reason | Chain of Responsibility |
| `ApprovalRule` | verified now, or needs review | Strategy |
| `EnrichmentPipeline` | queue → spec → sources → verifiers → approval → store | Template Method |
| `CatalogFactRepository` · `EnrichmentQueueRepository` | all SQL | Repository |

## Data (planned, S2)

```text
catalog_facts      domain · entity · field · value · unit · source kind/name/url · quote · retrieved at ·
                   valid until · status (verified | needs_review | rejected) · reviewed by/at
enrichment_queue   domain · entity · field · reason (nightly | user_need) · status · attempts · last error
```

The current value of a field = the newest **verified**, **unexpired** fact, preferring official > open data > maker >
web.
