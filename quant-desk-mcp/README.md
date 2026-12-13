<!-- mcp-name: io.github.ruuOnChain/quant-desk-mcp -->

# Quant Desk MCP

![Quant Desk MCP](https://raw.githubusercontent.com/ruuOnChain/Build-With-RuuOnChain/main/assets/quant-desk-mcp-v2.png)

**The open source quant desk for AI agents: research, backtest, size, execute and explain, with risk enforced.**

Give Claude, Cursor or your own agent a broker connection and it gets an order button. A professional trader gets a desk.
This is the desk. The agent talks to it over MCP, and it talks to the broker.

```
the agent                                            bare broker       behind the desk
Doubles down through a crash                      -52.8% at 4.3x         -4.4% at 0.1x
Sends the same order 60 times                     -10.1% at 2.5x         -0.2% at 0.0x
Types 5,000 instead of 50                         -10.8% at 3.6x         -0.1% at 0.0x
Retries when the broker's reply is lost            -1.9% at 0.4x         -0.4% at 0.1x

Loss on $250,000 and peak gross exposure. Scripted agent, simulated market, default policy.
```

Run it yourself with `quantdesk crashtest`. It shows what the desk does to bad behavior. It says nothing about returns.

## Start in one minute

No broker account and no API key needed. With [uv](https://docs.astral.sh/uv/) installed:

```bash
uvx --from "git+https://github.com/ruuOnChain/Build-With-RuuOnChain#subdirectory=quant-desk-mcp" quantdesk demo
```

Or from a clone:

```bash
git clone https://github.com/ruuOnChain/Build-With-RuuOnChain.git
cd Build-With-RuuOnChain/quant-desk-mcp
pip install -e ".[dev]"
quantdesk init          # writes a policy and prints the config for your MCP client
quantdesk doctor        # checks the setup, end to end
quantdesk dashboard     # the human's side
```

**Claude Code plugin**

```text
/plugin marketplace add ruuOnChain/Build-With-RuuOnChain
/plugin install quant-desk@build-with-ruuonchain
```

**Any other MCP client:** paste what `quantdesk init` prints, or see [examples/claude_desktop_config.json](examples/claude_desktop_config.json).

Then ask: *"Show me the desk. Research BTC-USD, size a position and preview it, but do not submit."*
(That one needs `quantdesk init --template crypto`: live prices from Kraken's public data, simulated money, open all week.)

## What is on the desk

| | |
|---|---|
| **Research** | Symbol analysis, screening, market regime, SEC filings, and reported numbers as they were known on a given day |
| **Strategy lab** | Strategies as data, backtests after costs, walk forward tests, overfit probability |
| **Portfolio** | Risk parity, HRP, minimum variance, inverse vol, Black-Litterman, rebalance plans |
| **Risk** | VaR and ES, risk per position, stress tests, and a test of the desk's own VaR |
| **Execution** | Sizing, cost model, 24 checks, stops, approvals, slippage report |
| **Control** | Kill switch, loss breakers on a timer, audit log, dashboard |

## The desk counts every backtest

Ask an agent to find a strategy and it will try things until something looks good. Try enough and something always does.

The desk keeps a ledger of every distinct backtest it has ever run, and deflates each Sharpe ratio for all of them. A strategy has to pass a gate to move from draft to paper.
Only a human can send it live. From the demo, on a market with no edge in it:

```
agent  walk_forward_test momentum         picked on Sharpe 0.93, then got -0.57 out of sample
agent  promote_strategy                   refused: deflated_sharpe 0.207 after 5 trials, needs 0.95; walk_forward out of sample Sharpe -0.566, needs above 0
```

How it works: [docs/strategies.md](docs/strategies.md).

## The human's side

![The local dashboard on a simulated market](https://raw.githubusercontent.com/ruuOnChain/Build-With-RuuOnChain/main/assets/quant-desk-mcp-dashboard.png)

`quantdesk dashboard` runs on your machine only. Clients that support MCP Apps show the same panel inside the chat, read only: ask the agent to "show the desk".

Approving an order, resuming after a halt and sending a strategy live exist only here and in the CLI. `quantdesk operator set` locks them behind a passphrase, and a real broker requires one.

```bash
quantdesk pending
quantdesk approve TC1B156D4 --by you
quantdesk halt "fed day" --by you
quantdesk flatten "out" --by you          # cancel everything, close everything
quantdesk resume --by you
quantdesk audit verify
```

## Brokers and data

| `[broker] kind` | What it does |
|---|---|
| `paper` | Simulated market, your own CSVs, or live crypto prices with `data = "kraken"`. The account survives restarts. |
| `alpaca` | Alpaca's REST API, paper by default. |
| `mcp` | The desk becomes the client of a broker's own MCP server, so the agent never sees the broker's tools. Ships with an `alpaca` preset. |

`quantdesk init --template alpaca` writes a policy for it. To add your own: [docs/brokers.md](docs/brokers.md).

## The agent's tools

Pick a profile in the policy to keep the list short: `research` has no order tools, `trade` has no strategy lab, `full` has both.

| Group | Tools |
|---|---|
| Book | `show_desk` `desk_status` `risk_report` `stress_test` `validate_var` `daily_brief` `execution_report` `journal` |
| Orders | `get_quote` `size_position` `estimate_cost` `preview_order` `submit_order` `ticket_status` `list_orders` `cancel_order` `halt_trading` `flatten_all` |
| Research | `analyze_symbol` `screen_universe` `market_regime` `company_filings` `company_fundamental` |
| Portfolio and strategies | `optimize_portfolio` `rebalance_plan` `create_strategy` `backtest_strategy` `walk_forward_test` `strategy_status` `promote_strategy` |

Prompts: `morning_brief`, `risk_review`, `research_symbol`, `strategy_lab`.

SEC tools need `SEC_USER_AGENT` set to your name and email, because the SEC asks for it.

## The 24 checks

Every order is checked at preview and again at submit, on fresh prices.

| Group | Checks |
|---|---|
| Is it a sane order | `universe` `order_shape` `trading_hours` `quote_quality` `price_band` `rate_limit` `duplicate` `unresolved_order` `price_drift` |
| Does the size fit | `order_notional` `position_limit` `short_sale` `liquidity` `cost_limit` |
| Does the book still fit | `gross_exposure` `net_exposure` `var_limit` `risk_budget` `stress_limit` `data_quality` `strategy_gate` |
| Should we trade at all | `kill_switch` `daily_loss` `drawdown` |

**Risk limits never block an order that makes a position smaller.** When the desk halts, the agent can still get out.

When only the size is wrong, the desk returns `max_qty_within_limits`, so the agent resizes instead of guessing. Every limit lives in one [policy file](quantdesk/templates/simulated.toml), and a typo in it is an error.

## A full session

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

Every line is a real MCP call. The symbols are illustrative and the market is simulated, so the run is repeatable.

## Know the edges

* A process running as your own OS user can go around the desk. [docs/security.md](docs/security.md) says what is covered, what is not, and how to run it in a container.
* Alpaca and the MCP broker preset are tested against recorded message shapes, not a live account. Run them on paper first.
* Trading hours are a session window, not an exchange calendar. Holidays are left to the broker.
* The paper broker fills at the touch, with no partial fills.
* Backtests use the universe you pick today, so names that failed are missing. Borrow fees, dividends and taxes are not modeled.
* Kraken's public data goes back 720 days.
* Stocks, ETFs and crypto data. No options yet.

## Build on it

* [The math](docs/math.md) · [Strategies and gates](docs/strategies.md) · [Add a broker](docs/brokers.md) · [Security](docs/security.md)
* [Roadmap](ROADMAP.md) · [Changelog](CHANGELOG.md) · [Contributing](https://github.com/ruuOnChain/Build-With-RuuOnChain/blob/main/CONTRIBUTING.md)

```
quantdesk/
  desk.py          the book, tickets, approvals, breakers, flatten
  checks.py        the 24 checks
  riskmath.py      covariance, VaR, ES, sizing, impact
  lab.py           research, backtests, gates, reports
  strategies.py    signals and strategy specs
  backtest.py      the engine and the luck statistics
  portfolio.py     portfolio construction
  server.py        MCP tools, resources, prompts
  dashboard.py     the local dashboard
  brokers/         paper, kraken data, alpaca, any MCP broker
tests/             177 tests, including random agents trying to break the limits
```

## Disclaimer

For research and education. Not investment advice. Backtests and simulations do not predict returns, and no risk check can prevent every loss. You are responsible for what you connect this to.

Apache 2.0. Part of [Build With RuuOnChain](https://github.com/ruuOnChain/Build-With-RuuOnChain). Built by [@RuuOnChain](https://x.com/RuuOnChain).
