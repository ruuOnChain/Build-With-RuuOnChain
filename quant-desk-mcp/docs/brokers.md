# Add a broker

Implement seven methods from `quantdesk/brokers/base.py`: `account`, `positions`, `quote`, `history`, `submit`, `cancel`, `open_orders`.
Add `find_order(client_order_id)` too. Without it, an order that timed out stays unknown until a human runs `quantdesk resolve`.

Three rules decide whether an adapter is safe:

1. **Send `client_order_id` to the broker.** It is the ticket id, and the only way to find an order whose reply was lost.
2. **Raise the right error.** `BrokerError` means the broker said no and nothing happened. `BrokerUncertain` means you do not know. A timeout on `submit` is always uncertain.
3. **Return open orders with `symbol`, `side`, `qty`, `filled_qty` and a price.** The desk counts them as risk.

## Another broker's MCP server

The desk can be the client of any broker MCP server, so the agent never sees the broker's own tools.

```bash
quantdesk --policy policy.toml inspect       # lists the upstream tools and their schemas
```

Then write a preset like `ALPACA` in `quantdesk/brokers/mcp_upstream.py`: a tool name, a function that builds its arguments, and one that parses the reply.

## Test it

`tests/test_alpaca.py` and `tests/test_sources.py` show the pattern: a fake transport, the real adapter, no network.
Cover a timeout, a rejection and a lost reply. Then run it on a paper account before anything else.
