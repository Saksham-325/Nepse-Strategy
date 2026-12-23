"""Backfill BrokerDailySummary from the public NEPSE floorsheet dataset.

Source: Hugging Face ``sandil716/Nepse_Floorsheet`` — one Parquet file per
month under ``data/YYYY/YYYY-MM.parquet``, one row per executed contract
(business_date, stock_symbol, buyer, seller, quantity, rate, amount).

The command aggregates contracts into daily per-stock per-broker buy/sell
quantity, amount and trade counts and upserts them into
``BrokerDailySummary``.  It is resumable (months already stored are skipped),
idempotent (re-running a month overwrites with identical totals), streams
Parquet in batches (bounded memory) and caches downloads on disk.

Broker flow is clients trading through a broker firm — not broker holding.
"""

import calendar
import urllib.request
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from market.models import Broker, BrokerDailySummary, Company, FloorsheetContract

DATASET_URL = (
    "https://huggingface.co/datasets/sandil716/Nepse_Floorsheet"
    "/resolve/main/data/{year}/{year}-{month:02d}.parquet"
)
COLUMNS = [
    "contract_no", "business_date", "stock_symbol",
    "buyer", "seller", "quantity", "rate", "amount",
]
# A fully stored month normally has >=18 trading days; fewer means the
# month was only partially imported (or is the current month), so redo it.
COMPLETE_MONTH_MIN_DAYS = 18


def month_range(end_year, end_month, months):
    """Return [(year, month), ...] oldest-first ending at end_year/end_month."""
    result = []
    year, month = end_year, end_month
    for _ in range(months):
        result.append((year, month))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return list(reversed(result))


def aggregate_rows(rows):
    """Aggregate contract dicts into summary totals.

    Returns (summary, totals) where summary maps
    (date, symbol, broker_code) -> [buy_qty, sell_qty, buy_amt, sell_amt,
    buy_trades, sell_trades] and totals validates buy == sell == contracts.
    """
    summary = defaultdict(
        lambda: [0, 0, Decimal("0"), Decimal("0"), 0, 0]
    )
    totals = {"contracts": 0, "quantity": 0, "skipped": 0}
    for row in rows:
        symbol = (row.get("stock_symbol") or "").strip().upper()
        day = row.get("business_date")
        buyer = row.get("buyer")
        seller = row.get("seller")
        quantity = int(row.get("quantity") or 0)
        if not symbol or day is None or buyer is None or seller is None \
                or quantity <= 0:
            totals["skipped"] += 1
            continue
        amount = row.get("amount")
        amount = Decimal(str(amount)) if amount is not None else Decimal("0")
        totals["contracts"] += 1
        totals["quantity"] += quantity

        buy = summary[(day, symbol, str(buyer))]
        buy[0] += quantity
        buy[2] += amount
        buy[4] += 1
        sell = summary[(day, symbol, str(seller))]
        sell[1] += quantity
        sell[3] += amount
        sell[5] += 1
    return summary, totals


def validate(summary, totals):
    buy_qty = sum(v[0] for v in summary.values())
    sell_qty = sum(v[1] for v in summary.values())
    if buy_qty != totals["quantity"] or sell_qty != totals["quantity"]:
        raise CommandError(
            f"Validation failed: contract qty={totals['quantity']} "
            f"buy qty={buy_qty} sell qty={sell_qty} (must all be equal)."
        )
    return buy_qty, sell_qty


class Command(BaseCommand):
    help = (
        "Backfill daily broker summaries (default 12 months) from the "
        "Hugging Face NEPSE floorsheet dataset. Resumable and idempotent."
    )

    def add_arguments(self, parser):
        parser.add_argument("--months", type=int, default=12,
                            help="Months to backfill (default 12).")
        parser.add_argument("--end", default="",
                            help="Last month as YYYY-MM (default: current month).")
        parser.add_argument("--cache-dir", default="",
                            help="Download cache (default: <project>/data_cache/floorsheet).")
        parser.add_argument("--dry-run", action="store_true",
                            help="Download and aggregate but write nothing.")
        parser.add_argument("--sample-rows", type=int, default=0,
                            help="Only read N contracts from the first month "
                                 "(implies --dry-run; for a quick test).")
        parser.add_argument("--force", action="store_true",
                            help="Reprocess months even if already stored.")
        parser.add_argument("--contracts-days", type=int, default=0,
                            help="Also store contract-level rows for the last "
                                 "N days (e.g. 60). Large: ~70k rows/day. "
                                 "Default 0 = summaries only.")
        parser.add_argument("--keep-cache", action="store_true",
                            help="Keep downloaded Parquet files (default: keep; "
                                 "flag kept for clarity).")

    # -- download ---------------------------------------------------------
    def _download(self, year, month, cache_dir):
        path = cache_dir / f"{year}-{month:02d}.parquet"
        if path.exists() and path.stat().st_size > 0:
            self.stdout.write(f"  cache hit: {path.name} "
                              f"({path.stat().st_size / 1e6:.1f} MB)")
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
                downloaded = 0
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if downloaded % (5 * 1024 * 1024) < 1024 * 256:
                        self.stdout.write(f"    {downloaded / 1e6:.0f} MB...")
        except Exception as exc:  # network / 404 for a future month
            tmp.unlink(missing_ok=True)
            raise CommandError(f"Download failed for {year}-{month:02d}: {exc}")
        tmp.replace(path)
        self.stdout.write(f"  downloaded {path.name} "
                          f"({path.stat().st_size / 1e6:.1f} MB)")
        return path

    # -- one month --------------------------------------------------------
    def _stored_days(self, year, month):
        return (
            BrokerDailySummary.objects.filter(
                date__year=year, date__month=month
            ).values("date").distinct().count()
        )

    def _process_month(self, path, options, contract_cutoff):
        try:
            import pyarrow.parquet as pq
        except ImportError:
            raise CommandError(
                "pyarrow is not installed. Run: pip install pyarrow"
            )
        parquet = pq.ParquetFile(path)
        sample = options["sample_rows"]
        dry_run = options["dry_run"] or bool(sample)

        companies = {c.symbol: c for c in Company.objects.all()}
        brokers = {b.code: b for b in Broker.objects.all()}
        new_companies, new_brokers = {}, {}

        def company_for(symbol):
            if symbol not in companies and symbol not in new_companies:
                new_companies[symbol] = Company(symbol=symbol, name=symbol)
            return companies.get(symbol) or new_companies[symbol]

        def broker_for(code):
            if code not in brokers and code not in new_brokers:
                new_brokers[code] = Broker(code=code, name="")
            return brokers.get(code) or new_brokers[code]

        summary = defaultdict(lambda: [0, 0, Decimal("0"), Decimal("0"), 0, 0])
        totals = {"contracts": 0, "quantity": 0, "skipped": 0}
        contracts_saved = 0
        seen = 0

        for batch in parquet.iter_batches(batch_size=65536, columns=COLUMNS):
            rows = batch.to_pylist()
            if sample:
                rows = rows[: max(sample - seen, 0)]
            seen += len(rows)

            batch_summary, batch_totals = aggregate_rows(rows)
            for key, values in batch_summary.items():
                target = summary[key]
                for i in range(6):
                    target[i] += values[i]
            for key in totals:
                totals[key] += batch_totals[key]

            if contract_cutoff and not dry_run:
                for row in rows:
                    symbol = (row.get("stock_symbol") or "").strip().upper()
                    if symbol:
                        company_for(symbol)
                    if row.get("buyer") is not None:
                        broker_for(str(row["buyer"]))
                    if row.get("seller") is not None:
                        broker_for(str(row["seller"]))
                self._flush_new(new_companies, new_brokers,
                                companies, brokers)
                contract_rows = []
                for row in rows:
                    day = row.get("business_date")
                    if day is None or day < contract_cutoff:
                        continue
                    symbol = (row.get("stock_symbol") or "").strip().upper()
                    if not symbol or row.get("buyer") is None \
                            or row.get("seller") is None:
                        continue
                    contract_rows.append(FloorsheetContract(
                        company=companies[symbol],
                        date=day,
                        contract_id=str(row.get("contract_no") or "")[:80],
                        buyer_broker=brokers[str(row["buyer"])],
                        seller_broker=brokers[str(row["seller"])],
                        quantity=int(row.get("quantity") or 0),
                        rate=row.get("rate"),
                        amount=row.get("amount"),
                        source="HF sandil716/Nepse_Floorsheet",
                    ))
                if contract_rows:
                    FloorsheetContract.objects.bulk_create(
                        contract_rows, batch_size=2000, ignore_conflicts=True
                    )
                    contracts_saved += len(contract_rows)

            if seen % 500000 < 65536:
                self.stdout.write(f"    contracts read: {seen:,}")
            if sample and seen >= sample:
                break

        buy_qty, sell_qty = validate(summary, totals)
        dates = sorted({key[0] for key in summary})
        self.stdout.write(
            f"  contracts={totals['contracts']:,} qty={totals['quantity']:,} "
            f"buy_qty={buy_qty:,} sell_qty={sell_qty:,} "
            f"skipped={totals['skipped']:,} summary_rows={len(summary):,} "
            f"days={len(dates)}"
            + (f" ({dates[0]}..{dates[-1]})" if dates else "")
        )
        if dry_run:
            self.stdout.write("  dry-run: nothing written.")
            return len(summary), len(dates), contracts_saved

        with transaction.atomic():
            for _day, symbol, code in summary:
                company_for(symbol)
                broker_for(code)
            self._flush_new(new_companies, new_brokers, companies, brokers)
            objects = []
            for (day, symbol, code), v in summary.items():
                objects.append(BrokerDailySummary(
                    company=companies[symbol],
                    broker=brokers[code],
                    date=day,
                    buy_quantity=v[0], sell_quantity=v[1],
                    net_quantity=v[0] - v[1],
                    buy_amount=v[2], sell_amount=v[3],
                    net_amount=v[2] - v[3],
                    buy_trades=v[4], sell_trades=v[5],
                ))
            BrokerDailySummary.objects.bulk_create(
                objects, batch_size=2000, update_conflicts=True,
                unique_fields=["company", "broker", "date"],
                update_fields=[
                    "buy_quantity", "sell_quantity", "net_quantity",
                    "buy_amount", "sell_amount", "net_amount",
                    "buy_trades", "sell_trades",
                ],
            )
        return len(objects), len(dates), contracts_saved

    @staticmethod
    def _flush_new(new_companies, new_brokers, companies, brokers):
        if new_companies:
            Company.objects.bulk_create(
                list(new_companies.values()), ignore_conflicts=True
            )
            companies.update({c.symbol: c for c in Company.objects.filter(
                symbol__in=list(new_companies))})
            new_companies.clear()
        if new_brokers:
            Broker.objects.bulk_create(
                list(new_brokers.values()), ignore_conflicts=True
            )
            brokers.update({b.code: b for b in Broker.objects.filter(
                code__in=list(new_brokers))})
            new_brokers.clear()

    # -- main -------------------------------------------------------------
    def handle(self, *args, **options):
        months = options["months"]
        if months < 1 or months > 48:
            raise CommandError("--months must be between 1 and 48.")
        if options["end"]:
            try:
                end_year, end_month = map(int, options["end"].split("-"))
                date(end_year, end_month, 1)
            except ValueError:
                raise CommandError("--end must look like YYYY-MM, e.g. 2026-12.")
        else:
            today = date.today()
            end_year, end_month = today.year, today.month

        cache_dir = Path(options["cache_dir"]) if options["cache_dir"] else \
            Path(settings.BASE_DIR) / "data_cache" / "floorsheet"
        cache_dir.mkdir(parents=True, exist_ok=True)

        plan = month_range(end_year, end_month, months)
        self.stdout.write(
            f"Backfill plan: {plan[0][0]}-{plan[0][1]:02d} .. "
            f"{plan[-1][0]}-{plan[-1][1]:02d} ({months} months). "
            f"Estimate: ~18 MB download/month, ~1.4M contracts/month, "
            f"~100k summary rows/month."
        )

        contract_cutoff = None
        if options["contracts_days"] > 0:
            last_day = date(end_year, end_month,
                            calendar.monthrange(end_year, end_month)[1])
            contract_cutoff = last_day - timedelta(
                days=options["contracts_days"])
            self.stdout.write(
                f"Contract-level rows will be stored from {contract_cutoff} "
                f"(~70k rows/day — check disk space)."
            )

        total_rows = total_days = total_contracts = 0
        for index, (year, month) in enumerate(plan, 1):
            label = f"[{index}/{months}] {year}-{month:02d}"
            is_last = (year, month) == plan[-1]
            if not options["force"] and not options["sample_rows"] \
                    and not is_last:
                stored = self._stored_days(year, month)
                if stored >= COMPLETE_MONTH_MIN_DAYS:
                    self.stdout.write(
                        f"{label}: already stored ({stored} days), skipping. "
                        f"Use --force to redo."
                    )
                    continue
            self.stdout.write(f"{label}: processing...")
            path = self._download(year, month, cache_dir)
            rows, days, contracts = self._process_month(
                path, options, contract_cutoff)
            total_rows += rows
            total_days += days
            total_contracts += contracts
            if options["sample_rows"]:
                break

        stored_total = BrokerDailySummary.objects.values("date") \
            .distinct().count()
        self.stdout.write(self.style.SUCCESS(
            f"Done. Summary rows written/seen: {total_rows:,}, "
            f"trading days processed: {total_days}, "
            f"contract rows seen for storage: {total_contracts:,}. "
            f"Broker summary days now stored in DB: {stored_total}."
        ))
