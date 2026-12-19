def _candle_date(candle):
    return candle.get("date") or candle.get("time")


def analyse_ipo(candles, supertrend_values):
    """
    Alex IPO SuperTrend Cycle Strategy.

    New IPO first rises, then falls. Buy signal is SuperTrend
    turning green after the downfall. Cycles 1-5 are shown,
    with earlier cycles given higher priority. IPO age is
    up to about 1 year (250 trading days).
    """
    trading_age = len(candles)

    if trading_age < 25 or trading_age > 250:
        return None

    latest = candles[-1]
    close = latest["close"]
    if close <= 0:
        return None

    # First listing rise: highest price in first 30 trading days.
    initial_window = candles[: min(30, trading_age)]
    initial_peak = max(candle["high"] for candle in initial_window)
    peak_index = next(
        index
        for index, candle in enumerate(initial_window)
        if candle["high"] == initial_peak
    )

    after_peak = candles[peak_index:]
    lowest_after_peak = min(candle["low"] for candle in after_peak)
    drawdown_percent = (
        (initial_peak - lowest_after_peak) / initial_peak * 100
        if initial_peak
        else 0
    )

    # Count red-to-green SuperTrend flips after the first peak.
    green_flips = []
    for index in range(max(1, peak_index), trading_age):
        previous = supertrend_values[index - 1]
        current = supertrend_values[index]
        if (
            previous
            and current
            and previous["trend"] == -1
            and current["trend"] == 1
        ):
            green_flips.append(index)

    latest_trend = (
        supertrend_values[-1]["trend"]
        if supertrend_values and supertrend_values[-1]
        else 0
    )

    # Age of current green run. 0 means flipped green today.
    flip_age = None
    if latest_trend == 1:
        flip_age = 0
        for index in range(trading_age - 2, -1, -1):
            item = supertrend_values[index]
            if item and item["trend"] == 1:
                flip_age += 1
            else:
                break

    cycle_number = len(green_flips)
    next_cycle = cycle_number + 1

    fresh_flip = (
        latest_trend == 1
        and flip_age is not None
        and flip_age <= 2
        and 1 <= cycle_number <= 5
    )

    if fresh_flip:
        stage = f"IPO Cycle {cycle_number} Buy Signal"
    elif latest_trend == -1 and next_cycle <= 5:
        stage = f"Waiting for IPO Cycle {next_cycle} Green Flip"
    elif cycle_number > 5:
        stage = "IPO Cycles Finished - Low Trust"
    elif latest_trend == 1:
        stage = f"IPO Cycle {cycle_number} Running"
    else:
        stage = "IPO Watch"

    score = 0
    reasons = []

    if 1 <= cycle_number <= 5:
        score += {1: 40, 2: 35, 3: 30, 4: 25, 5: 20}[cycle_number]
        reasons.append(f"IPO SuperTrend cycle {cycle_number} of 5")

    if fresh_flip:
        score += 30
        reasons.append(
            f"Fresh green flip after downfall ({flip_age} days ago)"
        )

    if drawdown_percent >= 25:
        score += 15
        reasons.append(
            f"Strong fall from listing peak ({drawdown_percent:.1f}%)"
        )
    elif drawdown_percent >= 15:
        score += 10
        reasons.append(
            f"Fall from listing peak ({drawdown_percent:.1f}%)"
        )

    if trading_age <= 125:
        score += 15
        reasons.append("IPO age within about 6 months")
    else:
        score += 8
        reasons.append("IPO age within about 1 year")

    if cycle_number > 5:
        score = min(score, 20)
        reasons.append(
            "More than 5 cycles: SuperTrend accuracy reduced"
        )

    return {
        "stage": stage,
        "score": min(100, score),
        "trading_age": trading_age,
        "listing_date": _candle_date(candles[0]),
        "initial_peak": initial_peak,
        "lowest_after_peak": lowest_after_peak,
        "drawdown_percent": drawdown_percent,
        "cycle_number": cycle_number,
        "next_cycle": next_cycle,
        "flip_age": flip_age,
        "latest_trend": latest_trend,
        "fresh_flip": fresh_flip,
        "green_flip_dates": [
            _candle_date(candles[index]) for index in green_flips
        ],
        "reasons": reasons,
    }