import re
from collections import defaultdict
from datetime import timedelta

from django.db import connection

from .adjusted import adjusted_candles
from .broker import load_broker_analysis
from .indicators import ema, higher_timeframe_trends, rsi, supertrend
from .ipo import analyse_ipo
from .levels import support_resistance
from .models import Company, DailyPrice
from .patterns import detect_candlesticks, price_action
from .sleeping import sleeping_stock
from .strategy_signals import strategy_analysis
from .tradeplan import make_trade_plan


def is_ordinary_share(company):
    """Ordinary shares only: exclude promoter shares, mutual-fund
    schemes and debentures by name, sector and NEPSE symbol pattern
    (e.g. KBLPO promoter, LSH12/RSY2 schemes, NICD88 debenture)."""
    name = company.name.lower()
    sector = (getattr(company, "sector", "") or "").lower()
    symbol = (getattr(company, "symbol", "") or "").upper()
    blocked_words = [
        "debenture", "promoter", "mutual", "fund", "bond", "%",
        "rinpatra", "yojana", "scheme", "horizon",
    ]
    if any(word in name or word in sector for word in blocked_words):
        return False
    if symbol.endswith("PO"):  # promoter-share symbol convention
        return False
    if re.fullmatch(r"[A-Z]+D\d{2}", symbol):  # debenture, e.g. NICD88
        return False
    return True


def load_candles_by_company(limit_per_company=500):
    companies = {
        company.id: company
        for company in Company.objects.filter(is_active=True)
    }
    grouped = defaultdict(list)

    # Only the latest limit (+5 buffer for bonus-adjustment
    # detection) candles per company leave the database. Loading
    # every stored candle (~490k rows) from Neon and slicing in
    # Python made daily_update step 4 hang for 10+ minutes.
    keep = limit_per_company + 5
    placeholder = "%s" if connection.vendor == "postgresql" else "?"
    company_ids = list(companies.keys())
    marks = ",".join([placeholder] * len(company_ids))
    table = DailyPrice._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT id FROM ("
            f"SELECT id, ROW_NUMBER() OVER ("
            f"PARTITION BY company_id ORDER BY date DESC) AS rn "
            f"FROM {table} WHERE company_id IN ({marks})"
            f") ranked WHERE rn <= {placeholder}",
            [*company_ids, keep],
        )
        keep_ids = [row[0] for row in cursor.fetchall()]

    rows = (
        DailyPrice.objects.filter(id__in=keep_ids)
        .order_by("company_id", "date")
        .values(
            "company_id", "date", "open", "high", "low",
            "close", "volume", "turnover", "per_change",
        )
        .iterator(chunk_size=5000)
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
                "per_change": (float(row["per_change"])
                               if row["per_change"] is not None
                               else None),
            }
        )

    # Adjusted prices so bonus/right gaps do not create fake
    # SuperTrend flips, sleeping labels or backtest returns.
    return {
        companies[company_id]: adjusted_candles(
            candles, symbol=companies[company_id].symbol
        )[0][-limit_per_company:]
        for company_id, candles in grouped.items()
    }


def analyse_company(company, candles, broker_data=None):
    if len(candles) < 220:
        return None

    closes = [candle["close"] for candle in candles]
    volumes = [candle["volume"] for candle in candles]

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    ema200 = ema(closes, 200)
    rsi_values = rsi(closes, 14)
    supertrend_values = supertrend(candles, period=10, factor=2.0)
    weekly_trends = higher_timeframe_trends(candles, "weekly")
    monthly_trends = higher_timeframe_trends(candles, "monthly")

    latest = candles[-1]
    latest_supertrend = supertrend_values[-1]
    weekly_trend = weekly_trends[-1]
    monthly_trend = monthly_trends[-1]

    if latest_supertrend is None:
        return None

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

    action = price_action(candles)
    candlesticks = detect_candlesticks(candles)
    sleeping = sleeping_stock(candles)
    strategy = strategy_analysis(candles)

    score = 0
    reasons = []

    if latest_supertrend["trend"] == 1:
        score += 10
        reasons.append("Daily SuperTrend green")
        if flip_age is not None and flip_age <= 2:
            score += 10
            reasons.append(f"Fresh flip {flip_age} day(s) ago")
        elif flip_age is not None and flip_age <= 5:
            score += 5
            reasons.append(f"Flip {flip_age} days ago")
    else:
        reasons.append("Daily SuperTrend red")

    if weekly_trend == 1:
        score += 10
        reasons.append("Weekly SuperTrend green")
    else:
        reasons.append("Weekly SuperTrend red")

    if monthly_trend == 1:
        score += 10
        reasons.append("Monthly SuperTrend green")
    else:
        reasons.append("Monthly SuperTrend red")

    if ema20[-1] and latest["close"] > ema20[-1]:
        score += 5
        reasons.append("Close above EMA 20")

    if ema20[-1] and ema50[-1] and ema20[-1] > ema50[-1]:
        score += 5
        reasons.append("EMA 20 above EMA 50")

    if ema200[-1] and latest["close"] > ema200[-1]:
        score += 5
        reasons.append("Close above EMA 200")

    latest_rsi = rsi_values[-1]
    if latest_rsi is not None:
        if 50 <= latest_rsi <= 70:
            score += 5
            reasons.append(f"RSI healthy at {latest_rsi:.1f}")
        elif 45 <= latest_rsi < 50 or 70 < latest_rsi <= 75:
            score += 2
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

    bullish_strength = sum(
        item["strength"] for item in candlesticks
        if item["bias"] == "bullish"
    )
    bearish_strength = sum(
        item["strength"] for item in candlesticks
        if item["bias"] == "bearish"
    )

    if bullish_strength:
        score += min(10, bullish_strength * 3)
    if bearish_strength:
        score -= min(10, bearish_strength * 3)

    for item in candlesticks:
        reasons.append(f"Candlestick: {item['name']} ({item['bias']})")

    if action["breakout_60"]:
        score += 8
        reasons.append("60-day breakout")
    elif action["breakout_20"]:
        score += 5
        reasons.append("20-day breakout")

    if "uptrend" in action["structure"]:
        score += 5
        reasons.append(f"Price action: {action['structure']}")
    elif "downtrend" in action["structure"]:
        score -= 5
        reasons.append(f"Price action: {action['structure']}")
    else:
        reasons.append("Price action: sideways structure")

    if action["resistance_distance_percent"] >= 10:
        score += 4
        reasons.append(
            f"Resistance room {action['resistance_distance_percent']:.1f}%"
        )
    elif action["resistance_distance_percent"] >= 5:
        score += 2
        reasons.append(
            f"Resistance room {action['resistance_distance_percent']:.1f}%"
        )
    elif action["resistance_distance_percent"] < 3:
        score -= 5
        reasons.append(
            "Too close to resistance "
            f"({action['resistance_distance_percent']:.1f}% room)"
        )

    if action["support_distance_percent"] <= 8:
        score += 3
        reasons.append(
            f"Support nearby ({action['support_distance_percent']:.1f}% below)"
        )
    elif action["support_distance_percent"] > 15:
        score -= 5
        reasons.append(
            "Price extended from support "
            f"({action['support_distance_percent']:.1f}% above)"
        )

    if broker_data:
        if broker_data["top_buyer_share"] >= 20:
            score += 5
            reasons.append(
                f"Broker {broker_data['top_buyer_code']} strong accumulation "
                f"({broker_data['top_buyer_share']:.1f}% net buy share)"
            )
        elif broker_data["top_buyer_share"] >= 10:
            score += 3
            reasons.append(
                f"Broker {broker_data['top_buyer_code']} accumulation "
                f"({broker_data['top_buyer_share']:.1f}% net buy share)"
            )

        if broker_data["top3_buyer_share"] >= 35:
            score += 3
            reasons.append(
                f"Top 3 brokers net bought "
                f"{broker_data['top3_buyer_share']:.1f}%"
            )

        if broker_data["top_seller_share"] >= 20:
            score -= 5
            reasons.append(
                f"Broker {broker_data['top_seller_code']} strong distribution "
                f"({broker_data['top_seller_share']:.1f}% net sell share)"
            )
        elif broker_data["top_seller_share"] >= 12:
            score -= 2
            reasons.append(
                f"Broker {broker_data['top_seller_code']} distribution "
                f"({broker_data['top_seller_share']:.1f}% net sell share)"
            )
    else:
        reasons.append("Broker data not available")

    if sleeping:
        if sleeping["stage"] == "Breakout":
            score += 8
            reasons.append(
                f"Sleeping detector: Breakout, score {sleeping['score']}"
            )
        elif sleeping["stage"] == "Waking Up":
            score += 5
            reasons.append(
                f"Sleeping detector: Waking Up, score {sleeping['score']}"
            )
        elif sleeping["stage"] == "Sleeping" and sleeping["score"] >= 70:
            score += 3
            reasons.append(
                f"Sleeping detector: Sleeping, score {sleeping['score']}"
            )

        for reason in sleeping["reasons"][:3]:
            reasons.append(f"Base: {reason}")

    # YouTube-research inspired, testable rules: descriptive only until
    # separately backtested.  Keep weights small versus trend/broker/plan.
    fib = strategy.get("fibonacci") or {}
    vol = strategy.get("volume") or {}
    base = strategy.get("consolidation") or {}
    if fib.get("in_golden_pocket") and latest_supertrend["trend"] == 1:
        score += 2
        reasons.append("Fibonacci 50–61.8% golden-pocket confluence")
    if base.get("confirmed_breakout"):
        score += 4
        reasons.append("Volume-confirmed consolidation breakout")
    elif base.get("support_buy_watch"):
        score += 2
        reasons.append("Support-buy watch near tested support")
    if vol.get("is_dry_up") and base.get("is_consolidation"):
        score += 1
        reasons.append("Volume dry-up inside consolidation")
    if vol.get("is_climax"):
        score -= 2
        reasons.append("Volume climax warning — verify next close")
    for label in (vol.get("labels") or [])[:2]:
        reasons.append(f"Volume: {label}")

    score = max(0, min(100, score))

    strong_confluence = (
        latest_supertrend["trend"] == 1
        and flip_age is not None
        and flip_age <= 2
        and weekly_trend == 1
        and monthly_trend == 1
        and volume_ratio >= 1.5
        and latest_rsi is not None
        and 50 <= latest_rsi <= 70
        and bearish_strength == 0
    )

    levels = support_resistance(
        candles,
        sleeping=sleeping,
        ema_values={
            "EMA20": ema20[-1],
            "EMA50": ema50[-1],
            "EMA200": ema200[-1],
        },
        supertrend_value=latest_supertrend["value"],
    )
    strategy_type = (
        "sleeping_breakout"
        if sleeping and sleeping["stage"] == "Breakout"
        else "fresh_flip"
    )
    trade_plan = make_trade_plan(
        candles, levels,
        sleeping=sleeping,
        strategy_type=strategy_type,
    )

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
        "weekly_trend": weekly_trend,
        "monthly_trend": monthly_trend,
        "flip_age": flip_age,
        "flip_date": flip_date,
        "support": action["support"],
        "resistance": action["resistance"],
        "price_action": action,
        "candlesticks": candlesticks,
        "broker": broker_data,
        "sleeping": sleeping,
        "strategy": strategy,
        "levels": levels,
        "trade_plan": trade_plan,
        "score": score,
        "reasons": reasons,
        "strong_confluence": strong_confluence,
    }


def scan_stocks(candles_by_company=None, broker_analysis=None):
    if candles_by_company is None:
        candles_by_company = load_candles_by_company(
            limit_per_company=900
        )
    if broker_analysis is None:
        broker_analysis = load_broker_analysis()
    results = []

    for company, candles in candles_by_company.items():
        if not is_ordinary_share(company):
            continue

        result = analyse_company(
            company, candles, broker_analysis.get(company.id)
        )
        if result is None:
            continue
        if result["average_turnover_20"] < 100000:
            continue
        if result["volume"] <= 0:
            continue

        results.append(result)

    if results:
        market_latest_date = max(item["date"] for item in results)
        results = [
            item for item in results
            if item["date"] >= market_latest_date - timedelta(days=4)
        ]

    results.sort(key=lambda item: item["score"], reverse=True)
    return results


def scan_ipo_stocks(candles_by_company=None, broker_by_company=None):
    """Alex IPO strategy: new IPOs up to 1 year, cycles 1-5.

    Callers that already loaded candles (daily_update step 4) pass
    them in so the database is read once, not twice.
    """
    if candles_by_company is None:
        candles_by_company = load_candles_by_company(
            limit_per_company=300
        )
    if broker_by_company is None:
        broker_by_company = load_broker_analysis()
    results = []

    for company, loaded in candles_by_company.items():
        if not is_ordinary_share(company):
            continue
        if len(loaded) < 25 or loaded[-1]["volume"] <= 0:
            continue
        if len(loaded) > 250:
            continue
        candles = loaded[-300:]

        supertrend_values = supertrend(candles, period=10, factor=2.0)
        ipo = analyse_ipo(candles, supertrend_values)
        if not ipo:
            continue

        closes = [candle["close"] for candle in candles]
        volumes = [candle["volume"] for candle in candles]
        average_volume = (
            sum(volumes[-21:-1]) / len(volumes[-21:-1])
            if len(volumes) > 1
            else volumes[-1]
        )
        volume_ratio = (
            volumes[-1] / average_volume if average_volume else 0
        )
        rsi_values = rsi(closes, 14)
        broker_data = broker_by_company.get(company.id)

        score = ipo["score"]
        reasons = list(ipo["reasons"])

        if volume_ratio >= 1.5:
            score += 10
            reasons.append(f"Volume confirmation {volume_ratio:.1f}x")
        elif volume_ratio < 0.7:
            score -= 5
            reasons.append(f"Weak volume {volume_ratio:.1f}x")

        if broker_data:
            if broker_data["top_buyer_share"] >= 15:
                score += 5
                reasons.append("Broker accumulation")
            if broker_data["top_seller_share"] >= 20:
                score -= 10
                reasons.append("Broker distribution warning")

        levels = support_resistance(
            candles,
            ema_values={
                "EMA20": ema(closes, 20)[-1],
                "EMA50": ema(closes, 50)[-1],
                "EMA200": ema(closes, 200)[-1],
            },
            supertrend_value=(
                supertrend_values[-1]["value"]
                if supertrend_values[-1]
                else None
            ),
        )
        trade_plan = make_trade_plan(
            candles, levels, strategy_type="ipo"
        )

        results.append(
            {
                "company": company,
                "date": candles[-1].get("date")
                or candles[-1].get("time"),
                "close": closes[-1],
                "volume": volumes[-1],
                "volume_ratio": volume_ratio,
                "rsi": rsi_values[-1] if rsi_values else None,
                "ipo": ipo,
                "broker": broker_data,
                "levels": levels,
                "trade_plan": trade_plan,
                "score": max(0, min(100, score)),
                "reasons": reasons,
            }
        )

    def stage_priority(item):
        stage = item["ipo"]["stage"]
        if "Buy Signal" in stage:
            return 0
        if stage.startswith("Waiting"):
            return 1
        if "Running" in stage:
            return 2
        if "Finished" in stage:
            return 4
        return 3

    return sorted(
        results,
        key=lambda item: (
            stage_priority(item),
            item["ipo"]["cycle_number"]
            if "Buy Signal" in item["ipo"]["stage"]
            else item["ipo"]["next_cycle"],
            -item["score"],
        ),
    )