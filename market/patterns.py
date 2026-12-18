def _body(candle):
    return abs(candle["close"] - candle["open"])


def _range(candle):
    return max(candle["high"] - candle["low"], 0.0001)


def _upper_shadow(candle):
    return candle["high"] - max(candle["open"], candle["close"])


def _lower_shadow(candle):
    return min(candle["open"], candle["close"]) - candle["low"]


def detect_candlesticks(candles):
    """Detect important candlestick patterns on latest candles."""
    patterns = []
    if len(candles) < 3:
        return patterns

    first, previous, latest = candles[-3], candles[-2], candles[-1]

    if (
        previous["close"] < previous["open"]
        and latest["close"] > latest["open"]
        and latest["open"] <= previous["close"]
        and latest["close"] >= previous["open"]
    ):
        patterns.append(
            {"name": "Bullish Engulfing", "bias": "bullish", "strength": 3}
        )

    if (
        previous["close"] > previous["open"]
        and latest["close"] < latest["open"]
        and latest["open"] >= previous["close"]
        and latest["close"] <= previous["open"]
    ):
        patterns.append(
            {"name": "Bearish Engulfing", "bias": "bearish", "strength": 3}
        )

    if _body(latest) <= _range(latest) * 0.1:
        patterns.append(
            {"name": "Doji", "bias": "neutral", "strength": 1}
        )

    if (
        _body(latest) > 0
        and _lower_shadow(latest) >= _body(latest) * 2
        and _upper_shadow(latest) <= _body(latest) * 0.6
    ):
        patterns.append(
            {"name": "Hammer", "bias": "bullish", "strength": 2}
        )

    if (
        _body(latest) > 0
        and _upper_shadow(latest) >= _body(latest) * 2
        and _lower_shadow(latest) <= _body(latest) * 0.6
    ):
        patterns.append(
            {
                "name": "Shooting Star / Inverted Hammer",
                "bias": "bearish",
                "strength": 2,
            }
        )

    if latest["close"] > latest["open"] and _body(latest) >= _range(latest) * 0.85:
        patterns.append(
            {"name": "Bullish Marubozu", "bias": "bullish", "strength": 2}
        )

    if latest["close"] < latest["open"] and _body(latest) >= _range(latest) * 0.85:
        patterns.append(
            {"name": "Bearish Marubozu", "bias": "bearish", "strength": 2}
        )

    if (
        first["close"] < first["open"]
        and _body(previous) <= _body(first) * 0.5
        and latest["close"] > latest["open"]
        and latest["close"] > (first["open"] + first["close"]) / 2
    ):
        patterns.append(
            {"name": "Morning Star", "bias": "bullish", "strength": 3}
        )

    if (
        first["close"] > first["open"]
        and _body(previous) <= _body(first) * 0.5
        and latest["close"] < latest["open"]
        and latest["close"] < (first["open"] + first["close"]) / 2
    ):
        patterns.append(
            {"name": "Evening Star", "bias": "bearish", "strength": 3}
        )

    if (
        previous["close"] < previous["open"]
        and latest["close"] > latest["open"]
        and latest["open"] < previous["close"]
        and latest["close"] > (previous["open"] + previous["close"]) / 2
        and latest["close"] < previous["open"]
    ):
        patterns.append(
            {"name": "Piercing Line", "bias": "bullish", "strength": 2}
        )

    if (
        previous["close"] > previous["open"]
        and latest["close"] < latest["open"]
        and latest["open"] > previous["close"]
        and latest["close"] < (previous["open"] + previous["close"]) / 2
        and latest["close"] > previous["open"]
    ):
        patterns.append(
            {"name": "Dark Cloud Cover", "bias": "bearish", "strength": 2}
        )

    return patterns


def _swing_points(candles, window=3):
    highs = []
    lows = []

    for index in range(window, len(candles) - window):
        segment = candles[index - window : index + window + 1]

        if candles[index]["high"] >= max(item["high"] for item in segment):
            highs.append((index, candles[index]["high"]))

        if candles[index]["low"] <= min(item["low"] for item in segment):
            lows.append((index, candles[index]["low"]))

    return highs, lows


def price_action(candles):
    """Support, resistance, breakout and Dow structure."""
    latest = candles[-1]
    close = latest["close"]

    recent = candles[-120:]
    highs, lows = _swing_points(recent)

    support_candidates = [value for _, value in lows if value < close]
    resistance_candidates = [value for _, value in highs if value > close]

    prior_20 = candles[-21:-1]
    prior_60 = candles[-61:-1]

    support = (
        max(support_candidates)
        if support_candidates
        else min(item["low"] for item in prior_20)
    )
    resistance = (
        min(resistance_candidates)
        if resistance_candidates
        else max(item["high"] for item in prior_60)
    )

    breakout_20 = close > max(item["high"] for item in prior_20)
    breakout_60 = close > max(item["high"] for item in prior_60)

    structure = "sideways"
    if len(highs) >= 2 and len(lows) >= 2:
        if highs[-1][1] > highs[-2][1] and lows[-1][1] > lows[-2][1]:
            structure = "higher high + higher low (uptrend)"
        elif highs[-1][1] < highs[-2][1] and lows[-1][1] < lows[-2][1]:
            structure = "lower high + lower low (downtrend)"

    return {
        "support": support,
        "resistance": resistance,
        "support_distance_percent": (
            (close - support) / close * 100 if close else 0
        ),
        "resistance_distance_percent": (
            (resistance - close) / close * 100 if close else 0
        ),
        "breakout_20": breakout_20,
        "breakout_60": breakout_60,
        "structure": structure,
    }
