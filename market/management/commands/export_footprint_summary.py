"""Export compact footprint summary from LOCAL contracts.

Run locally (DATABASE_URL unset). Writes footprint_summary.json.gz
(symbol,date,levels buy/sell/delta,POC,totals) for last N days.
Then import on Neon with import_footprint_summary. No raw contracts.
"""
import os
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from market.footprint_sync import summarise_rows, write_export
from market.models import Company, FloorsheetContract


class Command(BaseCommand):
    help = "Export compact footprint daily summary (local) to .json.gz"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=75)
        parser.add_argument("--out", default="footprint_summary.json.gz")

    def handle(self, *args, **options):
        if os.environ.get("DATABASE_URL"):
            self.stdout.write(self.style.WARNING(
                "DATABASE_URL is set (Neon/live). Export is meant to "
                "run LOCAL: Remove-Item Env:DATABASE_URL first."))
        dates = list(FloorsheetContract.objects.values_list("date", flat=True)
                     .distinct().order_by("-date")[:options["days"]])
        if not dates:
            self.stdout.write(self.style.WARNING("No contracts stored."))
            return
        symbols = dict(Company.objects.values_list("id", "symbol"))
        grouped = defaultdict(list)
        qs = (FloorsheetContract.objects.filter(date__in=dates)
              .values_list("company_id", "date", "contract_id", "id",
                           "quantity", "rate")
              .iterator(chunk_size=20000))
        n = 0
        for cid_, day, contract_id, pk, qty, rate in qs:
            grouped[(symbols.get(cid_), str(day))].append(
                (contract_id, pk, qty, rate))
            n += 1
        records = []
        for (symbol, day), rows in sorted(grouped.items()):
            if not symbol:
                continue
            records.append({"symbol": symbol, "date": day,
                            **summarise_rows(rows)})
        out = Path(options["out"])
        if not out.is_absolute():
            out = Path(settings.BASE_DIR) / out
        write_export(out, records)
        self.stdout.write(self.style.SUCCESS(
            f"Exported {len(records):,} symbol-days "
            f"({len(dates)} days, {n:,} contracts summarised) -> {out} "
            f"({out.stat().st_size/1024:.0f} KB). "
            "Now set DATABASE_URL and run import_footprint_summary."))
