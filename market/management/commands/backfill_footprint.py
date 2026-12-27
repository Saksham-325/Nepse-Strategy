"""Backfill contract-level floorsheet rows for past trading days.

The live NEPSE floorsheet API (nepsepy) only serves the latest day —
it has no date parameter — so past-day footprint cannot come from it.
Past contracts come from the public Hugging Face dataset
``sandil716/Nepse_Floorsheet`` (one Parquet per month), the same
source ``backfill_broker_summaries`` already uses. The dataset can
lag the current month; days it does not have yet are reported
honestly and simply accumulate from daily_update onwards.

Only contract rows are written. Broker summaries and candles are
never touched. Days already stored are skipped, so re-running is
safe. Old contract rows are pruned by ``prune_old_contracts``
(rolling delete: keep the last 60 days).
"""

import urllib.request
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from market.models import Broker, Company, DailyPrice, FloorsheetContract

DATASET_URL = (
    "https://huggingface.co/datasets/sandil716/Nepse_Floorsheet"
    "/resolve/main/data/{year}/{year}-{month:02d}.parquet"
)
COLUMNS = [
    "contract_no", "business_date", "stock_symbol",
    "buyer", "seller", "quantity", "rate", "amount",
]
KEEP_DAYS = 60


def stored_contract_dates():
    return set(
        FloorsheetContract.objects.values_list("date", flat=True).distinct()
    )


def target_trading_days(days):
    """Last ``days`` trading days known from stored daily prices."""
    dates = list(
        DailyPrice.objects.values_list("date", flat=True)
        .distinct().order_by("-date")[:days]
    )
    return sorted(dates)


def missing_dates(target, stored):
    return [d for d in target if d not in stored]


def detect_missing_contract_days(window=60):
    """Price dates (last ``window``) with no contract rows stored.

    Catches a day whose candle was backfilled after the footprint
    backfill ran (e.g. 2026-12-22): that day was invisible to
    target_trading_days at the time, so its contracts never imported.
    """
    price_dates = target_trading_days(window)
    return missing_dates(price_dates, stored_contract_dates())


def parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise CommandError(f"Invalid --date {value!r}; use YYYY-MM-DD.")


def prune_old_contracts(keep_days=KEEP_DAYS, today=None):
    """Rolling delete: remove contract rows older than keep_days.

    Anchored on the latest stored contract date (not wall-clock
    today) so a market holiday gap never deletes recent data.
    Returns (deleted_count, cutoff_date or None).
    """
    latest = (
        FloorsheetContract.objects.order_by("-date")
        .values_list("date", flat=True).first()
    )
    if latest is None:
        return 0, None
    anchor = today or latest
    cutoff = anchor - timedelta(days=keep_days)
    deleted, _ = FloorsheetContract.objects.filter(date__lt=cutoff).delete()
    return deleted, cutoff


class Command(BaseCommand):
    help = (
        "Backfill contract-level floorsheet rows for the last N trading "
        "days (default 10) from the public floorsheet dataset, so past-"
        "day footprint works. Skips days already stored."
    )

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=10)
        parser.add_argument(
            "--date", default="",
            help="Backfill one specific date (YYYY-MM-DD), e.g. a day "
                 "whose candle was filled in later.")
        parser.add_argument(
            "--detect", action="store_true",
            help="Find price dates in the last 60 trading days that "
                 "have no contract rows and backfill those.")
        parser.add_argument(
            "--refresh-cache", action="store_true",
            help="Re-download the month parquet instead of using cache.")
        parser.add_argument("--cache-dir", default="")

    def _download(self, year, month, cache_dir, refresh=False):
        path = cache_dir / f"{year}-{month:02d}.parquet"
        if refresh and path.exists():
            path.unlink()
        if path.exists() and path.stat().st_size > 0:
            self.stdout.write(f"  cache hit: {path.name}")
            return path
        url = DATASET_URL.format(year=year, month=month)
        tmp = path.with_suffix(".parquet.part")
        self.stdout.write(f"  downloading {url}")
        request = urllib.request.Request(
            url, headers={"User-Agent": "nepse-strategy-backfill/1.0"}
        )
        try:
            with urllib.request.urlopen(request) as response, \
                    open(tmp, "wb") as out:
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    out.write(chunk)
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            raise CommandError(
                f"Download failed for {year}-{month:02d}: {exc}. "
                "The dataset may not have this month yet."
            )
        tmp.replace(path)
        return path

    def handle(self, *args, **options):
        if options["date"]:
            target = [parse_date(options["date"])]
            label = f"Footprint backfill for {target[0]}"
        elif options["detect"]:
            target = target_trading_days(60)
            label = "Footprint backfill (detect, last 60 price days)"
        else:
            target = target_trading_days(max(1, options["days"]))
            label = "Footprint backfill"
        if not target:
            self.stdout.write(self.style.WARNING(
                "No daily prices stored yet; run daily_update first."
            ))
            return
        stored = stored_contract_dates()
        missing = missing_dates(target, stored)
        self.stdout.write(
            f"{label}: {len(target)} day(s) "
            f"({target[0]} .. {target[-1]}); already stored: "
            f"{len(target) - len(missing)}, missing: {len(missing)}"
            + (f" -> {', '.join(str(d) for d in missing)}" if missing else "")
            + "."
        )
        if not missing:
            self.stdout.write(self.style.SUCCESS(
                "All target days already have contract data. Nothing to do."
            ))
            return

        try:
            import pyarrow.parquet as pq
        except ImportError:
            raise CommandError("pyarrow is not installed. Run: pip install pyarrow")

        cache_dir = Path(options["cache_dir"]) if options["cache_dir"] else \
            Path(settings.BASE_DIR) / "data_cache" / "floorsheet"
        cache_dir.mkdir(parents=True, exist_ok=True)

        companies = {c.symbol: c for c in Company.objects.all()}
        brokers = {b.code: b for b in Broker.objects.all()}
        wanted = set(missing)
        saved_per_day = Counter()
        months = sorted({(d.year, d.month) for d in missing})

        for year, month in months:
            try:
                path = self._download(year, month, cache_dir, refresh=options["refresh_cache"])
            except CommandError as exc:
                self.stdout.write(self.style.WARNING(str(exc)))
                continue
            parquet = pq.ParquetFile(path)
            for batch in parquet.iter_batches(
                batch_size=65536, columns=COLUMNS
            ):
                rows = [
                    r for r in batch.to_pylist()
                    if r.get("business_date") in wanted
                ]
                if not rows:
                    continue
                # Create any missing companies/brokers in bulk.
                new_symbols = {
                    (r.get("stock_symbol") or "").strip().upper()
                    for r in rows
                } - set(companies)
                new_symbols.discard("")
                if new_symbols:
                    Company.objects.bulk_create(
                        [Company(symbol=s, name=s) for s in new_symbols],
                        ignore_conflicts=True,
                    )
                    companies.update({
                        c.symbol: c for c in Company.objects.filter(
                            symbol__in=new_symbols)
                    })
                new_codes = {
                    str(r[k]) for r in rows for k in ("buyer", "seller")
                    if r.get(k) is not None
                } - set(brokers)
                if new_codes:
                    Broker.objects.bulk_create(
                        [Broker(code=c, name="") for c in new_codes],
                        ignore_conflicts=True,
                    )
                    brokers.update({
                        b.code: b for b in Broker.objects.filter(
                            code__in=new_codes)
                    })
                objects = []
                for r in rows:
                    symbol = (r.get("stock_symbol") or "").strip().upper()
                    if (not symbol or r.get("buyer") is None
                            or r.get("seller") is None
                            or symbol not in companies):
                        continue
                    objects.append(FloorsheetContract(
                        company=companies[symbol],
                        date=r["business_date"],
                        contract_id=str(r.get("contract_no") or "")[:80],
                        buyer_broker=brokers[str(r["buyer"])],
                        seller_broker=brokers[str(r["seller"])],
                        quantity=int(r.get("quantity") or 0),
                        rate=r.get("rate"),
                        amount=r.get("amount"),
                        source="HF sandil716/Nepse_Floorsheet",
                    ))
                    saved_per_day[r["business_date"]] += 1
                if objects:
                    FloorsheetContract.objects.bulk_create(
                        objects, batch_size=2000, ignore_conflicts=True
                    )

        for day in missing:
            count = saved_per_day.get(day, 0)
            if count:
                self.stdout.write(f"  {day}: {count:,} contract rows saved")
            else:
                self.stdout.write(self.style.WARNING(
                    f"  {day}: not in dataset yet (dataset lag, holiday, "
                    "or stale cache — retry with --refresh-cache)"
                ))
        # Refresh the Daily Footprint snapshot so the page loads fast.
        try:
            from market.footprint_daily import refresh_snapshot
            refresh_snapshot()
            self.stdout.write("Daily Footprint snapshot refreshed.")
        except Exception as exc:
            self.stdout.write(self.style.WARNING(
                f"Snapshot refresh failed: {exc}. Run "
                "python manage.py precompute_footprint"))
        total = FloorsheetContract.objects.count()
        self.stdout.write(self.style.SUCCESS(
            f"Backfill done. Contract rows now stored: {total:,} "
            f"across {len(stored_contract_dates())} days."
        ))
