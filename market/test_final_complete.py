from django.test import SimpleTestCase
from django.urls import reverse

from .final_complete import SECTORS, canonical_sector, sentiment_from_table


class FinalCompleteTests(SimpleTestCase):
    def test_thirteen_sectors(self):
        self.assertEqual(len(SECTORS), 13)

    def test_canonical_sector_non_life_wins(self):
        self.assertEqual(canonical_sector("Non Life Insurance"),
                         "non-life-insurance")
        self.assertEqual(canonical_sector("Life Insurance"),
                         "life-insurance")
        self.assertEqual(canonical_sector("Hydro Power"), "hydropower")

    def test_sentiment_bullish(self):
        table = [{"buy_qty": 800, "sell_qty": 200, "delta": 600,
                  "delta_pct": 60.0}]
        self.assertEqual(sentiment_from_table(table)["label"], "Bullish")

    def test_urls_exist(self):
        self.assertEqual(reverse("market_charts", args=["nepse"]),
                         "/market/charts/nepse/")
        self.assertEqual(reverse("new_stocks"), "/market/new-stocks/")
