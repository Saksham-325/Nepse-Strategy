from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .adjusted import adjusted_candles
from .levels import support_resistance
from .models import Company, DailyPrice


def range_candles(days=140, last_close=None):
    """Oscillate 100 (support) -> 120 (resistance) in 20-day cycles."""
    candles = []
    for i in range(days):
        phase = i % 20
        # Triangle wave 100..120..100
        close = 100 + (phase if phase <= 10 else 20 - phase) * 2
        candles.append({
            "date": date(2026, 1, 1) + timedelta(days=i),
            "open": close, "high": close + 0.5, "low": close - 0.5,
            "close": close, "volume": 20000, "per_change": None,
        })
    if last_close is not None:
        candles[-1].update(open=last_close, high=last_close + 0.5,
                           low=last_close - 0.5, close=last_close)
    return candles


class SupportResistanceAccuracyTests(TestCase):
    def test_zones_at_real_swing_levels(self):
        candles = range_candles(last_close=110)
        sr = support_resistance(candles)
        self.assertIsNotNone(sr["support_1"])
        self.assertIsNotNone(sr["resistance_1"])
        # Support zone sits at the repeated 99.5 swing lows,
        # resistance at the repeated 120.5 swing highs.
        self.assertAlmostEqual(sr["support_1"]["center"], 99.5, delta=1.5)
        self.assertAlmostEqual(sr["resistance_1"]["center"], 120.5, delta=1.5)
        self.assertGreaterEqual(sr["support_1"]["touches"], 3)
        self.assertGreaterEqual(sr["resistance_1"]["touches"], 3)
        self.assertGreater(sr["support_1"]["score"], 0)
        self.assertLess(sr["support_1"]["high"], 110)
        self.assertGreater(sr["resistance_1"]["low"], 110)

    def test_bonus_gap_does_not_create_fake_level(self):
        # 20% bonus: raw price drops 120 -> 100 overnight with
        # per_change ~0 (exchange adjusted prev close = 100).
        candles = range_candles(days=100, last_close=120)
        for i in range(10):
            close = 100 + i
            candles.append({
                "date": date(2026, 1, 1) + timedelta(days=100 + i),
                "open": close, "high": close + 0.5, "low": close - 0.5,
                "close": close, "volume": 20000,
                "per_change": 0.0 if i == 0 else 1.0,
            })
        adjusted, events = adjusted_candles(candles, symbol="TEST")
        self.assertTrue(events)
        sr = support_resistance(adjusted)
        # Adjusted history: old 100 support scales to ~83, so the
        # nearest support must be below the current ~109 close and
        # no fake raw 100-level cluster dominates as resistance.
        if sr["support_1"]:
            self.assertLess(sr["support_1"]["center"], 109)


class SupportResistancePageTests(TestCase):
    def setUp(self):
        cache.clear()
        start = date(2026, 1, 1)
        specs = {
            "RANGECO": ("Range Company Ltd", "Banking"),
            "MFCO": ("Some Mutual Fund", "Mutual Fund"),
        }
        for symbol, (name, sector) in specs.items():
            company = Company.objects.create(
                symbol=symbol, name=name, sector=sector)
            rows = []
            for c in range_candles(last_close=102):
                rows.append(DailyPrice(
                    company=company, date=c["date"],
                    open=Decimal(str(c["open"])),
                    high=Decimal(str(c["high"])),
                    low=Decimal(str(c["low"])),
                    close=Decimal(str(c["close"])),
                    volume=c["volume"],
                    turnover=Decimal(str(c["close"] * c["volume"]))))
            DailyPrice.objects.bulk_create(rows)

    def test_professional_page(self):
        response = self.client.get(
            reverse("phase1_page", args=["support-resistance"]))
        self.assertEqual(response.status_code, 200)
        for text in ("Support / Resistance Table",
                     "Near Support", "Near Resistance", "Breakout Watch",
                     "Breakdown Watch", "Support Zone", "Resistance Zone",
                     "Strength", "touches", "Data as of",
                     "Levels are zones, not exact prices",
                     "pivot", "RANGECO"):
            self.assertContains(response, text)
        for absent in ("AI Decision", "Verdict", "Why / Risk", "MFCO",
                       "How to read this page"):
            self.assertNotContains(response, absent)
        for css in ("minmax(min(160px,100%),1fr)",
                    "@media (max-width:900px)",
                    "@media (max-width:640px)",
                    "grid-template-columns:repeat(2,1fr)",
                    ".controls{flex-direction:column"):
            self.assertContains(response, css)

    def test_search(self):
        response = self.client.get(
            reverse("phase1_page", args=["support-resistance"]),
            {"q": "RANGE"})
        self.assertContains(response, "RANGECO")
        response = self.client.get(
            reverse("phase1_page", args=["support-resistance"]),
            {"q": "ZZZZ"})
        self.assertNotContains(response, "RANGECO")

    def test_cards_clickable_filter_active_and_clear(self):
        url = reverse("phase1_page", args=["support-resistance"])
        response = self.client.get(url)
        for key in ("near-support", "near-resistance", "breakout-watch",
                    "breakdown-watch", "strong-support",
                    "strong-resistance"):
            self.assertContains(response, f"sr_filter={key}")
        # RANGECO closes at 102, near its ~100 support.
        response = self.client.get(url, {"sr_filter": "near-support"})
        self.assertContains(response, "RANGECO")
        self.assertContains(response, "sr-card active")
        self.assertContains(response, "Clear filter")
        response = self.client.get(url, {"sr_filter": "near-resistance"})
        self.assertNotContains(response, "RANGECO")
        self.assertContains(response, "No stocks in this filter")
        # Invalid filter is ignored, not an error or empty page.
        response = self.client.get(url, {"sr_filter": "bogus"})
        self.assertContains(response, "RANGECO")
        self.assertNotContains(response, "Clear filter")
