from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Company, DailyPrice
from .phase1 import load_snapshot


class HomeMarketOverviewTests(TestCase):
    def setUp(self):
        cache.clear()
        start = date(2026, 1, 1)
        # UP rises, DOWN falls, FLAT unchanged on latest day.
        specs = {"UPCO": (100, 110), "DOWNCO": (100, 90),
                 "FLATCO": (100, 100)}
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

    def test_homepage_scanner_ai_section_removed(self):
        response = self.client.get(reverse("dashboard"))
        self.assertNotContains(response, "Scanner &amp; AI Signals")
        self.assertNotContains(response, "🔎 Scanner")
        self.assertNotContains(response, "🤖 AI Signals")
        self.assertNotContains(response, "Open Scanner")
        self.assertNotContains(response, "Open AI Signals")
        self.assertNotContains(response, "Every card below is clickable")
        self.assertContains(
            response,
            "Advances, declines, turnover and volume with a clear "
            "market decision.")
        self.assertNotContains(response, "Breadth verdict")

    def test_market_overview_clean_professional_tables(self):
        response = self.client.get(reverse("phase1_page", args=["market"]))
        self.assertNotContains(response, "AI Decision")
        self.assertNotContains(response, "Wait for confirmation")
        self.assertContains(response, "Breadth Ratio")
        self.assertContains(response, "Advances ÷ Declines")
        self.assertContains(response, "Top Turnover")
        self.assertContains(response, "Top Volume")
        self.assertContains(response, "<th>Open</th>")
        self.assertContains(response, "<th>Close</th>")
        for removed in ("Sajilo bhasama", "Key Level", "Verdict → Action",
                        "Why / Risk", "<th>RSI</th>", "Vol Ratio"):
            self.assertNotContains(response, removed)
        # Clickable breadth cards.
        for direction in ("advances", "declines", "unchanged"):
            self.assertContains(
                response, reverse("market_breadth", args=[direction]))

    def test_breadth_lists_colors_open_close_search_sort(self):
        snap = load_snapshot()
        self.assertTrue(all("open" in s for s in snap["stocks"]))
        up = self.client.get(reverse("market_breadth", args=["advances"]))
        self.assertContains(up, "UPCO")
        self.assertContains(up, 'class="advance"')
        self.assertContains(up, "<th>Open</th>")
        down = self.client.get(
            reverse("market_breadth", args=["declines"]))
        self.assertContains(down, "DOWNCO")
        self.assertContains(down, 'class="decline"')
        flat = self.client.get(
            reverse("market_breadth", args=["unchanged"]))
        self.assertContains(flat, "FLATCO")
        self.assertContains(flat, 'class="unchanged"')
        search = self.client.get(
            reverse("market_breadth", args=["advances"]), {"q": "down"})
        self.assertNotContains(search, "DOWNCO")
        self.assertEqual(self.client.get(
            reverse("market_breadth", args=["nope"])).status_code, 404)
