# Build It With Chronos-3

**Steer Amazon's Chronos-3 with the market calendar. No LLM, no cloud account.**

Chronos-3 can bend a forecast around an event described in text. Its built in translator sends that text to an LLM on
Amazon Bedrock, which rewrites it into the sentence forms the model was trained to read.

Markets already know most of their events in advance: earnings dates, index rebalances, half sessions, rate
decisions, inflation prints. This build writes those sentences straight from the calendar, and sizes each one from
the series' own history.

```
>>> texts = MarketCalendarTranslator(calendar).translate_df(df, prediction_length=10)
>>> explain(texts)
XYZ    step 3  a one-off positive shock, at 3 steps into the forecast window, decaying exponentially
               over 2 steps, with a peak height around 165% of its recent level.
ABC    step 1  a one-off negative shock, at 1 step into the forecast window, a one-step impulse,
               with its extreme about 56% below the recent level.
INDEX  step 2  a temporary more volatile burst of volatility, lasting about 1 step, with volatility
               about 2.6x the baseline, setting in at 2 steps into the forecast window.
```

<sub>Output of `python demo.py` on test series with known effects.</sub>

## Events

| Event | What Chronos-3 reads | Sized by |
|---|---|---|
| `earnings` | a one-off positive shock that fades over the following sessions | past earnings days against the 20 sessions before each, and how long the excess lasted |
| `rebalance` | a one-off positive shock | past rebalance days |
| `half_day` | a one-off negative shock | past half sessions |
| `macro` (on a return series) | a short burst of volatility | root mean square move on past event days against the sessions before them |

## Install

```bash
pip install -r requirements.txt
```

`chronos-3-base` runs on a GPU. The translator, the demo and the tests run on a CPU without model weights.

## Use

```python
from chronos import Chronos3Pipeline
from market_events import Event, MarketCalendarTranslator, explain, to_business_days

pipe = Chronos3Pipeline.from_pretrained("amazon/chronos-3-base", device_map="cuda")
df = to_business_days(df, "item_id", "timestamp", "target")        # holidays become missing values

# one calendar per series, past and upcoming: events in the window steer, earlier ones size them
calendar = {"XYZ": [Event("earnings", d) for d in earnings_dates]}

translator = MarketCalendarTranslator(calendar, context_length=pipe.model_context_length)
texts = translator.translate_df(df, prediction_length=10)          # a regular ForecastTexts, no LLM call
print(explain(texts))                                              # every sentence, before the model reads it
steered = pipe.predict_df(df, text=texts, prediction_length=10)
```

`MarketCalendarTranslator` subclasses the package's own `Translator`, and its output goes through the package's own
reply parser, the same path an LLM's answer takes. It is a drop in replacement for `BedrockTranslator`.

## Measure it on your data

```python
from market_events import walk_forward

res = walk_forward(pipe, df, calendar, cutoffs, prediction_length=10)
res.groupby("steered")[["wql_base", "wql_calendar"]].mean()
```

From every cutoff, `walk_forward` forecasts with the history alone and with the calendar, then scores both against
what happened with weighted quantile loss (lower is better). Each forecast and each translation sees only data up to
its cutoff. `steered` marks the windows the calendar had something to say about.

## How sizes are measured

- **Spikes and drops:** the median, over past events of the same kind, of the event day's value divided by the median
  of the 20 sessions before it, scaled to today's level.
- **How long it lasts:** one session, plus each following session in a row that keeps at least a quarter of the
  excess, up to four.
- **Volatility bursts:** the square root of the mean squared move on past event days over the mean squared move on
  the sessions before them.
- **Too little history:** a kind with fewer than `min_past` past events gets no sentence, so the forecast falls back
  to the history alone instead of a guess.

## Tested

`pytest -q` runs 7 tests against `chronos-forecasting` 3.0.0 on series with known event effects:

- events land on the right forecast step, and fading length is detected
- half sessions, volatility bursts and missing holidays are handled
- the same inputs give the same sentences; translations save, load and pass the package's window check
- too little history gives no sentence
- one calendar gives the same result as split upcoming and past events
- `walk_forward` runs end to end on a stand in model, and no data after a cutoff reaches its forecast
- sizes are unbiased: across 12 noisy series the earnings size centers on 152% against a true 150%; across 20, the
  volatility multiple centers on 2.57x against a true 2.6x

The tests check the translation and the scoring. Whether the calendar improves Chronos-3's forecasts on a given
dataset is what `walk_forward` is for.

## Tips

- Give the session the series reacts in: earnings after the close move the next session.
- Steer volume, volatility and spreads. They react to known events far more reliably than price direction.
- The module uses internals of `chronos-forecasting` 3.0.0; the version is pinned in `requirements.txt`.

## Files

| File | |
|---|---|
| `market_events.py` | the translator, `explain`, `walk_forward`, `to_business_days` |
| `test_market_events.py` | the tests |
| `demo.py` | one call on three test series, no model weights needed |
| `example.py` | the full workflow on your own data, with a GPU |
