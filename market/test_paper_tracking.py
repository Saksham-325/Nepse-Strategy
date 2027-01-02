"""Pure-logic tests for paper tracking (no DB needed)."""
import unittest

from market.paper_tracking import (
    evaluate, sector_open_count, simulate_record, summarize)


def bars(n=80, start=100.0, step=1.0):
    out, price = [], start
    for i in range(n):
        o = price
        c = price + step
        out.append({"date": f"2026-01-{i + 1:02d}" if i < 28
                    else f"2026-02-{i - 27:02d}",
                    "open": o, "high": c + 1, "low": o - 1,
                    "close": c, "volume": 100000})
        price = c
    return out


STATS = {"med_qty20": 80000, "med_trades20": 300, "poc15": 178.0,
         "delta10_pct": 12.0, "latest_delta": 5000}
SECTOR = {"ret20": 2.0, "rs20": 3.0, "pctile": 0.9}


def rec(**kw):
    base = {"strategy": "footprint_combo", "symbol": "TEST",
            "sector": "Commercial Banks", "signal_date": "2026-03-01",
            "status": "pending", "entry_limit": 100.0, "stop": 95.0,
            "target": 107.5, "buy_date": None, "buy_price": None,
            "sell_date": None, "sell_price": None, "exit_reason": None,
            "return_pct": None, "result": None, "sessions_held": 0}
    base.update(kw)
    return base


def future(prices):
    return [{"date": f"2026-03-{i + 2:02d}", "open": p, "high": p + 1,
             "low": p - 1, "close": p, "volume": 1}
            for i, p in enumerate(prices)]


class PaperTrackingTests(unittest.TestCase):
    def test_footprint_candidate(self):
        bl = bars()  # last close 180, poc 178 -> 1.12% above POC
        plan = evaluate("footprint_combo", bl, {}, STATS)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["entry_limit"], 178.0)

    def test_footprint_rejects_negative_delta(self):
        bl = bars()
        bad = dict(STATS, latest_delta=-1)
        self.assertIsNone(evaluate("footprint_combo", bl, {}, bad))

    def test_liquidity_gate(self):
        bl = bars()
        bad = dict(STATS, med_qty20=10000)
        self.assertIsNone(evaluate("footprint_combo", bl, {}, bad))

    def test_sector_rs_rejects_weak_sector(self):
        bl = bars()
        weak = {"ret20": 2.0, "rs20": -1.0, "pctile": 0.4}
        self.assertIsNone(
            evaluate("sector_rs_ema20", bl, weak, STATS))

    def test_target_early_sell_after_demat(self):
        r = rec()
        bl = future([100, 101, 102, 108])  # fill day1, target day4
        simulate_record(r, bl)
        self.assertEqual(r["status"], "closed")
        self.assertEqual(r["exit_reason"], "target_gap")
        self.assertGreater(r["return_pct"], 0)

    def test_no_exit_during_demat_lock(self):
        r = rec()
        bl = future([100, 90, 90, 101])  # stop touched in lock only
        simulate_record(r, bl)
        self.assertEqual(r["status"], "open")

    def test_time_exit_session_20(self):
        r = rec()
        bl = future([100] + [101] * 25)
        simulate_record(r, bl)
        self.assertEqual(r["exit_reason"], "time_exit")
        self.assertEqual(r["sessions_held"], 20)

    def test_no_fill(self):
        r = rec()
        bl = future([110, 111, 112, 113])
        simulate_record(r, bl)
        self.assertEqual(r["status"], "no_fill")

    def test_sector_cap_count(self):
        rows = [rec(symbol="A", status="open"),
                rec(symbol="B", status="pending"),
                rec(symbol="C", status="closed",
                    sell_date="2026-02-01")]
        self.assertEqual(
            sector_open_count(rows, "footprint_combo",
                              "Commercial Banks", "2026-03-02"), 2)

    def test_summarize(self):
        rows = [rec(status="closed", return_pct=5.0),
                rec(symbol="B", status="closed", return_pct=-2.0),
                rec(symbol="C", status="no_fill")]
        s = summarize(rows, "footprint_combo")
        self.assertEqual((s["closed"], s["win_pct"], s["avg_pct"]),
                         (2, 50.0, 1.5))


if __name__ == "__main__":
    unittest.main()
