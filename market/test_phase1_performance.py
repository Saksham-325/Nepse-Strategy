"""Performance regression tests for Phase 1 pages.

Standing rule (Alex, 2026-12-24): every patch must be fast/responsive.
Pages must read precomputed snapshots, never scan candle/broker tables,
and stay within a small query bound regardless of data volume.
"""
import io
from contextlib import redirect_stdout
from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.management import call_command, execute_from_command_line
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import Broker, BrokerDailySummary, Company, DailyPrice, PrecomputedSnapshot
from .phase1 import PAGES, phase1_page, precompute_phase1

MAX_PAGE_QUERIES = 6


class Phase1PerformanceTests(TestCase):
    def setUp(self):
        cache.clear()
        start = date(2026, 1, 1)
        company = Company.objects.create(symbol="PERF", name="Perf Ltd")
        DailyPrice.objects.bulk_create([
            DailyPrice(company=company, date=start + timedelta(days=i),
                       open=Decimal(100 + i), high=Decimal(102 + i),
                       low=Decimal(98 + i), close=Decimal(100 + i),
                       volume=5000, turnover=Decimal(500000))
            for i in range(260)
        ])
        broker = Broker.objects.create(code="58", name="Firm")
        latest = start + timedelta(days=259)
        BrokerDailySummary.objects.bulk_create([
            BrokerDailySummary(
                company=company, broker=broker,
                date=latest - timedelta(days=i), buy_quantity=2000,
                sell_quantity=500, net_quantity=1500,
                buy_amount=Decimal(200000), sell_amount=Decimal(50000),
                net_amount=Decimal(150000), buy_trades=5, sell_trades=1)
            for i in range(30)
        ])

    def test_precompute_stores_snapshots(self):
        result = precompute_phase1()
        self.assertEqual(result["stocks"], 1)
        self.assertEqual(PrecomputedSnapshot.objects.count(), 12)  # snapshot+broker+10 top windows

    def test_every_page_within_query_bound_after_precompute(self):
        precompute_phase1()
        cache.clear()  # cold memory cache: must hit snapshot row only
        for slug in PAGES:
            with CaptureQueriesContext(connection) as ctx:
                self.assertIsNotNone(phase1_page(slug))
            self.assertLessEqual(
                len(ctx), MAX_PAGE_QUERIES,
                f"{slug} used {len(ctx)} queries (bound {MAX_PAGE_QUERIES})")

    def test_stock_page_never_queries_broker_table(self):
        precompute_phase1()
        cache.clear()
        with CaptureQueriesContext(connection) as ctx:
            phase1_page("near-1y-low")
        sql = " ".join(q["sql"] for q in ctx)
        self.assertNotIn("brokerdailysummary", sql.lower().replace("_", ""))

    def test_broker_page_never_queries_price_table(self):
        precompute_phase1()
        cache.clear()
        with CaptureQueriesContext(connection) as ctx:
            phase1_page("broker-favorite")
        sql = " ".join(q["sql"] for q in ctx).lower()
        self.assertNotIn("dailyprice", sql.replace("_", ""))

    def test_precompute_command_via_call_command(self):
        # Regression: handle() returned the result dict, which Django
        # then tried to write to stdout and crashed. It must return a
        # string (carrying the dict as .data for daily_update).
        out = io.StringIO()
        result = call_command("precompute_phase1", stdout=out)
        self.assertIsInstance(result, str)
        self.assertIn("Phase 1 snapshots ready: 1 stocks", out.getvalue())
        self.assertEqual(result.data["stocks"], 1)
        self.assertEqual(PrecomputedSnapshot.objects.count(), 12)  # snapshot+broker+10 top windows

    def test_precompute_command_via_cli(self):
        # Same regression through the real CLI entry point Alex runs:
        # python manage.py precompute_phase1
        out = io.StringIO()
        with redirect_stdout(out):
            execute_from_command_line(["manage.py", "precompute_phase1"])
        self.assertIn("Phase 1 snapshots ready: 1 stocks", out.getvalue())
        self.assertEqual(PrecomputedSnapshot.objects.count(), 12)  # snapshot+broker+10 top windows

    def test_pages_render_fast_path(self):
        precompute_phase1()
        cache.clear()
        for slug in ("market", "broker-favorite", "unusual-volume"):
            response = self.client.get(
                reverse("phase1_page", kwargs={"slug": slug}))
            self.assertEqual(response.status_code, 200)
