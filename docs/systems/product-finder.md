# Product Finder — how it decides

What happens between a shopper's question and the answer, and **who decides each step**.
Decision points are numbered **D1 … D10** so notes and discussions can point at them.

**To draw on it (iPad):** [download the PDF](../assets/product-finder-decisions.pdf) — one diagram per A4 page with
room for notes, and the decision table + open questions at the end. Open it in Files, Notes or GoodNotes.

!!! info "Live vs. on hold"
    **Live (v2, `sha-7e4f42e`):** one CrewAI research agent with tools — diagrams 1–3.
    **On hold (branch `hold/product-finder-crew`, not deployed):** two parallel searchers + a quality reviewer — diagram 4.
    We decide between them with a Product Finder test set (baseline first), not by feel.

## Who decides what

| Mark | Who | Decides | Cost |
|---|---|---|---|
| 🧠 | **the agent** — CrewAI, model task `tool_use` (mid tier) | what to search, which pages to read, when it has enough, the answer | the main cost |
| 🔍 | **the cheap model** — task `extraction` (low tier) | reads one shop page: title, price, version, "needs a phone plan?" | small, one call per page |
| ⚙️ | **our code** | everything that must be right: safe fetching, price-on-page check, budgets, currency, final price check | free |

## 0 · The crew — who is who

```mermaid
flowchart TB
  subgraph LIVE["LIVE (v2) — 1 CrewAI crew · 1 agent · 1 task"]
    A1["🧠 <b>Product Research Specialist</b><br/>goal: find products that fit + best prices, with proof<br/>backstory: prompt <i>research_role</i><br/>model: task-tool_use → mid tier<br/>max 12 steps · 8 searches · 15 pages"]:::agent
    T1["📋 Task <i>research_task</i><br/>in: question + chat, date, country<br/>out: the answer (Markdown)"]:::task
    T1 --> A1
  end
  A1 -->|calls| S1["🔧 search_web<br/>open web, or only<br/>the country's shops"]:::code
  A1 -->|calls| R1["🔧 read_page<br/>text + offer,<br/>price verified on the page"]:::code
  A1 -->|calls| F1["🔧 convert_currency<br/>ECB rates"]:::code
  R1 --> X1["🔍 extractor (cheap model)<br/>reads one shop page"]:::cheap

  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
  classDef task fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef cheap fill:#fff7ed,stroke:#ea580c,color:#7c2d12
```

```mermaid
flowchart TB
  subgraph HOLD["ON HOLD — 3 agents (each its own one-agent crew), run by our code"]
    direction TB
    RS["🧠 <b>Review scout</b><br/>mode: reviews & buying guides first<br/>backstory: <i>searcher_role</i> · mode: <i>mode_review_scout</i><br/>task: <i>searcher_task</i> → Findings<br/>model: tool_use (mid) · 4 searches · 8 pages"]:::agent
    SS["🧠 <b>Shop scout</b><br/>mode: shops & price comparison first<br/>backstory: <i>searcher_role</i> · mode: <i>mode_shop_scout</i><br/>task: <i>searcher_task</i> → Findings<br/>model: tool_use (mid) · 4 searches · 8 pages"]:::agent
    MG["⚙️ merge (code)<br/>duplicates · verified prices"]:::code
    QR["🧠 <b>Quality Reviewer</b> (no tools)<br/>backstory: <i>reviewer_role</i><br/>task: <i>reviewer_task</i> → Review (verdict, discarded, answer)<br/>model: synthesis (mid) · max 1 extra round"]:::agent
    RS -->|parallel| MG
    SS -->|parallel| MG
    MG --> QR
  end
  RS -. same 3 tools .-> T["🔧 search_web · read_page · convert_currency"]:::code
  SS -. same 3 tools .-> T

  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
```

| Agent | Status | Role | Tools | Model | Prompts (`prompts/product_finder.yaml`) | Limits (`config/agents/product_finder.yaml`) |
|---|---|---|---|---|---|---|
| Product Research Specialist | **live** | finds products + prices, writes the answer | search_web, read_page, convert_currency | `tool_use` (mid) | research_role, research_task | research: 12 steps, 8 searches, 15 pages |
| Review scout | on hold | reviews/guides first → candidates → prices | same 3 | `tool_use` (mid) | searcher_role, searcher_task, mode_review_scout | crew.searchers: 4 searches, 8 pages |
| Shop scout | on hold | shops/price comparison first → what's sold | same 3 | `tool_use` (mid) | searcher_role, searcher_task, mode_shop_scout | crew.searchers: 4 searches, 8 pages |
| Quality Reviewer | on hold | drops what doesn't fit, checks the request is met, writes the answer | none | `synthesis` (mid) | reviewer_role, reviewer_task | crew.reviewer: 1 extra round |
| Extractor (not a CrewAI agent) | live | reads one shop page inside `read_page` | — | `extraction` (low) | extractor | — |

## 0b · Inside one crew — the loop

**CrewAI doesn't think.** It is the loop that carries messages between the brain (Gemini) and the tools (our
code), and counts the rounds. All the thinking — what to do next, "is this enough?", the answer — is Gemini.

```mermaid
flowchart TD
  Q([question + task instructions]):::io --> NB["📓 the notebook<br/>task + question"]:::crew
  NB --> ASK{"🧠 ① CrewAI sends the whole notebook to Gemini:<br/>'what next?'"}:::agent
  ASK -->|"'call search_web(…)'"| T1["🔧 search_web → Tavily<br/>titles · links · snippets"]:::code
  ASK -->|"'call read_page(url)'"| T2["🔧 read_page → download the page<br/>+ 🔍 cheap Gemini finds the price<br/>+ ⚙️ price really on the page?"]:::code
  ASK -->|"'call convert_currency(…)'"| T3["🔧 convert_currency → ECB rates"]:::code
  T1 --> W["② CrewAI writes the tool's result<br/>into the notebook"]:::crew
  T2 --> W
  T3 --> W
  W -->|"next round (max 12)"| ASK
  ASK -->|"'FINAL ANSWER: …'"| OUT([the answer leaves the crew]):::io

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef crew fill:#f3f4f6,stroke:#6b7280,color:#111827
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
```

**The notebook** = the list of messages CrewAI keeps for one agent during one question:

```text
1. system     who you are + rules              (role, goal, backstory = prompt research_role)
2. user       the task + the shopper's question
3. assistant  Gemini: "call search_web('leather folio iPad Pro 13 review')"
4. tool       Tavily's results (titles, links, snippets)
5. assistant  Gemini: "call read_page('ldlc.com/nomad')"
6. tool       the page text + "offer: 119.95 EUR, verified on the page"
…             grows every round
```

**Why the whole notebook goes to Gemini every round:** Gemini has **no memory between calls** — each call starts
from zero. To "remember" what it already searched and read, it must be sent the full list again, and it reads all of
it before deciding the next step (every chat AI works like this). So each round costs more tokens than the last — the
reason a question uses ~15–20k tokens, and why rounds are capped at 12 and page text at 5,000 characters.

The loop, in plain words (this code lives in the CrewAI library):

```text
repeat up to 12 times:
    reply = ask Gemini(notebook)            ← all the thinking happens here
    if reply is "call a tool":
        result = run that tool (our code)    ← Tavily / page download / currency
        add the result to the notebook
    else:                                    ← "final answer"
        stop and return it
```

| Who | Is | Does |
|---|---|---|
| 🧠 Gemini Flash | the brain | decides each next step, decides when it has enough, writes the answer |
| 🔁 CrewAI | the loop | sends the notebook to Gemini, runs the tool Gemini asked for, writes the result back, stops at 12 rounds |
| 🔧 tools (our code) | the hands | search (Tavily), read a page (download + 🔍 cheap Gemini for the price + ⚙️ price check), convert currency |
| ⚙️ Product Finder service (our code) | the manager | starts the crew(s), merges results (on hold version), final price check, stores offers |

## 0c · The big picture with two crews (on hold)

Live today there is **one** crew between Product Finder and the answer, and no reviewer.

```mermaid
flowchart LR
  Q([question]):::io --> TR["🔍 Triage<br/>which assistant?"]:::cheap
  TR -->|product question| PF["⚙️ Product Finder<br/>(our code = the manager)"]:::code
  PF --> C1["🔁 CrewAI 1 — Review scout<br/>loop: 🧠 Gemini ⇄ 🔧 tools<br/>(Tavily · read page · FX)"]:::agent
  PF --> C2["🔁 CrewAI 2 — Shop scout<br/>loop: 🧠 Gemini ⇄ 🔧 tools<br/>(Tavily · read page · FX)"]:::agent
  C1 -->|findings| MG["⚙️ merge<br/>duplicates · verified prices"]:::code
  C2 -->|findings| MG
  MG --> RV["🔁 CrewAI 3 — Quality Reviewer<br/>🧠 Gemini, no tools<br/>judge + write"]:::agent
  RV -->|"not enough → 1 more round"| PF
  RV --> A([answer]):::io

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef cheap fill:#fff7ed,stroke:#ea580c,color:#7c2d12
  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
```

## 1 · The whole journey

```mermaid
flowchart TD
  Q([Shopper's question]):::io --> D1{"D1 ⚙️🔍 Triage<br/>which assistant?<br/>which skills?"}:::cheap
  D1 -->|product_finder| R["⚙️ Runner<br/>plan · rate limit · daily quota"]:::code
  D1 -->|other assistant / direct / out of scope| X([not Product Finder]):::io
  R --> C{"⚙️ Same first question<br/>answered in the last 30 min?"}:::code
  C -->|yes| CA([cached answer]):::io
  C -->|no| M["⚙️ Memory<br/>chat summary + last 4 messages<br/>(up to 4,000 characters each)"]:::code
  M --> A[["🧠 Research agent<br/>— diagram 2 —"]]:::agent
  A --> P{"D9 ⚙️ Price check<br/>every price in the answer<br/>returned by a tool?"}:::code
  P -->|no| NV["adds '(not verified)'<br/>+ Guardrails event"]:::code
  P -->|yes| OUT
  NV --> OUT([Answer + verified offers stored<br/>+ memory updated]):::io

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef cheap fill:#fff7ed,stroke:#ea580c,color:#7c2d12
  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
```

## 2 · The research agent's loop (live)

```mermaid
flowchart TD
  S([Question + chat]):::io --> D3{"D3 🧠 Country?<br/>named in question or chat,<br/>else FR (said in the answer)"}:::agent
  D3 --> D2{"D2 🧠 What kind of request?"}:::agent
  D2 -->|FOLLOW-UP<br/>'which storage was that?'| F["answer from the earlier answers<br/>search only if something is missing"]:::agent
  D2 -->|EXACT<br/>'iPhone 18 Pro 256 GB'| E["search shops (shops_only) + web<br/>for that exact product"]:::agent
  D2 -->|DISCOVERY<br/>'premium leather folio…'| DI["search reviews / buying guides<br/>→ pick 3–5 candidates"]:::agent
  DI --> SH["search shops for each candidate"]:::agent
  E --> RP
  SH --> RP[["read_page — diagram 3"]]:::code
  RP --> D8{"D8 🧠⚙️ Enough to answer?<br/>budget left: 8 searches · 15 pages · 12 steps"}:::agent
  D8 -->|"no, and budget left<br/>(shop blocked → try another)"| SH
  D8 -->|yes, or budget used| W["D10 🧠 Write the answer"]:::agent
  F --> W
  W --> FMT{"format by kind"}:::agent
  FMT -->|DISCOVERY| G["Best value · Most premium ·<br/>Cheaper alternatives<br/>link + price ✓/~ + 2–3 facts"]:::agent
  FMT -->|EXACT| T["table: Shop · Version · Price · Stock<br/>sorted by price"]:::agent
  G --> N["notes: what to check, what couldn't be verified,<br/>assumed country"]:::agent
  T --> N

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
```

## 3 · Reading one page (`read_page`)

```mermaid
flowchart TD
  U([a page address]):::io --> D4{"D4 ⚙️ Can we read it?"}:::code
  D4 -->|no| NO(["not read:<br/>social / reference site → skipped<br/>private or unsafe address → blocked (Guardrails)<br/>HTTP 401 / 403 / 429 / 503 → 'blocks automated reading'<br/>→ the agent tries another shop<br/>not an HTML page → skipped"]):::stop
  D4 -->|yes| TX["⚙️ page text (first 5,000 characters go to the agent)"]:::code
  TX --> D5{"D5 ⚙️ Product data on the page?<br/>one schema.org price,<br/>not a 'from' price, not a phone carrier"}:::code
  D5 -->|yes| OK1(["offer ✓ — exact, no AI"]):::ok
  D5 -->|no| D6{"D6 🔍 Cheap model:<br/>one product with a price?"}:::cheap
  D6 -->|"no (list, review, options to pick first)"| TXT(["text only →<br/>the agent may use it as ~ (approximate)"]):::warn
  D6 -->|yes| D7{"D7 ⚙️ Is that exact price<br/>written on the page?"}:::code
  D7 -->|no| DR(["dropped — Guardrails 'grounding'<br/>(hallucinated or injected price)"]):::stop
  D7 -->|yes| OK2(["offer ✓<br/>+ version (e.g. 256 GB)<br/>+ needs a phone plan?"]):::ok

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef cheap fill:#fff7ed,stroke:#ea580c,color:#7c2d12
  classDef ok fill:#dcfce7,stroke:#16a34a,color:#14532d
  classDef warn fill:#fef9c3,stroke:#ca8a04,color:#713f12
  classDef stop fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
```

## 4 · On hold: the crew (two searchers + a reviewer)

```mermaid
flowchart TD
  Q([Question + chat]):::io --> RS["🧠 Review scout<br/>reviews & guides first<br/>4 searches · 8 pages"]:::agent
  Q --> SS["🧠 Shop scout<br/>shops & price comparison first<br/>4 searches · 8 pages"]:::agent
  RS -->|findings| MG
  SS -->|findings| MG["⚙️ Merge<br/>duplicates combined · 'found by both'<br/>✓ only if our code read that price on that page<br/>prices no page showed → removed"]:::code
  MG --> RV{"🧠 Quality reviewer<br/>fits the request? enough options?<br/>right model / size?"}:::agent
  RV -->|"needs more (max 1 extra round)"| FB["feedback → both scouts search again"]:::agent
  FB --> RS
  FB --> SS
  RV -->|approved| W["reviewer writes the answer"]:::agent
  W --> P{"⚙️ Price check"}:::code
  P --> OUT([Answer]):::io

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef code fill:#ecfdf5,stroke:#059669,color:#064e3b
  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
```

Cost and time (estimate, not measured): about 2–3× the live version.

## All decision points

| # | Decision | Who | Where it is set |
|---|---|---|---|
| D1 | Which assistant answers, which skills | 🔍 triage (+ ⚙️ keyword fallback) | `prompts/edge.yaml` triage · `config/scope.yaml` |
| D2 | Exact product, discovery, or follow-up | 🧠 agent | `prompts/product_finder.yaml` |
| D3 | Country (default FR, said in the answer) | 🧠 agent | `config/agents/product_finder.yaml` `search.default_country` |
| D4 | Can this page be read | ⚙️ code | `search.exclude_domains`, `fetch.*` |
| D5 | Price straight from the page's product data | ⚙️ code | `extraction.prefer_structured_data`, `search.carrier_domains` |
| D6 | One product with a price on this page | 🔍 cheap model | `prompts/product_finder.yaml` extractor |
| D7 | Is the price really on the page | ⚙️ code | `extraction.verify_price_on_page` |
| D8 | Enough to answer / budget | 🧠 agent + ⚙️ budgets | `research.max_searches`, `max_pages`, `max_iterations` |
| D9 | Every price in the answer returned by a tool | ⚙️ code | always on |
| D10 | How the answer is written | 🧠 agent | `prompts/product_finder.yaml` |

## Open questions (to decide before changing anything)

1. **D2** — when a price-changing option is missing (storage, size): show all versions, or ask first?
2. **D3** — default country FR, or ask the shopper once and remember it?
3. **D8** — how much research per question is acceptable (time, cost)?
4. **D10** — how many options by default for discovery questions? Always mark ✓ / ~?
5. Which shops per country matter most (`retailer_hints`)? Price-comparison sites first?
6. Reviewer and/or second searcher (diagram 4) — only if the test set shows they help.
