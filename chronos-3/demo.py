"""One call, three series: the exact output shown on the post. Runs without model weights."""
import numpy as np
import pandas as pd

from market_events import Event, MarketCalendarTranslator, explain
from test_market_events import synthetic

H = 10
frames, calendar = [], {}

# XYZ: daily volume, earnings 4 sessions after the cutoff
df, days, earn, reb, half = synthetic(seed=4)
cut = earn[-1] - 4
frames.append(df.iloc[: cut + 1].assign(item_id="XYZ"))
calendar["XYZ"] = [Event("earnings", str(days[t].date())) for t in earn]

# ABC: daily volume, a half session 2 sessions after the cutoff
df, days, earn, reb, half = synthetic(seed=5)
t_half = [t for t in half if t > 500][-1]
frames.append(df.iloc[: t_half - 1].assign(item_id="ABC"))
calendar["ABC"] = [Event("half_day", str(days[t].date())) for t in half]

# INDEX: daily returns, a rate decision 3 sessions after the cutoff
rng = np.random.default_rng(0)
days = pd.bdate_range("2024-01-02", periods=700)
r = rng.normal(0, 0.01, len(days))
macro = list(range(30, 700, 30))
r[macro] *= 2.6
frames.append(pd.DataFrame({"item_id": "INDEX", "timestamp": days, "target": r}).iloc[: macro[-1] - 2])
calendar["INDEX"] = [Event("macro", str(days[t].date())) for t in macro]

df = pd.concat(frames, ignore_index=True)
texts = MarketCalendarTranslator(calendar).translate_df(df, prediction_length=H)
pd.set_option("display.max_colwidth", 200, "display.width", 250)
print(explain(texts)[["item_id", "type", "steps", "sentence"]].to_string(index=False))
