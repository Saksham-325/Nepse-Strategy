"""Batched snapshot load must give identical results, and a dropped
Neon connection during save/load must retry instead of killing
precompute_phase1 (SSL closed twice on 2026-12-27)."""
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.db import OperationalError
from django.test import TestCase

from . import phase1
from .models import Company, DailyPrice


def _seed(symbol, base, days=80):
    company = Company.objects.create(
        symbol=symbol, name=f"{symbol} Ltd", sector="Banking")
    latest = date(2026, 12, 23)
    DailyPrice.objects.bulk_create([
        DailyPrice(
            company=company, date=latest - timedelta(days=i),
            open=Decimal(base + i), high=Decimal(base + i + 5),
            low=Decimal(base + i - 5), close=Decimal(base + i),
            volume=10000 + i, turnover=Decimal("1000000"))
        for i in range(days, -1, -1)])
    return company


class BatchedSnapshotTests(TestCase):
    def setUp(self):
        cache.clear()
        for n in range(5):
            _seed(f"CO{n}", 100 + n * 50)

    def test_small_batches_same_result_as_one_batch(self):
        whole = phase1._load_snapshot_uncached()
        with mock.patch.object(phase1, "COMPANY_BATCH", 2):
            batched = phase1._load_snapshot_uncached()
        self.assertEqual(
            [s["symbol"] for s in whole["stocks"]],
            [s["symbol"] for s in batched["stocks"]])
        for a, b in zip(whole["stocks"], batched["stocks"]):
            for key in ("close", "change_pct", "rsi", "atr_pct", "ma180",
                        "alltime_low", "alltime_high", "history_days",
                        "volume_ratio", "vol_percentile"):
                self.assertEqual(a[key], b[key], f"{a['symbol']}.{key}")
        self.assertEqual(whole["market"]["advances"],
                         batched["market"]["advances"])

    def test_save_retries_after_dropped_connection(self):
        real = phase1.PrecomputedSnapshot.objects.update_or_create
        calls = {"n": 0}

        def flaky(**kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OperationalError("SSL connection has been closed")
            return real(**kwargs)

        with mock.patch.object(
                phase1.PrecomputedSnapshot.objects, "update_or_create",
                side_effect=flaky), \
                mock.patch.object(phase1.time, "sleep", lambda s: None):
            phase1._save_snapshot("test-key", "fp", {"stocks": []})
        self.assertEqual(calls["n"], 2)
        self.assertTrue(phase1.PrecomputedSnapshot.objects.filter(
            key="test-key").exists())

    def test_retry_gives_up_after_attempts(self):
        def always_down():
            raise OperationalError("down")

        with mock.patch.object(phase1.time, "sleep", lambda s: None):
            with self.assertRaises(OperationalError):
                phase1._with_retry(always_down, "test", attempts=2)
