from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .adjusted import adjusted_candles
from .breakout import breakout_events
from .models import Company, DailyPrice


def candles(closes, volumes=None, highs=None, lows=None):
    out = []
    for i, close in enumerate(closes):
        out.append({
            "date": date(2025, 1, 1) + timedelta(days=int(i * 7 / 5)),
            "open": close,
            "high": highs[i] if highs else close + 0.5,
            "low": lows[i] if lows else close - 0.5,
            "close": close,
            "volume": volumes[i] if volumes else 10000,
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


class BreakoutLogicTests(TestCase):
    def test_250d_breakout_with_volume_confirmation(self):
        closes = range_closes(260) + [126]
        vols = [10000] * 260 + [30000]
        bo, bd = breakout_events(candles(closes, vols))
        self.assertIsNotNone(bo)
        self.assertEqual(bo["window"], 250)
        self.assertIn(20, bo["windows_broken"])
        self.assertEqual(bo["status"], "Fresh")
        self.assertEqual(bo["volume_label"], "Confirmed")
        self.assertGreaterEqual(bo["score"], 70)
        self.assertIsNone(bd)

    def test_60d_only_when_history_short(self):
        # 90 candles: a 120D/250D label would be a lie, 60D is exact.
        closes = range_closes(89) + [126]
        bo, _ = breakout_events(candles(closes))
        self.assertIsNotNone(bo)
        self.assertEqual(bo["window"], 60)

    def test_false_breakout_closed_back_inside(self):
        closes = range_closes(130) + [126, 124, 118]
        bo, _ = breakout_events(candles(closes))
        self.assertIsNotNone(bo)
        self.assertEqual(bo["status"], "False Breakout")
        self.assertLessEqual(bo["score"], 35)
        self.assertIn("Avoid", bo["action"])

    def test_retest_holding(self):
        closes = range_closes(130) + [126, 121.5, 123]
        lows = [c - 0.5 for c in closes]
        lows[-2] = 120.8  # dipped to the level, closed back above
        bo, _ = breakout_events(candles(closes, lows=lows))
        self.assertIsNotNone(bo)
        self.assertEqual(bo["status"], "Retest Holding")

    def test_extended_do_not_chase(self):
        closes = [110] * 130 + [126, 135]
        bo, _ = breakout_events(candles(closes))
        self.assertEqual(bo["status"], "Extended")
        self.assertIn("Do not chase", bo["action"])

    def test_wick_only_is_not_breakout(self):
        closes = [110] * 130 + [109]
        highs = [c + 0.5 for c in closes]
        highs[-1] = 135  # intraday spike, close back inside range
        bo, _ = breakout_events(candles(closes, highs=highs))
        self.assertIsNone(bo)

    def test_breakdown_and_false_breakdown(self):
        closes = range_closes(130) + [94]
        _, bd = breakout_events(candles(closes))
        self.assertIsNotNone(bd)
        self.assertEqual(bd["status"], "Fresh")
        self.assertIn("Avoid", bd["action"])
        closes = range_closes(130) + [94, 96, 103]
        _, bd = breakout_events(candles(closes))
        self.assertEqual(bd["status"], "False Breakdown")

    def test_bonus_gap_is_not_fake_breakdown_after_adjustment(self):
        # Raw price halves on a bonus ex-date; adjusted history must
        # not read that as a breakdown through the old low.
        closes = range_closes(130, lo=190, hi=210) + [100, 101, 102]
        raw = candles(closes)
        raw[-3]["open"] = 100
        raw[-3]["per_change"] = 2.0
        adj, events = adjusted_candles(raw, symbol="BONUSCO")
        self.assertTrue(events)
        _, bd = breakout_events(adj)
        self.assertIsNone(bd)

    def test_illiquid_excluded(self):
        closes = range_closes(130) + [126]
        bo, _ = breakout_events(candles(closes, [100] * len(closes)))
        self.assertIsNone(bo)


class BreakoutPageTests(TestCase):
    def test_page_professional_and_ordinary_only(self):
        cache.clear()
        specs = {
            "BOCO": (range_closes(260) + [126], "BOCO Ltd"),
            "DOWNCO": (range_closes(130) + [94], "DOWNCO Ltd"),
            "FALSECO": (range_closes(130) + [126, 124, 118],
                        "FALSECO Ltd"),
            "FUNDX": (range_closes(260) + [126], "FUNDX Mutual Fund"),
            "BOCO PO": (range_closes(260) + [126], "BOCO Promoter"),
        }
        # Promoter symbol convention is a PO suffix without space.
        specs["BOCOPO"] = specs.pop("BOCO PO")
        prices = []
        latest = date(2025, 1, 1) + timedelta(days=int(260 * 7 / 5))
        for symbol, (closes, name) in specs.items():
            company = Company.objects.create(symbol=symbol, name=name)
            for i, close in enumerate(closes):
                day = latest - timedelta(
                    days=int((len(closes) - 1 - i) * 7 / 5))
                prices.append(DailyPrice(
                    company=company, date=day,
                    open=Decimal(str(close)),
                    high=Decimal(str(close + 0.5)),
                    low=Decimal(str(close - 0.5)),
                    close=Decimal(str(close)),
                    volume=30000 if i == len(closes) - 1 else 10000,
                    turnover=Decimal("1000000")))
        DailyPrice.objects.bulk_create(prices)
        url = reverse("phase1_page", args=["breakout-breakdown"])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "BOCO")
        # Long reason text under the symbol is removed (clean rows).
        self.assertNotContains(response, 'class="reasons"')
        self.assertNotContains(response, "broken on close")
        self.assertContains(response, "DOWNCO")
        self.assertContains(response, "250D high")
        self.assertContains(response, "False Breakout")
        self.assertContains(response, "Volume Confirmed")
        self.assertNotContains(response, "FUNDX")
        self.assertNotContains(response, "BOCOPO")
        self.assertNotContains(response, "AI Decision")
        self.assertNotContains(response, "prior 60-day")
        # Card filters isolate each side / status.
        response = self.client.get(url, {"bo_filter": "breakdowns"})
        self.assertContains(response, "DOWNCO")
        self.assertNotContains(response, "FALSECO")
        response = self.client.get(url, {"bo_filter": "false"})
        self.assertContains(response, "FALSECO")
        self.assertNotContains(response, "DOWNCO")
