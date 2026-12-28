"""daily_update step 4 must not re-read every candle from Neon."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from market.models import Company, DailyPrice
from market.scanner import load_candles_by_company, scan_ipo_stocks


def make_company(symbol, days, start=date(2025, 1, 1)):
    company = Company.objects.create(
        symbol=symbol, name=f"{symbol} Company", sector="Hydro"
    )
    DailyPrice.objects.bulk_create([
        DailyPrice(
            company=company,
            date=start + timedelta(days=i),
            open=Decimal("100"), high=Decimal("101"),
            low=Decimal("99"), close=Decimal("100"),
            volume=10000, turnover=Decimal("1000000"),
            per_change=Decimal("0"),
        )
        for i in range(days)
    ])
    return company


class ScannerFastTests(TestCase):
    def test_load_returns_only_latest_limit_per_company(self):
        make_company("OLDCO", 400)
        make_company("NEWCO", 30)
        loaded = load_candles_by_company(limit_per_company=50)
        by_symbol = {c.symbol: v for c, v in loaded.items()}
        self.assertEqual(len(by_symbol["OLDCO"]), 50)
        self.assertEqual(len(by_symbol["NEWCO"]), 30)
        # Latest candle kept, oldest dropped.
        self.assertEqual(
            by_symbol["OLDCO"][-1]["date"],
            date(2025, 1, 1) + timedelta(days=399),
        )

    def test_ipo_scan_no_per_company_count_query(self):
        make_company("OLDCO", 400)
        candles = load_candles_by_company(limit_per_company=900)
        with self.assertNumQueries(0):
            results = scan_ipo_stocks(
                candles_by_company=candles, broker_by_company={}
            )
        # >250 stored days: not a new IPO, excluded without queries.
        self.assertEqual(results, [])

    def test_save_predictions_loads_candles_once(self):
        make_company("OLDCO", 30)
        with patch(
            "market.management.commands.save_predictions."
            "load_candles_by_company",
            wraps=load_candles_by_company,
        ) as loader:
            call_command("save_predictions")
        self.assertEqual(loader.call_count, 1)
