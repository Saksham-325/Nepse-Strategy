"""Adjusted-price candles (bonus / right-share adjustment).

No data source we use provides adjusted prices directly: the open
dataset CSV has raw open/high/low/close, but its per_change column is
the exchange % change vs the ADJUSTED previous close (verified
2026-12-27 on HLBSL: 6.65% bonus gap -5.9% with per_change +0.34
recovers official adjusted close 872.01; 4.75% bonus recovers
801.91). So per_change is stored on DailyPrice and corporate actions
are detected exactly from it, including small 5-10% bonuses whose
gap alone is under the old 8% threshold. Candles without per_change
fall back to the conservative gap detection below.

Detection (conservative, to avoid hiding real crashes):
- overnight gap down: open <= 92% of previous close (bonus/right
  ex-date price drops; NEPSE daily circuit makes a normal >8% gap
  open rare), AND
- the event day itself trades normally around the new level
  (close within +/-6% of open, range not a panic bar), AND
- the next up-to-3 closes stay near the new level (within +18% of
  the event close) instead of rebounding to the old level.
A real crash that keeps falling or rebounds hard is NOT adjusted.

Factor = open / previous close (estimated; the true official factor
uses the exchange's adjusted previous close, which we do not store,
so adjusted history can be off by that day's small move).
All candles before the event are scaled by the factor; multiple
events compound. Latest prices are never changed, so entry/stop/
target and footprint prices stay at real traded levels.
"""

GAP_MAX_RATIO = 0.92
# With per_change stored, an adjustment >=2% is detected exactly,
# so small bonuses (5-10%) are caught too, not only >8% gaps.
PER_CHANGE_MAX_FACTOR = 0.98
# per_change compares to the previous TRADING day; if the previous
# stored candle is much older (missing data), the comparison is
# meaningless, so skip the exact method for long gaps.
MAX_PREV_GAP_DAYS = 14
EVENT_CLOSE_BAND = 0.06
REBOUND_MAX = 1.18
# Manual override: {(symbol, "YYYY-MM-DD"): factor} to force an
# adjustment, or factor None to suppress a false detection.
MANUAL_ADJUSTMENTS = {}


def _prev_gap_ok(prev, cur):
    from datetime import date as _date

    def parse(candle):
        value = candle.get("date") or candle.get("time")
        if isinstance(value, _date):
            return value
        try:
            return _date.fromisoformat(str(value)[:10])
        except (ValueError, TypeError):
            return None

    prev_date, cur_date = parse(prev), parse(cur)
    if prev_date is None or cur_date is None:
        return True
    return 0 < (cur_date - prev_date).days <= MAX_PREV_GAP_DAYS


def detect_adjustments(candles, symbol=None):
    """Return [{index, date, factor, gap_pct}] oldest first."""
    events = []
    for i in range(1, len(candles)):
        prev, cur = candles[i - 1], candles[i]
        if not prev["close"] or not cur["open"]:
            continue
        ratio = cur["open"] / prev["close"]
        date_key = str(cur.get("date") or cur.get("time") or "")[:10]
        manual = MANUAL_ADJUSTMENTS.get((symbol, date_key), "unset")
        if manual is None:
            continue
        if manual != "unset":
            events.append({"index": i, "date": date_key,
                           "factor": float(manual),
                           "gap_pct": round((ratio - 1) * 100, 2),
                           "manual": True})
            continue
        # Exact method first: per_change is measured against the
        # exchange's adjusted previous close, so
        # close/(1+per_change/100) recovers that adjusted close.
        # Factor < 0.98 means a bonus/right adjustment happened,
        # however small the bonus. A real crash has per_change
        # matching the raw fall, giving factor ~= 1: not adjusted.
        per_change = cur.get("per_change")
        if per_change is not None and per_change > -100 \
                and ratio <= 0.99 and _prev_gap_ok(prev, cur):
            adjusted_prev = cur["close"] / (1 + per_change / 100)
            factor = adjusted_prev / prev["close"]
            if factor <= PER_CHANGE_MAX_FACTOR:
                events.append({"index": i, "date": date_key,
                               "factor": factor,
                               "gap_pct": round((factor - 1) * 100, 2),
                               "manual": False})
                continue
        if ratio > GAP_MAX_RATIO:
            continue
        if abs(cur["close"] / cur["open"] - 1) > EVENT_CLOSE_BAND:
            continue
        following = candles[i + 1:i + 4]
        if following and max(c["close"] for c in following) > \
                cur["close"] * REBOUND_MAX:
            continue
        events.append({"index": i, "date": date_key,
                       "factor": ratio,
                       "gap_pct": round((ratio - 1) * 100, 2),
                       "manual": False})
    return events


def adjusted_candles(candles, symbol=None):
    """Return (new_candles, events); input dicts are not mutated."""
    events = detect_adjustments(candles, symbol=symbol)
    if not events:
        return [dict(c) for c in candles], []
    out = []
    for i, candle in enumerate(candles):
        factor = 1.0
        for event in events:
            if i < event["index"]:
                factor *= event["factor"]
        new = dict(candle)
        if factor != 1.0:
            for key in ("open", "high", "low", "close"):
                new[key] = round(candle[key] * factor, 2)
        out.append(new)
    return out, events
