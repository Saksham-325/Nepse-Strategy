from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Broker, BrokerDailySummary, Company, DailyPrice
from .phase1 import PAGES, broker_features, load_snapshot, phase1_page


class Phase1Tests(TestCase):
    def setUp(self):
        cache.clear()
        self.start = date(2026, 1, 1)
        self.companies = {}
        # LOWCO falls to near low, HIGHCO rises to near high, BASECO sideways.
        specs = {
            "LOWCO": (500, 200), "HIGHCO": (200, 500), "BASECO": (300, 305),
        }
        prices = []
        for symbol, (first, last) in specs.items():
            company = Company.objects.create(symbol=symbol, name=f"{symbol} Ltd")
            self.companies[symbol] = company
            for i in range(260):
                close = first + (last - first) * i / 259
                if symbol == "BASECO":
                    close = 300 + (5 if i % 2 else -5)
                volume = 10000 if i == 259 else 2000
                prices.append(DailyPrice(
                    company=company, date=self.start + timedelta(days=i),
                    open=Decimal(str(close)), high=Decimal(str(close + 2)),
                    low=Decimal(str(close - 2)), close=Decimal(str(close)),
                    volume=volume, turnover=Decimal(str(close * volume)),
                ))
        DailyPrice.objects.bulk_create(prices)
        self.broker = Broker.objects.create(code="58", name="Test Firm")
        self.seller = Broker.objects.create(code="99", name="Seller Firm")
        rows = []
        latest = self.start + timedelta(days=259)
        for i in range(30):
            day = latest - timedelta(days=29 - i)
            # Broker 58 persistently net buys HIGHCO; entry flip on BASECO.
            rows.append(BrokerDailySummary(
                company=self.companies["HIGHCO"], broker=self.broker, date=day,
                buy_quantity=2000, sell_quantity=500, net_quantity=1500,
                buy_amount=Decimal("1000000"), sell_amount=Decimal("250000"),
                net_amount=Decimal("750000"), buy_trades=10, sell_trades=2))
            rows.append(BrokerDailySummary(
                company=self.companies["HIGHCO"], broker=self.seller, date=day,
                buy_quantity=500, sell_quantity=2000, net_quantity=-1500,
                buy_amount=Decimal("250000"), sell_amount=Decimal("1000000"),
                net_amount=Decimal("-750000"), buy_trades=2, sell_trades=10))
            net = 2000 if i >= 25 else -200
            rows.append(BrokerDailySummary(
                company=self.companies["BASECO"], broker=self.broker, date=day,
                buy_quantity=max(net, 0), sell_quantity=max(-net, 0),
                net_quantity=net, buy_amount=Decimal("0"),
                sell_amount=Decimal("0"), net_amount=Decimal("0"),
                buy_trades=5, sell_trades=1))
        BrokerDailySummary.objects.bulk_create(rows)

    def test_snapshot_metrics_and_market_decision(self):
        snap = load_snapshot()
        self.assertEqual(len(snap["stocks"]), 3)
        self.assertIn("decision", snap["market"])
        by_symbol = {s["symbol"]: s for s in snap["stocks"]}
        self.assertLess(by_symbol["LOWCO"]["year_low_dist_pct"], 10)
        self.assertLess(by_symbol["HIGHCO"]["year_high_dist_pct"], 10)
        self.assertIsNotNone(by_symbol["BASECO"]["sideways_score"])
        self.assertGreater(by_symbol["HIGHCO"]["volume_ratio"], 2)

    def test_broker_features_favorite_entry_top(self):
        feats = broker_features()
        self.assertTrue(any(
            r["symbol"] == "HIGHCO" and r["broker"] == "58"
            for r in feats["favorite"]))
        self.assertTrue(any(
            r["symbol"] == "BASECO" for r in feats["entry"]))
        self.assertEqual(feats["top_buyers"][0]["broker"], "58")

    def test_all_phase1_pages_render_with_decision(self):
        for slug in PAGES:
            response = self.client.get(reverse("phase1_page", args=[slug]))
            self.assertEqual(response.status_code, 200, slug)
            if slug in ("market", "market-toppers", "top-gainers-losers",
                        "near-1y-low", "near-1y-high",
                        "near-alltime-low", "near-alltime-high",
                        "below-180d-average", "unusual-volume", "stock-volatility",
                        "circuit-counts", "rsi-screener", "support-resistance",
                        "sideways-detector",
                        "breakout-breakdown"):
                # These pages have no AI Decision box by design.
                self.assertNotContains(response, "AI Decision")
            else:
                self.assertContains(response, "AI Decision")
            if slug == "circuit-counts":
                # Live-market service, not connected yet: coming-soon
                # page with no data and no fake numbers.
                self.assertContains(response, "Service Coming Soon")
            else:
                self.assertContains(response, "Data as of")

    def test_unknown_page_404_and_dashboard_menu(self):
        self.assertEqual(
            self.client.get(reverse("phase1_page", args=["nope"])).status_code,
            404)
        response = self.client.get(reverse("dashboard"))
        for label in ("Market Information", "Premium Services",
                      "Broker Favorite", "Near 1 Year Low"):
            self.assertContains(response, label)

    def test_cache_second_load_fast_path(self):
        first = phase1_page("market")
        second = phase1_page("market")
        self.assertEqual(first["latest_date"], second["latest_date"])
