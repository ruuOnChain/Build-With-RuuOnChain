# Quant Desk MCP

![Quant Desk MCP](../assets/quant-desk-mcp-hero.png)

**A quant desk between your AI agent and your broker.**

AI agents can now place real orders through broker MCP servers. What they get is an order button.
What a professional trader gets is a desk: sizing, pre trade risk, portfolio VaR, cost estimates,
approvals, loss breakers, a kill switch and an audit trail.

This repo gives the agent the desk.

```
 AI agent (Claude, Cursor, your own)
        │  MCP: 12 desk tools, zero broker tools
        ▼
 ┌──────────────────────────── QUANT DESK ────────────────────────────┐
 │  SIZE      volatility target, solved against every limit           │
 │  RISK      EWMA covariance, pro forma VaR99 and ES97.5,            │
 │            risk contribution per position                          │
 │  COST      half spread + square root impact                        │
 │  CHECK     19 pre trade checks, again at submit on fresh prices    │
 │  APPROVE   large orders wait for a human (operator CLI)            │
 │  BREAKERS  daily loss stop, drawdown stop, kill switch             │
 │  AUDIT     append only, SHA256 hash chained                        │
 └────────────────────────────────────────────────────────────────────┘
        │  paper  │  Alpaca REST  │  any broker MCP server  │  yours
        ▼
     market
```

## Run it in one minute

```bash
git clone https://github.com/ruuOnChain/Build-With-RuuOnChain.git
cd Build-With-RuuOnChain/quant-desk-mcp
pip install -e ".[dev]"
python examples/demo.py      # a full desk session over MCP, simulated market
pytest                       # 48 tests
```

Real output of `examples/demo.py`:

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

The symbols are illustrative and the market is simulated, so the run is repeatable. Ticket ids change each run.

## Connect your agent

Claude Code:

```bash
claude mcp add --transport stdio quant-desk -- quantdesk --policy /absolute/path/policy.toml serve
```

Claude Desktop, Cursor or any MCP client: see `examples/claude_desktop_config.json`.

## Three ways to reach a broker

| `[broker] kind` | What it does |
|---|---|
| `paper` | Simulated market (or your own CSVs). Fills at the touch, tracks cash, positions and P&L. |
| `alpaca` | Alpaca REST API, paper by default. Keys from `ALPACA_API_KEY` and `ALPACA_SECRET_KEY`. |
| `mcp` | The desk launches a broker's own MCP server as a child process and acts as its client. The agent only ever sees the desk. Ships with an `alpaca` preset for `alpaca-mcp-server`. |

Bring your own broker by implementing seven methods: `account`, `positions`, `quote`, `history`,
`submit`, `cancel`, `open_orders` (see `quantdesk/brokers/base.py`).
For another MCP broker, run `quantdesk --policy p.toml inspect` to list its tools and schemas,
then write a preset like `ALPACA` in `quantdesk/brokers/mcp_upstream.py`.

The `mcp` broker passes the child process a minimal environment plus only the variables you list
in `pass_env`, so your other secrets stay out of it.

## The agent's tools

| Tool | What it returns |
|---|---|
| `desk_status` | equity, day P&L, drawdown, gross and net exposure, VaR, limit headroom, halt state |
| `risk_report` | one day sigma, VaR99 and ES97.5 (parametric and historical), risk contribution per position |
| `get_quote` | bid, ask, mid, spread |
| `size_position` | volatility targeted size, the largest size every limit allows, cost and approval flag |
| `estimate_cost` | half spread plus square root impact, bps and dollars |
| `preview_order` | all 19 checks, pro forma risk and cost, and a ticket when they pass |
| `submit_order` | sends a previewed ticket after checking everything again |
| `ticket_status` | previewed, pending_approval, approved, submitted, rejected, expired |
| `list_orders`, `cancel_order` | open orders at the broker |
| `halt_trading` | engages the kill switch |
| `flatten_all` | engages the kill switch and closes every position |

There is no tool to resume trading and no tool to approve an order. Those live in the operator CLI,
outside the agent's reach.

## The 19 checks

Every order is checked at preview and again at submit, on fresh prices.

| # | Check | Passes when |
|---|---|---|
| 1 | kill_switch | trading is live, or the order reduces a position |
| 2 | universe | symbol is on the allow list and not on the block list |
| 3 | order_shape | valid side, type, positive size, limit price for limits |
| 4 | trading_hours | inside a configured session (sessions may wrap midnight) |
| 5 | quote_quality | spread within `max_spread_bps` |
| 6 | price_band | limit price within `price_band_bps` of mid |
| 7 | order_notional | order value within `max_order_notional` |
| 8 | position_limit | position after the trade within the dollar cap and the share of equity cap |
| 9 | short_sale | no short is created unless `allow_short` |
| 10 | gross_exposure | sum of absolute positions over equity within cap |
| 11 | net_exposure | net position over equity within cap |
| 12 | liquidity | order within `max_adv_participation` of 20 day average volume |
| 13 | cost_limit | expected cost within `max_cost_bps` |
| 14 | var_limit | pro forma one day VaR99 within `max_var99_pct` of equity |
| 15 | risk_budget | no position carries more than `max_risk_share` of portfolio risk |
| 16 | daily_loss | day P&L above the stop |
| 17 | drawdown | equity above the drawdown stop |
| 18 | rate_limit | fewer than `max_orders_per_minute` orders sent in the last minute |
| 19 | duplicate | no identical order inside `duplicate_window_seconds` |

**One rule runs through all of them:** an order that makes a position smaller is never blocked by a
risk limit. When the desk halts, the agent can still get smaller. Only a human can make the book
bigger again.

When an order fails only size dependent checks, the desk returns `max_qty_within_limits`, the largest
whole share size that passes, found by binary search over the same checks. The agent resizes instead
of guessing.

## The math

Returns are daily log returns over `lookback_days`. Dollar exposures are $x_i = q_i P_i$.

| Quantity | Formula |
|---|---|
| Covariance (RiskMetrics) | $\Sigma = \sum_k w_k\, r_{t-k} r_{t-k}^\top,\ \ w_k \propto (1-\lambda)\lambda^k,\ \lambda = 0.94$ |
| Portfolio sigma | $\sigma_p = \sqrt{x^\top \Sigma x}$ |
| VaR99, one day | $2.326\,\sigma_p$ |
| ES97.5, one day | $\sigma_p\,\varphi(1.96)/0.025 = 2.338\,\sigma_p$ |
| Risk contribution | $RC_i = x_i (\Sigma x)_i / \sigma_p$, and $\sum_i RC_i = \sigma_p$ |
| Historical VaR, ES | full revaluation $P\&L_t = \sum_i x_i (e^{r_{t,i}} - 1)$, empirical 1% quantile and 2.5% tail mean |
| Volatility target size | $q = b\,E / (\sigma_i P_i)$, budget $b$ of equity $E$ |
| Expected cost | $\tfrac{1}{2}\text{spread} + Y \sigma_i \sqrt{Q/\text{ADV}}$, with $Y = 1$ |

## Human controls

```bash
quantdesk --policy policy.toml status
quantdesk --policy policy.toml risk
quantdesk --policy policy.toml pending
quantdesk --policy policy.toml approve TC1B156D4 --by ruuj
quantdesk --policy policy.toml reject  TC1B156D4 --by ruuj
quantdesk --policy policy.toml halt "fed day" --by ruuj
quantdesk --policy policy.toml resume --by ruuj
quantdesk --policy policy.toml audit verify
quantdesk --policy policy.toml audit tail -n 20
```

The server and the CLI share one SQLite file (WAL mode), so approvals, halts and resumes take effect
while the agent is connected.

## Safety properties the tests prove

* A ticket cannot be sent twice: submit is a compare and set in SQLite, and the ticket id is the
  broker's `client_order_id`, so a retry after a timeout cannot double fill.
* Checks run again at submit. A halt or a price move between preview and submit blocks the order.
* Large orders do not reach the broker until a human approves. Rejected and expired tickets never trade.
* The daily loss and drawdown breakers halt the desk on their own, and reducing orders still pass.
* Editing or deleting any audit line is detected at the first record that no longer matches.
* Behind an MCP broker, the broker's own tools (including `close_all_positions`) are never visible to the agent.
* A typo in the policy file is an error, never a silently ignored limit.

## Audit log

`state_dir/audit.jsonl`, one JSON record per line:

```json
{"seq":4,"ts":1796743801.0,"actor":"human:ruuj","event":"approved","data":{...},"prev":"9f2c...","hash":"41ab..."}
```

`hash = sha256(prev + canonical_json(seq, ts, actor, event, data))`. Writers take a file lock, so the
server and the CLI append to one chain.

## Know the edges

* Trading hours are a session window, not an exchange calendar. Holidays are left to the broker.
* Parametric VaR assumes normal returns; switch `var_method = "historical"` for empirical tails.
* Sizes are whole shares. Stocks and ETFs only for now; options and crypto are natural next presets.
* Paper fills at the touch with no partial fills.
* The `alpaca` presets follow Alpaca's published REST and MCP schemas. Run on paper first.

## Layout

```
quantdesk/
  config.py        policy file, every limit
  riskmath.py      covariance, VaR, ES, risk contributions, sizing, impact
  checks.py        the 19 checks
  desk.py          book, breakers, tickets, approvals, flatten
  server.py        the MCP server (12 tools, 2 resources)
  state.py         SQLite: kill switch, tickets, marks
  audit.py         hash chained audit log
  cli.py           serve and the human controls
  brokers/         paper, alpaca, mcp_upstream
examples/          policies, client config, demo
tests/             48 tests, including MCP end to end over stdio
```

Apache 2.0 licensed. Part of [Build With RuuOnChain](https://github.com/ruuOnChain/Build-With-RuuOnChain). Built by [@RuuOnChain](https://x.com/RuuOnChain).
