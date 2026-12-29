"""Precompute Daily Footprint snapshot so the page loads instantly.

Heavy 10-day footprint analysis + accuracy backtest run here once;
the page then reads one stored PrecomputedSnapshot row.
"""

from django.core.management.base import BaseCommand

from market.footprint_daily import refresh_snapshot

from .import_floorsheet import CommandResult


class Command(BaseCommand):
    help = "Precompute Daily Candle Footprint snapshot (fast page load)"

    def handle(self, *args, **options):
        payload = refresh_snapshot(progress=lambda m: self.stdout.write(m))
        return CommandResult(
            f"Daily Footprint snapshot ready: {len(payload['rows'])} stocks, "
            f"{payload['days_available']} of {payload['window']} days, "
            f"latest {payload['day']}. Page now reads precomputed data.",
            {"stocks": len(payload["rows"]),
             "days_available": payload["days_available"]},
        )
