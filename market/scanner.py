from collections import defaultdict
from datetime import timedelta

from .indicators import ema, rsi, supertrend
from .models import Company, DailyPrice

def is_ordinary_share(company):
    name = company.name.lower()
    blocked_words = [
        "debenture",
        "promoter",
        "mutual fund",
        "bond",
        "%",
    ]
    return not any(word in name for word in blocked_words)

def load_candles_by_company(limit_per_company=500):
    companies = {
        company.id: company
        for company in Company.objects.filter(is_active=True)
    }

    grouped = defaultdict(list)

    rows = (
        DailyPrice.objects.filter(company_id__in=companies.keys())
        .order_by("company_id", "date")
        .values(
            "company_id",
            "date",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "turnover",
        )
    )

    for row in rows:
        grouped[row["company_id"]].append(
            {
                "date": row["date"],
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": row["volume"],
                "turnover": float(row["turnover"] or 0),
            }
        )

    result = {}
    for company_id, candles in grouped.items():
        result[companies[company_id]] = candles[-limit_per_company:]

    return result


def analyse_company(company, candles):
    if len(candles) < 220:
        return None

    closes = [candle["close"] for candle in candles]
    volumes = [candle["volume"] for candle in candles]

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    ema200 = ema(closes, 200)
    rsi_values = rsi(closes, 14)
    supertrend_values = supertrend(candles, period=10, factor=2.0)

    latest = candles[-1]
    latest_supertrend = supertrend_values[-1]

    if latest_supertrend is None:
        return None

    # How many trading days ago did SuperTrend last flip?
    flip_age = None
    flip_date = None
    for index in range(len(supertrend_values) - 1, 0, -1):
        current = supertrend_values[index]
        previous = supertrend_values[index - 1]
        if current and previous and current["trend"] != previous["trend"]:
            flip_age = len(supertrend_values) - 1 - index
            flip_date = candles[index]["date"]
            break

    average_volume_20 = sum(volumes[-21:-1]) / 20
    volume_ratio = (
        latest["volume"] / average_volume_20 if average_volume_20 else 0
    )

    recent_turnovers = [candle["turnover"] for candle in candles[-20:]]
    average_turnover_20 = sum(recent_turnovers) / len(recent_turnovers)

    support = min(candle["low"] for candle in candles[-21:-1])
    resistance = max(candle["high"] for candle in candles[-60:])

    score = 0
    reasons = []

    if latest_supertrend["trend"] == 1:
        score += 25
        reasons.append("SuperTrend green")

        if flip_age is not None and flip_age <= 2:
            score += 25
            reasons.append(f"Fresh green flip {flip_age} day(s) ago")
        elif flip_age is not None and flip_age <= 5:
            score += 15
            reasons.append(f"Green flip {flip_age} days ago")
        elif flip_age is not None and flip_age <= 10:
            score += 8
            reasons.append(f"Green flip {flip_age} days ago")
    else:
        reasons.append("SuperTrend red")

    if ema20[-1] and latest["close"] > ema20[-1]:
        score += 10
        reasons.append("Close above EMA 20")

    if ema20[-1] and ema50[-1] and ema20[-1] > ema50[-1]:
        score += 10
        reasons.append("EMA 20 above EMA 50")

    if ema200[-1] and latest["close"] > ema200[-1]:
        score += 10
        reasons.append("Close above EMA 200")

    latest_rsi = rsi_values[-1]
    if latest_rsi is not None:
        if 50 <= latest_rsi <= 70:
            score += 10
            reasons.append(f"RSI healthy at {latest_rsi:.1f}")
        elif 45 <= latest_rsi < 50 or 70 < latest_rsi <= 75:
            score += 5
            reasons.append(f"RSI okay at {latest_rsi:.1f}")
        elif latest_rsi > 75:
            reasons.append(f"RSI overbought at {latest_rsi:.1f}")
        else:
            reasons.append(f"RSI weak at {latest_rsi:.1f}")

    if volume_ratio >= 1.5:
        score += 10
        reasons.append(f"Volume {volume_ratio:.1f}x average")
    elif volume_ratio >= 1:
        score += 5
        reasons.append(f"Volume {volume_ratio:.1f}x average")
    else:
        reasons.append(f"Volume low at {volume_ratio:.1f}x average")

    return {
        "company": company,
        "date": latest["date"],
        "close": latest["close"],
        "volume": latest["volume"],
        "average_turnover_20": average_turnover_20,
        "volume_ratio": volume_ratio,
        "rsi": latest_rsi,
        "supertrend_trend": latest_supertrend["trend"],
        "supertrend_value": latest_supertrend["value"],
        "flip_age": flip_age,
        "flip_date": flip_date,
        "support": support,
        "resistance": resistance,
        "score": score,
        "reasons": reasons,
    }


def scan_stocks():
    candles_by_company = load_candles_by_company()
    results = []

    for company, candles in candles_by_company.items():
        if not is_ordinary_share(company):
            continue

        result = analyse_company(company, candles)
        if result is None:
            continue

        # Liquidity safety for a small trader:
        # skip very illiquid stocks.
        if result["average_turnover_20"] < 100000:
            continue

        # Skip stocks with no trade on latest candle.
        if result["volume"] <= 0:
            continue

        results.append(result)

    if results:
        market_latest_date = max(item["date"] for item in results)
        results = [
            item
            for item in results
            if item["date"] >= market_latest_date - timedelta(days=4)
        ]

    results.sort(key=lambda item: item["score"], reverse=True)
    return results