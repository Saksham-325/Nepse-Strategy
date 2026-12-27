"""Backtest Daily Candle Footprint Buy signals on stored contract days.

Reports next-day and 5-day win rate only from real stored data.
With too few contract days/signals it says so plainly instead of
printing a misleading accuracy number.
"""

from django.core.management.base import BaseCommand

from market.footprint_daily import (
    BACKTEST_MIN_DAYS,
    BACKTEST_MIN_SIGNALS,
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
        if (result["contract_days"] < BACKTEST_MIN_DAYS
                or result["signals"] < BACKTEST_MIN_SIGNALS):
            self.stdout.write(self.style.WARNING(
                "Accuracy: not enough history yet — backtest pending, "
                "do not trade on this alone. Keep importing contract "
                "floorsheet daily (import_floorsheet --save-contracts) "
                "and re-run this command."))
            return
        self.stdout.write(
            f"Next-day: win rate {result['next_day_win_rate']}% "
            f"avg {result['avg_next_day_pct']}% "
            f"({result['next_day_samples']} samples)")
        self.stdout.write(
            f"5-day: win rate {result['five_day_win_rate']}% "
            f"avg {result['avg_five_day_pct']}% "
            f"({result['five_day_samples']} samples)")
        self.stdout.write(
            "Past results do not guarantee future returns.")
