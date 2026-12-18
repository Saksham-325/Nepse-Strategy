import statistics


def _atr_values(candles, period=14):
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

    result = [None] * len(candles)
    if len(candles) <= period:
        return result

    current = sum(true_ranges[1 : period + 1]) / period
    result[period] = current

    for index in range(period + 1, len(candles)):
        current = (current * (period - 1) + true_ranges[index]) / period
        result[index] = current

    return result


def _bollinger_width(values):
    mean = statistics.mean(values)
    if not mean:
        return 999
    return 4 * statistics.pstdev(values) / mean * 100


def _return_percent(candles, days):
    if len(candles) <= days:
        return 0
    old_close = candles[-days - 1]["close"]
    if not old_close:
        return 0
    return (candles[-1]["close"] - old_close) / old_close * 100


def sleeping_stock(candles):
    if len(candles) < 180:
        return None

    latest = candles[-1]
    close = latest["close"]
    if close <= 0:
        return None

    windows = {}
    for days in (60, 120, 250, 500):
        if len(candles) >= days:
            segment = candles[-days:]
            high = max(candle["high"] for candle in segment)
            low = min(candle["low"] for candle in segment)
            windows[days] = {
                "high": high,
                "low": low,
                "range_percent": (high - low) / close * 100,
                "position_percent": (
                    (close - low) / (high - low) * 100
                    if high > low
                    else 50
                ),
            }

    base_days = None
    for days in (500, 250, 120):
        if days in windows and windows[days]["range_percent"] <= 35:
            base_days = days
            break

    if base_days is None:
        base_days = 120 if 120 in windows else 60

    base = windows[base_days]

    return_60 = _return_percent(candles, 60)
    return_120 = _return_percent(candles, 120)
    return_250 = _return_percent(candles, 250)
    return_500 = _return_percent(candles, 500)

    long_high = max(
        candle["high"] for candle in candles[-500:]
    )
    distance_from_long_high = (
        (long_high - close) / long_high * 100 if long_high else 100
    )

    closes = [candle["close"] for candle in candles]
    sma200 = statistics.mean(closes[-200:]) if len(closes) >= 200 else close
    distance_from_sma200 = (close - sma200) / sma200 * 100 if sma200 else 0

    atr_values = _atr_values(candles)
    recent_atr = statistics.mean(
        [value for value in atr_values[-20:] if value]
    )
    prior_atr_values = [value for value in atr_values[-80:-20] if value]
    prior_atr = (
        statistics.mean(prior_atr_values)
        if prior_atr_values
        else recent_atr
    )
    atr_ratio = recent_atr / prior_atr if prior_atr else 1

    current_width = _bollinger_width(closes[-20:])
    historical_widths = [
        _bollinger_width(closes[index - 20 : index])
        for index in range(120, len(closes) + 1, 5)
    ]
    width_percentile = (
        sum(1 for width in historical_widths if width <= current_width)
        / len(historical_widths)
        * 100
        if historical_widths
        else 50
    )

    recent_volume = statistics.mean(
        [candle["volume"] for candle in candles[-20:]]
    )
    prior_volume = statistics.mean(
        [candle["volume"] for candle in candles[-80:-20]]
    )
    volume_ratio = recent_volume / prior_volume if prior_volume else 1
    latest_volume_ratio = (
        latest["volume"] / recent_volume if recent_volume else 0
    )

    first_low = min(candle["low"] for candle in candles[-60:-30])
    second_low = min(candle["low"] for candle in candles[-30:])
    higher_lows = second_low > first_low

    prior_20_high = max(candle["high"] for candle in candles[-21:-1])
    prior_60_high = max(candle["high"] for candle in candles[-61:-1])
    breakout = close > prior_20_high
    strong_breakout = close > prior_60_high

    score = 0
    reasons = []

    if base_days >= 250:
        score += 20
        reasons.append(f"{base_days}-day long base")
    elif base_days >= 120:
        score += 15
        reasons.append(f"{base_days}-day base")

    if base["range_percent"] <= 25:
        score += 20
        reasons.append(f"Tight range {base['range_percent']:.1f}%")
    elif base["range_percent"] <= 35:
        score += 14
        reasons.append(f"Range {base['range_percent']:.1f}%")

    if atr_ratio <= 0.7:
        score += 15
        reasons.append(f"ATR contracted to {atr_ratio:.2f}x")
    elif atr_ratio <= 0.9:
        score += 10
        reasons.append(f"ATR contracting {atr_ratio:.2f}x")

    if width_percentile <= 20:
        score += 15
        reasons.append(f"Bollinger squeeze percentile {width_percentile:.0f}")
    elif width_percentile <= 40:
        score += 8
        reasons.append(f"Bollinger width percentile {width_percentile:.0f}")

    if volume_ratio <= 0.7:
        score += 10
        reasons.append(f"Volume dry-up {volume_ratio:.2f}x")
    elif volume_ratio <= 0.9:
        score += 6
        reasons.append(f"Volume cooling {volume_ratio:.2f}x")

    if higher_lows:
        score += 10
        reasons.append("Higher lows inside base")

    if 65 <= base["position_percent"] <= 95:
        score += 10
        reasons.append(
            f"Price near top of base ({base['position_percent']:.0f}%)"
        )
    elif 45 <= base["position_percent"] < 65:
        score += 5
        reasons.append(
            f"Price middle of base ({base['position_percent']:.0f}%)"
        )

    # Hard safety gates: extended uptrend is NOT sleeping.
    extended_uptrend = (
    return_500 > 35
    or return_250 > 25
    or return_120 > 25
    or distance_from_sma200 > 12
    or (
        return_500 > 15
        and distance_from_long_high <= 12
    )
    or (
        distance_from_long_high <= 5
        and return_250 > 10
    )
)
    
    true_sleeping_base = (
        base_days >= 120
        and base["range_percent"] <= 35
        and -35 <= return_250 <= 25
        and return_500 <= 25
        and distance_from_sma200 <= 12
        and not extended_uptrend
    )

    if extended_uptrend:
        stage = "Continuation / Extended"
        score = min(score, 40)
        reasons.append(
        f"Not sleeping: 500-day return {return_500:.1f}%, "
        f"{distance_from_long_high:.1f}% below long high, "
        f"{distance_from_sma200:.1f}% from SMA200"
)
    elif not true_sleeping_base:
        stage = "Not Sleeping"
        score = min(score, 45)
        reasons.append("Not a true long sleeping base")
    elif breakout and latest_volume_ratio >= 1.5:
        stage = "Breakout"
    elif (
        base["position_percent"] >= 75
        and latest_volume_ratio >= 1.3
        and score >= 45
    ):
        stage = "Waking Up"
    elif score >= 55:
        stage = "Sleeping"
    else:
        stage = "Not Sleeping"

    return {
        "score": min(100, score),
        "stage": stage,
        "base_days": base_days,
        "range_percent": base["range_percent"],
        "position_percent": base["position_percent"],
        "atr_ratio": atr_ratio,
        "bollinger_width_percentile": width_percentile,
        "volume_ratio": volume_ratio,
        "latest_volume_ratio": latest_volume_ratio,
        "higher_lows": higher_lows,
        "breakout": breakout,
        "strong_breakout": strong_breakout,
        "base_high": base["high"],
        "base_low": base["low"],
        "return_60": return_60,
        "return_120": return_120,
        "return_250": return_250,
        "return_500": return_500,
        "distance_from_long_high": distance_from_long_high,
        "distance_from_sma200": distance_from_sma200,
        "reasons": reasons,
    }