# Finance Analyst

Market analysis of stocks, ETFs and portfolios — returns, volatility, drawdown, fees — educational, never
personal advice.

!!! info "Framework"
    **AutoGen** (agentchat): a team of three agents taking turns.

## How it decides

```mermaid
flowchart TD
  Q([question + chat]):::io --> AN["🧠 Market Data Analyst (mid model)<br/>tools: search_symbols · get_quote · get_fundamentals<br/>get_risk_return · get_portfolio_metrics<br/>→ facts with values, period, currency"]:::agent
  AN --> ST["🧠 Strategist (high model, no tools)<br/>analysis using ONLY the reported figures<br/>comparison table · trade-offs · no buy/sell orders"]:::agent
  ST --> CO{"🔍 Compliance Reviewer (cheap model)<br/>invented numbers? promises? personal advice?"}:::cheap
  CO -->|REVISE| AN
  CO -->|APPROVED| OK([analysis + disclaimer]):::io
  CO -->|"never approved within 10 messages"| DATA(["verified data table only<br/>(the rejected text is withheld)"]):::warn

  classDef io fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef cheap fill:#fff7ed,stroke:#ea580c,color:#7c2d12
  classDef agent fill:#f5f3ff,stroke:#7c3aed,color:#3b0764
  classDef warn fill:#fef9c3,stroke:#ca8a04,color:#713f12
```

## Data and rules

| | |
|---|---|
| market data | yfinance (free), cached in Redis; tickers found by name on the user's country exchanges (FR → Paris) |
| default country | FR, said in the answer when assumed |
| every number | comes from a tool; the strategist may not introduce figures |
| skills | Finance can load installed skills (Admin → Skills) — instructions only, never scripts |
