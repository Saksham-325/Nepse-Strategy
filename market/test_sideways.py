from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Company, DailyPrice
from .phase1 import sideways_base


def candles(closes, volumes=None):
    out = []
    for i, close in enumerate(closes):
        out.append({
            # ~5 trading days per week
            "date": date(2025, 1, 1) + timedelta(days=int(i * 7 / 5)),
            "open": close, "high": close + 0.5, "low": close - 0.5,
            "close": close,
            "volume": (volumes[i] if volumes else 10000),
            "per_change": None,
        })
    return out


def range_closes(days, lo=100, hi=120):
    closes = []
    for i in range(days):
        phase = i % 40
        frac = phase / 20 if phase <= 20 else (40 - phase) / 20
        closes.append(lo + (hi - lo) * frac)
    return closes


class SidewaysBaseTests(TestCase):
    """Any duration within the last 1 year shows (Alex 2026-12-27):
    3, 6 and 11 month bases all qualify, labelled by duration bucket."""

    def test_3_month_base_after_trend_included(self):
        # Strong trend down into a ~3 month base: must show, bucket 3-6.
        # (Seeding the band from 100 candles would miss this.)
        trend = [220 - i * 0.9 for i in range(130)]  # 220 -> ~104
        closes = trend + range_closes(65)
        result = sideways_base(candles(closes), volume_ratio=1.0)
        self.assertIsNotNone(result)
        self.assertEqual(result["duration_bucket"], "3-6")
        self.assertGreaterEqual(result["duration_days"], 50)
        self.assertLess(result["duration_days"], 125)
        # Duration score must not overly punish a clean 3-month base.
        self.assertGreaterEqual(result["score"], 50)

    def test_5_month_base_now_included(self):
        # The corrected rule: a 5-6 month base DOES appear now.
        trend = [220 - i * 0.9 for i in range(130)]
        closes = trend + range_closes(110)
        result = sideways_base(candles(closes), volume_ratio=1.0)
        self.assertIsNotNone(result)
        self.assertIn(result["duration_bucket"], ("3-6", "6-9"))

    def test_6_month_base_included(self):
        closes = range_closes(110, lo=190, hi=210) + range_closes(130)
        result = sideways_base(candles(closes), volume_ratio=1.0)
        self.assertIsNotNone(result)
        self.assertEqual(result["duration_bucket"], "6-9")
        self.assertGreaterEqual(result["duration_days"], 125)
        self.assertLess(result["duration_days"], 185)

    def test_11_month_base_included(self):
        closes = range_closes(235)  # ~11 months of trading days
        vols = [20000] * 60 + [10000] * 175
        result = sideways_base(candles(closes, vols), volume_ratio=1.0)
        self.assertIsNotNone(result)
        self.assertEqual(result["duration_bucket"], "9-12")
        self.assertGreaterEqual(result["duration_days"], 185)
        self.assertGreaterEqual(result["duration_months"], 9)
        self.assertLessEqual(result["width_pct"], 45)
        self.assertGreaterEqual(result["touches_top"], 2)
        self.assertGreaterEqual(result["touches_bottom"], 2)
        self.assertLess(result["volume_contraction_ratio"], 1)

    def test_short_base_volume_contraction_adapts(self):
        # Early window must adapt: first-60 vs last-30 on a 65-day base
        # would compare the base mostly with itself.
        vols = [20000] * 22 + [10000] * 43
        result = sideways_base(candles(range_closes(65), vols),
                               volume_ratio=1.0)
        self.assertIsNotNone(result)
        self.assertEqual(result["duration_bucket"], "3-6")
        self.assertLess(result["volume_contraction_ratio"], 0.8)

    def test_trending_excluded(self):
        closes = [100 + i * 0.8 for i in range(240)]
        self.assertIsNone(sideways_base(candles(closes), volume_ratio=1.0))
        closes = [300 - i * 0.8 for i in range(240)]
        self.assertIsNone(sideways_base(candles(closes), volume_ratio=1.0))

    def test_too_short_excluded(self):
        # Under ~50 trading days is not a base yet.
        self.assertIsNone(
            sideways_base(candles(range_closes(40)), volume_ratio=1.0))

    def test_page_shows_all_durations(self):
        cache.clear()
        specs = {
            "LONGCO": range_closes(240),
            "MIDCO": range_closes(110, lo=190, hi=210) + range_closes(130),
            "SHORTCO": [220 - i * 0.9 for i in range(130)]
                       + range_closes(65),
            "TRENDCO": [100 + i * 0.8 for i in range(240)],
        }
        prices = []
        latest = date(2025, 1, 1) + timedelta(days=int(239 * 7 / 5))
        for symbol, closes in specs.items():
            company = Company.objects.create(symbol=symbol,
                                             name=f"{symbol} Ltd")
            for i, close in enumerate(closes):
                # Align every series to end on the same latest date.
                day = latest - timedelta(
                    days=int((len(closes) - 1 - i) * 7 / 5))
                prices.append(DailyPrice(
                    company=company, date=day,
                    open=Decimal(str(close)), high=Decimal(str(close + 0.5)),
                    low=Decimal(str(close - 0.5)), close=Decimal(str(close)),
                    volume=10000, turnover=Decimal("1000000")))
        DailyPrice.objects.bulk_create(prices)
        url = reverse("phase1_page", args=["sideways-detector"])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "LONGCO")
        self.assertContains(response, "MIDCO")
        self.assertContains(response, "SHORTCO")
        self.assertNotContains(response, "TRENDCO")
        self.assertContains(response, "any duration within the last 1 year")
        self.assertContains(response, "3-6 Months")
        self.assertContains(response, "6-9 Months")
        self.assertContains(response, "9-12 Months")
        self.assertContains(response, "3-6 months")
        self.assertContains(response, "Breakout Watch")
        self.assertNotContains(response, "AI Decision")
        # Duration bucket card filters isolate each duration.
        response = self.client.get(url, {"sw_filter": "dur-3-6"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SHORTCO")
        self.assertNotContains(response, "MIDCO")
        self.assertNotContains(response, "LONGCO")
        response = self.client.get(url, {"sw_filter": "dur-6-9"})
        self.assertContains(response, "MIDCO")
        self.assertNotContains(response, "SHORTCO")
        self.assertNotContains(response, "LONGCO")
        response = self.client.get(url, {"sw_filter": "dur-9-12"})
        self.assertContains(response, "LONGCO")
        self.assertNotContains(response, "SHORTCO")
        self.assertNotContains(response, "MIDCO")
        # Status card filter still works.
        response = self.client.get(url, {"sw_filter": "strong"})
        self.assertEqual(response.status_code, 200)
