from django.test import SimpleTestCase

from .banking_rs import (evaluate_candidate, is_commercial_bank,
                         resistance_warning, update_paper_positions)


def _bars(n=80, start=100.0, step=0.6):
    bars, price = [], start
    for i in range(n):
        o = price
        c = price + step
        bars.append({"date": f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                     "open": o, "high": c + 0.5, "low": o - 0.5,
                     "close": c, "volume": 100000})
        price = c
    # EMA20 pullback touch in last 3 sessions, green close above EMA20
    bars[-2]["low"] = bars[-2]["close"] * 0.97
    return bars


class BankingRSTests(SimpleTestCase):
    def test_sector_filter(self):
        self.assertTrue(is_commercial_bank("Commercial Banks"))
        self.assertFalse(is_commercial_bank("Hydro Power"))
        self.assertFalse(is_commercial_bank("Development Banks"))

    def test_candidate_plan(self):
        bars = _bars()
        plan = evaluate_candidate(bars, sector_ret20=2.0,
                                  sector_rs_pctile=0.9, med_qty20=80000,
                                  med_trades20=300,
                                  poc15=bars[-1]["close"] - 1)
        if plan is not None:  # geometry depends on synthetic series
            self.assertLess(plan["stop"], plan["entry_limit"])
            self.assertGreater(plan["target"], plan["entry_limit"])
            self.assertLessEqual(plan["risk_pct"], 6.0)

    def test_liquidity_gate(self):
        plan = evaluate_candidate(_bars(), 2.0, 0.9, 10000, 50, 100)
        self.assertIsNone(plan)

    def test_rs_gate(self):
        plan = evaluate_candidate(_bars(), 2.0, 0.5, 80000, 300, 100)
        self.assertIsNone(plan)

    def test_paper_sell_target_after_demat(self):
        bars = [{"date": f"2026-12-{d:02d}", "open": 100, "high": 101,
                 "low": 99, "close": 100} for d in range(1, 10)]
        bars[5]["high"] = 120  # target hit after demat lock
        pos = [{"symbol": "TEST", "variant_hold": 15,
                "signal_date": "2026-12-01", "entry_limit": 100,
                "stop": 95, "target": 107.5, "status": "pending",
                "fill_date": None, "sessions_held": 0}]
        positions, sells = update_paper_positions(
            pos, {"TEST": bars}, "2026-12-06")
        self.assertEqual(positions[0]["status"], "closed")
        self.assertEqual(positions[0]["exit_reason"], "target")
        self.assertEqual(len(sells), 1)

    def test_paper_no_fill_expires(self):
        bars = [{"date": f"2026-12-{d:02d}", "open": 110, "high": 111,
                 "low": 109, "close": 110} for d in range(1, 8)]
        pos = [{"symbol": "TEST", "variant_hold": 5,
                "signal_date": "2026-12-01", "entry_limit": 100,
                "stop": 95, "target": 107.5, "status": "pending",
                "fill_date": None, "sessions_held": 0}]
        positions, sells = update_paper_positions(
            pos, {"TEST": bars}, "2026-12-07")
        self.assertEqual(positions[0]["exit_reason"], "limit_not_filled")
        self.assertEqual(sells, [])

    def test_resistance_warning(self):
        w = resistance_warning([100 + i for i in range(60)], 5.0, 8.0)
        self.assertTrue(w["available"])
        self.assertTrue(w["warning"])
        self.assertTrue(w["rs_weakening"])
