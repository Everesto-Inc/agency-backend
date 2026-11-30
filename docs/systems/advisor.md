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
  R --> OUT(["your switch in numbers (fuel today vs home charging, savings, CO₂, trips)<br/>+ top 3 + every assumption"]):::io

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef form fill:#fff7ed,stroke:#ea580c,color:#7c2d12
  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
  classDef data fill:#e2e8f0,stroke:#475569,color:#0f172a
```

## A switching conversation, not a catalogue filter

The EV advisor is written the way an EV sales director would talk to a petrol or diesel driver: start from the car
they drive **today**, show that electric fits their **real** driving, match the way they **pay**, and end with
**"your switch in numbers"**. Three steps (`steps` in `config/advisor.yaml`), one click per answer, "not sure" always
allowed (an official average, said as an assumption).

| Step | Question | Options | Powers |
|---|---|---|---|
| ① Your car today | What do you drive today? | Diesel · Petrol · Hybrid · Plug-in hybrid · No car yet | the comparison baseline (typical L/100 km per type) |
| | Fuel per month? *(only with a car)* | < €80 · €80–150 · €150–250 · > €250 · not sure (→ worked out from km) | fuel today, savings |
| | How old is it? *(only with a car)* | < 5 · 5–10 · > 10 years | trade-in / "switch rather than repair" |
| ② How you really drive | km per year | < 8k · 8–15k · 15–25k · > 25k · don't know (→ FR average) | energy cost |
| | A typical day | < 30 · 30–80 · 80–150 · > 150 km | "one night on a socket covers it" |
| | Longest trip, a few times a year | < 300 · 300–600 · > 600 km | range filter + charging stops per car |
| | Where the car sleeps | house · flat with private parking (droit à la prise) · street + work · street | home-charging plan |
| | Who travels with you | 1–2 · family up to 5 · 6–7 | 7-seat filter |
| ③ How you'd like to pay | Pay in full · loan · leasing | | which budget question |
| | Budget *(cash / loan)* or monthly budget *(leasing, ≈ 80× = list price)* | ranges | price filter |

Then at most 2 **refining** questions, only when they split the remaining cars (picked from the data): body shape,
fast-charging power, where it's built (only if factory data exists).

**Your switch in numbers** (`SwitchConfig`, every constant in the result's assumptions):

| Number | How |
|---|---|
| fuel today / year | the monthly spend × 12, else km × typical L/100 km × official pump price (EU Weekly Oil Bulletin) |
| home charging / year (per car) | km × the car's consumption × official electricity price (Eurostat) |
| saving / year and over 5 years | fuel today − home charging |
| exhaust CO₂ avoided | litres no longer burned × 2.31 (petrol) / 2.68 (diesel) kg per litre — battery and grid not counted |
| longest trip (per car) | motorway range ≈ 75 % of official; leave at 100 %, stop at 10 %, charge to 80 % at ≈ 60 % of peak DC power |
| a night at home (per car) | 10 h on a 2.3 kW socket / 7.4 kW wallbox at the car's consumption |
| insights | one line per answer (`insight` in the config): what it means for the switch — factual, no incentive amounts |

Questions are config: `step`, `when` (asked only if another answer is one of these options — shown in the same form
as soon as it's picked), `insight` per option, `assumption` per question. Incentive amounts and city rules are
deliberately not in the questions: they change often and have no open data.

**Answers:** a range → its middle *and* both ends (the answer shows a range); "I don't know" → the official average,
shown as an assumption; answers already in "About you" are not asked again.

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
