"""Backfill missing trading dates (e.g. 2026-12-29 and 2026-12-31).

Use when daily_update was skipped on some trading days but ran on a
later day, so the chart has 1 Jan data but 29/31 Dec candles are
missing. Example:

    python manage.py backfill_missing_dates --from 2026-12-28 --to 2027-01-01

For every date in the range this command:
1. Checks how many DailyPrice candles (and IndexDailyPrice rows, when
   that model exists) are already stored.
2. Skips dates that are already present, Saturdays (NEPSE weekend)
   and known market holidays.
3. For a missing date, fetches all symbols from the same source
   daily_update uses (nepsepy today_price_all for that business
   date), then falls back to the open per-symbol history dataset
   only for symbols still missing.
4. Inserts ONLY missing (company, date) rows. Existing candles are
   never overwritten, so re-running is safe (idempotent).
5. If index rows are missing and the existing import_index_history
   command is available (daily_update runs it), runs it once and
   reports how many index rows each date gained.
6. Prints one report line per date: inserted / skipped (already
   present) / holiday / weekend / no source data.

Database: with DATABASE_URL set this writes to Neon (live);
without it, to the local SQLite database only.
"""

import csv
import io
import os
import time
import urllib.request
from datetime import date as date_cls
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.core.management import get_commands
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count

from market.models import Company, DailyPrice

DATASET_URL = (
    "https://raw.githubusercontent.com/Aabishkar2/nepse-data/"
    "main/data/company-wise/{symbol}.csv"
)


def parse_decimal(value):
    try:
        if value is None or str(value).strip().lower() in ("", "nan", "none"):
            return None
        return Decimal(str(value).strip().replace(",", ""))
    except InvalidOperation:
        return None


def daterange(start, end):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def present_threshold(counts):
    """A date counts as present when it has a normal number of candles."""
    nonzero = sorted(c for c in counts if c > 0)
    if not nonzero:
        return 1
    typical = nonzero[len(nonzero) // 2]
    return max(1, typical // 5)


def classify(count, threshold, day, holidays):
    """Pure classification used by the report (and unit tests)."""
    if count >= threshold and count > 0:
        return "present"
    if day.weekday() == 5:  # Saturday: NEPSE weekend
        return "weekend"
    if day in holidays:
        return "holiday"
    return "missing"


def fetch_official_rows(day):
    """All symbols' OHLCV for one business date (daily_update source)."""
    from nepsepy import NepseClient

    client = NepseClient()
    return client.today_price_all(business_date=day.isoformat()) or []


def fetch_holidays(years):
    """Known market holidays from nepsepy; empty set on any failure."""
    holidays = set()
    try:
        from nepsepy import NepseClient

        client = NepseClient()
        for year in years:
            for row in client.holidays(year) or []:
                raw = str(row.get("holidayDate") or "").strip()[:10]
                try:
                    holidays.add(datetime.strptime(raw, "%Y-%m-%d").date())
                except ValueError:
                    continue
    except Exception:
        return set()
    return holidays


def fetch_dataset_row(symbol, day):
    """One symbol's candle for `day` from the open dataset, or None."""
    url = DATASET_URL.format(symbol=symbol)
    request = urllib.request.Request(
        url, headers={"User-Agent": "NepseStrategyLab/1.0"}
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode("utf-8")
    for row in csv.DictReader(io.StringIO(text)):
        if (row.get("published_date") or "").strip() != day.isoformat():
            continue
        values = [parse_decimal(row.get(k))
                  for k in ("open", "high", "low", "close")]
        if None in values:
            return None
        volume = parse_decimal(row.get("traded_quantity"))
        return {
            "open": values[0], "high": values[1],
            "low": values[2], "close": values[3],
            "volume": int(volume) if volume is not None else 0,
            "turnover": parse_decimal(row.get("traded_amount")),
            "per_change": parse_decimal(
                row.get("per_change") or row.get("percentage_change")),
        }
    return None


def index_model():
    try:
        from market.models import IndexDailyPrice

        return IndexDailyPrice
    except Exception:
        return None


def counts_by_date(model, start, end):
    return dict(
        model.objects.filter(date__gte=start, date__lte=end)
        .values("date").annotate(n=Count("id"))
        .values_list("date", "n")
    )


class Command(BaseCommand):
    help = "Backfill missing trading dates in a range (idempotent)"

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="from_date",
                            help="Start date YYYY-MM-DD")
        parser.add_argument("--to", dest="to_date",
                            help="End date YYYY-MM-DD (default: today)")
        parser.add_argument("--dry-run", action="store_true",
                            help="Report only, insert nothing")
        parser.add_argument("--no-dataset", action="store_true",
                            help="Skip the per-symbol dataset fallback")
        parser.add_argument("--skip-index", action="store_true",
                            help="Do not run import_index_history for "
                                 "missing index rows")

    # -- one missing stock date -------------------------------------
    def backfill_stock_date(self, day, companies, dry_run, use_dataset):
        existing = set(
            DailyPrice.objects.filter(date=day)
            .values_list("company_id", flat=True)
        )
        fields = {f.name for f in DailyPrice._meta.get_fields()}
        prev_close = {}
        if "per_change" in fields:
            for company_id, close in (
                    DailyPrice.objects.filter(date__lt=day)
                    .order_by("company_id", "-date")
                    .values_list("company_id", "close")):
                prev_close.setdefault(company_id, close)

        def make_price(company, data, source):
            kwargs = {
                "company": company, "date": day,
                "open": data["open"], "high": data["high"],
                "low": data["low"], "close": data["close"],
                "volume": data.get("volume") or 0,
            }
            if "turnover" in fields:
                kwargs["turnover"] = data.get("turnover")
            if "source" in fields:
                kwargs["source"] = source
            if "per_change" in fields:
                pc = data.get("per_change")
                if pc is None and prev_close.get(company.id):
                    pc = ((data["close"] - prev_close[company.id])
                          / prev_close[company.id] * 100)
                kwargs["per_change"] = pc
            return DailyPrice(**kwargs)

        new_prices, filled = [], set()
        official_error = None
        if dry_run:
            return {"inserted": 0, "official": 0, "dataset": 0,
                    "official_rows": 0, "official_error": None,
                    "dry_run": True}
        try:
            rows = fetch_official_rows(day)
        except Exception as error:  # source unreachable: report, continue
            rows, official_error = [], error
        for row in rows:
            symbol = (row.get("symbol") or "").strip().upper()
            company = companies.get(symbol)
            if (company is None or company.id in existing
                    or company.id in filled):
                continue
            row_date = (row.get("businessDate") or "").strip()[:10]
            if row_date and row_date != day.isoformat():
                continue
            values = [parse_decimal(row.get(k)) for k in
                      ("openPrice", "highPrice", "lowPrice", "closePrice")]
            if None in values:
                continue
            volume = parse_decimal(row.get("totalTradedQuantity"))
            new_prices.append(make_price(company, {
                "open": values[0], "high": values[1],
                "low": values[2], "close": values[3],
                "volume": int(volume) if volume is not None else 0,
                "turnover": parse_decimal(row.get("totalTradedValue")),
                "per_change": parse_decimal(
                    row.get("percentageChange") or row.get("perChange")),
            }, getattr(getattr(DailyPrice, "Source", None), "NEPSE", "nepse")))
            filled.add(company.id)

        # Dataset fallback only when the official source confirmed a
        # trading day (returned rows); on a holiday/no-data day this
        # avoids hundreds of useless per-symbol downloads.
        dataset_filled = 0
        if use_dataset and rows:
            still_missing = [c for c in companies.values()
                             if c.id not in existing
                             and c.id not in filled]
            for company in still_missing:
                try:
                    data = fetch_dataset_row(company.symbol, day)
                except Exception:
                    data = None
                if data is not None:
                    new_prices.append(make_price(
                        company, data,
                        getattr(getattr(DailyPrice, "Source", None),
                                "DATASET", "dataset")))
                    dataset_filled += 1
                time.sleep(0.02)

        if new_prices and not dry_run:
            DailyPrice.objects.bulk_create(
                new_prices, batch_size=1000, ignore_conflicts=True)
        return {
            "inserted": len(new_prices),
            "official": len(filled),
            "dataset": dataset_filled,
            "official_rows": len(rows),
            "official_error": official_error,
        }

    def handle(self, *args, **options):
        def parse_date(raw, label):
            try:
                return datetime.strptime(raw, "%Y-%m-%d").date()
            except (TypeError, ValueError):
                raise CommandError(
                    f"{label} must be YYYY-MM-DD, got: {raw!r}")

        end = (parse_date(options["to_date"], "--to")
               if options["to_date"] else date_cls.today())
        start = (parse_date(options["from_date"], "--from")
                 if options["from_date"] else end - timedelta(days=14))
        if start > end:
            raise CommandError("--from must be on or before --to")

        if os.environ.get("DATABASE_URL"):
            self.stdout.write(self.style.WARNING(
                "DATABASE_URL is set: writing to Neon (LIVE) database."))
        else:
            self.stdout.write(
                "DATABASE_URL not set: writing to LOCAL SQLite only "
                "(live site will not change).")
        if options["dry_run"]:
            self.stdout.write("Dry run: nothing will be inserted.")

        companies = {c.symbol: c for c in Company.objects.all()}
        stock_counts = counts_by_date(DailyPrice, start, end)
        # Threshold from a wider window so a fully-missing range still
        # knows what a normal trading day looks like.
        wide = counts_by_date(DailyPrice, start - timedelta(days=60),
                              end + timedelta(days=60))
        threshold = present_threshold(wide.values())
        holidays = fetch_holidays({start.year, end.year})
        idx_model = index_model()
        index_before = {}
        if idx_model:
            try:
                index_before = counts_by_date(idx_model, start, end)
            except Exception as error:
                # e.g. Neon table not migrated yet: report, do not crash.
                self.stdout.write(self.style.WARNING(
                    "Index table not available (" + str(error) + "). "
                    "Run python manage.py migrate against this database "
                    "first, then re-run backfill_missing_dates."))
                idx_model = None

        results = {}
        for day in daterange(start, end):
            count = stock_counts.get(day, 0)
            kind = classify(count, threshold, day, holidays)
            if kind == "present":
                results[day] = ("skipped (already present)", count)
                continue
            if kind in ("weekend", "holiday"):
                results[day] = (kind, count)
                continue
            outcome = self.backfill_stock_date(
                day, companies, options["dry_run"],
                use_dataset=not options["no_dataset"])
            if outcome.get("dry_run"):
                results[day] = ("missing (dry run: would fetch/insert)", count)
            elif outcome["inserted"]:
                results[day] = (
                    f"inserted {outcome['inserted']} candles "
                    f"(official {outcome['official']}, "
                    f"dataset {outcome['dataset']})",
                    count + outcome["inserted"])
            elif outcome["official_error"] is not None:
                results[day] = (
                    "no source data (official fetch failed: "
                    f"{outcome['official_error']})", count)
            else:
                results[day] = (
                    "no source data (possible holiday or source has "
                    "no rows for this date)", count)

        # Index rows: delegate to the existing importer daily_update
        # uses, once, only if some date in range has no index rows.
        index_after = dict(index_before)
        index_note = None
        if idx_model and not options["skip_index"]:
            missing_index = [d for d in daterange(start, end)
                             if d.weekday() != 5
                             and index_before.get(d, 0) == 0]
            if missing_index and not options["dry_run"]:
                if "import_index_history" in get_commands():
                    self.stdout.write(
                        "Index rows missing for "
                        + ", ".join(str(d) for d in missing_index)
                        + "; running import_index_history once...")
                    from django.core.management import call_command

                    try:
                        call_command("import_index_history")
                    except Exception as error:
                        index_note = f"import_index_history failed: {error}"
                    index_after = counts_by_date(idx_model, start, end)
                else:
                    index_note = ("import_index_history command not "
                                  "found; index rows not backfilled")

        self.stdout.write("")
        self.stdout.write(f"Backfill report {start} to {end}:")
        for day in daterange(start, end):
            status, total = results[day]
            line = f"  {day} ({day:%a}): {status}; candles now {total}"
            if idx_model:
                gained = index_after.get(day, 0) - index_before.get(day, 0)
                line += (f"; index rows {index_after.get(day, 0)}"
                         + (f" (+{gained})" if gained else ""))
            self.stdout.write(line)
        if index_note:
            self.stdout.write(self.style.WARNING(index_note))
        self.stdout.write(self.style.SUCCESS(
            "Done. Re-running this command is safe: existing candles "
            "are never overwritten."))
