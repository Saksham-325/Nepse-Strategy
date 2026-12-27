from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand

from market.models import Company, DailyPrice
from nepsepy import NepseClient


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
    help = "Save today's candles for all stocks from NEPSE"

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            help="Business date YYYY-MM-DD. Default: latest trading day",
        )

    def handle(self, *args, **options):
        client = NepseClient()
        rows = client.today_price_all(business_date=options["date"])

        companies = {company.symbol: company for company in Company.objects.all()}
        prices = []
        skipped_unknown = []
        skipped_bad_data = 0
        business_date = None

        for row in rows:
            symbol = (row.get("symbol") or "").strip().upper()
            company = companies.get(symbol)

            if company is None:
                skipped_unknown.append(symbol)
                continue

            try:
                date = datetime.strptime(
                    row["businessDate"].strip(), "%Y-%m-%d"
                ).date()
            except (KeyError, ValueError, AttributeError):
                skipped_bad_data += 1
                continue

            business_date = date
            open_price = parse_decimal(row.get("openPrice"))
            high_price = parse_decimal(row.get("highPrice"))
            low_price = parse_decimal(row.get("lowPrice"))
            close_price = parse_decimal(row.get("closePrice"))

            if None in (open_price, high_price, low_price, close_price):
                skipped_bad_data += 1
                continue

            prices.append(
                DailyPrice(
                    company=company,
                    date=date,
                    open=open_price,
                    high=high_price,
                    low=low_price,
                    close=close_price,
                    volume=int(row.get("totalTradedQuantity") or 0),
                    per_change=parse_per_change(
                        row.get("percentageChange")
                        or row.get("percentage_change")
                        or row.get("perChange")),
                    turnover=parse_decimal(row.get("totalTradedValue")),
                    source=DailyPrice.Source.NEPSE,
                )
            )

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

        self.stdout.write(
            self.style.SUCCESS(
                f"Daily update done. Date: {business_date}, "
                f"Saved candles: {len(prices)}, "
                f"Unknown symbols skipped: {len(skipped_unknown)}, "
                f"Bad rows skipped: {skipped_bad_data}, "
                f"Total candles in database: {DailyPrice.objects.count()}"
            )
        )

        if skipped_unknown:
            self.stdout.write(
                "Unknown symbols: " + ", ".join(skipped_unknown)
            )