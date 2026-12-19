import statistics
from collections import defaultdict
from datetime import date

from django.core.management.base import BaseCommand

from market.indicators import rsi, supertrend
from market.scanner import is_ordinary_share, load_candles_by_company


COST_PERCENT = 1.1


def simulate(candles, signal_index, exit_type):
    entry_index = signal_index + 1
    if entry_index >= len(candles):
        return None

    entry = candles[entry_index]["open"]
    if entry <= 0:
        return None

    if exit_type == "target10_stop5":
        target, stop, max_hold = entry * 1.10, entry * 0.95, 20
    elif exit_type == "target15_stop7":
        target, stop, max_hold = entry * 1.15, entry * 0.93, 30
    elif exit_type == "red_stop8":
        target, stop, max_hold = None, entry * 0.92, 60
    elif exit_type == "red_stop12":
        target, stop, max_hold = None, entry * 0.88, 60
    else:
        target, stop, max_hold = None, None, 60

    supertrend_values = supertrend(candles, period=10, factor=2.0)

    for hold in range(max_hold):
        index = entry_index + hold
        if index >= len(candles):
            break
        candle = candles[index]

        if stop and candle["low"] <= stop:
            return (stop - entry) / entry * 100 - COST_PERCENT, hold + 1
        if target and candle["high"] >= target:
            return (target - entry) / entry * 100 - COST_PERCENT, hold + 1

        if exit_type.startswith("red") or exit_type == "supertrend_red":
            item = supertrend_values[index]
            if item and item["trend"] == -1 and hold > 0:
                exit_price = candle["close"]
                return (
                    (exit_price - entry) / entry * 100 - COST_PERCENT,
                    hold + 1,
                )

    last_index = min(entry_index + max_hold - 1, len(candles) - 1)
    exit_price = candles[last_index]["close"]
    return (
        (exit_price - entry) / entry * 100 - COST_PERCENT,
        last_index - entry_index + 1,
    )


def print_stats(title, trades):
    if not trades:
        print(title, "no trades")
        return
    returns = [trade[0] for trade in trades]
    holds = [trade[1] for trade in trades]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value <= 0]
    profit_factor = (
        sum(wins) / abs(sum(losses)) if losses and sum(losses) else 999
    )
    print(
        f"{title}: trades {len(trades)}, "
        f"win {len(wins) / len(trades) * 100:.1f}%, "
        f"avg {statistics.mean(returns):.2f}%, "
        f"median {statistics.median(returns):.2f}%, "
        f"PF {profit_factor:.2f}, "
        f"best {max(returns):.1f}%, worst {min(returns):.1f}%, "
        f"avg hold {statistics.mean(holds):.1f} days"
    )


class Command(BaseCommand):
    help = "Backtest Alex IPO SuperTrend cycle strategy"

    def handle(self, *args, **options):
        candles_by_company = load_candles_by_company(
            limit_per_company=5000
        )
        exit_types = [
            "supertrend_red", "red_stop8", "red_stop12",
            "target10_stop5", "target15_stop7",
        ]
        trades_by_exit = defaultdict(list)
        trades_by_cycle = defaultdict(list)
        recent_trades = defaultdict(list)
        filter_trades = defaultdict(list)
        ipo_count = 0

        for company, all_candles in candles_by_company.items():
            if not is_ordinary_share(company):
                continue
            if len(all_candles) < 60:
                continue
            if all_candles[0]["date"] < date(2020, 1, 1):
                continue

            candles = all_candles[:250]
            ipo_count += 1

            initial_window = candles[:30]
            initial_peak = max(c["high"] for c in initial_window)
            peak_index = next(
                i for i, c in enumerate(initial_window)
                if c["high"] == initial_peak
            )

            values = supertrend(candles, period=10, factor=2.0)
            closes = [c["close"] for c in candles]
            rsi_values = rsi(closes, 14)
            cycle = 0

            for index in range(max(1, peak_index), len(candles) - 1):
                previous, current = values[index - 1], values[index]
                if not (
                    previous and current
                    and previous["trend"] == -1
                    and current["trend"] == 1
                ):
                    continue

                cycle += 1
                if cycle > 5:
                    break

                prior = candles[max(0, index - 20):index]
                avg_turnover = (
                    statistics.mean([c["turnover"] for c in prior])
                    if prior else 0
                )
                if avg_turnover < 100000:
                    continue

                avg_volume = (
                    statistics.mean([c["volume"] for c in prior])
                    if prior else 0
                )
                volume_ratio = (
                    candles[index]["volume"] / avg_volume
                    if avg_volume else 0
                )
                lowest_after_peak = min(
                    c["low"] for c in candles[peak_index:index + 1]
                )
                drawdown = (
                    (initial_peak - lowest_after_peak)
                    / initial_peak * 100
                )
                signal_rsi = rsi_values[index]

                for exit_type in exit_types:
                    result = simulate(candles, index, exit_type)
                    if not result:
                        continue
                    trades_by_exit[exit_type].append(result)

                    if exit_type == "red_stop8":
                        trades_by_cycle[cycle].append(result)
                        if all_candles[0]["date"] >= date(2025, 1, 1):
                            recent_trades[cycle].append(result)

                        if volume_ratio >= 1.5:
                            filter_trades["volume>=1.5"].append(result)
                        if drawdown >= 25:
                            filter_trades["drawdown>=25"].append(result)
                        if signal_rsi and 50 <= signal_rsi <= 70:
                            filter_trades["rsi50-70"].append(result)
                        if (
                            volume_ratio >= 1.5
                            and drawdown >= 25
                            and signal_rsi
                            and 50 <= signal_rsi <= 70
                        ):
                            filter_trades["all_filters"].append(result)
                        if cycle <= 2:
                            filter_trades["cycle1-2"].append(result)
                        if cycle <= 2 and volume_ratio >= 1.5:
                            filter_trades[
                                "cycle1-2+volume"
                            ].append(result)

        print(f"IPOs tested (listed from 2020): {ipo_count}")
        print("\nExit comparison:")
        for exit_type in exit_types:
            print_stats(exit_type, trades_by_exit[exit_type])

        print("\nCycle results (red flip + 8% safety stop):")
        for cycle in range(1, 6):
            print_stats(f"Cycle {cycle}", trades_by_cycle[cycle])

        print("\nFilter results (red flip + 8% safety stop):")
        for name, trades in filter_trades.items():
            print_stats(name, trades)

        print("\nRecent IPOs listed from 2025 (red + 8% stop):")
        all_recent = []
        for cycle in range(1, 6):
            print_stats(f"Recent Cycle {cycle}", recent_trades[cycle])
            all_recent.extend(recent_trades[cycle])
        print_stats("Recent ALL", all_recent)