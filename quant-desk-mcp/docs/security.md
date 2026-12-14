# What the desk defends against

The desk assumes the agent can be wrong, confused, or following instructions hidden in a web page.

| The agent tries to | What stops it |
|---|---|
| place an order that is too big | 24 checks, at preview and again at submit |
| split it into small ones | new risk in one direction adds up over `approval_window_seconds` |
| leave many limit orders in the book | resting orders count as if they will fill |
| retry after a timeout | one ticket is one order, and the desk looks it up before anything else happens in that symbol |
| approve its own order, or resume | there is no such tool, and the CLI and dashboard ask for a passphrase |
| keep testing until a backtest looks good | every distinct backtest is counted, and the Sharpe ratio is deflated for all of them |
| go quiet while losses grow | the breakers run on a timer |

## What it does not defend against

**A process running as your own OS user.** It can read the broker keys, edit the policy, or call the broker directly.
The passphrase stops an agent from typing `quantdesk approve`. It does not turn your laptop into two computers.
If your agent has a shell and the account is real, run the desk under another user or in a container, and keep the keys only there:

```bash
docker build -t quant-desk .
docker run -i --rm -v quant-desk:/desk -e ALPACA_API_KEY -e ALPACA_SECRET_KEY quant-desk
```

**Orders placed outside the desk.** They show up in the book and in the risk numbers, but nothing checked them first.

**A rewritten audit log.** The chain shows any edit, and an anchor in the desk's database shows a cut. Someone who can write both files can forge both.
To rule that out, store the `head` from `quantdesk audit verify` somewhere else from time to time, and check with `--expect-head`.

**Gaps.** A stop is a trigger, not a promise. Prices can jump through it.

## Dashboard

It binds to 127.0.0.1, refuses requests with a foreign `Host`, and needs its own header on every write, so another website cannot drive it.
Halting and rejecting never need a passphrase. Approving and resuming do, once one is set.
