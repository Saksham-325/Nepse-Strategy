"""Broker Zone performance regression tests.

The page used to load every stored summary row into Python for the
market-wide ranking/flow (2.8M rows after the 1-year backfill), taking
over 3 minutes.  These tests pin the query counts so that cannot return:
ranking/flow/agent must stay a handful of aggregate queries no matter how
many companies/days are stored, and repeat loads must hit the cache.
"""
from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.urls import reverse

from .broker import load_multi_day_broker_flow
from .broker_agent import broker_agent_analysis
from .broker_zone import stock_broker_analysis, top_accumulation_stocks
from .models import Broker, BrokerDailySummary, Company, DailyPrice


class BrokerZonePerformanceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.brokers = [
            Broker.objects.create(code=str(i), name=f"Broker {i}")
            for i in (4, 28, 58)
        ]
        self.companies = [
            Company.objects.create(symbol=f"S{i:03d}", name=f"Co {i}")
            for i in range(12)
        ]
        self.nabil = Company.objects.create(symbol="NABIL", name="Nabil Bank")
        start = date(2026, 11, 1)
        rows = []
        for day in range(35):
            d = start + timedelta(days=day)
            for ci, company in enumerate(self.companies + [self.nabil]):
                for bi, broker in enumerate(self.brokers):
                    buy = 1000 + ci * 10 + bi * 100 + day
                    sell = 900 + bi * 50
                    rows.append(BrokerDailySummary(
                        company=company, broker=broker, date=d,
                        buy_quantity=buy, sell_quantity=sell,
                        net_quantity=buy - sell,
                        buy_amount=Decimal(buy * 500),
                        sell_amount=Decimal(sell * 500),
                        net_amount=Decimal((buy - sell) * 500),
                        buy_trades=10, sell_trades=9,
                    ))
        BrokerDailySummary.objects.bulk_create(rows)
        DailyPrice.objects.bulk_create([
            DailyPrice(
                company=self.nabil, date=start + timedelta(days=i),
                open=500, high=505, low=495, close=500 + i, volume=30000,
            )
            for i in range(80)
        ])

    def test_ranking_and_flow_are_few_aggregate_queries(self):
        with CaptureQueriesContext(connection) as ctx:
            ranking = top_accumulation_stocks(days=30, limit=15)
        self.assertLessEqual(len(ctx), 16)
        self.assertTrue(ranking["rows"])
        with CaptureQueriesContext(connection) as ctx:
            flow = load_multi_day_broker_flow(days=30, limit=10)
        self.assertLessEqual(len(ctx), 8)
        self.assertTrue(flow["buyers"])

    def test_repeat_loads_hit_cache(self):
        top_accumulation_stocks(days=30, limit=15)
        load_multi_day_broker_flow(days=30, limit=10)
        broker_agent_analysis(self.nabil, selected_days=30)
        stock_broker_analysis(self.nabil, days=30)
        with CaptureQueriesContext(connection) as ctx:
            top_accumulation_stocks(days=30, limit=15)
            load_multi_day_broker_flow(days=30, limit=10)
            broker_agent_analysis(self.nabil, selected_days=30)
            stock_broker_analysis(self.nabil, days=30)
        # Only cheap fingerprint/latest-date lookups remain.
        self.assertLessEqual(len(ctx), 24)

    def test_new_data_invalidates_cache(self):
        before = stock_broker_analysis(self.nabil, days=1)
        BrokerDailySummary.objects.create(
            company=self.nabil, broker=self.brokers[0],
            date=date(2026, 12, 10), buy_quantity=7777, sell_quantity=0,
            net_quantity=7777, buy_amount=Decimal(7777 * 500),
            sell_amount=0, net_amount=Decimal(7777 * 500),
            buy_trades=5, sell_trades=0,
        )
        after = stock_broker_analysis(self.nabil, days=1)
        self.assertNotEqual(before["total_quantity"], after["total_quantity"])
        self.assertEqual(after["latest_date"], date(2026, 12, 10))

    def test_broker_zone_page_query_count_bounded(self):
        from .broker_accum import precompute_broker_accum
        precompute_broker_accum()  # daily_update does this; page reads snapshot
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(
                reverse("broker_zone"), {"symbol": "NABIL", "days": 30}
            )
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(ctx), 60)
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(
                reverse("broker_zone"), {"symbol": "NABIL", "days": 30}
            )
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(ctx), 30)  # warm cache
