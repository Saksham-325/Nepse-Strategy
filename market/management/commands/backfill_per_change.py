"""Fill DailyPrice.per_change from the open dataset, all symbols.

per_change (exchange % change vs adjusted previous close) is what
lets adjusted-price detection catch small 5-10% bonuses exactly.
Existing candles were imported before the field existed, so run
this once after migrating. Only per_change is written; stored
OHLCV is never touched. Safe to re-run.
"""
import csv
import io
import time
import urllib.error
import urllib.request
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand

from market.models import Company, DailyPrice

DATASET_URL = (
    "https://raw.githubusercontent.com/Aabishkar2/nepse-data/"
    "main/data/company-wise/{symbol}.csv"
)


def parse_decimal(value):
    try:
        if value is None or str(value).strip().lower() in (
                "", "nan", "none", "inf", "-inf", "+inf", "infinity"):
            return None
        number = Decimal(str(value).strip())
        # Dataset contains inf/nan (e.g. per_change when previous
        # close was 0); Decimal('inf') parses but crashes on save.
        return number if number.is_finite() else None
    except InvalidOperation:
        return None


def parse_per_change(value):
    """per_change safe for DailyPrice.per_change (max_digits=8).

    Non-finite or absurd values become None (unknown), never a
    crash; the candle itself is still stored/backfilled around it.
    """
    number = parse_decimal(value)
    if number is None or not (-100 < number < 1000000):
        return None
    return number


class Command(BaseCommand):
    help = "Backfill per_change on stored candles from the dataset"

    def add_arguments(self, parser):
        parser.add_argument(
            "symbol", nargs="?",
            help="Only this symbol, example: HLBSL (default: all)",
        )

    def backfill_one(self, company):
        url = DATASET_URL.format(symbol=company.symbol)
        request = urllib.request.Request(
            url, headers={"User-Agent": "NepseStrategyLab/1.0"}
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            text = response.read().decode("utf-8")

        per_change_by_date = {}
        for row in csv.DictReader(io.StringIO(text)):
            try:
                date = datetime.strptime(
                    row["published_date"].strip(), "%Y-%m-%d"
                ).date()
            except (KeyError, ValueError, AttributeError):
                continue
            value = parse_per_change(row.get("per_change"))
            if value is not None:
                per_change_by_date[date] = value

        rows = list(
            DailyPrice.objects.filter(
                company=company, per_change__isnull=True,
                date__in=per_change_by_date.keys(),
            )
        )
        for price in rows:
            price.per_change = per_change_by_date[price.date]
        DailyPrice.objects.bulk_update(rows, ["per_change"], batch_size=1000)
        return len(rows)

    def handle(self, *args, **options):
        companies = Company.objects.filter(is_active=True).order_by("symbol")
        if options["symbol"]:
            companies = companies.filter(symbol=options["symbol"].upper())
        companies = list(companies)
        total = 0
        failed = []
        for index, company in enumerate(companies, start=1):
            try:
                filled = self.backfill_one(company)
            except (urllib.error.URLError, OSError):
                failed.append(company.symbol)
                continue
            except Exception as exc:  # one bad symbol must not kill
                # the whole 555-symbol run; re-running resumes
                # because only per_change IS NULL rows are filled.
                failed.append(f"{company.symbol} ({exc.__class__.__name__})")
                continue
            total += filled
            if index % 50 == 0 or len(companies) == 1:
                self.stdout.write(
                    f"[{index}/{len(companies)}] {company.symbol}: "
                    f"{filled} candles filled (total {total})"
                )
            time.sleep(0.02)
        self.stdout.write(self.style.SUCCESS(
            f"Done. per_change filled on {total} candles; "
            f"{len(failed)} symbols skipped/failed."
        ))
        if failed:
            self.stdout.write("Skipped/failed: " + ", ".join(failed[:20]))
