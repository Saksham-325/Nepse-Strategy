from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Company, DailyPrice


class Below180Tests(TestCase):
    def setUp(self):
        cache.clear()
        start = date(2026, 1, 1)
        specs = {
            "DOWNCO": ("Down Company Ltd", "Banking", 200, 105),
            "UPCO": ("Up Company Ltd", "Banking", 100, 195),
            "MFCO": ("Some Mutual Fund", "Mutual Fund", 200, 105),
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

    def test_below_180_clean_professional(self):
        response = self.client.get(
            reverse("phase1_page", args=["below-180d-average"]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "DOWNCO")
        self.assertContains(response, "Current Price")
        self.assertContains(response, "180D Average")
        self.assertContains(response, "Below Average")
        self.assertContains(response, "downtrend risk")
        self.assertContains(response, "Data as of")
        for removed in ("AI Decision", "Key Level", "Verdict",
                        "Why / Risk", "<th>RSI</th>", "Vol Ratio",
                        "MFCO", "UPCO"):
            self.assertNotContains(response, removed)

    def test_below_180_search(self):
        response = self.client.get(
            reverse("phase1_page", args=["below-180d-average"]),
            {"q": "DOWN"})
        self.assertContains(response, "DOWNCO")
