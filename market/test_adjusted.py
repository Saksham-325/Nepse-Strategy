from django.test import TestCase
from django.urls import reverse

from .adjusted import adjusted_candles, detect_adjustments
from .models import Company, DailyPrice


def candle(date, o, h, l, c, v=10000, per_change=None):
    return {"date": date, "time": date, "open": o, "high": h,
            "low": l, "close": c, "volume": v,
            "per_change": per_change}


MAKAR_LIKE = [
    candle("2026-12-15", 460, 463.6, 453.6, 453.7),
    candle("2026-12-16", 455, 458, 452.3, 457.0),
    candle("2026-12-17", 406, 410, 399.2, 401.0),   # bonus ex-date
    candle("2026-12-18", 404.9, 404.9, 390.3, 392.0),
    candle("2026-12-21", 391, 391, 385.4, 387.9),
    candle("2026-12-23", 386, 392, 385.1, 390.0),
]


class AdjustedTests(TestCase):
    def test_makar_bonus_gap_detected_and_scaled(self):
        out, events = adjusted_candles(MAKAR_LIKE, symbol="MAKAR")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["date"], "2026-12-17")
        # Pre-event close scaled near post-event level, no fake fall.
        self.assertAlmostEqual(out[1]["close"], 457 * 406 / 457, places=1)
        self.assertLess(abs(out[1]["close"] / out[2]["open"] - 1), 0.02)
        # Latest prices unchanged.
        self.assertEqual(out[-1]["close"], 390.0)
        # Input not mutated.
        self.assertEqual(MAKAR_LIKE[1]["close"], 457.0)

    def test_real_crash_rebound_not_adjusted(self):
        crash = [
            candle("2026-01-01", 100, 101, 99, 100),
            candle("2026-01-02", 90, 92, 89, 91),
            candle("2026-01-05", 98, 110, 97, 108),  # hard rebound
            candle("2026-01-06", 108, 109, 105, 106),
        ]
        self.assertEqual(detect_adjustments(crash), [])

    def test_small_gap_not_adjusted(self):
        series = [candle("2026-01-01", 100, 101, 99, 100),
                  candle("2026-01-02", 95, 96, 94, 95.5),
                  candle("2026-01-05", 95, 96, 94, 95)]
        self.assertEqual(detect_adjustments(series), [])

    def test_candles_api_adjusted_default_and_raw_toggle(self):
        company = Company.objects.create(
            symbol="MAKAR", name="Makar Hydropower", is_active=True)
        for c in MAKAR_LIKE:
            DailyPrice.objects.create(
                company=company, date=c["date"], open=c["open"],
                high=c["high"], low=c["low"], close=c["close"],
                volume=c["volume"])
        url = reverse("candles_api", args=["MAKAR"])
        data = self.client.get(url + "?light=1").json()
        self.assertTrue(data["adjusted"])
        self.assertEqual(len(data["adjustments"]), 1)
        self.assertLess(data["candles"][1]["close"], 420)
        raw = self.client.get(url + "?light=1&adjusted=0").json()
        self.assertFalse(raw["adjusted"])
        self.assertEqual(raw["candles"][1]["close"], 457.0)


# Real HLBSL rows: 6.65% bonus (2026-01-04, gap -5.9%, per_change
# +0.34) and 4.75% bonus (2026-12-09, gap -4.8%, per_change -1.11).
# Both gaps are under the old 8% threshold, so gap-only detection
# missed them and Oct-2025 prices stayed raw (~876 vs NepseAlpha
# adjusted ~784).
HLBSL_LIKE = [
    candle("2025-10-26", 856, 876, 837, 876, per_change=0.79),
    candle("2025-12-31", 934.9, 944.5, 923.1, 944, per_change=1.61),
    candle("2026-01-01", 935, 938, 926.8, 930, per_change=-1.48),
    candle("2026-01-04", 875, 875, 875, 875, per_change=0.34),
    candle("2026-12-07", 831, 860, 831, 847, per_change=1.44),
    candle("2026-12-08", 863, 863, 830, 840, per_change=-0.83),
    candle("2026-12-09", 800, 818, 793, 793, per_change=-1.11),
    candle("2026-12-10", 785, 793, 775, 777, per_change=-2.02),
]


class SmallBonusPerChangeTests(TestCase):
    def test_hlbsl_small_bonuses_detected_and_compounded(self):
        out, events = adjusted_candles(HLBSL_LIKE, symbol="HLBSL")
        self.assertEqual([e["date"] for e in events],
                         ["2026-01-04", "2026-12-09"])
        # Oct-2025 close scaled by both factors: 876*.9377*.9546.
        self.assertAlmostEqual(out[0]["close"], 784, delta=3)
        # Latest price unchanged.
        self.assertEqual(out[-1]["close"], 777)

    def test_real_crash_with_per_change_not_adjusted(self):
        # -6% gap, per_change matches raw fall: factor ~= 1.
        crash = [
            candle("2026-01-01", 100, 101, 99, 100, per_change=0.5),
            candle("2026-01-02", 94, 95, 92, 93, per_change=-7.0),
            candle("2026-01-05", 92, 93, 90, 91, per_change=-2.15),
        ]
        self.assertEqual(detect_adjustments(crash), [])

    def test_api_uses_stored_per_change(self):
        company = Company.objects.create(
            symbol="HLBSL", name="Himalayan Laghubitta", is_active=True)
        for c in HLBSL_LIKE:
            DailyPrice.objects.create(
                company=company, date=c["date"], open=c["open"],
                high=c["high"], low=c["low"], close=c["close"],
                volume=c["volume"], per_change=c["per_change"])
        url = reverse("candles_api", args=["HLBSL"])
        data = self.client.get(url + "?light=1").json()
        self.assertEqual(len(data["adjustments"]), 2)
        self.assertAlmostEqual(data["candles"][0]["close"], 784, delta=3)


class PerChangeInfinityTests(TestCase):
    """Dataset has inf/nan per_change; must never crash a backfill."""

    def test_parse_per_change_rejects_non_finite_and_absurd(self):
        from decimal import Decimal

        from .management.commands import (
            backfill_missing_day, backfill_per_change, import_history,
            update_daily,
        )
        for module in (backfill_per_change, import_history,
                       update_daily, backfill_missing_day):
            for bad in ("inf", "-inf", "Infinity", "nan", "", None,
                        "999999999", "-100", "-150"):
                self.assertIsNone(module.parse_per_change(bad),
                                  (module.__name__, bad))
            self.assertEqual(module.parse_per_change("1.61"),
                             Decimal("1.61"))
            self.assertIsNone(module.parse_decimal("inf"))

    def test_backfill_skips_inf_row_and_resumes(self):
        from unittest.mock import patch

        from django.core.management import call_command

        company = Company.objects.create(
            symbol="INFT", name="Inf Test", is_active=True)
        for day, close in (("2026-01-01", 100), ("2026-01-02", 101),
                           ("2026-01-05", 102)):
            DailyPrice.objects.create(
                company=company, date=day, open=close, high=close,
                low=close, close=close, volume=1000)
        csv_text = (
            "published_date,open,high,low,close,per_change,"
            "traded_quantity,traded_amount,status\n"
            "2026-01-01,100,100,100,100,inf,1000,100000,1\n"
            "2026-01-02,101,101,101,101,1.00,1000,101000,1\n"
            "2026-01-05,102,102,102,102,nan,1000,102000,1\n"
        )

        class FakeResponse:
            def read(self):
                return csv_text.encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch("urllib.request.urlopen",
                   return_value=FakeResponse()):
            call_command("backfill_per_change", "INFT")
            # Re-run (resume after crash) must also succeed and
            # not overwrite the already-filled row.
            call_command("backfill_per_change", "INFT")
        rows = {str(p.date): p.per_change for p in
                DailyPrice.objects.filter(company=company)}
        self.assertIsNone(rows["2026-01-01"])   # inf skipped
        self.assertEqual(str(rows["2026-01-02"]), "1.00")
        self.assertIsNone(rows["2026-01-05"])   # nan skipped
