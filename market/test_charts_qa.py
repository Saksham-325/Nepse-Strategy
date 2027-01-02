"""QA regression tests (2027-01-02): chart + 60-day footprint."""
import math
from datetime import date, timedelta
from pathlib import Path

from django.test import SimpleTestCase, TestCase

from market import pro_charts
from market.management.commands.backfill_footprint import _as_date
from market.models import Company, DailyPrice


class QaPureTests(SimpleTestCase):
    def test_business_date_string_normalised(self):
        self.assertEqual(_as_date("2026-12-29"), date(2026, 12, 29))
        self.assertEqual(_as_date(date(2026, 12, 29)), date(2026, 12, 29))
        self.assertIsNone(_as_date("junk"))

    def test_sr_zones_require_two_touches(self):
        bars = []
        for i in range(220):
            mid = 110 + 9 * math.sin(i / 9)
            bars.append({"date": "2026-01-01", "open": mid,
                         "high": min(121, mid + 2.5),
                         "low": max(99, mid - 2.5), "close": mid,
                         "volume": 100000})
        bars[-1]["close"] = 110
        zones = pro_charts.sr_zones(bars)
        self.assertTrue(zones)
        self.assertTrue(all(z["touches"] >= 2 for z in zones))

    def test_template_date_axis_and_zone_opacity(self):
        text = Path(__file__).with_name("templates").joinpath(
            "market", "pro_charts.html").read_text(encoding="utf-8")
        self.assertIn("#tvChart{height:600px;min-height:600px", text)
        self.assertNotIn("padding-bottom:38px", text)
        self.assertIn('dateFormat:"dd MMM yyyy"', text)
        self.assertIn('rgba("+col+",0.08)', text)  # transparent zones
        self.assertIn("c.touches>=2", text)
        self.assertNotIn("FVG = blue gap zones", text)  # no axis overlap


class QaFootprintSelectorTests(TestCase):
    def test_selector_shows_60_days_even_without_contracts(self):
        comp = Company.objects.create(symbol="QA1", name="QA1")
        day = date(2027, 1, 1)
        made = 0
        while made < 80:
            if day.weekday() != 5:
                DailyPrice.objects.create(
                    company=comp, date=day, open=100, high=105, low=95,
                    close=102, volume=1000)
                made += 1
            day -= timedelta(days=1)
        out = pro_charts.footprint("QA1")
        self.assertEqual(len(out["available_dates"]), 60)
        self.assertEqual(out["stored_dates"], [])
        self.assertEqual(out["footprint_days_stored"], 0)
        self.assertIn("backfill_footprint --days 75",
                      out["footprint_history_note"])
