"""Stock-style index/sector footprint: SELLING | BUYING level rows.

NEPSE and every sector (Banking included) show the same footprint
table as a stock chart. Levels are estimated index levels from
constituent trades, bucketed proportionally inside the official
candle low-high, with a POC (max-quantity row) highlight.
"""
from django.test import SimpleTestCase

from .final_complete import (empty_index_levels, finalize_index_levels,
                             index_level_for_trade, sentiment_summary)

# Alex's Dec 23 candle: panel levels once showed 2,294-2,909.
CANDLE = {"open": 2576.29, "high": 2579.85, "low": 2574.57,
          "close": 2579.0}


class IndexFootprintStockStyleTests(SimpleTestCase):
    def test_levels_stay_inside_candle(self):
        for rate in (90, 100, 105, 110, 200):  # stock +/-10% and beyond
            level = index_level_for_trade(rate, 100, 110, CANDLE)
            self.assertGreaterEqual(level, CANDLE["low"])
            self.assertLessEqual(level, CANDLE["high"])

    def test_level_order_low_mid_high(self):
        low = index_level_for_trade(100, 100, 110, CANDLE)
        mid = index_level_for_trade(105, 100, 110, CANDLE)
        high = index_level_for_trade(110, 100, 110, CANDLE)
        self.assertLess(low, mid)
        self.assertLess(mid, high)

    def test_all_rows_present_highest_first(self):
        rows = empty_index_levels(CANDLE)
        self.assertEqual(len(rows), 20)
        rates = [r["rate"] for r in rows]
        self.assertEqual(rates, sorted(rates, reverse=True))
        self.assertTrue(all(CANDLE["low"] <= r <= CANDLE["high"]
                            for r in rates))

    def test_poc_is_max_quantity_row(self):
        rows = empty_index_levels(CANDLE)
        rows[5]["buying_qty"] = 700
        rows[5]["selling_qty"] = 300
        rows[9]["buying_qty"] = 100
        finalize_index_levels(rows)
        self.assertTrue(rows[5]["is_poc"])
        self.assertEqual(rows[5]["total_qty"], 1000)
        self.assertFalse(rows[9]["is_poc"])
        self.assertEqual(sum(r["total_qty"] for r in rows), 1100)

    def test_sentiment_summary_reconciles(self):
        s = sentiment_summary(700, 300)
        self.assertEqual(s["total_qty"], 1000)
        self.assertEqual(s["delta"], 400)
        self.assertEqual(s["dominant"], "Buyers")
