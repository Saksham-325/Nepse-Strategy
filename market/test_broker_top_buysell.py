"""Broker Top Buy/Sell windows + top-5 stocks + verdict regression tests."""
import time
from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import Broker, BrokerDailySummary, Company
from .phase1 import TOP_WINDOWS, broker_detail, broker_top_buy_sell, phase1_page, precompute_phase1


class BrokerTopBuySellTests(TestCase):
    def setUp(self):
        cache.clear()
        self.start = date(2026, 1, 1)
        self.companies = [Company.objects.create(symbol=f"S{i}", name=f"Stock {i}")
                          for i in range(7)]
        self.b58 = Broker.objects.create(code="58", name="Naasa")
        self.b34 = Broker.objects.create(code="34", name="Vision")
        rows = []
        for d in range(40):  # 40 stored days: 360D must cap at 40
            day = self.start + timedelta(days=d)
            for i, c in enumerate(self.companies):
                # broker58 heavy buyer net positive; broker34 net seller
                rows.append(BrokerDailySummary(
                    company=c, broker=self.b58, date=day,
                    buy_quantity=1000 - i * 100, sell_quantity=100,
                    net_quantity=900 - i * 100,
                    buy_amount=Decimal(100000), sell_amount=Decimal(10000),
                    net_amount=Decimal(90000)))
                rows.append(BrokerDailySummary(
                    company=c, broker=self.b34, date=day,
                    buy_quantity=50, sell_quantity=800 - i * 50,
                    net_quantity=-750 + i * 50,
                    buy_amount=Decimal(5000), sell_amount=Decimal(80000),
                    net_amount=Decimal(-75000)))
        BrokerDailySummary.objects.bulk_create(rows)

    def test_windows_cap_and_top5_stocks(self):
        for w in TOP_WINDOWS:
            data = broker_top_buy_sell(w)
            self.assertEqual(data["actual_days"], min(w, 40))
            self.assertEqual(data["stored_days"], 40)
            top = data["top_buyers"][0]
            self.assertEqual(top["broker"], "58")
            self.assertEqual(len(top["top_bought"]), 5)
            self.assertEqual(top["top_bought"][0]["symbol"], "S0")
            self.assertEqual(top["top_bought"][0]["buy"],
                             1000 * min(w, 40))
            # Main page: no duplicate data — buyers show bought only,
            # sellers show sold only.
            self.assertEqual(top["top_sold"], [])
            seller = data["top_sellers"][0]
            self.assertEqual(seller["broker"], "34")
            self.assertEqual(seller["top_bought"], [])
            self.assertEqual(seller["top_sold"][0]["symbol"], "S0")

    def test_verdict_not_overwritten_between_tables(self):
        data = broker_top_buy_sell(1)
        buy58 = [r for r in data["top_buyers"] if r["broker"] == "58"][0]
        sell58 = [r for r in data["top_sellers"] if r["broker"] == "58"]
        self.assertEqual(buy58["decision"]["verdict"], "Net Buying")
        self.assertEqual(buy58["net_label"], "Net Buy")
        if sell58:  # same broker in both lists keeps separate verdicts
            self.assertEqual(sell58[0]["decision"]["verdict"],
                             "Heavy Selling, Net Buying")
        sell34 = data["top_sellers"][0]
        self.assertEqual(sell34["decision"]["verdict"], "Net Selling")
        self.assertEqual(sell34["net_label"], "Net Sell")
        self.assertNotIn("buy_amount", buy58)
        self.assertNotIn("sell_amount", buy58)
        self.assertIsNotNone(data["decision"])

    def test_page_renders_windows_and_stock_links_fast(self):
        precompute_phase1()
        cache.clear()
        start = time.time()
        resp = self.client.get(
            reverse("phase1_page", args=["broker-top-buy-sell"]),
            {"window": 360})
        elapsed = time.time() - start
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode()
        for label in ("1D", "7D", "30D", "360D", "Top 5 Bought Stocks",
                      "Top 5 Sold Stocks", "40 trading days",
                      "Net Buy", "Net Sell", "broker-pair",
                      "Data as of:", "/broker/58/"):
            self.assertIn(label, body)
        for banned in ("Buy Amount", "Sell Amount", "Baki Kitta",
                       "Sajilo", "Dherai", "clients ko flow",
                       "Mutual fund stocks exclude", "After-close only"):
            self.assertNotIn(banned, body)
        # Buying left, selling right: buying heading comes first.
        self.assertLess(body.index("Top Buying Brokers"),
                        body.index("Top Selling Brokers"))
        self.assertIn("/stock/S0/", body)
        self.assertLess(elapsed, 2.0)
        with CaptureQueriesContext(connection) as ctx:
            phase1_page("broker-top-buy-sell", window=30)
        self.assertLessEqual(len(ctx), 8)


    def test_mutual_funds_excluded_from_totals_and_top5(self):
        mf = Company.objects.create(
            symbol="NIBLGF", name="NIBL Growth Fund",
            sector="Mutual Fund")
        mf2 = Company.objects.create(
            symbol="XYZMF", name="XYZ Scheme", sector="Mutual Fund")
        day = self.start + timedelta(days=39)
        for company in (mf, mf2):
            BrokerDailySummary.objects.create(
                company=company, broker=self.b58, date=day,
                buy_quantity=999999, sell_quantity=888888,
                net_quantity=111111,
                buy_amount=Decimal(1), sell_amount=Decimal(1),
                net_amount=Decimal(0))
        cache.clear()
        data = broker_top_buy_sell(1)
        top = data["top_buyers"][0]
        self.assertEqual(top["broker"], "58")
        # Mutual-fund kitta must not inflate broker totals.
        self.assertEqual(top["buy"], sum(1000 - i * 100 for i in range(7)))
        symbols = [st["symbol"] for st in top["top_bought"]]
        self.assertNotIn("NIBLGF", symbols)
        self.assertNotIn("XYZMF", symbols)


    def test_broker_detail_page_windows_and_stocks_fast(self):
        detail = broker_detail("58", window=30)
        self.assertEqual(detail["broker"], "58")
        self.assertEqual(len(detail["windows"]), len(TOP_WINDOWS))
        self.assertEqual(detail["selected"]["actual_days"], 30)
        self.assertEqual(detail["top_bought"][0]["symbol"], "S0")
        self.assertTrue(detail["top_sold"])
        cache.clear()
        start = time.time()
        resp = self.client.get(reverse("broker_detail", args=["58"]),
                               {"window": 30})
        self.assertLess(time.time() - start, 2.0)
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode()
        for label in ("Broker 58", "Window Summary", "Remaining Units",
                      "Top Bought Stocks", "Top Sold Stocks",
                      "Net Buy", "Data as of:"):
            self.assertIn(label, body)
        self.assertNotIn("Baki Kitta", body)
        with CaptureQueriesContext(connection) as ctx:
            broker_detail("58", window=30)
        self.assertLessEqual(len(ctx), 4)
        self.assertEqual(
            self.client.get(reverse("broker_detail", args=["999"]))
            .status_code, 404)
