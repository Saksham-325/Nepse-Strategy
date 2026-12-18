import statistics
from collections import OrderedDict

from django.core.management.base import BaseCommand

from market.indicators import ema, rsi, supertrend
from market.scanner import is_ordinary_share, load_candles_by_company


ROUND_TRIP_COST_PERCENT = 1.0


def score_at(index, candles, ema20, ema50, ema200, rsi_values):
    candle = candles[index]
    score = 50

    if ema20[index] and candle["close"] > ema20[index]:
        score += 10
    if ema20[index] and ema50[index] and ema20[index] > ema50[index]:
        score += 10
    if ema200[index] and candle["close"] > ema200[index]:
        score += 10

    latest_rsi = rsi_values[index]
    if latest_rsi is not None:
        if 50 <= latest_rsi <= 70:
            score += 10
        elif 45 <= latest_rsi < 50 or 70 < latest_rsi <= 75:
            score += 5

    previous_volumes = [
        item["volume"] for item in candles[index - 20 : index]
    ]
    average_volume = (
        sum(previous_volumes) / len(previous_volumes)
        if previous_volumes
        else 0
    )
    volume_ratio = (
        candle["volume"] / average_volume if average_volume else 0
    )

    if volume_ratio >= 1.5:
        score += 10
    elif volume_ratio >= 1:
        score += 5

    return score, volume_ratio


def higher_timeframe_trends(candles, timeframe):
    """Map each daily candle index to weekly/monthly SuperTrend trend."""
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


def run_trade(
    candles,
    supertrend_values,
    signal_index,
    target_percent=None,
    stop_percent=None,
    max_hold_days=20,
    exit_on_red=False,
):
    entry_index = signal_index + 1
    if entry_index >= len(candles):
        return None

    entry_price = candles[entry_index]["open"]
    if entry_price <= 0:
        return None

    target_price = (
        entry_price * (1 + target_percent / 100)
        if target_percent
        else None
    )
    stop_price = (
        entry_price * (1 - stop_percent / 100)
        if stop_percent
        else None
    )

    last_index = min(entry_index + max_hold_days - 1, len(candles) - 1)
    exit_index = last_index
    exit_price = candles[last_index]["close"]
    exit_reason = "time"

    for index in range(entry_index, last_index + 1):
        candle = candles[index]

        if stop_price and candle["low"] <= stop_price:
            exit_index = index
            exit_price = stop_price
            exit_reason = "stop"
            break

        if target_price and candle["high"] >= target_price:
            exit_index = index
            exit_price = target_price
            exit_reason = "target"
            break

        if exit_on_red:
            trend_item = supertrend_values[index]
            if trend_item and trend_item["trend"] == -1:
                exit_index = index
                exit_price = candle["close"]
                exit_reason = "red_flip"
                break

    gross_return = (exit_price - entry_price) / entry_price * 100

    return {
        "return_percent": gross_return - ROUND_TRIP_COST_PERCENT,
        "hold_days": exit_index - entry_index + 1,
        "exit_reason": exit_reason,
        "exit_index": exit_index,
    }


def print_stats(title, trades):
    if not trades:
        print(f"{title}: no trades")
        return

    returns = [trade["return_percent"] for trade in trades]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value <= 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (
        gross_profit / gross_loss if gross_loss else float("inf")
    )

    print(
        f"{title}: trades={len(trades)}, "
        f"win_rate={len(wins) / len(trades) * 100:.1f}%, "
        f"avg_return={statistics.mean(returns):.2f}%, "
        f"median={statistics.median(returns):.2f}%, "
        f"profit_factor={profit_factor:.2f}, "
        f"best={max(returns):.1f}%, worst={min(returns):.1f}%, "
        f"avg_hold={statistics.mean(t['hold_days'] for t in trades):.1f}d"
    )


VARIANTS = [
    ("A Target10 Stop5 Hold20", dict(target_percent=10, stop_percent=5, max_hold_days=20)),
    ("B Hold20 only", dict(max_hold_days=20)),
    ("C Target5 Stop5 Hold20", dict(target_percent=5, stop_percent=5, max_hold_days=20)),
    ("D Target15 Stop5 Hold40", dict(target_percent=15, stop_percent=5, max_hold_days=40)),
    ("E Exit on red flip / 40d", dict(max_hold_days=40, exit_on_red=True)),
    ("F Stop8 + red flip / 60d", dict(stop_percent=8, max_hold_days=60, exit_on_red=True)),
]


class Command(BaseCommand):
    help = "Backtest SuperTrend fresh flip variants"

    def handle(self, *args, **options):
        candles_by_company = load_candles_by_company(
            limit_per_company=10000
        )

        signals = []

        for company, candles in candles_by_company.items():
            if not is_ordinary_share(company):
                continue
            if len(candles) < 260:
                continue

            closes = [candle["close"] for candle in candles]
            ema20 = ema(closes, 20)
            ema50 = ema(closes, 50)
            ema200 = ema(closes, 200)
            rsi_values = rsi(closes, 14)
            supertrend_values = supertrend(
                candles, period=10, factor=2.0
            )
            weekly_trends = higher_timeframe_trends(candles, "weekly")
            monthly_trends = higher_timeframe_trends(candles, "monthly")

            for index in range(220, len(candles) - 1):
                current = supertrend_values[index]
                previous = supertrend_values[index - 1]
                if not current or not previous:
                    continue
                if not (
                    previous["trend"] == -1 and current["trend"] == 1
                ):
                    continue

                recent_turnovers = [
                    candle["turnover"]
                    for candle in candles[index - 20 : index]
                ]
                average_turnover = (
                    sum(recent_turnovers) / len(recent_turnovers)
                    if recent_turnovers
                    else 0
                )
                if average_turnover < 100000:
                    continue

                score, volume_ratio = score_at(
                    index, candles, ema20, ema50, ema200, rsi_values
                )

                signals.append(
                    {
                        "company": company,
                        "candles": candles,
                        "supertrend_values": supertrend_values,
                        "index": index,
                        "score": score,
                        "rsi": rsi_values[index],
                        "volume_ratio": volume_ratio,
                        "weekly_trend": weekly_trends[index],
                        "monthly_trend": monthly_trends[index],
                    }
                )

        print(f"Total fresh green flip signals: {len(signals)}")
        print("Cost deducted: 1% per trade. Buy next day open.")
        print()

        for title, settings in VARIANTS:
            trades = []
            for signal in signals:
                trade = run_trade(
                    signal["candles"],
                    signal["supertrend_values"],
                    signal["index"],
                    **settings,
                )
                if trade:
                    trades.append(trade)
            print_stats(title, trades)

        print()
        print("With higher timeframe filter, using variant A:")
        variant_a = VARIANTS[0][1]

        filter_groups = [
            ("Weekly green", lambda s: s["weekly_trend"] == 1),
            ("Monthly green", lambda s: s["monthly_trend"] == 1),
            (
                "Weekly + Monthly green",
                lambda s: s["weekly_trend"] == 1
                and s["monthly_trend"] == 1,
            ),
            (
                "Weekly green + Volume>=1.5x",
                lambda s: s["weekly_trend"] == 1
                and s["volume_ratio"] >= 1.5,
            ),
            (
                "Weekly+Monthly green + Volume>=1.5x + RSI50-70",
                lambda s: s["weekly_trend"] == 1
                and s["monthly_trend"] == 1
                and s["volume_ratio"] >= 1.5
                and s["rsi"] is not None
                and 50 <= s["rsi"] <= 70,
            ),
        ]

        for title, condition in filter_groups:
            trades = []
            for signal in signals:
                if not condition(signal):
                    continue
                trade = run_trade(
                    signal["candles"],
                    signal["supertrend_values"],
                    signal["index"],
                    **variant_a,
                )
                if trade:
                    trades.append(trade)
            print_stats(title, trades)