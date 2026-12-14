---
name: quant-desk
description: Work through the Quant Desk MCP server. Use when researching a symbol, testing a trading strategy, reviewing portfolio risk, or placing, sizing or cancelling an order.
---

# Working the desk

**Before an order.** Call `desk_status`. If the desk is halted, only reducing orders pass, and only a human can resume.

**Placing one.** `size_position`, then `preview_order` with a one line `thesis`, then `submit_order` with the ticket.
When a check fails, read its detail and use `max_qty_within_limits`. Do not split an order to stay under the approval line: the desk adds them up.

**When the answer is "unknown".** The order may be live. Call `ticket_status` until it settles. Never place it again.

**Testing an idea.** Write down why it should work before you test it. Then `create_strategy`, `backtest_strategy` once, `walk_forward_test` with a small grid, and `promote_strategy`.
Every backtest raises the bar for the next one. If the gates refuse it, report that and stop.

**Reporting.** Give the deflated Sharpe, the number of trials and the out of sample result, not the best number you saw.
Say whether prices are simulated, paper or live. Never describe a backtest as expected returns.

**Human only.** Approving orders, resuming after a halt and sending a strategy live happen in `quantdesk dashboard` or the CLI. Do not run those commands for the user.
