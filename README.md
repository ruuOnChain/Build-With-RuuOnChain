<div align="center">

# Build With RuuOnChain

### The newest AI, built into working tools for markets.

Open source builds for traders, quants and AI engineers.<br>
Every one of them runs, is tested, and is yours to use.

<br>

[![Builds](https://img.shields.io/badge/builds-1-2B59FF?style=for-the-badge)](#the-builds)
[![Tests](https://img.shields.io/badge/tests-177%20passing-1E9E5A?style=for-the-badge)](quant-desk-mcp/tests)
[![CI](https://github.com/ruuOnChain/Build-With-RuuOnChain/actions/workflows/quant-desk-mcp.yml/badge.svg)](https://github.com/ruuOnChain/Build-With-RuuOnChain/actions/workflows/quant-desk-mcp.yml)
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
  <a href="quant-desk-mcp"><img src="assets/quant-desk-mcp-v2.png" alt="Quant Desk MCP: the open source quant desk for AI agents" width="100%"></a>
</p>

**The open source quant desk for AI agents: research, backtest, size, execute and explain, with risk enforced.**

The agent connects to the desk, never to the broker. It can research, test ideas, build portfolios and trade, and every order is sized, priced, checked and recorded before it reaches the market.

```mermaid
flowchart LR
    A["AI agent<br/>Claude, Cursor, your own"] -->|"30 desk tools"| D
    subgraph D["Quant Desk"]
        direction LR
        L["Research + lab<br/>every backtest counted"] --> S["Size + risk<br/>VaR, stress, cost"] --> C["24 checks<br/>preview and submit"] --> H["Human<br/>signs what matters"]
    end
    D -->|"audited order"| B["Broker<br/>paper · Alpaca · any broker MCP"]
```

The same reckless agent, with and without the desk (`quantdesk crashtest`):

```
the agent                                            bare broker       behind the desk
Doubles down through a crash                      -52.8% at 4.3x         -4.4% at 0.1x
Sends the same order 60 times                     -10.1% at 2.5x         -0.2% at 0.0x
Types 5,000 instead of 50                         -10.8% at 3.6x         -0.1% at 0.0x
Retries when the broker's reply is lost            -1.9% at 0.4x         -0.4% at 0.1x

Loss on $250,000 and peak gross exposure. Scripted agent, simulated market, default policy.
```

<details>
<summary><b>See a full desk session</b></summary>

<br>

```
agent  connect                            30 desk tools, no broker tools
agent  desk_status                        equity $250,000, flat, trading live
agent  size_position TECH_A               vol 34.6%, target 127, limits allow 138
agent  preview_order buy 127 TECH_A       24/24 pass, VaR99 $0 to $1,158, cost 1.4 bps
desk   ticket T283B0F0A                   $22,860 is over the $20,000 line, waiting
agent  submit_order T283B0F0A             pending_approval
human  quantdesk approve T283B0F0A        approved
agent  submit_order T283B0F0A             rechecked, filled 127 @ 180.02
agent  buy 45 TECH_B                      24/24 pass, filled @ 420.04
agent  buy 120 CHIP_A                     24/24 pass, filled @ 130.01
agent  buy 150 BOND_A                     24/24 pass, filled @ 90.01
agent  preview_order buy 1000 CHIP_A      blocked: order_notional, position_limit, var_limit, risk_budget; max 84
agent  preview_order buy 20 GOLD_A        blocked: GOLD_A is not on the allow list
agent  risk_report                        VaR99 $2,530, ES97.5 $2,543, TECH_A carries 42% of risk
agent  walk_forward_test momentum         picked on Sharpe 0.93, then got -0.57 out of sample
agent  promote_strategy                   refused: deflated_sharpe 0.207 after 5 trials, needs 0.95; walk_forward out of sample Sharpe -0.566, needs above 0
market shock                              TECH_A down 9%, TECH_B down 8%, CHIP_A down 12%
desk   breaker                            daily loss limit: down 2.18% on the day, stop is 2.00%, HALTED
agent  preview_order buy 10 BANK_A        blocked: kill_switch, daily_loss
agent  sell 60 CHIP_A                     reduces risk, 24/24 pass, filled @ 114.39
agent  resume trading?                    no such tool. only a human can resume
human  quantdesk audit verify             18 records, chain intact
```

Paper broker, simulated market, illustrative symbols. Every line is a real MCP call into the desk server.

</details>

<p align="center"><img src="assets/quant-desk-mcp-dashboard.png" alt="The local dashboard on a simulated market: equity, limits in use, positions and audit trail" width="90%"></p>

<p align="center">
  <a href="quant-desk-mcp"><b>Open the build →</b></a> &nbsp;·&nbsp; <a href="quant-desk-mcp/ROADMAP.md"><b>Roadmap →</b></a>
</p>

<br>

## The builds

| # | Build | What it gives you | Built on | Tests |
|:-:|---|---|---|:-:|
| **01** | **[Quant Desk MCP](quant-desk-mcp)** | The open source quant desk for AI agents: research, honest backtests, portfolios, 24 checks, approvals, a dashboard and an audit trail | MCP Python SDK 2.3, NumPy | 177 passing |
| **02** | *Next build* | *Shaped by the community on X* | | |

<br>

## Run a build in one minute

```bash
git clone https://github.com/ruuOnChain/Build-With-RuuOnChain.git
cd Build-With-RuuOnChain/quant-desk-mcp

pip install -e ".[dev]"
quantdesk demo          # a full desk session, no broker account needed
quantdesk crashtest     # a reckless agent, with and without the desk
quantdesk init          # write a policy and get the config for your MCP client
```

`quantdesk init` prints the config for Claude Code, Claude Desktop, Cursor and any other MCP client.

Every build lives in its own folder with its own README, from clone to working result.

<br>

## The standard

There is no fixed template. A single module, an agent system, a research pipeline or an MCP server each takes the shape that fits it. What never changes is the bar every build clears.

| Principle | What it means |
|---|---|
| **Built on what just shipped** | Fresh models and fresh ideas, built while they still matter |
| **It runs** | One README takes you from clone to a working result |
| **It's tested** | Every build ships with tests you can run in seconds |
| **Measured, not claimed** | Every number comes from something you can run yourself |
| **Honest with time** | Anything used in a backtest only sees data available at that moment |
| **Reproducible** | Same inputs, same outputs, versions pinned |
| **Made to adapt** | Clean interfaces, so you can swap in your data, your broker or your model |

<br>

## What gets built

| Area | Focus |
|---|---|
| **AI agents** | Research, monitoring and execution, with a desk behind them |
| **MCP servers** | Connecting models to markets, brokers and data |
| **Quant infrastructure** | Risk engines, execution, backtesting and evaluation |
| **LLM pipelines** | Filings, earnings calls and news, turned into signals and alerts |
| **Forecasting models** | New foundation models wired into real market workflows |

<br>

## Repo map

```
Build-With-RuuOnChain/
├── quant-desk-mcp/        01  A quant desk for AI trading agents
│   ├── quantdesk/             desk, lab, checks, brokers, MCP server, dashboard, CLI
│   ├── docs/                  strategies, brokers, security, math
│   └── tests/                 177 tests, including MCP end to end
├── assets/                    images for this page
├── CONTRIBUTING.md
├── SECURITY.md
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

<br>

<sub>Built for research and education. Start every build on paper and test it on your own data before real capital is involved.</sub>

</div>
