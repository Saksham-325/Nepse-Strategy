import statistics
from collections import defaultdict

from django.core.management.base import BaseCommand

from market.indicators import supertrend
from market.scanner import is_ordinary_share, load_candles_by_company
from market.sleeping import sleeping_stock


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
    elif exit_type == "target20_stop8":
        target, stop, max_hold = entry * 1.20, entry * 0.92, 60
    else:
        target, stop, max_hold = None, entry * 0.92, 60

    values = supertrend(candles, period=10, factor=2.0)

    for hold in range(max_hold):
        index = entry_index + hold
        if index >= len(candles):
            break
        candle = candles[index]
        if candle["low"] <= stop:
            return (stop - entry) / entry * 100 - COST_PERCENT, hold + 1
        if target and candle["high"] >= target:
            return (target - entry) / entry * 100 - COST_PERCENT, hold + 1
        if exit_type == "red_stop8" and hold > 0:
            item = values[index]
            if item and item["trend"] == -1:
                return (
                    (candle["close"] - entry) / entry * 100
                    - COST_PERCENT,
                    hold + 1,
                )

    last_index = min(entry_index + max_hold - 1, len(candles) - 1)
    return (
        (candles[last_index]["close"] - entry) / entry * 100
        - COST_PERCENT,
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
    pf = sum(wins) / abs(sum(losses)) if losses and sum(losses) else 999
    print(
        f"{title}: trades {len(trades)}, "
        f"win {len(wins) / len(trades) * 100:.1f}%, "
        f"avg {statistics.mean(returns):.2f}%, "
        f"median {statistics.median(returns):.2f}%, "
        f"PF {pf:.2f}, best {max(returns):.1f}%, "
        f"worst {min(returns):.1f}%, "
        f"avg hold {statistics.mean(holds):.1f} days"
    )


class Command(BaseCommand):
    help = "Backtest sleeping stock detector"

    def handle(self, *args, **options):
        candles_by_company = load_candles_by_company(
            limit_per_company=5000
        )
        exit_types = ["target10_stop5", "target20_stop8", "red_stop8"]
        by_exit = defaultdict(list)
        by_stage = defaultdict(list)
        by_score = defaultdict(list)
        tested = 0

        for company, candles in candles_by_company.items():
            if not is_ordinary_share(company) or len(candles) < 300:
                continue
            tested += 1
            last_signal_index = -100

            # Check every 5 trading days to keep backtest fast.
            for index in range(250, len(candles) - 61, 5):
                if index - last_signal_index < 20:
                    continue

                prior = candles[index - 20:index]
                avg_turnover = statistics.mean(
                    [c["turnover"] for c in prior]
                )
                if avg_turnover < 100000:
                    continue

                result = sleeping_stock(candles[:index + 1])
                if not result:
                    continue
                if result["stage"] not in ("Waking Up", "Breakout"):
                    continue

                last_signal_index = index

                for exit_type in exit_types:
                    trade = simulate(candles, index, exit_type)
                    if not trade:
                        continue
                    by_exit[exit_type].append(trade)
                    if exit_type == "red_stop8":
                        by_stage[result["stage"]].append(trade)
                        if result["score"] >= 80:
                            by_score["score>=80"].append(trade)
                        elif result["score"] >= 65:
                            by_score["score65-79"].append(trade)
                        else:
                            by_score["score<65"].append(trade)

        print(f"Stocks tested: {tested}")
        print("\nExit comparison:")
        for exit_type in exit_types:
            print_stats(exit_type, by_exit[exit_type])

        print("\nStage results (red flip + 8% stop):")
        for stage, trades in by_stage.items():
            print_stats(stage, trades)

        print("\nScore results (red flip + 8% stop):")
        for name, trades in by_score.items():
            print_stats(name, trades)