"""Testable price/volume strategy calculations.

These are descriptive after-close signals, not profit predictions.  Every
rule is deliberately parameterised so it can be backtested before it is
trusted with real money.
"""

import statistics

FIB_RATIOS = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0)


def _mean(values):
    return sum(values) / len(values) if values else 0.0


def fibonacci_retracement(candles, lookback=120):
    """Retracement levels for the dominant swing in ``lookback`` candles.

    If the swing low occurs before the swing high the impulse is up and
    retracement levels fall from high to low.  If the high occurs first
    the impulse is down and levels rise from low to high.
    """
    if len(candles) < 20:
        return None
    window = candles[-lookback:]
    low_index = min(range(len(window)), key=lambda i: window[i]["low"])
    high_index = max(range(len(window)), key=lambda i: window[i]["high"])
    swing_low = float(window[low_index]["low"])
    swing_high = float(window[high_index]["high"])
    if swing_high <= swing_low:
        return None
    direction = "up" if low_index < high_index else "down"
    span = swing_high - swing_low
    levels = []
    for ratio in FIB_RATIOS:
        if direction == "up":
            price = swing_high - span * ratio
        else:
            price = swing_low + span * ratio
        levels.append({"ratio": ratio, "percent": ratio * 100, "price": price})
    close = float(candles[-1]["close"])
    nearest = min(levels, key=lambda item: abs(item["price"] - close))
    golden_low = min(
        item["price"] for item in levels if item["ratio"] in (0.5, 0.618)
    )
    golden_high = max(
        item["price"] for item in levels if item["ratio"] in (0.5, 0.618)
    )
    return {
        "direction": direction,
        "swing_low": swing_low,
        "swing_high": swing_high,
        "swing_low_date": window[low_index].get("date") or window[low_index].get("time"),
        "swing_high_date": window[high_index].get("date") or window[high_index].get("time"),
        "levels": levels,
        "nearest_level": nearest,
        "nearest_distance_percent": abs(close - nearest["price"]) / close * 100 if close else 0,
        "golden_pocket_low": golden_low,
        "golden_pocket_high": golden_high,
        "in_golden_pocket": golden_low <= close <= golden_high,
        "invalidation": swing_low if direction == "up" else swing_high,
    }


def volume_signals(candles):
    """Classify latest volume without claiming who traded."""
    if len(candles) < 25:
        return None
    latest = candles[-1]
    prior20 = candles[-21:-1]
    volumes = [float(c["volume"]) for c in prior20]
    average20 = _mean(volumes)
    median20 = statistics.median(volumes) if volumes else 0
    ratio = float(latest["volume"]) / average20 if average20 else 0
    recent5 = _mean([float(c["volume"]) for c in candles[-6:-1]])
    prior_volume = _mean([float(c["volume"]) for c in candles[-26:-6]])
    dry_up_ratio = recent5 / prior_volume if prior_volume else 0
    candle_range = max(float(latest["high"]) - float(latest["low"]), 0.0001)
    close_location = (float(latest["close"]) - float(latest["low"])) / candle_range
    prior_ranges = [
        float(c["high"]) - float(c["low"]) for c in prior20
    ]
    range_ratio = candle_range / _mean(prior_ranges) if _mean(prior_ranges) else 0
    up_volume = sum(float(c["volume"]) for c in candles[-10:] if c["close"] >= c["open"])
    down_volume = sum(float(c["volume"]) for c in candles[-10:] if c["close"] < c["open"])
    up_down_ratio = up_volume / down_volume if down_volume else (999.0 if up_volume else 0)

    obv = 0.0
    obv_series = []
    for index, candle in enumerate(candles):
        if index:
            if candle["close"] > candles[index - 1]["close"]:
                obv += float(candle["volume"])
            elif candle["close"] < candles[index - 1]["close"]:
                obv -= float(candle["volume"])
        obv_series.append(obv)
    obv_20_high = obv_series[-1] >= max(obv_series[-20:])
    price_20_high = float(latest["close"]) >= max(float(c["close"]) for c in candles[-20:])
    obv_accumulation_watch = bool(obv_20_high and not price_20_high)
    labels = []
    if obv_accumulation_watch:
        labels.append("OBV 20-day high while price is not — accumulation watch")
    if ratio >= 3 and range_ratio >= 1.5:
        labels.append("Volume climax — exhaustion or distribution risk, verify next close")
    elif ratio >= 1.5 and close_location >= 0.65:
        labels.append("Bullish volume expansion")
    elif ratio >= 1.5 and close_location <= 0.35:
        labels.append("Bearish volume expansion / distribution warning")
    if dry_up_ratio <= 0.7:
        labels.append("Volume dry-up before latest candle")
    if up_down_ratio >= 1.5:
        labels.append("10-day up-volume dominates down-volume")
    elif up_down_ratio <= 0.67:
        labels.append("10-day down-volume dominates up-volume")
    return {
        "volume_ratio": ratio,
        "average_volume_20": average20,
        "median_volume_20": median20,
        "dry_up_ratio": dry_up_ratio,
        "is_dry_up": dry_up_ratio <= 0.7,
        "is_climax": ratio >= 3 and range_ratio >= 1.5,
        "close_location": close_location,
        "range_ratio": range_ratio,
        "up_down_volume_ratio_10d": up_down_ratio,
        "obv": obv_series[-1],
        "obv_20_day_high": obv_20_high,
        "obv_accumulation_watch": obv_accumulation_watch,
        "labels": labels,
    }


def consolidation_signals(candles):
    """Long-base, support-buy and confirmed-breakout classification."""
    if len(candles) < 65:
        return None
    latest = candles[-1]
    close = float(latest["close"])
    prior20 = candles[-21:-1]
    prior60 = candles[-61:-1]
    support20 = min(float(c["low"]) for c in prior20)
    resistance20 = max(float(c["high"]) for c in prior20)
    support60 = min(float(c["low"]) for c in prior60)
    resistance60 = max(float(c["high"]) for c in prior60)
    width20 = (resistance20 - support20) / close * 100 if close else 0
    width60 = (resistance60 - support60) / close * 100 if close else 0
    # Count distinct approaches to within 2% of each boundary.
    def touches(rows, level, side):
        count = 0
        was_near = False
        for candle in rows:
            near = (
                float(candle["low"]) <= level * 1.02
                if side == "support"
                else float(candle["high"]) >= level * 0.98
            )
            if near and not was_near:
                count += 1
            was_near = near
        return count

    support_touches = touches(prior60, support60, "support")
    resistance_touches = touches(prior60, resistance60, "resistance")
    volume = volume_signals(candles)
    volume_ratio = volume["volume_ratio"] if volume else 0
    bullish_reversal = (
        latest["close"] > latest["open"]
        and float(latest["low"]) <= support20 * 1.03
        and close >= support20
    )
    support_buy_watch = bool(
        close <= support20 * 1.05
        and close >= support20 * 0.98
        and bullish_reversal
        and volume_ratio >= 0.8
    )
    breakout_20 = close > resistance20
    breakout_60 = close > resistance60
    confirmed_breakout = bool(
        (breakout_20 or breakout_60) and volume_ratio >= 1.5
    )
    # Neeraj Joshi video-evidenced increment, adapted to daily NEPSE:
    # >=3 resistance touches, candle close breakout, volume above its MA.
    three_touch_breakout = bool(
        resistance_touches >= 3 and (breakout_20 or breakout_60)
        and volume_ratio > 1
    )
    closes = [float(c["close"]) for c in candles]
    ema200 = None
    if len(closes) >= 200:
        multiplier = 2 / 201
        ema200 = sum(closes[:200]) / 200
        for value in closes[200:]:
            ema200 = value * multiplier + ema200 * (1 - multiplier)
    donchian_ema200_breakout = bool(
        breakout_20 and ema200 is not None and close > ema200
    )
    retest_watch = bool(
        resistance20 * 0.98 <= close <= resistance20 * 1.03
        and not breakout_20
        and volume_ratio < 1.5
    )
    is_consolidation = width60 <= 35 and support_touches >= 2 and resistance_touches >= 2
    labels = []
    if is_consolidation:
        labels.append(
            f"60-day consolidation {support60:.1f}–{resistance60:.1f} ({width60:.1f}% wide)"
        )
    if support_buy_watch:
        labels.append("Support-buy watch: reversal near tested support")
    if confirmed_breakout:
        labels.append("Volume-confirmed consolidation breakout")
    elif breakout_20 or breakout_60:
        labels.append("Breakout without 1.5x volume confirmation")
    if three_touch_breakout:
        labels.append("3-touch resistance breakout with volume above average")
    if donchian_ema200_breakout:
        labels.append("20-day Donchian breakout above EMA200")
    if retest_watch:
        labels.append("Resistance/retest watch — do not chase")
    return {
        "support_20": support20,
        "resistance_20": resistance20,
        "support_60": support60,
        "resistance_60": resistance60,
        "width_20_percent": width20,
        "width_60_percent": width60,
        "support_touches_60": support_touches,
        "resistance_touches_60": resistance_touches,
        "is_consolidation": is_consolidation,
        "support_buy_watch": support_buy_watch,
        "breakout_20": breakout_20,
        "breakout_60": breakout_60,
        "confirmed_breakout": confirmed_breakout,
        "retest_watch": retest_watch,
        "three_touch_breakout": three_touch_breakout,
        "donchian_ema200_breakout": donchian_ema200_breakout,
        "ema200": ema200,
        "labels": labels,
    }


def strategy_analysis(candles):
    return {
        "fibonacci": fibonacci_retracement(candles),
        "volume": volume_signals(candles),
        "consolidation": consolidation_signals(candles),
    }
