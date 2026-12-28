"""Broker sections: favourite, heatmap, top, BO-to-BO proxy."""
from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .broker_sections import compute_window
from .models import Broker, BrokerDailySummary, Company, DailyPrice


class BrokerSectionsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.start = date(2026, 1, 1)
        self.comp = Company.objects.create(symbol="FAVCO", name="Fav Co")
        self.mf = Company.objects.create(
            symbol="XYZMF", name="XYZ Mutual Fund", sector="Mutual Fund")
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
            BrokerDailySummary.objects.create(
                company=self.mf, broker=self.b58, date=day,
                buy_quantity=99999, sell_quantity=0, net_quantity=99999,
                buy_amount=Decimal(1), sell_amount=Decimal(0))

    def test_favorite_heatmap_bo_verified(self):
        data = compute_window(20)
        fav = [r for r in data["favorite"] if r["symbol"] == "FAVCO"]
        self.assertEqual(len(fav), 1)  # ONE row per company
        row = fav[0]
        self.assertEqual(row["broker_count"], 2)
        by_broker = {b["broker"]: b for b in row["brokers"]}
        self.assertEqual(by_broker["58"]["net"], 2500 * 20)  # recomputed
        self.assertEqual(by_broker["58"]["avg_buy"], 100.0)
        self.assertEqual(by_broker["99"]["net"], 1000 * 20)
        self.assertEqual(by_broker["99"]["avg_buy"], 100.0)
        self.assertEqual(row["net"], 3500 * 20)  # interested brokers total
        self.assertEqual(row["share"], 35.0)  # of official volume
        c = data["counts"]
        self.assertEqual(c["favorite_pairs"], 2)
        self.assertEqual(c["favorite_companies"], 1)
        self.assertEqual(c["favorite_brokers"], 2)
        self.assertEqual(c["favorite_strong_companies"],
                         len({r["symbol"] for r in data["favorite"]
                              if r["label"] == "Strong Favourite"}))
        self.assertFalse(any(r["symbol"] == "XYZMF"
                             for r in data["favorite"]))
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
             ["Broker Favourite", "official volume", "FAVCO",
              "All Companies", "one row per company",
              "Interested Brokers", "Broker 58", "Broker 99",
              "avg buy", "Strong Favourite Companies"]),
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
