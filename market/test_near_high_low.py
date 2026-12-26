from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Company, DailyPrice


class NearHighLowTests(TestCase):
    def setUp(self):
        cache.clear()
        start = date(2026, 1, 1)
        specs = {
            "LOWCO": ("Low Company Ltd", "Banking", 200, 105),
            "HIGHCO": ("High Company Ltd", "Banking", 100, 195),
            "MFCO": ("Some Mutual Fund", "Mutual Fund", 200, 105),
            "PROMO": ("Promo Promoter Share", "Banking", 200, 105),
            "DEB": ("Some Debenture 2085", "Debenture", 200, 105),
        }
        for symbol, (name, sector, first, last) in specs.items():
            company = Company.objects.create(
                symbol=symbol, name=name, sector=sector)
            rows = []
            for i in range(70):
                close = first + (last - first) * i / 69
                rows.append(DailyPrice(
                    company=company, date=start + timedelta(days=i),
                    open=Decimal(str(close - 1)),
                    high=Decimal(str(close + 2)),
                    low=Decimal(str(close - 2)),
                    close=Decimal(str(close)), volume=30000,
                    turnover=Decimal(str(close * 30000))))
            DailyPrice.objects.bulk_create(rows)

    def test_near_pages_clean_professional(self):
        cases = {
            "near-1y-low": ("LOWCO", "52W Low", "52W High",
                            "Falling knife risk until reversal candle "
                            "plus volume confirmation."),
            "near-1y-high": ("HIGHCO", "52W Low", "52W High",
                             "Resistance rejection risk"),
            "near-alltime-low": ("LOWCO", "1 Year Low", "1 Year High",
                                 "Falling knife risk"),
            "near-alltime-high": ("HIGHCO", "1 Year Low", "1 Year High",
                                  "Resistance rejection risk"),
        }
        for slug, (symbol, low_label, high_label, risk) in cases.items():
            response = self.client.get(reverse("phase1_page", args=[slug]))
            self.assertEqual(response.status_code, 200, slug)
            self.assertContains(response, symbol)
            self.assertContains(response, "Current Price")
            self.assertContains(response, low_label)
            self.assertContains(response, high_label)
            self.assertContains(response, risk)
            self.assertContains(response, "Data as of")
            for removed in ("AI Decision", "After-close only",
                            "After close only", "Cheap alone",
                            "Key Level", "Verdict", "Why / Risk",
                            "<th>RSI</th>", "Vol Ratio", "Volatility",
                            "Stored All-Time Low", "Stored All-Time High",
                            "MFCO", "PROMO", "DEB"):
                self.assertNotContains(response, removed, msg_prefix=slug)
            if slug.startswith("near-alltime"):
                # Selection stays stored-all-time based; History Since
                # stays honest about where our data starts.
                self.assertContains(response, "History Since")

    def test_opposite_extreme_columns_and_sort(self):
        cases = {
            "near-1y-low": "Below 52W High",
            "near-1y-high": "Above 52W Low",
            "near-alltime-low": "Below 1 Year High",
            "near-alltime-high": "Above 1 Year Low",
        }
        for slug, label in cases.items():
            response = self.client.get(
                reverse("phase1_page", args=[slug]), {"sort": "opposite"})
            self.assertEqual(response.status_code, 200, slug)
            self.assertContains(response, label, msg_prefix=slug)
            self.assertContains(response, "Sort: " + label, msg_prefix=slug)
        # LOWCO fell 200 -> 105 (52W high ~202): about 48% below high.
        response = self.client.get(reverse("phase1_page", args=["near-1y-low"]))
        self.assertContains(response, "48.02%")

    def test_search_and_sort(self):
        url = reverse("phase1_page", args=["near-1y-low"])
        response = self.client.get(url, {"q": "LOWCO", "sort": "symbol"})
        self.assertContains(response, "LOWCO")
        response = self.client.get(url, {"q": "ZZZZ"})
        self.assertContains(response, "No matching stocks")
