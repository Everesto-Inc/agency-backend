# EV Helper

Answers questions about electric cars — specs, charging, running costs, EV vs petrol/diesel — for **Germany and
France first**, from our own knowledge base before the web.

!!! info "Framework"
    **CrewAI** (since S7 of the [plan](../plan.md); it was LangGraph): a **CrewAI Flow** runs the steps in order
    (`ev_research/flow.py` — `@start` / `@router` / `@listen`), and general questions go to a **CrewAI agent** with the
    EV tools (`ev_research/crew.py`). The steps and rules are the same as before; every test of the old graph passes.

## How it decides
```mermaid
flowchart TD
  Q([question + chat]):::io --> PI{"🔍 parse_intent (cheap model)<br/>car · compare · general · not EV<br/>+ country, km/year, model"}:::cheap
  PI -->|car / compare| RT["⚙️ retrieve<br/>catalogue first, then verified web lookup<br/>(numbers checked on the page)"]:::code
  PI -->|general| TA["🧠 CrewAI agent (mid model, max 6 rounds)<br/>search_catalog · car_specs · energy_prices<br/>running_costs · charging_time"]:::agent
  PI -->|not EV| OS([out of scope → short polite answer]):::io
  RT --> CA["⚙️ calculate<br/>running costs, EV vs fuel (pure Python)"]:::code
  CA --> SY["🧠 synthesize (mid model)<br/>only from grounded data"]:::agent
  SY --> PX["⚙️ pictures (cached image or search)"]:::code
  PX --> LOG([log_run → answer]):::io
  TA --> LOG

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef cheap fill:#fff7ed,stroke:#ea580c,color:#7c2d12
  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
```

## Knowledge base

| Data | Source | Refresh |
|---|---|---|
| electricity prices (DE, FR) | Eurostat `nrg_pc_204` (official) | weekly CronJob `ev-kb-refresh` |
| petrol / diesel prices | EU Weekly Oil Bulletin (official) | weekly |
| ~1,300 EVs: battery, range, consumption, charging curve | Open EV Data (MIT) | weekly |
| price (FR), body type, seats, factory country | [Data enrichment](enrichment.md): ADEME · Wikidata · maker sites, with proof | nightly CronJob `ev-enrichment` |

## Tools (the CrewAI agent)

| Tool | Does |
|---|---|
| `search_catalog` | find/rank EVs by filters (range, battery, charging, efficiency, year) |
| `car_specs` | specs of one named EV, catalogue first, web last (numbers checked on the page) |
| `energy_prices` | electricity + fuel prices of a country, official first |
| `running_costs` | €/year, €/100 km, EV vs petrol/diesel (code calculates) |
| `charging_time` | minutes from x % to y % along the car's charging curve |

Rules: never guesses what changes the answer (no country → asks); every default is listed as an assumption.
