<div align="center">

# Build With RuuOnChain

### The newest AI, built into working tools for markets.

Open source builds for traders, quants and AI engineers.<br>
Every one of them runs, is tested, and is yours to use.

<br>

[![Builds](https://img.shields.io/badge/builds-1-2B59FF?style=for-the-badge)](#the-builds)
[![Tests](https://img.shields.io/badge/tests-48%20passing-1E9E5A?style=for-the-badge)](quant-desk-mcp/tests)
[![Python](https://img.shields.io/badge/python-3.11+-14161A?style=for-the-badge&logo=python&logoColor=white)](quant-desk-mcp/pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache%202.0-14161A?style=for-the-badge)](LICENSE)
[![Follow on X](https://img.shields.io/badge/follow-%40RuuOnChain-000000?style=for-the-badge&logo=x)](https://x.com/RuuOnChain)

[![Stars](https://img.shields.io/github/stars/ruuOnChain/Build-With-RuuOnChain?style=social)](https://github.com/ruuOnChain/Build-With-RuuOnChain/stargazers)
[![Last commit](https://img.shields.io/github/last-commit/ruuOnChain/Build-With-RuuOnChain)](https://github.com/ruuOnChain/Build-With-RuuOnChain/commits/main)

**[Latest build](#latest-build-quant-desk-mcp)** · **[The builds](#the-builds)** · **[Run one](#run-a-build-in-one-minute)** · **[The standard](#the-standard)** · **[What's next](#shape-what-gets-built-next)**

</div>

<br>

> **New models ship every week. Most get a demo and a benchmark chart, then the timeline moves on.**<br>
> This repo is where they become tools you can clone, run and trade with.

<br>

## Latest build: Quant Desk MCP

<p align="center">
  <a href="quant-desk-mcp"><img src="assets/quant-desk-mcp-hero.png" alt="Quant Desk MCP: a quant desk for AI trading agents" width="100%"></a>
</p>

**AI agents can place real orders through MCP now. This build gives them the desk a professional trader works behind.**

The agent connects to the desk, never to the broker. Every order is sized, priced, checked and recorded before it reaches the market.

```mermaid
flowchart LR
    A["AI agent<br/>Claude, Cursor, your own"] -->|"12 desk tools"| D
    subgraph D["Quant Desk"]
        direction LR
        S["Size<br/>volatility target"] --> R["Risk + cost<br/>VaR, ES, impact"] --> C["19 checks<br/>preview and submit"] --> H["Human approval<br/>above the line"]
    end
    D -->|"audited order"| B["Broker<br/>paper · Alpaca · any broker MCP"]
```

| Function    | What the desk does on every order                                                                       |
| ----------- | ------------------------------------------------------------------------------------------------------- |
| **Size**    | Targets volatility, then solves for the largest size every limit allows                                 |
| **Risk**    | Reprices the whole portfolio with the order included: EWMA covariance, VaR99, ES97.5, risk per position |
| **Cost**    | Prices the trade with half spread plus square root market impact                                        |
| **Check**   | Runs 19 checks at preview and all 19 again at submit, on fresh prices                                   |
| **Approve** | Holds large orders for a human, through a CLI the agent cannot reach                                    |
| **Protect** | Guards the book with daily loss and drawdown breakers and a kill switch                                 |
| **Record**  | Writes every decision to a hash chained audit log that catches any edit                                 |

<details>
<summary><b>See a real session</b> (output of <code>python examples/demo.py</code>)</summary>

<br>

```
agent  connect                            12 desk tools, no broker tools
agent  desk_status                        equity $250,000, flat, trading live
agent  size_position TECH_A               vol 30.7%, target 143, limits allow 138
agent  preview_order buy 138 TECH_A       19/19 pass, VaR99 $0 to $1,117, cost 1.3 bps
desk   ticket TC1B156D4                   $24,840 is over the $20,000 line, waiting
agent  submit_order TC1B156D4             pending_approval
human  quantdesk approve TC1B156D4        approved
agent  submit_order TC1B156D4             rechecked, filled 138 @ 180.02
agent  buy 45 TECH_B                      19/19 pass, filled @ 420.04
agent  buy 120 CHIP_A                     19/19 pass, filled @ 130.01
agent  buy 150 BOND_A                     19/19 pass, filled @ 90.01
agent  preview_order buy 1000 CHIP_A      blocked: order_notional, position_limit, var_limit, risk_budget; max 56
agent  preview_order buy 20 GOLD_A        blocked: GOLD_A is not on the allow list
agent  risk_report                        VaR99 $2,515, ES97.5 $2,528, TECH_A carries 38% of risk
market shock                              TECH_A down 9%, TECH_B down 8%, CHIP_A down 12%
desk   breaker                            daily loss limit: down 2.25% on the day, stop is 2.00%, HALTED
agent  preview_order buy 10 BANK_A        blocked: kill_switch, daily_loss
agent  sell 60 CHIP_A                     reduces risk, 19/19 pass, filled @ 114.39
agent  resume trading?                    no such tool. only a human can resume
human  quantdesk audit verify             15 records, chain intact
```

Paper broker, simulated market, illustrative symbols. Every line is a real MCP call into the desk server.

</details>

<p align="center">
  <a href="quant-desk-mcp"><b>Open the build →</b></a> &nbsp;·&nbsp; <a href="assets/quant-desk-mcp-full.png"><b>Full build sheet →</b></a>
</p>

<br>

## The builds

|   #    | Build                                | What it gives you                                                                                                                          | Built on                  |   Tests    |
| :----: | ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------- | :--------: |
| **01** | **[Quant Desk MCP](quant-desk-mcp)** | A complete quant desk between any AI agent and its broker: sizing, portfolio risk, cost, 19 checks, approvals, breakers and an audit trail | MCP Python SDK 2.3, NumPy | 48 passing |
| **02** | _Next build_                         | _Shaped by the community on X_                                                                                                             |                           |            |

<br>

## Run a build in one minute

```bash
git clone https://github.com/ruuOnChain/Build-With-RuuOnChain.git
cd Build-With-RuuOnChain/quant-desk-mcp

pip install -e ".[dev]"
pytest                      # 48 tests
python examples/demo.py     # a full desk session, no broker account needed
```

Plug it into Claude Desktop, Cursor or any MCP client:

```json
{
  "mcpServers": {
    "quantdesk": {
      "command": "quantdesk",
      "args": ["serve"],
      "env": { "QUANTDESK_POLICY": "/absolute/path/to/policy.toml" }
    }
  }
}
```

Every build lives in its own folder with its own README, from clone to working result.

<br>

## The standard

There is no fixed template. A single module, an agent system, a research pipeline or an MCP server each takes the shape that fits it. What never changes is the bar every build clears.

| Principle                      | What it means                                                             |
| ------------------------------ | ------------------------------------------------------------------------- |
| **Built on what just shipped** | Fresh models and fresh ideas, built while they still matter               |
| **It runs**                    | One README takes you from clone to a working result                       |
| **It's tested**                | Every build ships with tests you can run in seconds                       |
| **Measured, not claimed**      | Every number comes from something you can run yourself                    |
| **Honest with time**           | Anything used in a backtest only sees data available at that moment       |
| **Reproducible**               | Same inputs, same outputs, versions pinned                                |
| **Made to adapt**              | Clean interfaces, so you can swap in your data, your broker or your model |

<br>

## What gets built

| Area                     | Focus                                                            |
| ------------------------ | ---------------------------------------------------------------- |
| **AI agents**            | Research, monitoring and execution, with a desk behind them      |
| **MCP servers**          | Connecting models to markets, brokers and data                   |
| **Quant infrastructure** | Risk engines, execution, backtesting and evaluation              |
| **LLM pipelines**        | Filings, earnings calls and news, turned into signals and alerts |
| **Forecasting models**   | New foundation models wired into real market workflows           |

<br>

## Repo map

```
Build-With-RuuOnChain/
├── quant-desk-mcp/        01  A quant desk for AI trading agents
│   ├── quantdesk/             desk, risk math, checks, brokers, MCP server, CLI
│   ├── examples/              policies, client config, demo
│   └── tests/                 48 tests, including MCP end to end
├── assets/                    images for this page
├── CONTRIBUTING.md
└── LICENSE
```

<br>

## Shape what gets built next

Have a model, a paper or a tool you want built for markets? **[Send it on X](https://x.com/RuuOnChain).** The best ideas become the next build.

Pull requests that improve a build are always welcome. See **[CONTRIBUTING.md](CONTRIBUTING.md)**.

**Star the repo** to catch every build the day it ships.

<br>

<div align="center">

## Follow the builds

Every build lands on X the day it ships, with the breakdown of how it works and the math behind it.

### **[Follow @RuuOnChain →](https://x.com/RuuOnChain)**

DMs are open for collaborations and discussions.

<br>

<sub>Built for research and education. Start every build on paper and test it on your own data before real capital is involved.</sub>

</div>
