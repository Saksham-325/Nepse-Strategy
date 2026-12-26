from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Company, DailyPrice
from .phase1 import load_snapshot, precompute_phase1
from .scanner import is_ordinary_share


def candle(company, day, close, high=None, low=None):
    close = Decimal(str(close))
    return DailyPrice(
        company=company, date=day, open=close,
        high=Decimal(str(high)) if high else close,
        low=Decimal(str(low)) if low else close,
        close=close, volume=10000, turnover=close * 10000)


class AllTimeExtremesTests(TestCase):
    def setUp(self):
        cache.clear()
        self.latest = date(2026, 12, 23)
        # BENH-like: old high 932 / low 270 over a year ago, recent
        # range only 681-717, current 699.6.
        benh = Company.objects.create(
            symbol="BENH", name="Beni Hydropower Project Limited",
            sector="Hydro Power")
        rows = [candle(benh, date(2025, 10, 15), 300, high=932, low=270)]
        for i in range(70):
            rows.append(candle(
                benh, self.latest - timedelta(days=69 - i), 699.6,
                high=717.3, low=681.1))
        DailyPrice.objects.bulk_create(rows)
        # Non-ordinary instruments that must never appear.
        for symbol, name, sector in [
            ("KBLPO", "Kumari Bank Limited Promoter Share", "Banking"),
            ("LSH12", "LS Horizon 12", "Mutual Fund"),
            ("RSY2", "Reliable Samriddhi Yojana -2", "Mutual Fund"),
            ("NICD88", "NIC ASIA Rinpatra 2088", "Debenture"),
        ]:
            c = Company.objects.create(symbol=symbol, name=name, sector=sector)
            DailyPrice.objects.bulk_create([
                candle(c, self.latest - timedelta(days=69 - i), 100)
                for i in range(70)])

    def test_alltime_uses_full_history_52w_uses_last_year(self):
        snap = load_snapshot()
        benh = next(s for s in snap["stocks"] if s["symbol"] == "BENH")
        self.assertEqual(benh["alltime_high"], 932)
        self.assertEqual(benh["alltime_low"], 270)
        self.assertEqual(benh["year_high"], 717.3)
        self.assertEqual(benh["year_low"], 681.1)
        self.assertEqual(str(benh["history_first_date"]), "2025-10-15")
        self.assertEqual(benh["history_total_days"], 71)

    def test_non_ordinary_excluded(self):
        symbols = {s["symbol"] for s in load_snapshot()["stocks"]}
        self.assertEqual(symbols, {"BENH"})
        for symbol, name in [("KBLPO", "Kumari Bank Limited Promoter Share"),
                             ("LSH12", "LS Horizon 12"),
                             ("RSY2", "Reliable Samriddhi Yojana -2"),
                             ("NICD88", "NIC ASIA Rinpatra 2088")]:
            c = Company(symbol=symbol, name=name, sector="")
            self.assertFalse(is_ordinary_share(c), symbol)
        self.assertTrue(is_ordinary_share(Company(
            symbol="NABIL", name="Nabil Bank Limited", sector="Banking")))

    def test_precompute_forces_recompute(self):
        load_snapshot()  # stores snapshot
        Company.objects.create(symbol="NEWCO", name="New Company Limited",
                               sector="Banking")
        newco = Company.objects.get(symbol="NEWCO")
        DailyPrice.objects.bulk_create([
            candle(newco, self.latest - timedelta(days=69 - i), 500)
            for i in range(70)])
        precompute_phase1()
        symbols = {s["symbol"] for s in load_snapshot()["stocks"]}
        self.assertIn("NEWCO", symbols)

    def test_alltime_page_labels_stored_history(self):
        # Alex 2026-12-26: no Stored All-Time price columns on the
        # all-time pages; 1 Year Low/High columns only. Selection and
        # distance stay stored-all-time based, History Since stays.
        response = self.client.get(
            reverse("phase1_page", args=["near-alltime-high"]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "1 Year Low")
        self.assertContains(response, "1 Year High")
        self.assertNotContains(response, "Stored All-Time Low")
        self.assertNotContains(response, "Stored All-Time High")
        self.assertContains(response, "History Since")
