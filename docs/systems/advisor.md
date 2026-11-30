# Guided advisor

For **big decisions** ("should I switch to an EV?", "which EV under €30k?"): a few smart questions as **forms**
(choices with realistic ranges and "I don't know"), then a recommendation built from verified data. Chat stays
for free questions; the advisor is the guided path.

**Status:** built — backend (S5) and the web pages (S6): **Advisor** in the main menu, **Account → About you**,
**Admin → Data**. See the [plan](../plan.md).
Questions and choices: `config/advisor.yaml` (also editable in Admin → Settings → Guided advisor).

## The flow

```mermaid
flowchart TD
  Q(["'Should I switch to an EV?'<br/>(or the Advisor page)"]):::io --> P["⚙️ read the profile ('About you')<br/>+ the chat"]:::code
  P --> M{"⚙️ must-know inputs missing?<br/>budget · km/year · home charging"}:::code
  M -->|yes| F1["📝 form ① — max 4 questions<br/>ranges + 'I don't know' (= official average)<br/>[Submit] [skip — use averages]"]:::form
  F1 --> SAVE1[("💾 profile")]:::data
  M -->|no| C
  SAVE1 --> C["⚙️ candidates = catalogue filtered by the answers<br/>(verified facts only)"]:::code
  C --> N{"⚙️ question picker:<br/>which question splits the remaining cars best?"}:::code
  N -->|"one still helps<br/>(e.g. 40 cars: body type splits them)"| F2["📝 form ② — 1–3 questions chosen from the data<br/>body type · made in · must-haves"]:::form
  F2 --> SAVE2[("💾 profile + 📊 demand stats<br/>'EV · <30k · FR · SUV · Europe'")]:::data
  SAVE2 --> C
  N -->|"nothing splits any more<br/>or ≤ 8 cars left"| R["⚙️ shortlist (code)<br/>known values first · range · price<br/>yearly charging cost for YOUR km → top 3 with reasons"]:::code
  R --> OUT(["answer + every assumption with [change]<br/>(recalculated by code, no new research)"]):::io

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef form fill:#fff7ed,stroke:#ea580c,color:#7c2d12
  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
  classDef data fill:#e2e8f0,stroke:#475569,color:#0f172a
```

## Questions come from the data, not a fixed list

The picker asks **only questions that change the result**: for each possible question it measures how evenly the
answers would split the remaining candidates, and asks the best one. If every remaining car is an SUV, it never asks
about body type. Questions without data behind them (no factory country known yet) are not asked.

| Question | Asked when | Options (example) |
|---|---|---|
| km per year | missing | < 8k · 8–15k · 15–25k · > 25k · I don't know (→ FR average) |
| home / work charging | missing | home · work · neither · not sure |
| budget | missing | < €20k · €20–30k · €30–40k · > €40k · leasing per month |
| body type | it splits the candidates | city · family/estate · SUV · sporty |
| made in | it splits the candidates **and** factory data exists | Europe · Korea · Japan · USA · China · no preference |
| must-haves | it splits the candidates | ≥ 400 km · ≥ 100 kW charging · 7 seats |

**Answers:** a range → its middle *and* both ends (the answer shows a range); "I don't know" → the official average,
shown with [change]; contradictions (low km but high fuel spend) are flagged, never silently picked.

## Data

| Store | What | Privacy |
|---|---|---|
| profile (`user_preferences`) | your answers, per key, with where they came from (form / chat / account) | visible and deletable in Account |
| demand stats | anonymous weekly counts per category | no user id |

## Design

| Part | Where | Pattern |
|---|---|---|
| config: questions, options (value + filter rule), defaults, stop rules | `agency_platform/advisor/config.py` · `config/advisor.yaml` | validated Registry |
| filter rules (`in` · `gte` · `lte`; unknown values kept) | `advisor/rules.py` | Specification |
| question picker (entropy of the split × known-data coverage; useless options hidden) | `advisor/picker.py` | Strategy |
| engine: start from the profile, next form, answers, skip, transparent shortlist | `advisor/engine.py` (pure, no I/O) | State |
| candidates: catalogue + verified facts + official electricity price | `repositories/ev_candidates.py` | Repository (read model) |
| I/O: session in Redis (24 h), profile, demand (once per session), look-ups for unknown values | `agency_edge_gateway/advisor_service.py` | providers per domain (Open/Closed) |

## API (on the gateway)

| Call | Does |
|---|---|
| `POST /api/v1/advisor/ev/sessions` | start — questions already in your profile are skipped |
| `POST /api/v1/advisor/ev/sessions/{id}/answers` | `{answers: {question: option}, skip}` → the next form or the result |
| `GET /api/v1/advisor/ev/sessions/{id}` | the current step again |
| `GET /api/v1/profile` · `DELETE /api/v1/profile?domain=&key=` | "About you": see and forget saved answers |

**The result** lists the remaining count, a shortlist (known values first, then range, then price) with "why"
(the answers each car matches) and the values still unknown, the yearly home-charging cost from the official
electricity price and your km, and every assumption. Unknown values of the shortlist are queued for
[data enrichment](enrichment.md) — the advisor improves the data it needs.
