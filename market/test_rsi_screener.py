from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Company, DailyPrice


class RsiScreenerTests(TestCase):
    def setUp(self):
        cache.clear()
        start = date(2026, 1, 1)
        # UPCO rises every day (RSI ~100), DOWNCO falls every day
        # (RSI ~0), FLATCO flat (RSI ~50, neither side), MFCO is a
        # mutual fund rising fast - must be excluded.
        specs = {
            "UPCO": ("Up Company Ltd", "Banking", 100, 2),
            "DOWNCO": ("Down Company Ltd", "Banking", 300, -2),
            "FLATCO": ("Flat Company Ltd", "Banking", 100, 0),
            "MFCO": ("Some Mutual Fund", "Mutual Fund", 100, 2),
        }
        for symbol, (name, sector, base, step) in specs.items():
            company = Company.objects.create(
                symbol=symbol, name=name, sector=sector)
            rows = []
            for i in range(70):
                close = base + step * i
                rows.append(DailyPrice(
                    company=company, date=start + timedelta(days=i),
                    open=Decimal(str(close)), high=Decimal(str(close + 1)),
                    low=Decimal(str(close - 1)), close=Decimal(str(close)),
                    volume=10000, turnover=Decimal(str(close * 10000))))
            DailyPrice.objects.bulk_create(rows)

    def test_two_panel_overbought_left_oversold_right(self):
        response = self.client.get(
            reverse("phase1_page", args=["rsi-screener"]))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertContains(response, "Overbought Stocks")
        self.assertContains(response, "Oversold Stocks")
        self.assertContains(response, "RSI above 70")
        self.assertContains(response, "RSI below 30")
        self.assertContains(response, "Data as of")
        self.assertContains(response, "RSI(14) measures momentum")
        self.assertContains(response, "can keep rising")
        # Left panel before right panel; UPCO in overbought,
        # DOWNCO in oversold.
        self.assertLess(content.index("Overbought Stocks"),
                        content.index("Oversold Stocks"))
        self.assertLess(content.index("UPCO"),
                        content.index("Oversold Stocks"))
        self.assertGreater(content.index("DOWNCO"),
                           content.index("Oversold Stocks"))
        for absent in ("AI Decision", "Verdict", "Why / Risk",
                       "FLATCO", "MFCO"):
            self.assertNotContains(response, absent)

    def test_search_filters_both_panels(self):
        response = self.client.get(
            reverse("phase1_page", args=["rsi-screener"]), {"q": "DOWN"})
        self.assertContains(response, "DOWNCO")
        self.assertNotContains(response, "UPCO")
