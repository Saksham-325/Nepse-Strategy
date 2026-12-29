"""NEPSE/sector charts must be the SAME chart page as a stock chart:
chart_detail.html with volume bars, S/R lines, click-candle footprint
panel (SELLING|BUYING price levels), timeframe buttons, search."""
from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse

from .models import Broker, Company, DailyPrice, FloorsheetContract


class IndexSectorSameChartTests(TestCase):
    def setUp(self):
        self.bank = Company.objects.create(
            symbol="NABIL", name="Nabil Bank Limited", sector="Banking")
        self.hydro = Company.objects.create(
            symbol="UPPER", name="Upper Tamakoshi Hydropower",
            sector="Hydropower")
        self.broker = Broker.objects.create(code="58", name="Test Broker")
        day = date(2026, 11, 2)  # Monday
        self.days = []
        price = 500.0
        while len(self.days) < 60:
            if day.weekday() < 5:
                self.days.append(day)
                for company, base in ((self.bank, price),
                                      (self.hydro, price / 2)):
                    DailyPrice.objects.create(
                        company=company, date=day, open=base,
                        high=base * 1.02, low=base * 0.99,
                        close=base * 1.01, volume=10000, per_change=1.0)
                price *= 1.005
            day += timedelta(days=1)
        self.latest = self.days[-1]
        # Contracts on the latest day: rising rates = buying pressure.
        latest_open = float(DailyPrice.objects.get(
            company=self.bank, date=self.latest).open)
        for i, rate in enumerate(
                latest_open * f for f in (1.0, 1.005, 1.01, 1.015)):
            FloorsheetContract.objects.create(
                company=self.bank, date=self.latest,
                contract_id=str(1000 + i), buyer_broker=self.broker,
                seller_broker=self.broker, quantity=100 * (i + 1),
                rate=rate)

    def test_nepse_chart_is_stock_chart_page(self):
        resp = self.client.get(reverse("market_charts",
                                       kwargs={"slug": "nepse"}))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "market/chart_detail.html")
        # Same UI pieces as the stock chart screenshot.
        for marker in ("footprint-panel", "SELLING", "BUYING",
                       "volumeSeries", "createPriceLine", "Support ",
                       "Resistance ", "tf-btn", "fullscreen-btn",
                       "embeddedCandles", "index-footprint",
                       "10-Day Footprint / Market Overview Table"):
            self.assertContains(resp, marker)
        self.assertTrue(resp.context["is_index"])
        self.assertTrue(resp.context["zones_json"] != "[]")

    def test_sector_chart_is_stock_chart_page(self):
        resp = self.client.get(reverse("market_charts",
                                       kwargs={"slug": "banking"}))
        self.assertTemplateUsed(resp, "market/chart_detail.html")
        self.assertContains(resp, "Banking")
        self.assertContains(resp, "footprint-panel")

    def test_charts_search_opens_index_and_sector(self):
        for query, slug in (("NEPSE", "nepse"), ("Banking", "banking"),
                            ("Hydro", "hydropower")):
            resp = self.client.get(reverse("charts_home"), {"q": query})
            self.assertRedirects(
                resp, reverse("market_charts", kwargs={"slug": slug}),
                fetch_redirect_response=False)
        resp = self.client.get(reverse("chart_detail", args=["Banking"]))
        self.assertRedirects(
            resp, reverse("market_charts", kwargs={"slug": "banking"}),
            fetch_redirect_response=False)

    def test_index_candles_api_shape_and_timeframes(self):
        for timeframe in ("daily", "weekly", "monthly"):
            resp = self.client.get(
                reverse("index_candles_api", kwargs={"slug": "nepse"}),
                {"timeframe": timeframe})
            data = resp.json()
            self.assertTrue(data["candles"])
            candle = data["candles"][-1]
            for key in ("time", "open", "high", "low", "close", "volume"):
                self.assertIn(key, candle)
            self.assertGreater(candle["volume"], 0)

    def test_index_footprint_api_levels(self):
        resp = self.client.get(
            reverse("index_footprint_api", kwargs={"slug": "nepse"}),
            {"date": self.latest.isoformat()})
        data = resp.json()
        self.assertTrue(data["levels"])
        self.assertEqual(data["total_buying"] + data["total_selling"],
                         data["total_qty"])
        self.assertGreater(data["total_buying"], 0)
        for level in data["levels"]:
            for key in ("rate", "selling_qty", "buying_qty",
                        "selling_intensity", "buying_intensity"):
                self.assertIn(key, level)
        # Levels sit near the derived candle, not at stock prices.
        candle = data["candle"]
        for level in data["levels"]:
            self.assertGreater(level["rate"], candle["low"] * 0.9)
            self.assertLess(level["rate"], candle["high"] * 1.1)

    def test_stock_chart_still_works(self):
        resp = self.client.get(reverse("chart_detail", args=["NABIL"]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "footprint-panel")
        self.assertContains(resp, "Adjusted")
