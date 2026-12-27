import csv
import io
import time
import urllib.error
import urllib.request
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Max, Min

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


def parse_int(value):
    number = parse_decimal(value)
    if number is None:
        return 0
    return int(number)


class Command(BaseCommand):
    help = "Import old daily price history from the open dataset"

    def add_arguments(self, parser):
        parser.add_argument(
            "symbol", nargs="?", help="Stock symbol, example: NABIL"
        )
        parser.add_argument(
            "--short-history", type=int, metavar="DAYS",
            help="Backfill companies with fewer than DAYS stored candles "
                 "(fixes all-time extremes for recent listings)",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            help="Import history for all companies",
        )

    def import_one(self, company):
        url = DATASET_URL.format(symbol=company.symbol)
        request = urllib.request.Request(
            url, headers={"User-Agent": "NepseStrategyLab/1.0"}
        )

        with urllib.request.urlopen(request, timeout=60) as response:
            text = response.read().decode("utf-8")

        reader = csv.DictReader(io.StringIO(text))
        prices_by_date = {}
        skipped = 0

        for row in reader:
            try:
                date = datetime.strptime(
                    row["published_date"].strip(), "%Y-%m-%d"
                ).date()
            except (KeyError, ValueError, AttributeError):
                skipped += 1
                continue

            open_price = parse_decimal(row.get("open"))
            high_price = parse_decimal(row.get("high"))
            low_price = parse_decimal(row.get("low"))
            close_price = parse_decimal(row.get("close"))

            if None in (open_price, high_price, low_price, close_price):
                skipped += 1
                continue

            # Never store mistaken candles: prices must be positive and
            # high/low must bracket open/close.
            if (min(open_price, high_price, low_price, close_price) <= 0
                    or high_price < max(open_price, close_price, low_price)
                    or low_price > min(open_price, close_price, high_price)):
                skipped += 1
                continue
            prices_by_date[date] = DailyPrice(
                company=company,
                date=date,
                open=open_price,
                high=high_price,
                low=low_price,
                close=close_price,
                volume=parse_int(row.get("traded_quantity")),
                per_change=parse_per_change(row.get("per_change")),
                turnover=parse_decimal(row.get("traded_amount")),
                source=DailyPrice.Source.DATASET,
            )

        prices = list(prices_by_date.values())

        DailyPrice.objects.bulk_create(
            prices,
            batch_size=1000,
            update_conflicts=True,
            unique_fields=["company", "date"],
            update_fields=[
                "open",
                "high",
                "low",
                "close",
                "volume",
                "per_change",
                "turnover",
                "source",
            ],
        )

        return len(prices), skipped

    def handle(self, *args, **options):
        if options.get("short_history"):
            companies = [
                c for c in Company.objects.filter(is_active=True)
                .annotate(n=Count("prices"))
                if c.n < options["short_history"]
            ]
            self.stdout.write(
                f"{len(companies)} companies under "
                f"{options['short_history']} stored candles")
            for company in companies:
                try:
                    rows, skipped = self.import_one(company)
                    dates = company.prices.aggregate(
                        first=Min("date"), last=Max("date"))
                    self.stdout.write(
                        f"{company.symbol}: dataset {rows} rows "
                        f"({skipped} invalid skipped), stored "
                        f"{company.prices.count()} candles "
                        f"{dates['first']}..{dates['last']}")
                except Exception as error:
                    self.stdout.write(
                        f"{company.symbol}: no dataset history ({error}); "
                        "stored history stays short - label stays honest")
                time.sleep(0.05)
            return
        if options["all"]:
            companies = list(Company.objects.filter(is_active=True))
            success = 0
            failed = []

            for index, company in enumerate(companies, start=1):
                try:
                    rows, skipped = self.import_one(company)
                    success += 1
                    self.stdout.write(
                        f"[{index}/{len(companies)}] {company.symbol}: "
                        f"{rows} candles"
                    )
                except urllib.error.HTTPError:
                    failed.append(company.symbol)
                    self.stdout.write(
                        f"[{index}/{len(companies)}] {company.symbol}: "
                        "no dataset file, skipped"
                    )
                except Exception as error:
                    failed.append(company.symbol)
                    self.stdout.write(
                        f"[{index}/{len(companies)}] {company.symbol}: "
                        f"failed ({error})"
                    )

                time.sleep(0.05)

            self.stdout.write(
                self.style.SUCCESS(
                    f"ALL DONE. Success: {success}, Failed/skipped: "
                    f"{len(failed)}, Total candles in database: "
                    f"{DailyPrice.objects.count()}"
                )
            )
            if failed:
                self.stdout.write("Failed symbols: " + ", ".join(failed))
            return

        if not options["symbol"]:
            raise CommandError(
                "Give one symbol, example: import_history NABIL, "
                "or use --all"
            )

        symbol = options["symbol"].strip().upper()

        try:
            company = Company.objects.get(symbol=symbol)
        except Company.DoesNotExist:
            raise CommandError(f"{symbol} not found. Run import_companies first.")

        rows, skipped = self.import_one(company)
        dates = company.prices.aggregate(first=Min("date"), last=Max("date"))

        self.stdout.write(
            self.style.SUCCESS(
                f"Done {symbol}. Unique rows: {rows}, Skipped: {skipped}, "
                f"Total candles in database: {company.prices.count()}, "
                f"First date: {dates['first']}, Last date: {dates['last']}"
            )
        )