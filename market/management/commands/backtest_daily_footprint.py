"""Backtest Daily Candle Footprint Buy signals on stored contract days.

Reports next-day and 5-day win rate only from real stored data.
With too few contract days/signals it says so plainly instead of
printing a misleading accuracy number.
"""

from django.core.management.base import BaseCommand

from market.footprint_daily import (
    BACKTEST_MIN_DAYS,
    BACKTEST_MIN_SIGNALS,
    DEMAT_SESSIONS,
    TRADE_COST_PCT,
    backtest_footprint,
)


class Command(BaseCommand):
    help = "Backtest Daily Candle Footprint Buy signals (next-day / 5-day)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30,
                            help="Past contract days to test (default 30).")

    def handle(self, *args, **options):
        result = backtest_footprint(max_days=options["days"])
        self.stdout.write(f"Contract days stored: {result['contract_days']}")
        self.stdout.write(f"Buy signals tested: {result['signals']}")
        self.stdout.write(
            f"Simulated trades: {result['trade_samples']} "
            f"(no fill: {result['no_fill']})")
        if result["trade_samples"]:
            self.stdout.write(
                f"Trade simulation (next open, stop/target, "
                f"~{TRADE_COST_PCT}% round-trip costs, "
                f"{DEMAT_SESSIONS}-session demat delay): "
                f"win rate {result['trade_win_rate']}%, "
                f"average {result['avg_trade_pct']}%; "
                f"targets {result['target_hits']}, stops "
                f"{result['stop_hits']}, timeouts {result['timeouts']}")
        else:
            self.stdout.write("Trade simulation: no fillable trades.")
        self.stdout.write(
            f"Next-session close: {result['next_day_win_rate']}% win rate, "
            f"average {result['avg_next_day_pct']}% "
            f"({result['next_day_samples']} samples)")
        self.stdout.write(
            f"Five-session close: {result['five_day_win_rate']}% win rate, "
            f"average {result['avg_five_day_pct']}% "
            f"({result['five_day_samples']} samples)")
        if result.get("reversal_next_day_samples"):
            self.stdout.write(
                f"Reversal Watch next-session close: "
                f"{result['reversal_next_day_win_rate']}% win rate, "
                f"average {result['reversal_avg_next_day_pct']}% "
                f"({result['reversal_next_day_samples']} samples)")
        usable = min(result["next_day_samples"], result["trade_samples"])
        if (result["contract_days"] < BACKTEST_MIN_DAYS
                or usable < BACKTEST_MIN_SIGNALS):
            self.stdout.write(self.style.WARNING(
                "Accuracy is not established: too few usable next-session "
                "and simulated-trade samples. Treat these descriptive "
                "results cautiously and keep importing contract floorsheets."))
            return
        self.stdout.write(
            "Past results do not guarantee future returns.")
