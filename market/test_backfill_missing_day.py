from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from market.models import Broker, BrokerDailySummary, Company, DailyPrice

CMD = "market.management.commands.backfill_missing_day"
DAY = date(2026, 12, 22)


def official_row(symbol, close="510"):
    return {
        "symbol": symbol, "businessDate": "2026-12-22",
        "openPrice": "500", "highPrice": "520",
        "lowPrice": "495", "closePrice": close,
        "totalTradedQuantity": 1000, "totalTradedValue": "505000",
    }


class BackfillMissingDayTests(TestCase):
    def setUp(self):
        self.a = Company.objects.create(symbol="AAA", name="A")
        self.b = Company.objects.create(symbol="BBB", name="B")
        self.c = Company.objects.create(symbol="CCC", name="C")

    def run_cmd(self, official, dataset=None):
        out = StringIO()
        with patch(f"{CMD}.fetch_official_rows", return_value=official), \
                patch(f"{CMD}.fetch_dataset_row",
                      side_effect=dataset or (lambda s, d: None)):
            call_command("backfill_missing_day",
                         date="2026-12-22", stdout=out)
        return out.getvalue()

    def test_fills_all_from_official(self):
        out = self.run_cmd([official_row("AAA"), official_row("BBB"),
                            official_row("CCC")])
        self.assertEqual(DailyPrice.objects.filter(date=DAY).count(), 3)
        self.assertIn("inserted 3", out)
        price = DailyPrice.objects.get(company=self.a, date=DAY)
        self.assertEqual(price.close, Decimal("510"))
        self.assertEqual(price.source, DailyPrice.Source.NEPSE)

    def test_never_overwrites_existing(self):
        DailyPrice.objects.create(
            company=self.a, date=DAY, open=1, high=1, low=1, close=999)
        self.run_cmd([official_row("AAA"), official_row("BBB")])
        self.assertEqual(
            DailyPrice.objects.get(company=self.a, date=DAY).close,
            Decimal("999"))
        self.assertEqual(DailyPrice.objects.filter(date=DAY).count(), 2)

    def test_dataset_fallback_for_still_missing(self):
        def dataset(symbol, day):
            if symbol == "CCC":
                return {"open": Decimal("10"), "high": Decimal("12"),
                        "low": Decimal("9"), "close": Decimal("11"),
                        "volume": 50, "turnover": Decimal("550")}
            return None
        out = self.run_cmd([official_row("AAA")], dataset)
        self.assertEqual(DailyPrice.objects.filter(date=DAY).count(), 2)
        self.assertEqual(
            DailyPrice.objects.get(company=self.c, date=DAY).source,
            DailyPrice.Source.DATASET)
        self.assertIn("Dataset filled 1", out)

    def test_official_failure_falls_back(self):
        out = StringIO()
        with patch(f"{CMD}.fetch_official_rows",
                   side_effect=RuntimeError("down")), \
                patch(f"{CMD}.fetch_dataset_row",
                      return_value=None):
            call_command("backfill_missing_day",
                         date="2026-12-22", stdout=out)
        self.assertIn("falling back to dataset", out.getvalue())
        self.assertEqual(DailyPrice.objects.filter(date=DAY).count(), 0)

    def test_idempotent_rerun(self):
        rows = [official_row("AAA"), official_row("BBB")]
        self.run_cmd(rows)
        out = self.run_cmd(rows)
        self.assertEqual(DailyPrice.objects.filter(date=DAY).count(), 2)
        self.assertIn("inserted 0", out)

    def test_detect_finds_missing_day(self):
        broker = Broker.objects.create(code=1, name="B1")
        for day in (date(2026, 12, 21), DAY, date(2026, 12, 23)):
            BrokerDailySummary.objects.create(
                broker=broker, company=self.a, date=day)
        for company in (self.a, self.b, self.c):
            for day in (date(2026, 12, 21), date(2026, 12, 23)):
                DailyPrice.objects.create(
                    company=company, date=day,
                    open=1, high=1, low=1, close=1)
        out = StringIO()
        with patch(f"{CMD}.fetch_official_rows",
                   return_value=[official_row("AAA"),
                                 official_row("BBB"),
                                 official_row("CCC")]), \
                patch(f"{CMD}.fetch_dataset_row", return_value=None):
            call_command("backfill_missing_day", detect=True, stdout=out)
        self.assertIn("2026-12-22", out.getvalue())
        self.assertEqual(DailyPrice.objects.filter(date=DAY).count(), 3)
