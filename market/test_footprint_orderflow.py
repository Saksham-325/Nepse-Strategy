"""Order-flow gates, trade plan, validation lock, exact-rule sim."""
from django.test import SimpleTestCase

from .footprint_daily import (
    analyze_stock, apply_validation, backtest_note, build_trade_plan,
    combine_multi_day, simulate_trade, validation_level,
)


def levels(buy_low=6000, sell_high=1000, buy_high=3000, sell_low=1000):
    return [
        {"rate": 110.0, "buying_qty": buy_high, "selling_qty": sell_high,
         "total_qty": buy_high + sell_high, "trades": 40},
        {"rate": 100.0, "buying_qty": buy_low, "selling_qty": sell_low,
         "total_qty": buy_low + sell_low, "trades": 40},
    ]


CANDLE = {"open": 100.0, "high": 112.0, "low": 99.0, "close": 110.0,
          "volume": 50000}
STRUCTURE = {"atr": 3.0, "support_1": {"center": 100.0},
             "resistance_1": {"center": 130.0}}


class OrderFlowGateTests(SimpleTestCase):
    def test_top_absorption_blocks_green_candle(self):
        # Identical green candle, but heavy volume absorbed at top.
        row = analyze_stock(levels(buy_low=1000, sell_high=8000, buy_high=1000),
                            {**CANDLE, "close": 104.0}, volume_ratio=1.6,
                            coverage_pct=100, structure=STRUCTURE)
        self.assertTrue(any("absorption at highs" in g for g in row["gates"]))
        self.assertNotIn(row["decision"], ("Buy Setup", "Strong Buy Setup"))

    def test_extended_move_do_not_chase(self):
        row = analyze_stock(levels(), {**CANDLE, "open": 100.0, "close": 110.0},
                            volume_ratio=2.0, coverage_pct=100,
                            structure=STRUCTURE)
        self.assertTrue(any("Extended" in g for g in row["gates"]))

    def test_low_volume_and_stale_gate(self):
        row = analyze_stock(levels(), CANDLE, volume_ratio=0.27,
                            coverage_pct=100, stale=True, structure=STRUCTURE)
        self.assertTrue(any("Low volume" in g for g in row["gates"]))
        self.assertTrue(any("stale" in g for g in row["gates"]))

    def test_sellers_aggressive_at_support_gate(self):
        row = analyze_stock(levels(buy_low=500, sell_low=6000, buy_high=500,
                                   sell_high=4000),
                            {**CANDLE, "close": 101.0}, volume_ratio=1.2,
                            coverage_pct=100, structure=STRUCTURE)
        self.assertTrue(any("sellers aggressive" in g for g in row["gates"]))

    def test_trade_plan_rr(self):
        plan = build_trade_plan(110.0, 106.0, CANDLE,
                                {"atr": 3.0, "support_1": {"center": 105.0},
                                 "resistance_1": {"center": 135.0}})
        self.assertLess(plan["stop"], plan["entry"])
        self.assertGreater(plan["target"], plan["entry"])
        self.assertGreaterEqual(plan["rr"], 1.8)

    def test_negative_cum_delta_blocks_multi_day(self):
        day = analyze_stock(levels(), CANDLE, volume_ratio=1.5,
                            coverage_pct=100, structure=STRUCTURE)
        bad = dict(day, delta=-5000, total_buying=1000, total_selling=6000,
                   total_qty=7000, absorption=None, poc=100.0, poc_adj=100.0)
        combined = combine_multi_day([bad] * 9 + [day])
        self.assertNotIn(combined["decision"],
                         ("Buy Setup", "Strong Buy Setup"))


class ValidationLockTests(SimpleTestCase):
    def test_no_validation_labels_paper_candidate_visible(self):
        rows = [{"decision": "Strong Buy Setup", "reasons": [],
                 "score": 91, "gates": []}]
        apply_validation(rows, {"trades": 3, "win_rate": 33.3,
                                "profit_factor": 1.46})
        self.assertEqual(rows[0]["decision"], "Paper Buy Candidate")
        self.assertEqual(rows[0]["candidate_tier"], "Strong")
        self.assertIn("only 3 trades", rows[0]["reasons"][-1])

    def test_near_candidate_flagged_separately(self):
        rows = [{"decision": "Watch", "reasons": [], "score": 66,
                 "gates": ["Low volume 0.6x average"]},
                {"decision": "Watch", "reasons": [], "score": 50,
                 "gates": []}]
        apply_validation(rows, {"trades": 3, "win_rate": 33.3,
                                "profit_factor": 1.46})
        self.assertTrue(rows[0]["near_candidate"])
        self.assertIn("Gate: Low volume 0.6x average", rows[0]["reasons"])
        self.assertFalse(rows[1]["near_candidate"])

    def test_tiny_backtest_labelled_insufficient_sample(self):
        note = backtest_note({"trades": 3, "win_rate": 33.3,
                              "profit_factor": 1.46, "avg_pct": 0.43}, 10)
        self.assertIn("too small to judge accuracy", note)
        self.assertIn("not a measured accuracy", note)
        self.assertNotIn("90%", note)

    def test_strong_unlocks_only_on_measured_thresholds(self):
        bt = {"trades": 120, "win_rate": 82.0, "profit_factor": 3.0}
        self.assertEqual(validation_level(bt), "strong")
        rows = [{"decision": "Strong Buy Setup", "reasons": []}]
        apply_validation(rows, bt)
        self.assertEqual(rows[0]["decision"], "Strong Buy Setup")


class SimulateTradeTests(SimpleTestCase):
    def test_stop_first_same_day_and_costs(self):
        future = [{"open": 100, "high": 130, "low": 90, "close": 120}]
        trade = simulate_trade(100, 95, 125, future)
        self.assertEqual(trade["outcome"], "stop")
        self.assertEqual(trade["return_pct"], -6.0)  # -5% -1% costs

    def test_target_hit(self):
        future = [{"open": 100, "high": 126, "low": 99, "close": 124}]
        trade = simulate_trade(100, 95, 125, future)
        self.assertEqual(trade["outcome"], "target")
        self.assertTrue(trade["win"])


class DayCacheTests(SimpleTestCase):
    def test_analyze_day_cached_per_day(self):
        from unittest.mock import patch
        from market import footprint_daily as fd
        cache = {}
        with patch.object(fd, "_analyze_day_uncached",
                          return_value=[{"symbol": "AAA"}]) as mock:
            fd.analyze_day("2026-12-28", day_cache=cache)
            fd.analyze_day("2026-12-28", day_cache=cache)
            fd.analyze_day("2026-12-27", day_cache=cache)
        self.assertEqual(mock.call_count, 2)
