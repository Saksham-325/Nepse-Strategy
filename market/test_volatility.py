from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Company, DailyPrice


class VolatilityTests(TestCase):
    def setUp(self):
        cache.clear()
        start = date(2026, 1, 1)
        # WILDCO: 10% daily range. CALMCO: 1% range.
        # MFCO: mutual fund, wildest — must be excluded.
        specs = {
            "WILDCO": ("Wild Company Ltd", "Banking", "95", "105"),
            "CALMCO": ("Calm Company Ltd", "Banking", "99.5", "100.5"),
            "MFCO": ("Some Mutual Fund", "Mutual Fund", "80", "120"),
        }
        for symbol, (name, sector, low, high) in specs.items():
            company = Company.objects.create(
                symbol=symbol, name=name, sector=sector)
            DailyPrice.objects.bulk_create([
                DailyPrice(
                    company=company, date=start + timedelta(days=i),
                    open=Decimal("100"), high=Decimal(high),
                    low=Decimal(low), close=Decimal("100"),
                    volume=10000, turnover=Decimal("1000000"))
                for i in range(70)])

    def test_volatility_dashboard(self):
        response = self.client.get(
            reverse("phase1_page", args=["stock-volatility"]))
        self.assertEqual(response.status_code, 200)
        for text in ("WILDCO", "CALMCO", "Median ATR", "Most Volatile",
                     "Volatility Heatmap", "In Squeeze", "Expanding",
                     "ATR (14D)", "Daily Range", "Realised Vol",
                     "Percentile", "State", "Risk", "Data as of",
                     "size positions by volatility"):
            self.assertContains(response, text)
        for removed in ("AI Decision", "Key Level", "Verdict",
                        "Why / Risk", "<th>RSI</th>", "MFCO"):
            self.assertNotContains(response, removed)
        # Wild stock ranks above calm stock.
        body = response.content.decode()
        self.assertLess(body.index("WILDCO"), body.index("CALMCO"))

    def test_volatility_search_and_sort(self):
        response = self.client.get(
            reverse("phase1_page", args=["stock-volatility"]),
            {"q": "CALM", "sort": "percentile"})
        self.assertContains(response, "CALMCO")
        # WILDCO still appears in summary/heatmap; table is filtered.
        self.assertContains(response, "Calm Company Ltd")
