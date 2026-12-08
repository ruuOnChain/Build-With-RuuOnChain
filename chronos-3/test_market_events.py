"""Checks market_events against the real chronos-forecasting 3.0.0 package (no model weights needed)."""
import numpy as np
import pytest
import pandas as pd

from chronos.chronos3.text import ForecastTexts
from market_events import Event, MarketCalendarTranslator, explain, to_business_days


def synthetic(seed=0, n=760, earn_every=63, earn_mult=2.5, after_mult=1.6, reb_mult=1.8, half_mult=0.5):
    """Daily volume with known event effects, so the measured sizes can be checked."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2023-12-04", periods=n)
    vol = 1_000_000 * np.exp(rng.normal(0, 0.18, n))
    earn = list(range(40, n, earn_every))
    for t in earn:
        vol[t] *= earn_mult
        if t + 1 < n:
            vol[t + 1] *= after_mult
    reb = [i for i, d in enumerate(days) if d.month in (3, 6, 9, 12) and d.weekday() == 4 and 15 <= d.day <= 21]
    for t in reb:
        vol[t] *= reb_mult
    half = [i for i, d in enumerate(days) if (d.month, d.day) in ((12, 24), (7, 3))]
    for t in half:
        vol[t] *= half_mult
    df = pd.DataFrame({"item_id": "DEMO", "timestamp": days, "target": vol})
    return df, days, earn, reb, half


def test_volume(tmp_path):
    df, days, earn, reb, half = synthetic()
    H = 10
    cutoff = earn[-1] - 4  # forecast from 4 sessions before the next earnings day
    ctx = df.iloc[: cutoff + 1]
    window = days[cutoff + 1: cutoff + 1 + H]
    upcoming = {"DEMO": [Event("earnings", str(days[earn[-1]].date()))]}
    upcoming["DEMO"] += [Event("rebalance", str(d.date())) for d in window
                         if d.month in (3, 6, 9, 12) and d.weekday() == 4 and 15 <= d.day <= 21]
    past = {"DEMO": [Event("earnings", str(days[t].date())) for t in earn if t < cutoff - 1]
            + [Event("rebalance", str(days[t].date())) for t in reb if t <= cutoff]
            + [Event("half_day", str(days[t].date())) for t in half if t <= cutoff]}
    tr = MarketCalendarTranslator(upcoming=upcoming, past=past)
    texts = tr.translate_df(ctx, prediction_length=H, strict=True)
    assert isinstance(texts, ForecastTexts) and not texts.failures
    rows = explain(texts)
    print(rows.to_string(index=False, max_colwidth=200))
    s = texts.items["DEMO"].statements[0]
    assert s.type == "jump" and s.episodes[0][0] == 3, s  # earnings 4 sessions ahead = step 3
    assert "decaying exponentially over 2 steps" in s.sentence, s.sentence
    pct = float(s.sentence.split("around ")[1].split("%")[0])
    assert 110 <= pct <= 200, pct  # true excess 150%
    assert s.value_hints and s.value_hints[0] > 0
    # the translation holds for exactly this window, as predict_df checks
    texts.check_window(freq="B", prediction_length=H, item_ids=np.array(["DEMO"]),
                       cutoffs=np.array([days[cutoff]], dtype="datetime64[ns]"))
    # deterministic, and blind to anything after the cutoff
    again = MarketCalendarTranslator(upcoming=upcoming, past=past).translate_df(df.iloc[: cutoff + 1], prediction_length=H)
    assert [x.sentence for x in again.items["DEMO"].statements] == [x.sentence for x in texts.items["DEMO"].statements]
    texts.save(tmp_path / "texts.json")
    assert ForecastTexts.load(tmp_path / "texts.json").items["DEMO"].statements == texts.items["DEMO"].statements


def test_half_day_and_holes():
    df, days, earn, reb, half = synthetic(seed=1)
    df = df[~df.timestamp.isin(days[[100, 300, 500]])]  # holidays missing from the raw data
    df = to_business_days(df, "item_id", "timestamp", "target")
    t_half = [t for t in half if t > 600][0]
    cutoff = t_half - 2
    ctx = df.iloc[: cutoff + 1]
    up = {"DEMO": [Event("half_day", str(days[t_half].date()))]}
    past = {"DEMO": [Event("half_day", str(days[t].date())) for t in half if t < cutoff]}
    texts = MarketCalendarTranslator(upcoming=up, past=past).translate_df(ctx, prediction_length=5, strict=True)
    s = texts.items["DEMO"].statements[0]
    print(s.sentence)
    assert s.type == "jump" and "below the recent level" in s.sentence and s.episodes == ((1, 1),)


def test_macro_volatility():
    rng = np.random.default_rng(0)
    days = pd.bdate_range("2024-01-02", periods=700)
    r = rng.normal(0, 0.01, len(days))
    macro = list(range(30, 700, 30))
    for t in macro:
        r[t] *= 2.6
    df = pd.DataFrame({"item_id": "SPX", "timestamp": days, "target": r})
    cutoff = macro[-1] - 3
    up = {"SPX": [Event("macro", str(days[macro[-1]].date()))]}
    past = {"SPX": [Event("macro", str(days[t].date())) for t in macro if t < cutoff]}
    texts = MarketCalendarTranslator(upcoming=up, past=past).translate_df(df.iloc[: cutoff + 1], prediction_length=5, strict=True)
    s = texts.items["SPX"].statements[0]
    print(s.sentence)
    assert s.type == "volatility_burst" and s.episodes == ((2, 2),)
    mult = float(s.sentence.split("about ")[2].split("x")[0])
    assert 1.6 <= mult <= 3.8, mult  # true multiple 2.6; one draw per event


def test_too_little_history():
    df, days, earn, reb, half = synthetic()
    cutoff = earn[1] - 3
    up = {"DEMO": [Event("earnings", str(days[earn[1]].date()))]}
    past = {"DEMO": [Event("earnings", str(days[earn[0]].date()))]}  # one past event only
    texts = MarketCalendarTranslator(upcoming=up, past=past).translate_df(df.iloc[: cutoff + 1], prediction_length=5)
    assert texts.items["DEMO"].statements == ()  # no guess: the forecast uses the history alone


def test_sizes_are_unbiased():
    """Across many noisy series, measured sizes center on the true effects."""
    from market_events import _vol_multiple
    sizes = []
    for seed in range(12):
        df, days, earn, reb, half = synthetic(seed=seed)
        cutoff = earn[-1] - 4
        up = {"DEMO": [Event("earnings", str(days[earn[-1]].date()))]}
        past = {"DEMO": [Event("earnings", str(days[t].date())) for t in earn if t < cutoff - 1]}
        s = MarketCalendarTranslator(upcoming=up, past=past).translate_df(df.iloc[: cutoff + 1], prediction_length=10)
        sizes.append(float(s.items["DEMO"].statements[0].sentence.split("around ")[1].split("%")[0]))
    mults = []
    for seed in range(20):
        r = np.random.default_rng(seed).normal(0, 0.01, 700)
        m = list(range(30, 700, 30))
        r[m] *= 2.6
        mults.append(_vol_multiple(r, m[:-1], 60))
    print(f"earnings size median {np.median(sizes):.1f}% (true 150%), volatility multiple median {np.median(mults):.2f}x (true 2.6x)")
    assert 140 <= np.median(sizes) <= 160 and 2.4 <= np.median(mults) <= 2.8


def test_one_calendar_api():
    """One full calendar gives the same sentences as the split upcoming and past."""
    df, days, earn, reb, half = synthetic()
    cutoff = earn[-1] - 4
    calendar = {"DEMO": [Event("earnings", str(days[t].date())) for t in earn]}
    up = {"DEMO": [Event("earnings", str(days[earn[-1]].date()))]}
    past = {"DEMO": [Event("earnings", str(days[t].date())) for t in earn[:-1]]}
    a = MarketCalendarTranslator(calendar).translate_df(df.iloc[: cutoff + 1], prediction_length=10)
    b = MarketCalendarTranslator(upcoming=up, past=past).translate_df(df.iloc[: cutoff + 1], prediction_length=10)
    assert a.items["DEMO"].statements == b.items["DEMO"].statements != ()


class MockPipe:
    """Stands in for Chronos3Pipeline: a flat forecast at the recent median, plus each statement's level where it
    is placed. It checks that no data after the cutoff reaches it."""

    model_context_length = 32768

    def __init__(self):
        self.max_seen = None

    def predict_df(self, df, prediction_length, quantile_levels, text=None, id_column="item_id",
                   timestamp_column="timestamp", target="target", **_):
        out = []
        for item_id, g in df.groupby(id_column):
            self.max_seen = max(self.max_seen or g[timestamp_column].max(), g[timestamp_column].max())
            level = np.nanmedian(g[target].to_numpy()[-20:])
            path = np.full(prediction_length, level)
            item = text.items.get(str(item_id)) if text else None
            for s in (item.statements if item else ()):
                if s.value_hints:
                    first, last = s.episodes[0]
                    path[first] = s.value_hints[0]
            stamps = pd.bdate_range(g[timestamp_column].max() + pd.offsets.BDay(), periods=prediction_length)
            frame = pd.DataFrame({id_column: item_id, timestamp_column: stamps, "predictions": path})
            for q in quantile_levels:
                frame[str(q)] = path * np.exp(0.18 * (q - 0.5) * 2.5)
            out.append(frame)
        return pd.concat(out, ignore_index=True)


def test_walk_forward():
    from market_events import walk_forward
    df, days, earn, reb, half = synthetic(seed=2)
    calendar = {"DEMO": [Event("earnings", str(days[t].date())) for t in earn]}
    cutoffs = [days[t - 4] for t in earn[4:]] + [days[t + 20] for t in earn[4:-1]]
    pipe = MockPipe()
    res = walk_forward(pipe, df, calendar, cutoffs, prediction_length=10)
    assert pipe.max_seen <= max(cutoffs)
    near = res[res.steered]
    calm = res[~res.steered]
    print(f"walk forward: {len(near)} windows with earnings, calendar loss {near.wql_calendar.mean():.3f} vs base "
          f"{near.wql_base.mean():.3f}; {len(calm)} calm windows unchanged")
    assert len(near) == len(earn[4:]) and (near.wql_calendar < near.wql_base).all()
    assert np.allclose(calm.wql_calendar, calm.wql_base)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
