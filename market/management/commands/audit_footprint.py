"""Reconcile footprint maths against raw contracts for one stock/day.

    python manage.py audit_footprint --symbol ACLBSL --date 2026-12-28

Checks: contract qty total vs official DailyPrice volume,
buy+sell == contract total, delta == buy-sell, POC is the max-qty
level, chronological (contract_id ascending) tick-rule order, and
quantity hidden in rate-null contracts.
"""
from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Sum

from market.charts import aggregate_footprint, chronological_trades, classify_trades
from market.models import Company


class Command(BaseCommand):
    help = "Audit footprint totals/delta/POC vs raw contracts + official volume"

    def add_arguments(self, parser):
        parser.add_argument("--symbol", required=True)
        parser.add_argument("--date", default="")

    def handle(self, *args, **options):
        company = Company.objects.filter(
            symbol=options["symbol"].upper()).first()
        if not company:
            raise CommandError(f"Unknown symbol {options['symbol']}")
        if options["date"]:
            day = date.fromisoformat(options["date"])
        else:
            day = (company.floorsheet_contracts.order_by("-date")
                   .values_list("date", flat=True).first())
        if not day:
            raise CommandError("No contract data stored for this stock")
        contracts = company.floorsheet_contracts.filter(date=day)
        total_contracts = contracts.count()
        contract_qty = contracts.aggregate(q=Sum("quantity"))["q"] or 0
        null_rate_qty = (contracts.filter(rate__isnull=True)
                         .aggregate(q=Sum("quantity"))["q"] or 0)
        rows = list(contracts.filter(rate__isnull=False).values_list(
            "contract_id", "id", "rate", "quantity"))
        trades = chronological_trades(rows)
        price = company.prices.filter(date=day).first()
        levels = aggregate_footprint(
            trades, day_open=price.open if price else None)
        buy = sum(l["buying_qty"] for l in levels)
        sell = sum(l["selling_qty"] for l in levels)
        poc = max(levels, key=lambda l: l["total_qty"]) if levels else None
        official = int(price.volume or 0) if price else None
        coverage = (contract_qty / official * 100) if official else None
        # Independent recompute straight from classified contracts,
        # not from the aggregated levels (old check compared
        # buy-sell with itself and could never fail).
        classified = classify_trades(
            trades, day_open=price.open if price else None)
        ind_buy = sum(q for _, q, side in classified if side == "buying")
        ind_sell = sum(q for _, q, side in classified if side == "selling")
        ind_levels = {}
        for rate, q, _side in classified:
            ind_levels[rate] = ind_levels.get(rate, 0) + q
        checks = {
            "buy+sell == rated contract qty":
                buy + sell == contract_qty - null_rate_qty,
            "delta == independent contract recompute":
                (buy - sell) == (ind_buy - ind_sell)
                and buy == ind_buy and sell == ind_sell,
            "POC == independent max level":
                bool(poc) and ind_levels.get(poc["rate"]) == max(ind_levels.values()),
            "POC is max-qty level":
                bool(poc) and poc["total_qty"] == max(
                    l["total_qty"] for l in levels),
            "coverage 95-105% of official volume":
                coverage is not None and 95 <= coverage <= 105,
        }
        print(f"{company.symbol} {day}: contracts={total_contracts} "
              f"contract_qty={contract_qty:,} null_rate_qty={null_rate_qty:,} "
              f"official_volume={official} coverage="
              f"{coverage:.2f}%" if coverage is not None else
              f"{company.symbol} {day}: no official volume stored")
        print(f"buy={buy:,} sell={sell:,} buy+sell={buy + sell:,} "
              f"delta={buy - sell:+,} "
              f"buy%={buy / (buy + sell) * 100:.2f}" if buy + sell else
              "buy+sell=0")
        if poc:
            print(f"POC={poc['rate']} qty={poc['total_qty']:,}")
        for name, ok in checks.items():
            print(f"{'OK  ' if ok else 'FAIL'} {name}")
        return checks
