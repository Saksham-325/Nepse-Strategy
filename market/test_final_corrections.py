from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse

from .final_complete import resolve_index_search, sector_name_for
from .models import Company, DailyPrice


class FinalCorrectionsTests(TestCase):
    def test_index_search_aliases(self):
        self.assertEqual(resolve_index_search("NEPSE"), "nepse")
        self.assertEqual(resolve_index_search("Banking"), "banking")
        self.assertEqual(resolve_index_search("Hydro"), "hydropower")
        self.assertIsNone(resolve_index_search("NABIL"))

    def test_sector_filled_from_name(self):
        c = Company(symbol="BENH", name="Beni Hydropower Project Limited",
                    sector="")
        self.assertEqual(sector_name_for(c), "Hydropower")

    def _stock(self, symbol, name, first, candles, latest):
        c = Company.objects.create(symbol=symbol, name=name, sector="")
        day, made = first, 0
        while made < candles:
            if day.weekday() < 5:
                DailyPrice.objects.create(
                    company=c, date=day, open=100, high=101, low=99,
                    close=100 + made, volume=1000, per_change=1.0)
                made += 1
            day += timedelta(days=1)
        return c

    def test_new_stocks_excludes_old_short_history(self):
        latest = date(2026, 12, 28)
        # BNL: old stock, first stored candle Dec 18 -> excluded.
        self._stock("BNL", "Bottlers Nepal Limited",
                    date(2026, 12, 18), 4, latest)
        # BENH: verified first trade Oct 15, incomplete candles.
        self._stock("BENH", "Beni Hydropower Project Limited",
                    date(2026, 12, 18), 4, latest)
        # Market-day filler so latest date exists.
        self._stock("NABIL", "Nabil Bank Limited",
                    date(2026, 12, 28), 1, latest)
        resp = self.client.get(reverse("new_stocks"))
        symbols = [r["symbol"] for r in resp.context["rows"]]
        self.assertNotIn("BNL", symbols)
        benh = next(r for r in resp.context["rows"]
                    if r["symbol"] == "BENH")
        self.assertEqual(benh["first_candle"], date(2026, 10, 15))
        self.assertEqual(benh["age_days"], 74)
        self.assertEqual(benh["sector"], "Hydropower")
        self.assertTrue(benh["incomplete"])
        self.assertNotContains(resp, "<th>Volume</th>")

    def test_charts_search_redirects_to_sector(self):
        resp = self.client.get(reverse("charts_home"), {"q": "Banking"})
        self.assertRedirects(resp, reverse("market_charts",
                                           kwargs={"slug": "banking"}),
                             fetch_redirect_response=False)
