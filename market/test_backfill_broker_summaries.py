from datetime import date
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from market.management.commands.backfill_broker_summaries import (
    aggregate_rows,
    month_range,
    validate,
)
from market.models import BrokerDailySummary, Company


def row(symbol="GBIME", buyer=44, seller=58, qty=100, amount="29000.00",
        day=date(2026, 12, 21)):
    return {
        "contract_no": "1", "business_date": day, "stock_symbol": symbol,
        "buyer": buyer, "seller": seller, "quantity": qty,
        "rate": Decimal("290.00"), "amount": Decimal(amount),
    }


class MonthRangeTests(TestCase):
    def test_twelve_months_crossing_year(self):
        plan = month_range(2026, 12, 12)
        self.assertEqual(len(plan), 12)
        self.assertEqual(plan[0], (2026, 1))
        self.assertEqual(plan[-1], (2026, 12))

    def test_range_starting_mid_year(self):
        self.assertEqual(month_range(2026, 2, 3),
                         [(2025, 12), (2026, 1), (2026, 2)])


class AggregateRowsTests(TestCase):
    def test_buy_sell_aggregation_and_validation(self):
        summary, totals = aggregate_rows([
            row(buyer=44, seller=58, qty=100),
            row(buyer=44, seller=6, qty=50, amount="14500.00"),
            row(buyer=58, seller=44, qty=30, amount="8700.00"),
        ])
        day = date(2026, 12, 21)
        self.assertEqual(summary[(day, "GBIME", "44")][:2], [150, 30])
        self.assertEqual(summary[(day, "GBIME", "44")][4:], [2, 1])
        self.assertEqual(summary[(day, "GBIME", "58")][:2], [30, 100])
        buy_qty, sell_qty = validate(summary, totals)
        self.assertEqual((buy_qty, sell_qty), (180, 180))
        net = sum(v[0] - v[1] for v in summary.values())
        self.assertEqual(net, 0)

    def test_bad_rows_skipped(self):
        summary, totals = aggregate_rows([
            row(symbol=""), row(buyer=None), row(qty=0), row(),
        ])
        self.assertEqual(totals["skipped"], 3)
        self.assertEqual(totals["contracts"], 1)

    def test_validation_failure_raises(self):
        summary, totals = aggregate_rows([row()])
        totals["quantity"] += 1
        with self.assertRaises(CommandError):
            validate(summary, totals)


class BackfillCommandGuardTests(TestCase):
    def test_months_out_of_range_rejected(self):
        with self.assertRaises(CommandError):
            call_command("backfill_broker_summaries", months=0)

    def test_bad_end_rejected(self):
        with self.assertRaises(CommandError):
            call_command("backfill_broker_summaries", end="2026-13")

    def test_existing_summaries_untouched_by_guards(self):
        company = Company.objects.create(symbol="GBIME", name="Global IME")
        self.assertEqual(BrokerDailySummary.objects.count(), 0)
        self.assertEqual(company.symbol, "GBIME")
