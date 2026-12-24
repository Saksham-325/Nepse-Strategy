"""Precompute Phase 1 screener snapshots so pages load instantly."""
from django.core.management.base import BaseCommand

from market.phase1 import precompute_phase1

from .import_floorsheet import CommandResult


class Command(BaseCommand):
    help = "Precompute Phase 1 market/broker screener snapshots"

    def handle(self, *args, **options):
        result = precompute_phase1()
        # Django writes handle()'s return value to stdout, so it must
        # be a string (returning the result dict crashed the CLI with
        # "'dict' object has no attribute 'endswith'"). CommandResult
        # is a str that also carries the dict as .data for callers
        # like daily_update.
        return CommandResult(
            f"Phase 1 snapshots ready: {result['stocks']} stocks, "
            f"{result['broker_days']} broker days. Pages now read "
            "precomputed data (no heavy scans).",
            result,
        )
