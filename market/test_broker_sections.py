"""Broker sections: favourite, heatmap, top, BO-to-BO proxy."""
from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .broker_sections import compute_favorite_window, compute_window
from .models import Broker, BrokerDailySummary, Company, DailyPrice


class BrokerSectionsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.start = date(2026, 1, 1)
        self.comp = Company.objects.create(symbol="FAVCO", name="Fav Co")
        self.mf = Company.objects.create(
            symbol="XYZMF", name="XYZ Mutual Fund", sector="Mutual Fund")
        self.comp2 = Company.objects.create(symbol="SEC2", name="Second Co")
        self.b58 = Broker.objects.create(code="58", name="Naasa")
        self.b34 = Broker.objects.create(code="34", name="Vision")
        self.b99 = Broker.objects.create(code="99", name="Second Buyer")
        for d in range(20):
            day = self.start + timedelta(days=d)
            DailyPrice.objects.create(
                company=self.comp, date=day, open=100, high=101, low=99,
                close=100, volume=10000, per_change=Decimal("0"))
            # Stored net deliberately WRONG: must be ignored.
            BrokerDailySummary.objects.create(
                company=self.comp, broker=self.b58, date=day,
                buy_quantity=3000, sell_quantity=500, net_quantity=-9999,
                buy_amount=Decimal(300000), sell_amount=Decimal(50000))
            BrokerDailySummary.objects.create(
                company=self.comp, broker=self.b34, date=day,
                buy_quantity=500, sell_quantity=3000, net_quantity=9999,
                buy_amount=Decimal(50000), sell_amount=Decimal(300000))
            # Second broker also net-buys FAVCO: same company, second
            # broker-stock pair (pairs != companies).
            BrokerDailySummary.objects.create(
                company=self.comp, broker=self.b99, date=day,
                buy_quantity=1000, sell_quantity=0, net_quantity=0,
                buy_amount=Decimal(100000), sell_amount=Decimal(0))
            DailyPrice.objects.create(
                company=self.comp2, date=day, open=50, high=51, low=49,
                close=50, volume=20000, per_change=Decimal("0"))
            BrokerDailySummary.objects.create(
                company=self.comp2, broker=self.b58, date=day,
                buy_quantity=1000, sell_quantity=0, net_quantity=0,
                buy_amount=Decimal(50000), sell_amount=Decimal(0))
            BrokerDailySummary.objects.create(
                company=self.mf, broker=self.b58, date=day,
                buy_quantity=99999, sell_quantity=0, net_quantity=99999,
                buy_amount=Decimal(1), sell_amount=Decimal(0))

    def test_favorite_heatmap_bo_verified(self):
        data = compute_window(20)
        fav = {r["broker"]: r for r in data["favorite"]}
        # Broker-first: one card per broker, Top 5 ranked 1..5.
        self.assertIn("58", fav)
        self.assertIn("99", fav)
        self.assertNotIn("34", fav)  # net seller: no favourites
        top = fav["58"]["top5"]
        self.assertEqual([t["rank"] for t in top], [1, 2])
        self.assertEqual(top[0]["symbol"], "FAVCO")
        self.assertEqual(top[0]["net"], 2500 * 20)  # recomputed
        self.assertEqual(top[0]["avg_buy"], 100.0)
        self.assertEqual(top[0]["official_volume"], 10000 * 20)
        # Net-buy value: FAVCO (300k-50k)*20=5,000,000;
        # SEC2 50k*20=1,000,000 -> shares 83.33 / 16.67.
        self.assertEqual(top[0]["net_value"], 5000000.0)
        self.assertAlmostEqual(top[0]["share_pct"], 83.33, places=2)
        self.assertAlmostEqual(top[1]["share_pct"], 16.67, places=2)
        self.assertAlmostEqual(
            sum(t["share_pct"] for t in top), 100.0, places=1)
        self.assertEqual(fav["58"]["total_net_value"], 6000000.0)
        self.assertEqual(fav["58"]["stocks_net_bought"], 2)
        self.assertFalse(any(t["symbol"] == "XYZMF"
                             for r in data["favorite"] for t in r["top5"]))
        self.assertEqual(data["counts"]["favorite_brokers"],
                         len(data["favorite"]))
        # Long windows: 360D uses all stored days, same Top 5.
        long = compute_favorite_window(360)
        self.assertEqual(long["days_available"], 20)
        l58 = {r["broker"]: r for r in long["favorite"]}["58"]
        self.assertEqual(l58["top5"][0]["symbol"], "FAVCO")
        heat = {r["broker"]: r for r in data["heatmap"]}
        self.assertGreater(heat["58"]["heat"], 0)
        self.assertLess(heat["34"]["heat"], 0)
        self.assertEqual(data["top_buyers"][0]["broker"], "58")
        self.assertEqual(data["top_sellers"][0]["broker"], "34")
        bo = [r for r in data["bo_proxy"] if r["symbol"] == "FAVCO"]
        self.assertEqual(len(bo), 1)
        self.assertIn("holding data unavailable", bo[0]["label"])

    def test_pages_easy_and_honest(self):
        for url, texts in [
            (reverse("phase1_page", args=["broker-favorite"]),
             ["Broker Favourite", "Top 5 favourite stocks", "FAVCO",
              "Broker 58", "Broker 99", "Share of broker net buying",
              "Avg buy", "360D", "of 2 brokers"]),
            (reverse("broker_heatmap"),
             ["Broker Heatmap", "Buying Heat", "Selling Heat"]),
            (reverse("bo_to_bo"),
             ["BO-to-BO", "Service Coming Soon", "NOT proof"]),
            (reverse("phase1_page", args=["broker-top-buy-sell"]),
             ["Top Buying Brokers", "Top Selling Brokers", "Net Buy"]),
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            body = resp.content.decode()
            for t in texts:
                self.assertIn(t, body, url)
        resp = self.client.get(
            reverse("phase1_page", args=["broker-favorite"]),
            {"window": 360})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Only 20 trading days",
                      resp.content.decode())
