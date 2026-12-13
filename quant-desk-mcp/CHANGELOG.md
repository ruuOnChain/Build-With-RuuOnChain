# Changelog

## 2.0.0 (unreleased)

### Fixed in the order path

Every item has a regression test in `tests/test_safety.py`.

- A broker timeout could lead to a double fill. Unconfirmed orders are now looked up at the broker, and the symbol is blocked until the answer is in.
- Resting limit orders did not count toward any limit. They now count as if they will fill.
- Several resting sells could add up to a short position.
- Splitting an order avoided approval. New risk in one direction now adds up over an hour.
- `flatten_all` could be stopped by the rate limit, trading hours or a wide spread, and left resting orders open. It now cancels everything, closes everything, and reports whether the book is really flat.
- The breakers only looked at the book when the agent called a tool. They now run on a timer.
- A halt now cancels resting orders that would add risk.
- After a drawdown stop a human could never resume, because the stop fired again at once.
- An order could fill far from its preview price.
- VaR was trusted with two days of history.
- Cutting the end of the audit log went unnoticed.
- An unknown section in the policy file was ignored, and impossible limits were accepted.
- The CLI showed an empty book when the server ran on paper. The paper account is now shared and survives restarts.
- The state folder depended on where the MCP client started the server. It now sits next to the policy file.
- Windows was not supported.

### Added

- Research: symbol analysis, screening, market regime, SEC filings and point in time fundamentals
- Portfolios: risk parity, HRP, minimum variance, inverse vol, Black-Litterman, rebalance plans
- Strategy lab: strategies as data, backtests after costs, walk forward tests, overfit probability, and a deflated Sharpe ratio that counts every backtest the desk has run
- Gates: draft, paper, live. Only a human can send a strategy live
- Risk: stress tests, a crisis limit, and a test of the desk's own VaR
- Stop orders, transaction cost analysis, a trading journal and a daily brief
- Live crypto prices on paper through Kraken's public data, with no key
- A local dashboard, and the same panel inside the chat through MCP Apps
- An operator passphrase for approvals, required with any real broker
- `init`, `doctor`, `demo`, `crashtest`, `flatten`, `resolve`, `strategies`, `promote`, `retire`
- Tool profiles: `full`, `trade`, `research`

### Changed

- Licensed under Apache 2.0, as the README already said. The package metadata and license file said MIT.
- 24 checks, up from 19
- A real broker needs an operator passphrase before `serve` starts
- Policy examples moved into `quantdesk init --template`

## 1.0.0

First release.
