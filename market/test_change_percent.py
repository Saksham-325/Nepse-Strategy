from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Company, DailyPrice
from .phase1 import load_snapshot


class ChangePercentTests(TestCase):
    def setUp(self):
        cache.clear()
        latest = date(2026, 12, 23)
        # CREST-like: Dec 22 candle missing from stored history, so the
        # previous stored close (817) is two trading days old. Official
        # per_change on Dec 23 is -3.27; stored-candle math gave -6.00.
        crest = Company.objects.create(
            symbol="CREST", name="Crest Micro Life Insurance Limited",
            sector="Life Insurance")
        rows = []
        for i in range(70, 0, -1):
            day = latest - timedelta(days=i)
            if day == date(2026, 12, 22):
                continue
            close = Decimal("900") - Decimal(i)
            rows.append(DailyPrice(
                company=crest, date=day, open=close, high=close + 5,
                low=close - 5, close=close, volume=10000,
                turnover=Decimal("1000000")))
        # Previous stored candle: Dec 21 close 817.
        rows[-1].close = Decimal("817")
        rows.append(DailyPrice(
            company=crest, date=latest, open=Decimal("785"),
            high=Decimal("785.7"), low=Decimal("750"),
            close=Decimal("768"), volume=100000,
            turnover=Decimal("10000000"), per_change=Decimal("-3.27")))
        DailyPrice.objects.bulk_create(rows)
        # OTHER defines Dec 22 as a trading day and has no per_change:
        # immediate-prior-candle fallback applies.
        other = Company.objects.create(
            symbol="OTHER", name="Other Company Ltd", sector="Banking")
        DailyPrice.objects.bulk_create([
            DailyPrice(
                company=other, date=latest - timedelta(days=i),
                open=Decimal("100"), high=Decimal("101"),
                low=Decimal("99"),
                close=Decimal("110") if i == 0 else Decimal("100"),
                volume=10000, turnover=Decimal("1000000"))
            for i in range(70, -1, -1)])
        # GAPCO: missing Dec 22 and no per_change -> unavailable.
        gap = Company.objects.create(
            symbol="GAPCO", name="Gap Company Ltd", sector="Banking")
        DailyPrice.objects.bulk_create([
            DailyPrice(
                company=gap, date=day, open=Decimal("100"),
                high=Decimal("101"), low=Decimal("99"),
                close=Decimal("100"), volume=10000,
                turnover=Decimal("1000000"))
            for day in (latest - timedelta(days=i) for i in range(70, -1, -1))
            if day != date(2026, 12, 22)])

    def _stock(self, symbol):
        snap = load_snapshot()
        return next(s for s in snap["stocks"] if s["symbol"] == symbol)

    def test_official_per_change_wins_over_missing_candle(self):
        crest = self._stock("CREST")
        self.assertAlmostEqual(crest["change_pct"], -3.27)
        self.assertAlmostEqual(crest["prev_close"], 768 / 0.9673, places=2)

    def test_fallback_immediate_prior_candle(self):
        self.assertAlmostEqual(self._stock("OTHER")["change_pct"], 10.0)

    def test_gap_without_per_change_is_unavailable(self):
        gap = self._stock("GAPCO")
        self.assertIsNone(gap["change_pct"])
        self.assertIsNone(gap["prev_close"])

    def test_pages_show_official_change(self):
        for slug in ("stock-volatility", "unusual-volume",
                     "below-180d-average", "near-1y-low"):
            response = self.client.get(
                reverse("phase1_page", args=[slug]), {"q": "CREST"})
            self.assertEqual(response.status_code, 200, slug)
            self.assertContains(response, "-3.27%", msg_prefix=slug)
            self.assertNotContains(response, "-6.00%", msg_prefix=slug)
