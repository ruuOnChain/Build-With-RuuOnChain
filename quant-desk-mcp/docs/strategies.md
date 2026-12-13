# Strategies and gates

A strategy is a spec, not code:

```json
{"name": "calm momentum", "universe": ["SPY", "TLT", "GLD", "QQQ"], "signal": "momentum",
 "params": {"lookback": 120, "skip": 5}, "weighting": "risk_parity", "top": 3, "target_vol": 0.10, "rebalance_days": 5}
```

Signals: `momentum`, `trend`, `breakout`, `mean_reversion`, `low_vol`, `buy_and_hold`.
Weightings: `equal`, `inverse_vol`, `min_variance`, `risk_parity`, `hrp`.

Its id is a hash of everything except the name. Change a parameter and it is a new strategy at the first gate.

## How the backtest works

1. On day *t* the strategy sees closes up to *t*. It receives a slice, so it has nothing else to look at.
2. It trades at the close of *t+1* and first earns on *t+2*.
3. Each trade pays half the spread plus $Y\sigma\sqrt{Q/\text{ADV}}$.

`tests/test_lab.py` rewrites the future at random and checks that no earlier return changes, for every signal and weighting.

## Why the Sharpe ratio gets deflated

Test 50 strategies on pure noise and the best one will usually look significant. In this repo's own test, the best of 50 noise strategies passes a plain 95% test in most runs, and the deflated version in very few.

The desk keeps a ledger of every distinct backtest it has run. With *N* trials whose Sharpe ratios have variance *V*, luck alone is expected to reach

$$SR_0 = \sqrt{V}\left[(1-\gamma)\,\Phi^{-1}\!\left(1-\tfrac{1}{N}\right)+\gamma\,\Phi^{-1}\!\left(1-\tfrac{1}{Ne}\right)\right]$$

The deflated Sharpe ratio is the probability that the true Sharpe is above $SR_0$, allowing for skew and fat tails (Bailey and López de Prado, 2014).
*V* is floored at the sampling variance $1/(T-1)$, so a ledger full of near copies does not lower the bar.

`walk_forward_test` also reports the probability of backtest overfitting: how often the best configuration on one half of the days lands in the bottom half on the other.

## The gates

| From | To | Needs | Who |
|---|---|---|---|
| draft | paper | deflated Sharpe, positive out of sample Sharpe, drawdown cap, enough days | the agent can ask, the numbers decide |
| paper | live | enough days and orders on paper | a human |

Set `require_approved = true` under `[gates]` and the desk refuses new risk from anything that has not passed.

## Add a signal

```python
from quantdesk.strategies import signal

@signal("my_signal", {"lookback": 20})
def my_signal(closes, p):              # closes: T x N, oldest first, up to now
    """One line the agent will read."""
    return closes[-1] / closes[-p["lookback"]] - 1
```

Ship it as a package with an entry point and the desk loads it at startup:

```toml
[project.entry-points."quantdesk.signals"]
mine = "my_package.signals"
```
