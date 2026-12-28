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
            BrokerDailySummary.objects.create(
                company=self.mf, broker=self.b58, date=day,
                buy_quantity=99999, sell_quantity=0, net_quantity=99999,
                buy_amount=Decimal(1), sell_amount=Decimal(0))

    def test_favorite_heatmap_bo_verified(self):
        data = compute_window(20)
        fav = [r for r in data["favorite"] if r["symbol"] == "FAVCO"]
        self.assertEqual(len(fav), 1)
        self.assertEqual(fav[0]["net"], 2500 * 20)  # recomputed
        self.assertEqual(fav[0]["share"], 25.0)  # of official volume
        self.assertEqual(fav[0]["persistence"], 100.0)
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
             ["Broker Favourite", "official volume", "FAVCO"]),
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
