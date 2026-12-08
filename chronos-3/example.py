"""
Forecast daily volume into an earnings day with Chronos-3, steered by the market calendar instead of an LLM.

pip install -r requirements.txt
chronos-3-base runs on a GPU. Needs a daily volume file with columns
item_id, timestamp, target.
"""
import pandas as pd
from chronos import Chronos3Pipeline

from market_events import Event, MarketCalendarTranslator, explain, to_business_days, walk_forward

H = 10  # sessions to forecast

df = pd.read_csv("volume.csv", parse_dates=["timestamp"])          # item_id, timestamp, target
df = to_business_days(df, "item_id", "timestamp", "target")       # holidays become missing values

calendar = {"XYZ": [Event("earnings", d) for d in                  # past and upcoming (illustrative dates)
                    ["2026-01-30", "2026-05-01", "2026-07-31", "2026-10-30", "2027-01-29"]]}

pipe = Chronos3Pipeline.from_pretrained("amazon/chronos-3-base", device_map="cuda")
translator = MarketCalendarTranslator(calendar, context_length=pipe.model_context_length)
texts = translator.translate_df(df, prediction_length=H)

print(explain(texts).to_string(index=False))                       # exactly what the model will read

base = pipe.predict_df(df, prediction_length=H)                    # history only
steered = pipe.predict_df(df, text=texts, prediction_length=H)     # history plus the calendar

# does the calendar help on this data? score both forecasts from many cutoffs
cutoffs = pd.bdate_range("2026-06-01", "2026-11-30", freq="10B")
res = walk_forward(pipe, df, calendar, cutoffs, prediction_length=H)
print(res.groupby("steered")[["wql_base", "wql_calendar"]].mean())
