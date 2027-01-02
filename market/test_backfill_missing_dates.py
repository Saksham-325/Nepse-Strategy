"""Synthetic tests for backfill_missing_dates (no network)."""

from datetime import date
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase

from market.management.commands import backfill_missing_dates as cmd
from market.models import Company, DailyPrice


def candle(company, day, close="100"):
    return DailyPrice(company=company, date=day, open=close, high=close,
                      low=close, close=close, volume=10)


class ClassifyTests(TestCase):
    def test_classify(self):
        tue = date(2026, 12, 29)
        sat = date(2027, 1, 2)
        self.assertEqual(cmd.classify(200, 40, tue, set()), "present")
        self.assertEqual(cmd.classify(0, 40, sat, set()), "weekend")
        self.assertEqual(cmd.classify(0, 40, tue, {tue}), "holiday")
        self.assertEqual(cmd.classify(0, 40, tue, set()), "missing")
        self.assertEqual(cmd.present_threshold([0, 0]), 1)
        self.assertEqual(cmd.present_threshold([200, 210, 190]), 40)


class BackfillCommandTests(TestCase):
    def setUp(self):
        self.companies = [
            Company.objects.create(symbol=f"S{i}", name=f"S{i}")
            for i in range(30)
        ]
        # 28 Dec and 1 Jan present (30 candles each); 29/30/31 missing.
        for day in (date(2026, 12, 28), date(2027, 1, 1)):
            DailyPrice.objects.bulk_create(
                [candle(c, day) for c in self.companies])

    def official_rows(self, day):
        if day == date(2026, 12, 30):
            return []  # no source data that day
        return [{
            "symbol": c.symbol, "businessDate": day.isoformat(),
            "openPrice": "101", "highPrice": "105", "lowPrice": "99",
            "closePrice": "103", "totalTradedQuantity": 500,
            "totalTradedValue": "51500", "percentageChange": "3.0",
        } for c in self.companies]

    def run_cmd(self, **kwargs):
        out = StringIO()
        with mock.patch.object(cmd, "fetch_official_rows",
                               side_effect=self.official_rows), \
                mock.patch.object(cmd, "fetch_holidays",
                                  return_value=set()), \
                mock.patch.object(cmd, "fetch_dataset_row",
                                  return_value=None):
            call_command("backfill_missing_dates",
                         "--from", "2026-12-28", "--to", "2027-01-01",
                         stdout=out, **kwargs)
        return out.getvalue()

    def test_inserts_only_missing_and_reports(self):
        output = self.run_cmd()
        for day in (date(2026, 12, 29), date(2026, 12, 31)):
            self.assertEqual(
                DailyPrice.objects.filter(date=day).count(), 30)
        self.assertEqual(
            DailyPrice.objects.filter(date=date(2026, 12, 30)).count(), 0)
        self.assertIn("2026-12-28 (Mon): skipped (already present)",
                      output)
        self.assertIn("2026-12-29 (Tue): inserted 30 candles", output)
        self.assertIn("2026-12-30 (Wed): no source data", output)
        self.assertIn("2026-12-31 (Thu): inserted 30 candles", output)
        self.assertIn("2027-01-01 (Fri): skipped (already present)",
                      output)
        self.assertIn("LOCAL SQLite", output)

    def test_idempotent_and_never_overwrites(self):
        self.run_cmd()
        # Tamper one inserted candle; re-run must not overwrite it.
        price = DailyPrice.objects.get(
            company=self.companies[0], date=date(2026, 12, 29))
        price.close = Decimal("999")
        price.save()
        output = self.run_cmd()
        price.refresh_from_db()
        self.assertEqual(price.close, Decimal("999"))
        self.assertEqual(DailyPrice.objects.count(), 120)
        self.assertIn("2026-12-29 (Tue): skipped (already present)",
                      output)

    def test_dry_run_inserts_nothing(self):
        output = self.run_cmd(dry_run=True)
        self.assertEqual(DailyPrice.objects.count(), 60)
        self.assertIn("Dry run", output)
