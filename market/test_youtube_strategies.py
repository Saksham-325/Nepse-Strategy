import datetime

from django.test import SimpleTestCase

from .youtube_strategies import (STRATEGIES, build_payload, enrich_payload,
                               evaluate, make_plan, simulate_record,
                               strategy_by_slug, summarize)


def bars(closes, start=datetime.date(2026, 1, 1)):
    out = []
    for i, c in enumerate(closes):
        out.append({"date": (start + datetime.timedelta(days=i)).isoformat(),
                    "open": c - 0.5, "high": c + 1.0, "low": c - 1.0,
                    "close": float(c), "volume": 100000})
    return out


STATS = {"med_qty20": 80000, "med_trades20": 300, "poc15": 199.0,
         "delta10_pct": 12.0, "latest_delta": 5000,
         "med_turnover20": 10_000_000}
SECTOR = {"ret20": 2.0, "rs20": 3.0, "pctile": 0.9}


class StrategySignalsTests(SimpleTestCase):
    def setUp(self):
        # Steady uptrend ending near 200.
        self.bars = bars([100 + i * 0.85 for i in range(120)])

    def test_ranking_order(self):
        self.assertEqual([s["key"] for s in STRATEGIES],
                         ["top_down", "footprint_combo", "sector_rs_ema20",
                          "smc_fib50", "sr_role_reversal", "weekly_ema_macd"])
        self.assertEqual([s["rank"] for s in STRATEGIES], [1, 2, 3, 4, 5, 6])

    def test_liquidity_gate(self):
        bad = dict(STATS, med_qty20=1000)
        self.assertIsNone(evaluate("footprint_combo", self.bars, SECTOR, bad))

    def test_unknown_stats_never_invented(self):
        self.assertIsNone(evaluate("footprint_combo", self.bars, SECTOR, None))

    def test_footprint_plan(self):
        plan = evaluate("footprint_combo", self.bars, SECTOR, STATS)
        self.assertIsNotNone(plan)
        self.assertLess(plan["stop"], plan["entry_limit"])
        self.assertGreater(plan["target"], plan["entry_limit"])
        self.assertIn("delta", plan["why"])

    def test_top_down_needs_breadth(self):
        self.assertIsNone(evaluate("top_down", self.bars, SECTOR, STATS,
                                   context={"breadth_pct": 20}))
        self.assertIsNone(evaluate("top_down", self.bars, SECTOR, STATS,
                                   context={}))

    def test_smc_needs_top_turnover(self):
        self.assertIsNone(evaluate("smc_fib50", self.bars, SECTOR, STATS,
                                   context={"top_turnover": False}))

    def test_plan_risk_cap(self):
        wild = bars([100] * 60)
        wild[-1] = dict(wild[-1], low=50.0)
        for b in wild[-10:]:
            b["low"] = 50.0
        self.assertIsNone(make_plan(wild, 100.0))

    def test_simulate_target_after_demat(self):
        rec = {"strategy": "footprint_combo", "symbol": "TEST",
               "sector": "Commercial Banks",
               "signal_date": self.bars[0]["date"], "status": "pending",
               "entry_limit": 100.0, "stop": 95.0, "target": 107.5,
               "buy_date": None, "buy_price": None, "sell_date": None,
               "sell_price": None, "exit_reason": None,
               "return_pct": None, "result": None, "sessions_held": 0}
        future = bars([100, 99, 120, 120, 107],
                      start=datetime.date(2026, 1, 1))
        simulate_record(rec, future)
        self.assertEqual(rec["status"], "closed")
        self.assertEqual(rec["exit_reason"], "target")
        self.assertEqual(rec["result"], "WIN")

    def test_simulate_time_exit_20(self):
        rec = {"strategy": "sector_rs_ema20", "symbol": "TEST",
               "sector": "Hydro Power",
               "signal_date": "2026-01-01", "status": "pending",
               "entry_limit": 100.0, "stop": 90.0, "target": 130.0,
               "buy_date": None, "buy_price": None, "sell_date": None,
               "sell_price": None, "exit_reason": None,
               "return_pct": None, "result": None, "sessions_held": 0}
        flat = bars([100] * 30, start=datetime.date(2026, 1, 1))
        simulate_record(rec, flat)
        self.assertEqual(rec["exit_reason"], "time_exit")
        self.assertEqual(rec["sessions_held"], 20)

    def test_summarize(self):
        recs = [{"strategy": "top_down", "status": "closed",
                 "return_pct": 3.0},
                {"strategy": "top_down", "status": "closed",
                 "return_pct": -1.0},
                {"strategy": "top_down", "status": "open",
                 "return_pct": None}]
        sm = summarize(recs, "top_down")
        self.assertEqual(sm["win_pct"], 50.0)
        self.assertEqual(sm["avg_pct"], 1.0)
        self.assertEqual(sm["pf"], 3.0)

    def test_slugs_unique_and_clickable(self):
        slugs = [s["slug"] for s in STRATEGIES]
        self.assertEqual(slugs, ["top-down-combined", "footprint-combo",
                                 "sector-rs-ema20", "smc-fib50",
                                 "sr-role-reversal", "weekly-ema-macd"])
        self.assertEqual(len(set(slugs)), 6)
        for s in STRATEGIES:
            self.assertIs(strategy_by_slug(s["slug"]), s)
        self.assertIsNone(strategy_by_slug("unknown-strategy"))

    def test_payload_strategies_have_slug(self):
        payload = build_payload([], "2026-12-31", 0)
        self.assertEqual([s["slug"] for s in payload["strategies"]],
                         [s["slug"] for s in STRATEGIES])

    def test_enrich_old_snapshot_adds_slug(self):
        old = {"strategies": [{"key": "footprint_combo", "candidates": []}]}
        enrich_payload(old)
        self.assertEqual(old["strategies"][0]["slug"], "footprint-combo")
