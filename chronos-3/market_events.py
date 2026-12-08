"""
market_events: steer Chronos-3 with the market calendar. No LLM, no cloud account.

Chronos-3 can bend a forecast around an event described in text. Its own translator sends that text to an LLM,
which writes the sentences the model was trained to read. This module writes those sentences directly from a
calendar of known market events, and sizes each one from the series' own history before the cutoff:

    earnings day volume       -> a one-off shock, sized by past earnings days, fading over the days after
    index rebalance days      -> a one-off shock, sized by past rebalance days
    half sessions             -> a one-off drop, sized by past half sessions
    rate decisions, CPI days  -> a short burst of volatility in a return series, sized by past event days

The output is a regular ``ForecastTexts`` that ``Chronos3Pipeline.predict_df(..., text=...)`` takes. Every number
comes from data before the cutoff, so a walk forward backtest never sees the future, and the same inputs always give
the same sentences.

Tested with chronos-forecasting 3.0.0. Apache 2.0.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from chronos.chronos3.text import ForecastTexts, ItemTranslation, TranslationError, Translator
from chronos.chronos3.text import _prompt

SPIKE_KINDS = {"earnings", "rebalance", "spike"}
DROP_KINDS = {"half_day", "drop"}
VOL_KINDS = {"macro", "volatility"}


@dataclass(frozen=True)
class Event:
    """A dated market event. ``date`` is the session the series feels it in: for earnings after the close, the
    next session."""

    kind: str
    date: str


def _business_days(df: pd.DataFrame, id_column: str, timestamp_column: str, target: str | list[str]) -> pd.DataFrame:
    """Each item on a business day grid, holidays as missing values: Chronos-3 needs a regular frequency."""
    targets = [target] if isinstance(target, str) else list(target)
    out = []
    for item_id, g in df.groupby(id_column, sort=False):
        g = g.set_index(pd.DatetimeIndex(g[timestamp_column]))[targets].sort_index()
        grid = pd.bdate_range(g.index.min(), g.index.max())
        g = g.reindex(grid).rename_axis(timestamp_column).reset_index()
        g.insert(0, id_column, item_id)
        out.append(g)
    return pd.concat(out, ignore_index=True)


to_business_days = _business_days


class MarketCalendarTranslator(Translator):
    """
    A drop in replacement for ``BedrockTranslator`` that needs no LLM.

    Parameters
    ----------
    events
        item_id -> the full calendar of known events. Those inside the forecast window steer it; those before the
        cutoff size them. The same calendar works at every cutoff of a backtest.
    upcoming, past
        The two halves given separately, instead of ``events``: events in the window, and events before the cutoff.
        Those before the cutoff size the upcoming ones. Kinds with fewer than ``min_past``
        events in the context get no statement, so the forecast falls back to the history alone.
    baseline
        Sessions before each event whose median is its normal level.
    min_past
        Past events of a kind needed to size it.
    """

    def __init__(
        self,
        events: Mapping[str, Sequence[Event]] | None = None,
        *,
        upcoming: Mapping[str, Sequence[Event]] | None = None,
        past: Mapping[str, Sequence[Event]] | None = None,
        baseline: int = 20,
        min_past: int = 2,
        context_length: int = 32768,
        **kwargs,
    ):
        super().__init__(context_length=context_length, max_workers=kwargs.pop("max_workers", 8), **kwargs)
        if events is not None:  # one calendar: events inside the window steer, events before the cutoff size them
            upcoming = past = events
        if upcoming is None or past is None:
            raise ValueError("give events, or both upcoming and past")
        self.upcoming = {str(k): list(v) for k, v in upcoming.items()}
        self.past = {str(k): list(v) for k, v in past.items()}
        self.baseline = baseline
        self.min_past = min_past

    def translate_df(self, df: pd.DataFrame, text=None, prediction_length: int = 1, *args, **kwargs) -> ForecastTexts:
        """Same signature as every ``Translator``; ``text`` is optional, items with upcoming events get statements."""
        if text is None:
            text = {item_id: "market calendar" for item_id in self.upcoming}
        return super().translate_df(df, text, prediction_length, *args, **kwargs)

    # the LLM call is replaced by a deterministic compiler
    def _complete(self, system, user, tool):  # pragma: no cover
        raise NotImplementedError("MarketCalendarTranslator does not call an LLM")

    def _translate_item(self, request: _prompt._TranslationRequest, system) -> ItemTranslation:
        reply = self.compile(request)
        statements = self._read_reply(reply, request)
        cutoff = pd.Timestamp(request.timestamps[request.context_length - 1])
        return ItemTranslation(cutoff=cutoff, statements=statements)

    # ---------- compiling events into the sentences Chronos-3 reads ----------

    def compile(self, request: _prompt._TranslationRequest) -> dict:
        """The reply an LLM translator would give for this item, as plain data."""
        target = request.target[0]
        x = np.asarray(request.context[target], dtype=float)
        stamps = pd.DatetimeIndex(request.timestamps)
        n_ctx = request.context_length
        index = {ts.normalize(): i for i, ts in enumerate(stamps)}
        statements = []
        for event in self.upcoming.get(request.item_id, []):
            pos = index.get(pd.Timestamp(event.date).normalize())
            if pos is None or pos < n_ctx:
                continue  # not a session inside the forecast window
            step = pos - n_ctx
            past = [index[d] for e in self.past.get(request.item_id, []) if e.kind == event.kind
                    and (d := pd.Timestamp(e.date).normalize()) in index and index[d] < n_ctx]
            stmt = self._statement(event.kind, step, past, x, stamps, n_ctx, request.prediction_length)
            if stmt is not None:
                statements.append(stmt)
        statements.sort(key=lambda s: s["anchor"]["episodes"][0]["start_step"])
        return {"per_variate": [{"variate": target, "statements": _no_overlap(statements)}]}

    def _statement(self, kind, step, past, x, stamps, n_ctx, horizon) -> dict | None:
        frame = _prompt.context_frame(x)
        if frame is None or len(past) < self.min_past:
            return None
        if kind in SPIKE_KINDS or kind in DROP_KINDS:
            ratios, after = _event_ratios(x, past, self.baseline)
            if len(ratios) < self.min_past:
                return None
            ratio = float(np.median(ratios))
            level_now = float(np.nanmedian(x[-self.baseline:]))
            peak = ratio * level_now  # the event's level, in today's units
            change = (peak - frame["recent"]) / frame["recent"] * 100 if frame["recent"] else 0.0
            if kind in SPIKE_KINDS:
                if change < 5:
                    return None
                fade = _fade_steps(ratio, after)
                shape = "a one-step impulse" if fade == 1 else f"decaying exponentially over {fade} steps"
                sentence = (f"a one-off positive shock, at {_at(step)}, {shape}, "
                            f"with a peak height around {change:.0f}% of its recent level.")
                last = min(step + fade - 1, horizon - 1)
                return _stmt(sentence, "jump", "up", step, last, stamps, n_ctx, len(ratios))
            if change > -5:
                return None
            sentence = (f"a one-off negative shock, at {_at(step)}, a one-step impulse, "
                        f"with its extreme about {abs(change):.0f}% below the recent level.")
            return _stmt(sentence, "jump", "down", step, step, stamps, n_ctx, len(ratios))
        if kind in VOL_KINDS:
            mult = _vol_multiple(x, past, max(self.baseline * 3, 40))
            if mult is None or mult < 1.2:
                return None
            sentence = (f"a temporary more volatile burst of volatility, lasting about 1 step, "
                        f"with volatility about {mult:.1f}x the baseline, setting in at {_at(step)}.")
            return _stmt(sentence, "volatility_burst", "up", step, step, stamps, n_ctx, len(past))
        raise ValueError(f"unknown event kind {kind!r}")


def walk_forward(
    pipe,
    df: pd.DataFrame,
    events: Mapping[str, Sequence[Event]],
    cutoffs: Sequence[str | pd.Timestamp],
    prediction_length: int,
    *,
    quantile_levels: Sequence[float] = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9),
    id_column: str = "item_id",
    timestamp_column: str = "timestamp",
    target: str = "target",
    **translator_kwargs,
) -> pd.DataFrame:
    """
    Forecast from each cutoff with the history alone and with the calendar, and score both against what happened.

    Returns one row per cutoff and item: ``steered`` (whether the calendar gave it any statement), and the weighted
    quantile loss of each forecast, ``wql_base`` and ``wql_calendar`` (lower is better). Only data up to each cutoff
    goes into its forecasts and its translation.
    """
    q = [float(x) for x in quantile_levels]
    df = df.sort_values([id_column, timestamp_column])
    ts = pd.to_datetime(df[timestamp_column])
    kw = dict(id_column=id_column, timestamp_column=timestamp_column, target=target)
    translator = MarketCalendarTranslator(
        events, context_length=getattr(pipe, "model_context_length", 32768), **translator_kwargs
    )
    rows = []
    for cutoff in pd.to_datetime(list(cutoffs)):
        context = df[ts <= cutoff]
        actual = df[ts > cutoff].groupby(id_column, sort=False).head(prediction_length)
        texts = translator.translate_df(context, prediction_length=prediction_length, **kw)
        base = pipe.predict_df(context, prediction_length=prediction_length, quantile_levels=q, **kw)
        steered = pipe.predict_df(context, text=texts, prediction_length=prediction_length, quantile_levels=q, **kw)
        for item_id, truth in actual.groupby(id_column, sort=False):
            y = truth[target].to_numpy(dtype=float)
            if len(y) < prediction_length or not np.isfinite(y).all():
                continue
            item = texts.items.get(str(item_id))
            rows.append({
                "cutoff": cutoff,
                id_column: item_id,
                "steered": bool(item and item.statements),
                "wql_base": _wql(base[base[id_column] == item_id], y, q),
                "wql_calendar": _wql(steered[steered[id_column] == item_id], y, q),
            })
    return pd.DataFrame(rows)


def _wql(forecast: pd.DataFrame, y: np.ndarray, levels: list[float]) -> float:
    """Weighted quantile loss: mean over levels of 2 x total pinball loss / total |y|."""
    losses = []
    for level in levels:
        f = forecast[str(level)].to_numpy(dtype=float)[: len(y)]
        diff = y - f
        losses.append(2 * np.sum(np.maximum(level * diff, (level - 1) * diff)))
    return float(np.mean(losses) / max(np.sum(np.abs(y)), 1e-12))


def explain(texts: ForecastTexts) -> pd.DataFrame:
    """Every statement the model will read, one row each: what steered each forecast."""
    rows = [{"item_id": item_id, "cutoff": item.cutoff, "type": s.type, "steps": s.episodes, "sentence": s.sentence}
            for item_id, item in texts.items.items() for s in item.statements]
    return pd.DataFrame(rows, columns=["item_id", "cutoff", "type", "steps", "sentence"])


# ---------- helpers ----------

def _at(step: int) -> str:
    return f"{step} step{'s' if step != 1 else ''} into the forecast window"


def _stmt(sentence, kind, direction, first, last, stamps, n_ctx, n_obs) -> dict:
    day = lambda s: stamps[n_ctx + s].strftime("%Y-%m-%d")
    return {
        "sentence": sentence,
        "type": kind,
        "direction": direction,
        "source": "text",
        "confidence": "high" if n_obs >= 4 else "medium",
        "anchor": {
            "kind": "point" if first == last else "span",
            "episodes": [{"start_step": first, "end_step": last, "start_date": day(first), "end_date": day(last)}],
        },
    }


def _event_ratios(x: np.ndarray, past: list[int], baseline: int) -> tuple[list[float], list[list[float]]]:
    """Each past event's value over the median of the sessions before it, and the same ratio for the 4 after."""
    ratios, after = [], []
    for t in past:
        base = np.nanmedian(x[max(0, t - baseline):t]) if t > 0 else np.nan
        if not np.isfinite(base) or base <= 0 or not np.isfinite(x[t]):
            continue
        ratios.append(x[t] / base)
        after.append([x[t + k] / base if t + k < len(x) and np.isfinite(x[t + k]) else np.nan for k in range(1, 5)])
    return ratios, after


def _fade_steps(ratio: float, after: list[list[float]]) -> int:
    """Sessions the event lasts: 1 plus the following sessions that keep at least a quarter of its excess."""
    if ratio <= 1 or not after:
        return 1
    excess = np.nanmedian(np.asarray(after, dtype=float), axis=0) - 1
    steps = 1
    for e in excess:
        if not np.isfinite(e) or e < 0.25 * (ratio - 1):
            break
        steps += 1
    return min(max(steps, 1), 4)


def _vol_multiple(r: np.ndarray, past: list[int], window: int) -> float | None:
    """Root mean square move on past event days over the root mean square move of the sessions before each, the
    efficient way to compare two scales when each event gives a single draw."""
    events = set(past)
    num, den = [], []
    for t in past:
        prior = [r[k] for k in range(max(0, t - window), t) if k not in events and np.isfinite(r[k])]
        if len(prior) >= 10 and np.isfinite(r[t]):
            num.append(r[t] ** 2)
            den.extend(np.square(prior))
    if len(num) < 2 or not den or np.mean(den) <= 0:
        return None
    return float(np.sqrt(np.mean(num) / np.mean(den)))


def _no_overlap(statements: list[dict]) -> list[dict]:
    """Episodes of one variate may not overlap: keep the earlier statement where two would."""
    out, end = [], -1
    for s in statements:
        ep = s["anchor"]["episodes"][0]
        if ep["start_step"] > end:
            out.append(s)
            end = ep["end_step"]
    return out
