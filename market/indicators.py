def ema(values, period):
    """Exponential Moving Average. Returns list same length as values."""
    result = [None] * len(values)
    if len(values) < period:
        return result

    multiplier = 2 / (period + 1)
    current = sum(values[:period]) / period
    result[period - 1] = current

    for index in range(period, len(values)):
        current = values[index] * multiplier + current * (1 - multiplier)
        result[index] = current

    return result


def atr(candles, period=10):
    """Average True Range using Wilder smoothing, like TradingView."""
    result = [None] * len(candles)
    if len(candles) <= period:
        return result

    true_ranges = []
    for index, candle in enumerate(candles):
        if index == 0:
            true_range = candle["high"] - candle["low"]
        else:
            previous_close = candles[index - 1]["close"]
            true_range = max(
                candle["high"] - candle["low"],
                abs(candle["high"] - previous_close),
                abs(candle["low"] - previous_close),
            )
        true_ranges.append(true_range)

    current = sum(true_ranges[1 : period + 1]) / period
    result[period] = current

    for index in range(period + 1, len(candles)):
        current = (current * (period - 1) + true_ranges[index]) / period
        result[index] = current

    return result


def supertrend(candles, period=10, factor=2.0):
    """
    SuperTrend indicator.
    Returns list of None or {"value": line_price, "trend": 1 or -1}.
    trend 1 = green/uptrend, trend -1 = red/downtrend.
    """
    atr_values = atr(candles, period)
    result = [None] * len(candles)

    final_upper = None
    final_lower = None
    trend = None

    for index, candle in enumerate(candles):
        if atr_values[index] is None:
            continue

        middle = (candle["high"] + candle["low"]) / 2
        basic_upper = middle + factor * atr_values[index]
        basic_lower = middle - factor * atr_values[index]

        if final_upper is None:
            final_upper = basic_upper
            final_lower = basic_lower
            trend = 1 if candle["close"] >= middle else -1
        else:
            previous_close = candles[index - 1]["close"]

            if basic_upper < final_upper or previous_close > final_upper:
                final_upper = basic_upper

            if basic_lower > final_lower or previous_close < final_lower:
                final_lower = basic_lower

            if trend == 1 and candle["close"] < final_lower:
                trend = -1
            elif trend == -1 and candle["close"] > final_upper:
                trend = 1

        result[index] = {
            "value": final_lower if trend == 1 else final_upper,
            "trend": trend,
        }

    return result


def rsi(values, period=14):
    """Relative Strength Index using Wilder smoothing."""
    result = [None] * len(values)
    if len(values) <= period:
        return result

    gains = []
    losses = []
    for index in range(1, period + 1):
        change = values[index] - values[index - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    average_gain = sum(gains) / period
    average_loss = sum(losses) / period

    if average_loss == 0:
        # No losses: 100 if price rose, 50 (neutral) if perfectly flat.
        result[period] = 100.0 if average_gain > 0 else 50.0
    else:
        relative_strength = average_gain / average_loss
        result[period] = 100 - (100 / (1 + relative_strength))

    for index in range(period + 1, len(values)):
        change = values[index] - values[index - 1]
        gain = max(change, 0)
        loss = max(-change, 0)

        average_gain = (average_gain * (period - 1) + gain) / period
        average_loss = (average_loss * (period - 1) + loss) / period

        if average_loss == 0:
            result[index] = 100.0 if average_gain > 0 else 50.0
        else:
            relative_strength = average_gain / average_loss
            result[index] = 100 - (100 / (1 + relative_strength))

    return result



def higher_timeframe_trends(candles, timeframe):
    """Map each daily candle to weekly/monthly SuperTrend trend."""
    from collections import OrderedDict

    groups = OrderedDict()

    for index, candle in enumerate(candles):
        date = candle["date"]
        if timeframe == "weekly":
            key = date.fromordinal(date.toordinal() - date.weekday())
        else:
            key = date.replace(day=1)

        if key not in groups:
            groups[key] = {
                "open": candle["open"],
                "high": candle["high"],
                "low": candle["low"],
                "close": candle["close"],
                "volume": candle["volume"],
                "daily_indexes": [index],
            }
        else:
            group = groups[key]
            group["high"] = max(group["high"], candle["high"])
            group["low"] = min(group["low"], candle["low"])
            group["close"] = candle["close"]
            group["volume"] += candle["volume"]
            group["daily_indexes"].append(index)

    grouped_candles = list(groups.values())
    trend_values = supertrend(grouped_candles, period=10, factor=2.0)

    result = [None] * len(candles)
    for group, trend_item in zip(grouped_candles, trend_values):
        trend = trend_item["trend"] if trend_item else None
        for daily_index in group["daily_indexes"]:
            result[daily_index] = trend

    return result