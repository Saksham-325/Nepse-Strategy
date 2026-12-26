from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Company, DailyPrice


class MarketToppersTests(TestCase):
    def setUp(self):
        cache.clear()
        start = date(2026, 1, 1)
        specs = {"UPCO": (100, 110), "DOWNCO": (100, 90)}
        for symbol, (first, last) in specs.items():
            company = Company.objects.create(
                symbol=symbol, name=f"{symbol} Ltd")
            rows = []
            for i in range(70):
                close = first + (last - first) * i / 69
                volume = 50000 if symbol == "UPCO" else 20000
                rows.append(DailyPrice(
                    company=company, date=start + timedelta(days=i),
                    open=Decimal(str(close - 1)),
                    high=Decimal(str(close + 2)),
                    low=Decimal(str(close - 2)),
                    close=Decimal(str(close)), volume=volume,
                    turnover=Decimal(str(close * volume))))
            DailyPrice.objects.bulk_create(rows)

    def test_toppers_clean_professional_tables(self):
        for slug in ("market-toppers", "top-gainers-losers"):
            response = self.client.get(reverse("phase1_page", args=[slug]))
            self.assertEqual(response.status_code, 200, slug)
            self.assertNotContains(response, "AI Decision")
            self.assertContains(response, "Data as of")
            self.assertContains(response, "Top Gainers")
            self.assertContains(response, "Top Losers")
            self.assertContains(response, "<th>Open</th>")
            self.assertContains(response, "<th>Close</th>")
            self.assertContains(response, "<th>Turnover</th>")
            self.assertContains(response, "UPCO")
            self.assertContains(response, "DOWNCO")
            for removed in ("Sajilo bhasama", "Key Level",
                            "Verdict → Action", "Why / Risk",
                            "<th>RSI</th>", "Vol Ratio"):
                self.assertNotContains(response, removed)
        response = self.client.get(
            reverse("phase1_page", args=["market-toppers"]))
        self.assertContains(response, "Top Turnover")
        self.assertContains(response, "Top Volume")
