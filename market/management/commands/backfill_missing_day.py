"""Backfill one missing trading day's candles for all companies.

Use when daily_update was skipped on a trading day (for example
2026-12-22): that day's candle is missing for every stock.

Source order:
1. Official NEPSE today-price API for that business date
   (one call returns every symbol).
2. Open per-symbol history dataset, only for symbols still
   missing after step 1.

Only missing (company, date) rows are inserted; existing
candles are never overwritten. Safe to re-run.
"""

import csv
import io
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count

from market.models import BrokerDailySummary, Company, DailyPrice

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


def fetch_official_rows(date):
    """All symbols' OHLCV for one business date from NEPSE."""
    from nepsepy import NepseClient

    client = NepseClient()
    return client.today_price_all(business_date=date.isoformat())


def fetch_dataset_row(symbol, date):
    """One symbol's candle for `date` from the open dataset, or None."""
    url = DATASET_URL.format(symbol=symbol)
    request = urllib.request.Request(
        url, headers={"User-Agent": "NepseStrategyLab/1.0"}
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode("utf-8")
    for row in csv.DictReader(io.StringIO(text)):
        if (row.get("published_date") or "").strip() != date.isoformat():
            continue
        values = [parse_decimal(row.get(k)) for k in
                  ("open", "high", "low", "close")]
        if None in values:
            return None
        volume = parse_decimal(row.get("traded_quantity"))
        return {
            "open": values[0], "high": values[1],
            "low": values[2], "close": values[3],
            "volume": int(volume) if volume is not None else 0,
            "per_change": parse_per_change(row.get("per_change")),
            "turnover": parse_decimal(row.get("traded_amount")),
        }
    return None


def detect_missing_days(limit_days=60):
    """Trading days (per broker summaries) with almost no candles."""
    latest = DailyPrice.objects.order_by("-date").values_list(
        "date", flat=True).first()
    if latest is None:
        return []
    start = latest - timedelta(days=limit_days)
    candle_counts = dict(
        DailyPrice.objects.filter(date__gte=start)
        .values("date").annotate(n=Count("id"))
        .values_list("date", "n")
    )
    trading_days = (
        BrokerDailySummary.objects.filter(date__gte=start, date__lte=latest)
        .values_list("date", flat=True).distinct().order_by("date")
    )
    counts = sorted(c for c in candle_counts.values() if c > 0)
    typical = counts[len(counts) // 2] if counts else 0
    threshold = max(10, typical // 5)
    return [d for d in trading_days
            if candle_counts.get(d, 0) < threshold]


class Command(BaseCommand):
    help = "Backfill a missing trading day's candles for all stocks"

    def add_arguments(self, parser):
        parser.add_argument("--date", help="Missing day YYYY-MM-DD")
        parser.add_argument(
            "--detect", action="store_true",
            help="Auto-detect and backfill missing days (last 60 days)",
        )

    def backfill_one_day(self, date):
        companies = {c.symbol: c for c in Company.objects.all()}
        existing = set(
            DailyPrice.objects.filter(date=date)
            .values_list("company_id", flat=True)
        )
        self.stdout.write(
            f"{date}: {len(existing)} candles already stored, "
            f"{len(companies) - len(existing)} companies missing."
        )
        new_prices = []
        filled = set()

        # 1) Official NEPSE rows for that date (all symbols, one call).
        try:
            rows = fetch_official_rows(date) or []
        except Exception as error:
            rows = []
            self.stdout.write(
                f"Official NEPSE fetch failed ({error}); "
                "falling back to dataset."
            )
        for row in rows:
            symbol = (row.get("symbol") or "").strip().upper()
            company = companies.get(symbol)
            if company is None or company.id in existing \
                    or company.id in filled:
                continue
            row_date = (row.get("businessDate") or "").strip()
            if row_date and row_date != date.isoformat():
                continue
            values = [parse_decimal(row.get(k)) for k in
                      ("openPrice", "highPrice", "lowPrice", "closePrice")]
            if None in values:
                continue
            new_prices.append(DailyPrice(
                company=company, date=date,
                open=values[0], high=values[1],
                low=values[2], close=values[3],
                volume=int(row.get("totalTradedQuantity") or 0),
                per_change=parse_per_change(
                    row.get("percentageChange")
                    or row.get("percentage_change")
                    or row.get("perChange")),
                turnover=parse_decimal(row.get("totalTradedValue")),
                source=DailyPrice.Source.NEPSE,
            ))
            filled.add(company.id)
        self.stdout.write(
            f"Official source filled {len(filled)} missing candles."
        )

        # 2) Dataset fallback for symbols still missing.
        still_missing = [
            c for c in companies.values()
            if c.id not in existing and c.id not in filled
        ]
        dataset_filled = 0
        no_data = []
        for index, company in enumerate(still_missing, start=1):
            try:
                data = fetch_dataset_row(company.symbol, date)
            except Exception:
                data = None
            if data is None:
                no_data.append(company.symbol)
            else:
                new_prices.append(DailyPrice(
                    company=company, date=date,
                    source=DailyPrice.Source.DATASET, **data,
                ))
                dataset_filled += 1
            if index % 50 == 0:
                self.stdout.write(
                    f"  dataset check {index}/{len(still_missing)}..."
                )
            time.sleep(0.02)
        if still_missing:
            self.stdout.write(
                f"Dataset filled {dataset_filled} more; "
                f"{len(no_data)} symbols have no {date} data anywhere "
                "(not traded that day, or dataset has no file)."
            )

        if new_prices:
            DailyPrice.objects.bulk_create(
                new_prices, batch_size=1000, ignore_conflicts=True,
            )
        total_now = DailyPrice.objects.filter(date=date).count()
        self.stdout.write(self.style.SUCCESS(
            f"Done {date}: inserted {len(new_prices)} candles, "
            f"total stored for {date} now {total_now}."
        ))
        return len(new_prices)

    def handle(self, *args, **options):
        if options["detect"]:
            missing = detect_missing_days()
            if not missing:
                self.stdout.write(
                    "No missing trading days detected in last 60 days."
                )
                return
            self.stdout.write(
                "Missing days detected: "
                + ", ".join(d.isoformat() for d in missing)
            )
            for date in missing:
                self.backfill_one_day(date)
            return
        if not options["date"]:
            raise CommandError(
                "Give --date YYYY-MM-DD, example: "
                "backfill_missing_day --date 2026-12-22, or --detect"
            )
        try:
            date = datetime.strptime(options["date"], "%Y-%m-%d").date()
        except ValueError:
            raise CommandError("Date must be YYYY-MM-DD")
        self.backfill_one_day(date)
