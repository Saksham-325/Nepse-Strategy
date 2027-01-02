"""Audit footprint delta sign vs candle colour (local contracts).

Usage: python manage.py audit_footprint_delta HDL --days 75
Prints positive/negative delta days split by green/red candle, so a
classification bias (e.g. delta always positive) is visible at once.
"""
from collections import defaultdict
from django.core.management.base import BaseCommand
from market.footprint_sync import summarise_rows
from market.models import Company, DailyPrice, FloorsheetContract

class Command(BaseCommand):
    help = "Audit footprint delta sign vs candle colour for a symbol"
    def add_arguments(self, parser):
        parser.add_argument("symbol")
        parser.add_argument("--days", type=int, default=75)
    def handle(self, *args, **o):
        comp = Company.objects.filter(symbol__iexact=o["symbol"]).first()
        if not comp:
            self.stdout.write(self.style.ERROR("Symbol not found")); return
        dates = list(FloorsheetContract.objects.filter(company=comp)
                     .values_list("date", flat=True).distinct()
                     .order_by("-date")[:o["days"]])[::-1]
        candles = {str(d): (op, cl) for d, op, cl in
                   DailyPrice.objects.filter(company=comp, date__in=dates)
                   .values_list("date", "open", "close")}
        grouped = defaultdict(list)
        for day, cid, pk, qty, rate in (FloorsheetContract.objects
                .filter(company=comp, date__in=dates)
                .values_list("date", "contract_id", "id", "quantity", "rate")
                .iterator(chunk_size=20000)):
            grouped[str(day)].append((cid, pk, qty, rate))
        stats = defaultdict(int)
        for day in map(str, dates):
            if day not in grouped:
                continue
            delta = summarise_rows(grouped[day])["delta"]
            op, cl = candles.get(day, (None, None))
            colour = ("green" if cl is not None and op is not None and cl >= op
                      else "red")
            sign = "positive" if delta > 0 else "negative" if delta < 0 else "zero"
            stats[(colour, sign)] += 1
            self.stdout.write(f"{day} {colour:5s} delta {delta:+,}")
        self.stdout.write(self.style.SUCCESS(
            "Summary: " + ", ".join(f"{c}/{s}={n}" for (c, s), n
                                    in sorted(stats.items()))))
