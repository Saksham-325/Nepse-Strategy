import statistics


def atr14(candles, period=14):
    if len(candles) <= period:
        return 0

    true_ranges = []
    for index in range(1, len(candles)):
        candle = candles[index]
        previous_close = candles[index - 1]["close"]
        true_ranges.append(
            max(
                candle["high"] - candle["low"],
                abs(candle["high"] - previous_close),
                abs(candle["low"] - previous_close),
            )
        )

    current = sum(true_ranges[:period]) / period
    for true_range in true_ranges[period:]:
        current = (current * (period - 1) + true_range) / period
    return current


def _swing_points(candles, window=3):
    points = []
    for index in range(window, len(candles) - window):
        candle = candles[index]
        left = candles[index - window:index]
        right = candles[index + 1:index + window + 1]

        if all(candle["high"] > item["high"] for item in left + right):
            points.append(
                {
                    "price": candle["high"],
                    "index": index,
                    "volume": candle["volume"],
                    "kind": "swing high",
                }
            )
        if all(candle["low"] < item["low"] for item in left + right):
            points.append(
                {
                    "price": candle["low"],
                    "index": index,
                    "volume": candle["volume"],
                    "kind": "swing low",
                }
            )
    return points


def support_resistance(
    candles,
    sleeping=None,
    ema_values=None,
    supertrend_value=None,
):
    if len(candles) < 60:
        return None

    close = candles[-1]["close"]
    atr = atr14(candles)
    if close <= 0 or atr <= 0:
        return None

    recent = candles[-250:]
    offset = len(candles) - len(recent)
    points = _swing_points(recent)

    # Structural levels get extra weight through confluence.
    structural = []
    if sleeping:
        structural.append(("base high", sleeping["base_high"]))
        structural.append(("base low", sleeping["base_low"]))

    for days in (20, 60, 250):
        segment = candles[-days:]
        structural.append(
            (f"{days}-day high", max(c["high"] for c in segment))
        )
        structural.append(
            (f"{days}-day low", min(c["low"] for c in segment))
        )

    if ema_values:
        for name, value in ema_values.items():
            if value:
                structural.append((name, value))
    if supertrend_value:
        structural.append(("SuperTrend", supertrend_value))

    # Round numbers near price.
    for step in (50, 100):
        nearest = round(close / step) * step
        if nearest > 0:
            structural.append((f"round {step}", nearest))

    average_volume = statistics.mean(
        [candle["volume"] for candle in candles[-60:]]
    ) or 1

    # Cluster swing points within 0.5 x ATR.
    clusters = []
    for point in sorted(points, key=lambda item: item["price"]):
        if (clusters
        and point["price"] - clusters[-1][-1]["price"] <= 0.5 * atr
        and point["price"] - clusters[-1][0]["price"] <= 1.0 * atr):
            clusters[-1].append(point)
        else:
            clusters.append([point])

    zones = []
    for cluster in clusters:
        prices = [point["price"] for point in cluster]
        zone_low = min(prices)
        zone_high = max(prices)
        center = statistics.mean(prices)
        touches = len(cluster)
        last_index = offset + max(point["index"] for point in cluster)
        age_days = len(candles) - 1 - last_index
        touch_volume_ratio = statistics.mean(
            [point["volume"] for point in cluster]
        ) / average_volume

        confluence = []
        for name, price in structural:
            if abs(price - center) <= 0.5 * atr and name not in confluence:
                confluence.append(name)

        if touches == 1:
            score = 15
        elif touches == 2:
            score = 30
        elif touches == 3:
            score = 40
        else:
            score = 30  # many touches can weaken a level

        if touch_volume_ratio >= 1.5:
            score += 15
        elif touch_volume_ratio >= 1:
            score += 8

        if age_days <= 60:
            score += 15
        elif age_days <= 180:
            score += 8

        score += min(20, len(confluence) * 10)

        zones.append(
            {
                "low": round(zone_low, 2),
                "high": round(zone_high, 2),
                "center": round(center, 2),
                "touches": touches,
                "score": min(100, score),
                "age_days": age_days,
                "volume_ratio": touch_volume_ratio,
                "confluence": confluence,
                "distance_percent": (center - close) / close * 100,
            }
        )

    supports = sorted(
        [zone for zone in zones if zone["high"] < close],
        key=lambda zone: zone["center"],
        reverse=True,
    )
    resistances = sorted(
        [zone for zone in zones if zone["low"] > close],
        key=lambda zone: zone["center"],
    )
    
    major_supports = [
    zone for zone in supports
    if zone["distance_percent"] <= -1
    ]
    major_resistances = [
    zone for zone in resistances
    if zone["distance_percent"] >= 1
    ]


    return {
        "close": close,
        "atr": atr,
        "support_1": supports[0] if supports else None,
        "support_2": supports[1] if len(supports) > 1 else None,
        "resistance_1": resistances[0] if resistances else None,
        "resistance_2": resistances[1] if len(resistances) > 1 else None,
        "major_support": major_supports[0] if major_supports else None,
       "major_resistance": (major_resistances[0] if major_resistances else None),
        "all_supports": supports[:5],
        "all_resistances": resistances[:5],
    }