from datetime import date, timedelta
from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .footprint_daily import ACCURACY_NOTE, accuracy_summary, analyze_stock
from .models import Broker, Company, DailyPrice, FloorsheetContract


def levels(buying, selling, rate=100.0, trades=30):
    return [{"rate": rate, "buying_qty": buying, "selling_qty": selling,
             "trades": trades, "total_qty": buying + selling}]


class FootprintScoringTests(TestCase):
    def test_strong_buying_green_candle_is_buy_setup(self):
        candle = {"open": 100, "high": 106, "low": 99, "close": 105,
                  "volume": 30000}
        row = analyze_stock(levels(8000, 2000, rate=102), candle,
                            volume_ratio=2.0)
        self.assertIn(row["decision"], ("Buy Setup", "Strong Buy Setup"))
        self.assertGreaterEqual(row["score"], 62)
        self.assertTrue(row["reasons"])
        self.assertIsNotNone(row["entry"])
        self.assertLess(row["stop"], row["entry"])
        self.assertGreater(row["target"], row["entry"])

    def test_strong_selling_red_candle_is_avoid(self):
        candle = {"open": 105, "high": 106, "low": 99, "close": 100,
                  "volume": 30000}
        row = analyze_stock(levels(1500, 8500, rate=103), candle,
                            volume_ratio=2.0)
        self.assertIn(row["decision"], ("Avoid", "Strong Avoid"))
        self.assertIsNone(row["entry"])

    def test_buying_absorption_detected(self):
        candle = {"open": 102, "high": 105, "low": 95, "close": 104,
                  "volume": 20000}
        lv = [
            {"rate": 96.0, "buying_qty": 4000, "selling_qty": 3000,
             "trades": 20, "total_qty": 7000},
            {"rate": 104.0, "buying_qty": 1500, "selling_qty": 500,
             "trades": 10, "total_qty": 2000},
        ]
        row = analyze_stock(lv, candle)
        self.assertEqual(row["absorption"], "Buying absorption at lows")
        self.assertTrue(any("absorption" in r for r in row["reasons"]))

    def test_low_liquidity_capped_at_watch(self):
        candle = {"open": 100, "high": 106, "low": 99, "close": 105,
                  "volume": 300}
        row = analyze_stock(levels(240, 60, rate=102, trades=5), candle)
        self.assertEqual(row["decision"], "Watch")
        self.assertTrue(any("Low liquidity" in r for r in row["reasons"]))

    def test_poc_is_max_volume_level(self):
        candle = {"open": 100, "high": 106, "low": 99, "close": 104,
                  "volume": 20000}
        lv = levels(1000, 1000, rate=100) + levels(5000, 1000, rate=103)
        row = analyze_stock(lv, candle)
        self.assertEqual(row["poc"], 103.0)
        self.assertGreater(row["close_vs_poc_pct"], 0)


class DailyFootprintPageTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            symbol="HDL", name="Himalayan Distillery Limited",
            sector="Manufacturing And Processing")
        self.buyer = Broker.objects.create(code="1", name="Buyer")
        self.seller = Broker.objects.create(code="2", name="Seller")
        self.day = date(2026, 12, 23)
        for i in range(25):
            DailyPrice.objects.create(
                company=self.company, date=self.day - timedelta(days=25 - i),
                open=Decimal("1000"), high=Decimal("1010"),
                low=Decimal("990"), close=Decimal("1005"), volume=10000)
        DailyPrice.objects.create(
            company=self.company, date=self.day, open=Decimal("1000"),
            high=Decimal("1030"), low=Decimal("995"),
            close=Decimal("1025"), volume=30000)
        # Rising rates -> tick rule classifies as buying.
        for i in range(40):
            FloorsheetContract.objects.create(
                company=self.company, date=self.day,
                contract_id=f"C{i}", buyer_broker=self.buyer,
                seller_broker=self.seller, quantity=200,
                rate=Decimal("1000") + Decimal(i))

    def test_page_loads_with_decision_and_reasons(self):
        response = self.client.get(reverse("daily_candle_footprint"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Daily Candle Footprint")
        self.assertContains(response, "HDL")
        self.assertContains(response, "buying pressure: Latest-day delta")
        self.assertContains(response, reverse("chart_detail", args=["HDL"]))

    def test_page_honest_accuracy_note_without_history(self):
        response = self.client.get(reverse("daily_candle_footprint"))
        self.assertContains(response, "not enough history yet")
        self.assertNotContains(response, "90%")
        summary = accuracy_summary()
        self.assertEqual(summary["note"], ACCURACY_NOTE)
        self.assertEqual(summary["contract_days"], 1)

    def test_page_search_filter(self):
        response = self.client.get(
            reverse("daily_candle_footprint"), {"q": "NOPE"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No stock matched")

    def test_nav_and_market_menu_link(self):
        response = self.client.get(reverse("daily_candle_footprint"))
        self.assertContains(response, reverse("daily_candle_footprint"))
        market = self.client.get(reverse("phase1_page", args=["market"]))
        self.assertContains(market, "Daily Footprint")
        self.assertContains(market, reverse("daily_candle_footprint"))
        menu = self.client.get(
            reverse("phase1_page", args=["market-toppers"]))
        self.assertContains(menu, "Daily Footprint")

    def test_page_without_contract_data(self):
        FloorsheetContract.objects.all().delete()
        response = self.client.get(reverse("daily_candle_footprint"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No floorsheet contract data")


class MultiDayFootprintTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            symbol="ECL", name="Test Hydro", sector="Hydro Power")
        self.buyer = Broker.objects.create(code="1", name="Buyer")
        self.seller = Broker.objects.create(code="2", name="Seller")
        self.latest = date(2026, 12, 23)
        # 3 contract days of strong buying, rising price/POC.
        for offset, base in [(2, 100), (1, 103), (0, 106)]:
            day = self.latest - timedelta(days=offset)
            DailyPrice.objects.create(
                company=self.company, date=day, open=Decimal(base),
                high=Decimal(base + 6), low=Decimal(base - 1),
                close=Decimal(base + 5), volume=30000)
            rate = Decimal(base)
            for i in range(30):
                rate += Decimal("0.2")  # rising rates = buying tick rule
                FloorsheetContract.objects.create(
                    company=self.company, date=day,
                    contract_id=str(100000 + i),
                    buyer_broker=self.buyer, seller_broker=self.seller,
                    quantity=200, rate=rate)

    def test_multi_day_combines_days_and_reports_honestly(self):
        from .footprint_daily import analyze_multi_day
        rows, days_available, window = analyze_multi_day()
        self.assertEqual((days_available, window), (3, 15))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["days_used"], 3)
        self.assertGreater(row["cum_delta_pct"], 0)
        self.assertEqual(row["positive_days"], 3)
        self.assertIsNotNone(row["poc_migration_pct"])
        self.assertTrue(any("Main 3-day cumulative delta" in r
                            for r in row["reasons"]))

    def test_page_shows_days_of_window(self):
        response = self.client.get(reverse("daily_candle_footprint"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "3 of 15")
        self.assertContains(response, "3/15")

    def test_short_history_note_on_chart(self):
        response = self.client.get(
            reverse("chart_detail", args=["ECL"]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Only 3 candles stored")


class MissingExactDateCandleTests(TestCase):
    """Contracts on latest day but no DailyPrice that exact day."""

    def setUp(self):
        self.buyer = Broker.objects.create(code="1", name="Buyer")
        self.seller = Broker.objects.create(code="2", name="Seller")
        self.day = date(2026, 12, 22)

    def _contracts(self, company):
        for i in range(40):
            FloorsheetContract.objects.create(
                company=company, date=self.day, contract_id=f"C{i}",
                buyer_broker=self.buyer, seller_broker=self.seller,
                quantity=200, rate=Decimal("500") + Decimal(i))

    def test_fallback_to_latest_candle_before_contract_day(self):
        from .footprint_daily import analyze_day
        company = Company.objects.create(
            symbol="SOPL", name="Test Pharma", sector="Manufacturing")
        for offset in range(25, 1, -1):  # last candle 2 days before
            DailyPrice.objects.create(
                company=company, date=self.day - timedelta(days=offset),
                open=Decimal("500"), high=Decimal("515"),
                low=Decimal("495"), close=Decimal("512"), volume=4000)
        self._contracts(company)
        rows = analyze_day(self.day)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["close"], 512.0)
        self.assertEqual(row["price_date"],
                         (self.day - timedelta(days=2)).isoformat())
        self.assertIsNotNone(row["close_vs_poc_pct"])
        self.assertIsNotNone(row["volume_ratio"])
        # Audit fix: stale candle must never create a Buy plan.
        self.assertEqual(row["decision"], "Watch")
        self.assertIsNone(row["entry"])
        self.assertIsNone(row["stop"])
        self.assertIsNone(row["target"])
        self.assertTrue(row["stale_candle"])
        self.assertTrue(any("No candle stored on" in r
                            for r in row["reasons"]))

    def test_no_price_anywhere_keeps_dash_with_reason(self):
        from .footprint_daily import analyze_day
        company = Company.objects.create(
            symbol="NEWCO", name="New Listing", sector="Hydro Power")
        self._contracts(company)
        rows = analyze_day(self.day)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertIsNone(row["close"])
        self.assertIsNone(row["entry"])
        self.assertTrue(any("close/entry unavailable" in r
                            for r in row["reasons"]))


class FootprintExactnessTests(TestCase):
    def test_entry_is_poc_not_close_and_exact_percentages(self):
        candle = {"open": 610, "high": 625, "low": 597.8, "close": 621.0, "volume": 100000}
        lv = [{"rate": 613.4, "buying_qty": 793, "selling_qty": 207, "trades": 40, "total_qty": 1000}]
        row = analyze_stock(lv, candle, coverage_pct=100.0)
        self.assertEqual(row["buy_pct"], 79.3)
        self.assertEqual(row["sell_pct"], 20.7)
        self.assertEqual(row["delta_pct"], 58.6)
        if row["entry"] is not None:
            self.assertEqual(row["entry"], 613.4)
            self.assertNotEqual(row["entry"], row["close"])

    def test_partial_coverage_caps_at_watch(self):
        candle = {"open": 100, "high": 106, "low": 99, "close": 105, "volume": 30000}
        row = analyze_stock(levels(8000, 2000, rate=102), candle, volume_ratio=2.0, coverage_pct=48.5)
        self.assertEqual(row["decision"], "Watch")
        self.assertIsNone(row["entry"])

    def test_chronological_trades_reverses_desc_import(self):
        from .charts import chronological_trades, aggregate_footprint
        # Stored newest-first (contractId desc): rates 103,102,101 in DB.
        rows = [("3", 1, 103, 100), ("2", 2, 102, 100), ("1", 3, 101, 100)]
        trades = chronological_trades(rows)
        self.assertEqual([r for r, q in trades], [101, 102, 103])
        lv = aggregate_footprint(trades, day_open=100)
        self.assertEqual(sum(l["buying_qty"] for l in lv), 300)


class DistributionGateTests(TestCase):
    """2026-12-29 lesson: PRVU/HBL/LSL Strong Buy at resistance on a
    volume spike fell next day. Gate must cap such rows at Watch."""

    def test_spike_at_resistance_with_rejection_caps_watch(self):
        candle = {"open": 195, "high": 203, "low": 192, "close": 198, "volume": 500000}
        row = analyze_stock(levels(8000, 2000, rate=200), candle,
                            volume_ratio=4.88, coverage_pct=100.0,
                            resistance=202.0)
        self.assertTrue(row["distribution_risk"])
        self.assertEqual(row["decision"], "Watch")
        self.assertIsNone(row["entry"])

    def test_spike_below_resistance_not_gated(self):
        candle = {"open": 100, "high": 106, "low": 99, "close": 105, "volume": 30000}
        row = analyze_stock(levels(8000, 2000, rate=102), candle,
                            volume_ratio=3.0, coverage_pct=100.0,
                            resistance=150.0)
        self.assertFalse(row["distribution_risk"])

    def test_six_filters_only_with_counts(self):
        from django.test import RequestFactory
        from unittest.mock import patch
        rows = [{"symbol": s, "name": s, "decision": d, "score": 50,
                 "days_used": 10, "close": 100, "buy_pct": 50, "sell_pct": 50,
                 "delta_pct": 0, "cum_delta_pct": 0, "poc": 100,
                 "close_vs_poc_pct": 0, "volume_ratio": 1, "entry": None,
                 "stop": None, "target": None, "reasons": []}
                for s, d in [("AAA", "Strong Buy Setup"), ("BBB", "Watch"),
                             ("CCC", "Strong Avoid")]]
        snap = {"day": "2026-12-28", "rows": rows, "days_available": 10,
                "window": 10, "accuracy": {"note": "x"}}
        with patch("market.footprint_daily.get_snapshot", return_value=snap):
            from .views import daily_candle_footprint
            resp = daily_candle_footprint(
                RequestFactory().get("/x/?decision=Watch"))
        html = resp.content.decode()
        for label in ["All Decisions (3)", "Strong Buy (1)", "Buy (0)",
                      "Watch (1)", "Avoid (0)", "Strong Avoid (1)"]:
            self.assertIn(label, html)
        self.assertNotIn("Top Candidates", html)
        self.assertNotIn("Paper Buy", html)


class SellingExhaustionReversalTests(TestCase):
    def _day(self, close, delta_pct, vol=1.0, absorption=None, poc=None):
        qty = 10000
        buying = int(qty * (50 + delta_pct / 2) / 100)
        return {"score": 20, "decision": "Strong Avoid", "reasons": [],
                "total_buying": buying, "total_selling": qty - buying,
                "total_qty": qty, "trades": 100, "delta": buying - (qty - buying),
                "delta_pct": delta_pct, "buy_pct": 50, "sell_pct": 50,
                "poc": poc or close, "close": close,
                "close_vs_poc_pct": 0, "absorption": absorption,
                "distribution_risk": False, "volume_ratio": vol,
                "entry": None, "entry_zone": None, "stop": None,
                "target": None, "coverage_pct": 100.0,
                "candle_low": close * 0.97, "candle_high": close * 1.03}

    def test_exhaustion_lifts_strong_avoid_to_watch_not_buy(self):
        from .footprint_daily import combine_multi_day
        rows = [self._day(120 - i * 3, -60, poc=120 - i * 3) for i in range(9)]
        rows.append(self._day(93, -20, vol=4.0,
                              absorption="Buying absorption at lows", poc=92))
        combined = combine_multi_day(rows)
        self.assertTrue(combined["reversal_candidate"])
        self.assertGreaterEqual(combined["reversal_score"], 55)
        self.assertEqual(combined["decision"], "Watch")  # never Buy
        self.assertIsNone(combined["entry"])
        self.assertTrue(any("Reversal Watch" in r for r in combined["reasons"]))
        self.assertIsNotNone(combined["reversal_trigger"])

    def test_no_climax_no_reversal(self):
        from .footprint_daily import combine_multi_day
        rows = [self._day(120 - i * 3, -60) for i in range(10)]
        combined = combine_multi_day(rows)  # vol 1.0, no climax
        self.assertFalse(combined["reversal_candidate"])
        self.assertIn(combined["decision"], ("Avoid", "Strong Avoid"))

    def test_not_oversold_no_reversal(self):
        from .footprint_daily import detect_selling_exhaustion
        rows = [self._day(100, 10, vol=5.0) for _ in range(5)]
        score, _ = detect_selling_exhaustion(rows, 10.0, 20.0, 2.0, 1)
        self.assertEqual(score, 0)


class SuperTrendGateTests(TestCase):
    """Alex 2026-12-29: Strong Buy Setup requires SuperTrend 10:2
    green/positive. Red (or unknown) demotes Strong Buy to Buy Setup."""

    def _strong(self, trend):
        candle = {"open": 100, "high": 106, "low": 99, "close": 105,
                  "volume": 30000}
        return analyze_stock(levels(8000, 2000, rate=102), candle,
                             volume_ratio=2.0, coverage_pct=100.0,
                             supertrend_trend=trend,
                             supertrend_value=98.5)

    def test_green_supertrend_allows_strong_buy(self):
        row = self._strong(1)
        self.assertGreaterEqual(row["score"], 75)
        self.assertEqual(row["decision"], "Strong Buy Setup")
        self.assertTrue(any("SuperTrend 10:2 green" in r
                            for r in row["reasons"]))

    def test_red_supertrend_demotes_strong_buy_to_buy(self):
        row = self._strong(-1)
        self.assertGreaterEqual(row["score"], 75)
        self.assertEqual(row["decision"], "Buy Setup")
        self.assertIsNotNone(row["entry"])  # plan kept, label demoted
        self.assertTrue(any("SuperTrend 10:2 red" in r
                            for r in row["reasons"]))

    def test_unknown_supertrend_cannot_confirm_strong_buy(self):
        row = self._strong(None)
        self.assertEqual(row["decision"], "Buy Setup")
        self.assertTrue(any("unavailable" in r for r in row["reasons"]))

    def test_combined_strong_buy_demoted_when_red(self):
        from .footprint_daily import combine_multi_day
        rows = [self._strong(-1) for _ in range(3)]
        combined = combine_multi_day(rows)
        self.assertNotEqual(combined["decision"], "Strong Buy Setup")
        self.assertEqual(combined["supertrend_trend"], -1)

    def test_fresh_green_flip_gets_more_score(self):
        candle = {"open": 100, "high": 103, "low": 99, "close": 101,
                  "volume": 30000}
        base = analyze_stock(levels(6500, 3500, rate=102), candle,
                             coverage_pct=100.0, supertrend_trend=1,
                             supertrend_value=98.5)
        fresh = analyze_stock(levels(6500, 3500, rate=102), candle,
                              coverage_pct=100.0, supertrend_trend=1,
                              supertrend_value=98.5,
                              supertrend_flip_days_ago=0)
        older = analyze_stock(levels(6500, 3500, rate=102), candle,
                              coverage_pct=100.0, supertrend_trend=1,
                              supertrend_value=98.5,
                              supertrend_flip_days_ago=10)
        self.assertEqual(fresh["score"], base["score"] + 8)
        self.assertTrue(fresh["supertrend_fresh_flip"])
        self.assertEqual(older["score"], base["score"])
        self.assertFalse(older["supertrend_fresh_flip"])
        self.assertTrue(any("Fresh SuperTrend green flip" in r
                            for r in fresh["reasons"]))

    def test_no_flip_bonus_when_red(self):
        candle = {"open": 100, "high": 103, "low": 99, "close": 101,
                  "volume": 30000}
        row = analyze_stock(levels(6500, 3500, rate=102), candle,
                            coverage_pct=100.0, supertrend_trend=-1,
                            supertrend_value=105.0,
                            supertrend_flip_days_ago=0)
        self.assertFalse(row["supertrend_fresh_flip"])


class FibonacciRetracementTests(TestCase):
    """Alex 2026-12-29 SNORL: swing high 995.95, low 635.21, close 761.
    Retrace support 0.236 = 720.35, resistance 0.382 = 773.02,
    next target 0.5 = 815.58."""

    def _snorl_candles(self):
        candles = [{"high": 900, "low": 850, "close": 880}] * 5
        candles.append({"high": 995.95, "low": 950, "close": 970})
        candles += [{"high": 800, "low": 700, "close": 750}] * 10
        candles.append({"high": 660, "low": 635.21, "close": 650})
        candles += [{"high": 770, "low": 720, "close": 761}] * 5
        return candles

    def test_snorl_levels_support_resistance_target(self):
        from .footprint_daily import fibonacci_retracement
        fib = fibonacci_retracement(self._snorl_candles(), close=761.0)
        self.assertEqual(fib["direction"], "downtrend_retracement")
        self.assertAlmostEqual(fib["levels"]["0.236"], 720.35, places=1)
        self.assertAlmostEqual(fib["levels"]["0.382"], 773.02, places=1)
        self.assertAlmostEqual(fib["levels"]["0.500"], 815.58, places=1)
        self.assertAlmostEqual(fib["support"], 720.35, places=1)
        self.assertAlmostEqual(fib["resistance"], 773.02, places=1)
        self.assertAlmostEqual(fib["next_target"], 815.58, places=1)
        # 761 sits just below 773 resistance: retrace risk, -6.
        self.assertEqual(fib["score_adjustment"], -6)

    def test_uptrend_pullback_levels(self):
        from .footprint_daily import fibonacci_retracement
        candles = [{"high": 110, "low": 100, "close": 105}] * 5
        candles += [{"high": 200, "low": 180, "close": 195}] * 20
        fib = fibonacci_retracement(candles, close=176.2)
        self.assertEqual(fib["direction"], "uptrend_retracement")
        self.assertAlmostEqual(fib["levels"]["0.236"], 176.4, places=1)
        self.assertAlmostEqual(fib["levels"]["0.618"], 138.2, places=1)

    def test_small_swing_returns_none(self):
        from .footprint_daily import fibonacci_retracement
        candles = [{"high": 105, "low": 100, "close": 102}] * 30
        self.assertIsNone(fibonacci_retracement(candles, close=102))

    def test_score_adjustment_applied_in_analyze_stock(self):
        from .footprint_daily import fibonacci_retracement
        candle = {"open": 750, "high": 770, "low": 740, "close": 761,
                  "volume": 30000}
        base = analyze_stock(levels(8000, 2000, rate=755), candle,
                             coverage_pct=100.0, supertrend_trend=1)
        fib = fibonacci_retracement(self._snorl_candles(), close=761.0)
        with_fib = analyze_stock(levels(8000, 2000, rate=755), candle,
                                 coverage_pct=100.0, supertrend_trend=1,
                                 fibonacci=fib)
        self.assertEqual(with_fib["score"], base["score"] - 6)
        self.assertAlmostEqual(with_fib["fib_support"], 720.35, places=1)
        self.assertTrue(any("Fibonacci swing" in r
                            for r in with_fib["reasons"]))

    def test_bounce_from_golden_support_helps(self):
        from .footprint_daily import fibonacci_retracement
        # Close just above 0.5 level 815.58.
        fib = fibonacci_retracement(self._snorl_candles(), close=820.0)
        self.assertEqual(fib["support_ratio"], "0.500")
        self.assertGreater(fib["score_adjustment"], 0)


class FifteenDaySystemTests(TestCase):
    """Alex 2026-12-30: 15-day system, 10 main (95%) + prior 5 (5%
    confirmation), latest day capped, operator gate ANLB/BJHL."""

    def _row(self, delta, qty=20000, score=80, poc=750.0, close=761.0,
             trades=183):
        buying = (qty + delta) // 2
        return {"score": score, "decision": "Strong Buy Setup",
                "reasons": [], "total_buying": buying,
                "total_selling": qty - buying, "total_qty": qty,
                "trades": trades, "delta": delta,
                "delta_pct": round(delta / qty * 100, 2),
                "buy_pct": 50, "sell_pct": 50, "poc": poc,
                "poc_qty": 6000, "close": close,
                "close_vs_poc_pct": 0, "absorption": None,
                "distribution_risk": False, "operator_risk": False,
                "volume_ratio": 1.2, "entry": poc, "entry_zone": [poc, close],
                "stop": poc * 0.98, "target": close * 1.08,
                "coverage_pct": 100.0, "candle_low": close * 0.98,
                "candle_high": close * 1.01, "supertrend_trend": 1}

    def test_snorl_pattern_13_of_15_prior_confirmation(self):
        from .footprint_daily import combine_multi_day
        # Prior 3 days + main 10; SNORL-like green deltas incl.
        # Dec22 +3355, Dec23 +711, Dec28 +17147, Dec29 +11524.
        deltas = [2000, 2500, 3000, 3355, 711, 4000, 5000, 6000,
                  7000, 8000, 9000, 17147, 11524]
        rows = [self._row(d, poc=720 + i * 4) for i, d in enumerate(deltas)]
        rows[-1]["poc"] = 769.9  # Dec29 latest-day POC (Alex)
        combined = combine_multi_day(rows)
        self.assertEqual(combined["days_used"], 13)
        self.assertEqual(combined["main_days"], 10)
        self.assertEqual(combined["prior_days"], 3)
        self.assertEqual(combined["latest_poc"], 769.9)
        self.assertIsNotNone(combined["multi_poc"])
        self.assertGreater(combined["cum_delta_pct"], 0)
        self.assertTrue(any("Prior 3-day cumulative delta" in r
                            and "agrees" in r for r in combined["reasons"]))
        self.assertTrue(any("not one-day analysis" in r
                            for r in combined["reasons"]))

    def test_prior_disagreement_small_penalty_only(self):
        from .footprint_daily import combine_multi_day
        main = [self._row(6000) for _ in range(10)]
        agree = combine_multi_day([self._row(6000) for _ in range(5)] + main)
        disagree = combine_multi_day(
            [self._row(-6000, score=20) for _ in range(5)] + main)
        self.assertGreater(agree["score"], disagree["score"])
        self.assertLessEqual(agree["score"] - disagree["score"], 6)
        self.assertTrue(any("disagrees" in r
                            for r in disagree["reasons"]))

    def test_latest_day_cannot_dominate(self):
        from .footprint_daily import combine_multi_day
        weak = [self._row(-8000, score=15) for _ in range(9)]
        combined = combine_multi_day(weak + [self._row(18000, score=100)])
        # One huge latest day must not create a Buy from 9 weak days.
        self.assertNotIn(combined["decision"],
                         ("Buy Setup", "Strong Buy Setup"))

    def test_operator_gate_anlb_bjhl_not_snorl(self):
        # ANLB: main volume ~4450, close painted 4998, thin.
        anlb = analyze_stock(
            [{"rate": 4450.0, "buying_qty": 900, "selling_qty": 600,
              "trades": 50, "total_qty": 1500},
             {"rate": 4998.0, "buying_qty": 184, "selling_qty": 0,
              "trades": 15, "total_qty": 184}],
            {"open": 4451, "high": 4998, "low": 4401.3, "close": 4998,
             "volume": 1684}, volume_ratio=1.9, coverage_pct=100.0,
            supertrend_trend=1)
        self.assertTrue(anlb["operator_risk"])
        self.assertEqual(anlb["decision"], "Watch")
        self.assertIsNone(anlb["entry"])
        # BJHL: main volume 475-476, close 485 last moment, 0.4x vol.
        bjhl = analyze_stock(
            [{"rate": 475.5, "buying_qty": 700, "selling_qty": 400,
              "trades": 40, "total_qty": 1100},
             {"rate": 485.0, "buying_qty": 394, "selling_qty": 0,
              "trades": 15, "total_qty": 394}],
            {"open": 478, "high": 485, "low": 473.2, "close": 485,
             "volume": 1494}, volume_ratio=0.4, coverage_pct=100.0,
            supertrend_trend=1)
        self.assertTrue(bjhl["operator_risk"])
        self.assertEqual(bjhl["decision"], "Watch")
        # SNORL genuine: 22,892 kitta, 183 trades, close near POC/VWAP.
        snorl = analyze_stock(
            [{"rate": 760.0, "buying_qty": 9000, "selling_qty": 4000,
              "trades": 100, "total_qty": 13000},
             {"rate": 769.9, "buying_qty": 6000, "selling_qty": 3892,
              "trades": 83, "total_qty": 9892}],
            {"open": 746, "high": 770, "low": 746, "close": 761,
             "volume": 22892}, volume_ratio=1.2, coverage_pct=100.0,
            supertrend_trend=1)
        self.assertFalse(snorl["operator_risk"])
        self.assertEqual(snorl["poc"], 760.0)


class BulkDivergenceTests(TestCase):
    """Alex 2026-12-30 evening: SHINE Strong Buy on -3.8% latest
    delta, STC trapped buyers, UMHL 30k block, ULBSL POC ranking,
    exact delta labels."""

    def _row(self, delta, qty=20000, score=80, poc=750.0, close=761.0):
        buying = (qty + delta) // 2
        return {"score": score, "decision": "Strong Buy Setup",
                "reasons": [], "total_buying": buying,
                "total_selling": qty - buying, "total_qty": qty,
                "trades": 183, "delta": delta,
                "delta_pct": round(delta / qty * 100, 2),
                "buy_pct": 50, "sell_pct": 50, "poc": poc,
                "poc_qty": 6000, "close": close,
                "close_vs_poc_pct": 0, "absorption": None,
                "distribution_risk": False, "operator_risk": False,
                "volume_ratio": 1.2, "entry": poc, "entry_zone": [poc, close],
                "stop": poc * 0.98, "target": close * 1.08,
                "coverage_pct": 100.0, "candle_low": close * 0.98,
                "candle_high": close * 1.01, "supertrend_trend": 1}

    def test_pressure_wording_thresholds(self):
        from .footprint_daily import pressure_label
        self.assertEqual(pressure_label(-3.82), "Mild selling pressure")
        self.assertEqual(pressure_label(50.34), "Strong buying pressure")
        self.assertEqual(pressure_label(92.56), "Strong buying pressure")
        self.assertEqual(pressure_label(-20), "Moderate selling pressure")
        self.assertEqual(pressure_label(5), "Mild buying pressure")

    def test_shine_contradiction_cannot_strong_buy(self):
        from .footprint_daily import combine_multi_day
        # SHINE: main10 cum +21.2%, 5/10 buying, latest -3.82% close low.
        rows = [self._row(9000, score=85, poc=400 + i) for i in range(5)]
        rows += [self._row(1000, score=70, poc=405 + i) for i in range(4)]
        shine_latest = analyze_stock(
            [{"rate": 413.0, "buying_qty": 4810, "selling_qty": 5190,
              "trades": 120, "total_qty": 10000}],
            {"open": 420, "high": 425, "low": 408, "close": 409,
             "volume": 10000}, volume_ratio=1.1, coverage_pct=100.0,
            supertrend_trend=1)
        self.assertTrue(shine_latest["latest_contradiction"])
        self.assertTrue(any("Mild selling pressure: Latest-day delta"
                            in r for r in shine_latest["reasons"]))
        self.assertFalse(any("Strong selling" in r
                             for r in shine_latest["reasons"]))
        shine_latest.update({"score": 90, "supertrend_trend": 1})
        combined = combine_multi_day(rows + [shine_latest])
        self.assertNotEqual(combined["decision"], "Strong Buy Setup")
        self.assertTrue(any("Main 10-day cumulative delta "
                            "(volume-weighted)" in r
                            for r in combined["reasons"]))

    def test_stc_trapped_buyers_divergence(self):
        # STC Dec 18: buying 671, selling 52, delta +619, red candle
        # open 5799.5 high 5800 low/close 5735.3, 10 trades.
        stc = analyze_stock(
            [{"rate": 5799.5, "buying_qty": 671, "selling_qty": 0,
              "trades": 7, "total_qty": 671},
             {"rate": 5735.3, "buying_qty": 0, "selling_qty": 52,
              "trades": 3, "total_qty": 52}],
            {"open": 5799.5, "high": 5800, "low": 5735.3,
             "close": 5735.3, "volume": 723},
            volume_ratio=1.6, coverage_pct=100.0, supertrend_trend=1)
        self.assertEqual(stc["divergence"], "trapped_buyers")
        self.assertNotIn(stc["decision"],
                         ("Buy Setup", "Strong Buy Setup"))
        self.assertTrue(any("trapped buyers" in r
                            for r in stc["reasons"]))

    def test_selling_absorption_divergence_bonus(self):
        row = analyze_stock(
            [{"rate": 500.0, "buying_qty": 3000, "selling_qty": 7000,
              "trades": 150, "total_qty": 10000}],
            {"open": 490, "high": 512, "low": 488, "close": 510,
             "volume": 10000}, volume_ratio=1.3, coverage_pct=100.0,
            supertrend_trend=1)
        self.assertEqual(row["divergence"], "selling_absorption")

    def test_umhl_block_transfer_capped(self):
        from .footprint_daily import (block_adjusted_delta_pct,
                                      combine_multi_day, detect_block)
        # UMHL Dec 29: 30,000 at 497 broker 62->100 of 35,158 total.
        contracts = (
            [{"rate": 497, "qty": 10000, "buyer": 100, "seller": 62,
              "side": "buying"}] * 2
            + [{"rate": 497, "qty": 5000, "buyer": 100, "seller": 62,
                "side": "buying"}] * 2
            + [{"rate": 500 + i, "qty": 515, "buyer": 34 + i,
                "seller": 58, "side": "buying" if i % 2 else "selling"}
               for i in range(10)])
        block = detect_block(contracts)
        self.assertIsNotNone(block)
        self.assertGreater(block["share_pct"], 70)
        self.assertEqual(block["buyer"], 100)
        self.assertEqual(block["seller"], 62)
        adj, capped = block_adjusted_delta_pct(30000, 35158, block)
        self.assertTrue(capped)
        self.assertLessEqual(adj, 45)  # raw ~85%, capped near 40%
        # Combined: weak prior/main -> Watch on block day.
        rows = [self._row(500, score=60) for _ in range(12)]
        latest = self._row(30000, qty=35158, score=95)
        latest["block"] = block
        latest["block_transfer"] = True
        combined = combine_multi_day(rows + [latest])
        self.assertEqual(combined["decision"], "Watch")
        # Genuine strong main+prior -> at most Buy, never Strong Buy.
        strong = [self._row(9000, score=90) for _ in range(12)]
        combined2 = combine_multi_day(strong + [dict(latest)])
        self.assertEqual(combined2["decision"], "Buy Setup")

    def test_ulbsl_poc_falling_bounded_not_below_shine(self):
        from .footprint_daily import combine_multi_day
        # ULBSL-type: cum +62%, prior agrees, POC falling -12%.
        ulbsl = [self._row(12400, score=88, poc=2700 - i * 36)
                 for i in range(13)]
        ulbsl[-1]["poc"] = 2443.4
        combined = combine_multi_day(ulbsl)
        self.assertIn(combined["decision"],
                      ("Buy Setup", "Strong Buy Setup"))
        self.assertTrue(any("penalty bounded" in r
                            for r in combined["reasons"]))
        self.assertTrue(any("Prior 3-day cumulative delta" in r
                            for r in combined["reasons"]))


class AuditFixTests(TestCase):
    """ChatGPT audit 2026-12-30 fixes."""

    def test_block_adjusted_multi_day_and_poc(self):
        from .footprint_daily import analyze_stock, combine_multi_day, detect_block
        candle = {"open": 495, "high": 510, "low": 493, "close": 505,
                  "volume": 35158}
        lv = [{"rate": 497.0, "buying_qty": 30000, "selling_qty": 0,
               "trades": 3, "total_qty": 30000},
              {"rate": 505.0, "buying_qty": 1000, "selling_qty": 4000,
               "trades": 40, "total_qty": 5000}]
        contracts = ([{"rate": 497, "qty": q, "buyer": 100, "seller": 62,
                       "side": "buying"} for q in (10000, 10000, 10000)]
                     + [{"rate": 505, "qty": 100, "buyer": 1, "seller": 2,
                         "side": "selling"}] * 50)
        block = detect_block(contracts)
        row = analyze_stock(lv, candle, block=block, supertrend_trend=1)
        # Adjusted delta far below raw +74%; POC no longer raw block level
        # dominating at full 30,000.
        self.assertLess(row["adj_delta"], row["delta"])
        self.assertLess(row["_level_qty"][497.0], 30000)
        combined = combine_multi_day([dict(row, score=80)] * 3)
        self.assertLess(combined["cum_delta_pct"], 74)

    def test_absorption_requires_zone_delta(self):
        candle = {"open": 102, "high": 105, "low": 95, "close": 104,
                  "volume": 20000}
        lv = [{"rate": 96.0, "buying_qty": 1000, "selling_qty": 6000,
               "trades": 20, "total_qty": 7000},
              {"rate": 104.0, "buying_qty": 1500, "selling_qty": 500,
               "trades": 10, "total_qty": 2000}]
        row = analyze_stock(lv, candle)
        self.assertIsNone(row["absorption"])

    def test_simulate_trade_stop_target_demat(self):
        from .footprint_daily import simulate_trade
        fut = [(i, 100, 112, 99, 110) for i in range(6)]  # target early
        sim = simulate_trade(100, 95, 110, fut)
        self.assertTrue(sim["early_target_touch"])
        self.assertEqual(sim["outcome"], "target")
        self.assertGreaterEqual(sim["sessions"], 4)
        fut2 = [(i, 100, 101, 94, 96) for i in range(6)]
        self.assertEqual(simulate_trade(100, 95, 110, fut2)["outcome"], "stop")
        self.assertIsNone(simulate_trade(100, 95, 110,
                                         [(0, 115, 116, 114, 115)]))


class PaperTrackingTests(TestCase):
    """Paper variants only; live rules unchanged (2026-12-30)."""

    def test_variants_separate(self):
        from .footprint_daily import simulate_variant
        row = {"entry": 100, "stop": 95, "target": 120, "close": 105,
               "multi_poc": 98}
        fut = [(i, 100, 103, 97, 102) for i in range(6)]
        fut += [(6, 102, 111, 101, 110)]
        base = simulate_variant(row, fut, "baseline")
        short = simulate_variant(row, fut, "shorter_target")
        poc = simulate_variant(row, fut, "poc_limit")
        self.assertEqual(base["outcome"], "timeout")
        self.assertEqual(short["outcome"], "target")
        self.assertEqual(poc["fill"], 98)

    def test_poc_limit_no_fill(self):
        from .footprint_daily import simulate_variant
        row = {"entry": 100, "stop": 95, "target": 120, "close": 105,
               "multi_poc": 90}
        fut = [(i, 100, 103, 99, 102) for i in range(6)]
        self.assertEqual(simulate_variant(row, fut, "poc_limit")["outcome"],
                         "no_fill")

    def test_cooldown_and_regime(self):
        from datetime import date, timedelta
        from .footprint_daily import apply_cooldown, classify_regime
        d0 = date(2026, 12, 1)
        sigs = [(d0 + timedelta(days=i), {"symbol": "SABBL"})
                for i in range(6)]
        sigs.append((d0 + timedelta(days=10), {"symbol": "SABBL"}))
        self.assertEqual(len(apply_cooldown(sigs, 5)), 2)
        closes = [(d0 + timedelta(days=i), 100 - i) for i in range(10)]
        self.assertEqual(classify_regime(closes, d0 + timedelta(days=9)),
                         "down")
        self.assertEqual(classify_regime([], d0), "unknown")


class PaperTrackingFixTests(TestCase):
    """2026-12-30 audit gaps: POC accounting, market-session
    cooldown, durable records, dynamic warning, regime caution."""

    def test_poc_limit_reconciles(self):
        from .footprint_daily import simulate_variant, _variant_stats
        base = {"entry": 100, "stop": 95, "target": 120, "close": 105}
        fut_fill = [(i, 100, 103, 97, 102) for i in range(6)]
        fut_none = [(i, 100, 103, 99, 102) for i in range(6)]
        # Gap through limit and stop: touched but invalid fill.
        fut_gap = [(0, 90, 92, 89, 91)] + fut_none[1:]
        sims = [
            simulate_variant(dict(base, multi_poc=98), fut_fill, "poc_limit"),
            simulate_variant(dict(base, multi_poc=90), fut_none, "poc_limit"),
            simulate_variant(dict(base, multi_poc=98), fut_gap, "poc_limit"),
            simulate_variant(dict(base, multi_poc=110), fut_fill, "poc_limit"),
        ]
        self.assertEqual([s["outcome"] for s in sims],
                         ["timeout", "no_fill", "invalid_fill", "ineligible"])
        stats = _variant_stats(sims)
        self.assertEqual(stats["eligible"], 3)
        self.assertEqual(stats["eligible"], stats["filled"]
                         + stats["no_fill"] + stats["invalid_fill"])
        self.assertEqual(stats["ineligible"], 1)
        self.assertEqual(stats["total_signals"], 4)

    def test_cooldown_uses_market_sessions(self):
        from datetime import date, timedelta
        from .footprint_daily import apply_cooldown
        d0 = date(2026, 12, 1)
        # Market open only on d0, d0+4, d0+8, d0+9 (holidays between).
        calendar = [d0, d0 + timedelta(days=4), d0 + timedelta(days=8),
                    d0 + timedelta(days=9), d0 + timedelta(days=15),
                    d0 + timedelta(days=16), d0 + timedelta(days=17),
                    d0 + timedelta(days=18)]
        sigs = [(d0, {"symbol": "SABBL"}),
                # 9 calendar days later but only 3 market sessions.
                (d0 + timedelta(days=9), {"symbol": "SABBL"}),
                # 7 market sessions after the first: kept.
                (d0 + timedelta(days=18), {"symbol": "SABBL"})]
        kept = apply_cooldown(sigs, 5, trading_sessions=calendar)
        self.assertEqual([d for d, _ in kept],
                         [d0, d0 + timedelta(days=18)])

    def test_records_merge_idempotent_and_updates(self):
        from .footprint_daily import merge_paper_records
        rec = {"symbol": "SNORL", "signal_date": "2026-12-29",
               "variant": "baseline", "outcome": "pending",
               "return_pct": None, "first_seen_as_of": "2026-12-29",
               "last_seen_as_of": "2026-12-29"}
        merged, new, upd = merge_paper_records({}, [rec])
        self.assertEqual((new, upd, len(merged)), (1, 0, 1))
        merged2, new2, upd2 = merge_paper_records(merged, [dict(rec)])
        self.assertEqual((new2, upd2), (0, 0))  # idempotent rerun
        matured = dict(rec, outcome="target", return_pct=5.0,
                       last_seen_as_of="2027-01-05")
        merged3, new3, upd3 = merge_paper_records(merged2, [matured])
        self.assertEqual((new3, upd3), (0, 1))
        only = list(merged3.values())[0]
        self.assertEqual(only["outcome"], "target")
        self.assertEqual(only["first_seen_as_of"], "2026-12-29")

    def test_dynamic_warning_and_regime_caution(self):
        from .footprint_daily import _paper_warning, _regime_caution
        note = _paper_warning({"samples": 151, "win_rate": 26.5,
                               "avg_pct": -1.62})
        self.assertIn("151 samples", note)
        self.assertIn("negative", note)
        self.assertIn("No usable", _paper_warning({"samples": 0}))
        self.assertIn("small sample", _regime_caution(16, 16))
        self.assertIsNone(_regime_caution(137, 137))


class PaperPendingTests(TestCase):
    """Latest pending signals recorded; all-variant accounting."""

    def test_baseline_accounting_counts_gap_through(self):
        from .footprint_daily import simulate_variant, _variant_stats
        row = {"entry": 100, "stop": 95, "target": 120, "close": 105,
               "multi_poc": 98}
        fut = [(i, 100, 103, 97, 102) for i in range(6)]
        gap = [(0, 125, 126, 124, 125)]  # open beyond target
        sims = [simulate_variant(row, fut, "baseline"),
                simulate_variant(row, gap, "baseline"),
                simulate_variant(row, [], "baseline"),
                simulate_variant({"close": 105}, fut, "baseline")]
        self.assertEqual([s["outcome"] for s in sims],
                         ["timeout", "invalid_fill", "pending",
                          "ineligible"])
        stats = _variant_stats(sims)
        self.assertEqual(stats["total_signals"],
                         stats["eligible"] + stats["ineligible"])
        self.assertEqual(stats["eligible"], stats["filled"]
                         + stats["no_fill"] + stats["invalid_fill"]
                         + stats["pending"])
        self.assertEqual((stats["samples"], stats["pending"]), (1, 1))

    def test_all_variants_pending_not_none(self):
        from .footprint_daily import simulate_variant
        row = {"entry": 100, "stop": 95, "target": 120, "close": 105,
               "multi_poc": 98}
        for variant in ("baseline", "poc_limit", "shorter_target",
                        "cooldown"):
            sim = simulate_variant(row, [], variant)
            self.assertEqual(sim["outcome"], "pending", variant)
            self.assertTrue(sim["eligible"], variant)

    def test_pending_record_resolves_later(self):
        from .footprint_daily import merge_paper_records
        rec = {"symbol": "STC", "signal_date": "2026-12-29",
               "variant": "baseline", "outcome": "pending",
               "status": "pending", "return_pct": None,
               "first_seen_as_of": "2026-12-29",
               "last_seen_as_of": "2026-12-29"}
        merged, new, _ = merge_paper_records({}, [rec])
        self.assertEqual(new, 1)
        resolved = dict(rec, outcome="timeout", status="resolved",
                        return_pct=1.5, last_seen_as_of="2027-01-06")
        merged, new, upd = merge_paper_records(merged, [resolved])
        self.assertEqual((new, upd), (0, 1))
        only = list(merged.values())[0]
        self.assertEqual(only["status"], "resolved")
        self.assertEqual(only["first_seen_as_of"], "2026-12-29")


class DiagnosticsSegmentTests(SimpleTestCase):
    """75-day diagnostics: segment stats + lead rule (positive,
    n>=50, positive train AND test). No live rule change."""

    def _rec(self, day, ret, **row):
        base = {"decision": "Buy Setup", "score": 72,
                "cum_delta_pct": 15.0, "positive_days": 7,
                "main_days": 10, "volume_ratio": 1.2, "trades": 150,
                "total_qty": 30000, "supertrend_trend": 1,
                "supertrend_flip_days_ago": 3, "close": 100.0,
                "fib_resistance": 110.0, "close_vs_multi_poc_pct": 1.0,
                "days_used": 15, "symbol": "TEST"}
        base.update(row)
        sim = {"outcome": "timeout", "return_pct": ret}
        return {"day": day, "row": base, "baseline": sim,
                "poc_limit": sim, "regime": "up"}

    def test_segment_stats_and_bands(self):
        from market.footprint_daily import segment_signals
        recs = [self._rec("2026-09-01", 2.0),
                self._rec("2026-11-02", -1.0, score=88,
                          decision="Strong Buy Setup")]
        out = segment_signals(recs, {"TEST": "Hydro Power"})
        dec = out["segments"]["decision"]
        self.assertEqual(dec["Buy Setup"]["baseline"]["avg_pct"], 2.0)
        self.assertEqual(
            dec["Strong Buy Setup"]["baseline"]["win_pct"], 0.0)
        self.assertIn("Hydro Power", out["segments"]["sector"])
        self.assertIn("train Aug-Oct", out["segments"]["period"])
        self.assertIn("test Nov-Dec", out["segments"]["period"])

    def test_lead_requires_both_periods_positive(self):
        from market.footprint_daily import segment_signals
        # 60 samples positive overall but test period negative:
        # must NOT be a lead (overfit / multiple-testing guard).
        recs = ([self._rec("2026-09-01", 3.0) for _ in range(40)]
                + [self._rec("2026-11-02", -1.0) for _ in range(20)])
        out = segment_signals(recs, {})
        self.assertEqual(out["leads"], [])
        # Positive in both periods with enough samples: lead.
        recs = ([self._rec("2026-09-01", 2.0) for _ in range(30)]
                + [self._rec("2026-11-02", 1.0) for _ in range(30)])
        out = segment_signals(recs, {})
        self.assertTrue(any(l["segment"] == "decision"
                            for l in out["leads"]))


class DiagnosticsFastTests(TestCase):
    """diagnose_footprint --days 75 speed fix: bulk history reuse,
    one-pass classify/block, per-date progress, cached rerun."""

    def test_fast_levels_block_matches_old_path(self):
        from .charts import aggregate_footprint, classify_trades
        from .footprint_daily import _fast_levels_block, detect_block
        items = [(str(i), i, rate, qty, bb, sb) for i, (rate, qty, bb, sb)
                 in enumerate([(100, 10000, 62, 100), (100, 10000, 62, 100),
                               (101, 200, 1, 2), (99, 300, 3, 4),
                               (102, 500, 1, 2)])]
        levels, block = _fast_levels_block(items, day_open=99)
        trades = [(float(it[2]), it[3]) for it in items]
        self.assertEqual(levels, aggregate_footprint(trades, day_open=99))
        contracts = [{"rate": float(it[2]), "qty": it[3], "buyer": it[4],
                      "seller": it[5], "side": side}
                     for it, (_r, _q, side)
                     in zip(items, classify_trades(trades, day_open=99))]
        self.assertEqual(block, detect_block(contracts))

    def test_bulk_matches_analyze_day_and_reports_progress(self):
        from .footprint_daily import analyze_day, analyze_days_bulk
        company = Company.objects.create(
            symbol="FAST", name="Fast Hydro", sector="Hydro Power")
        buyer = Broker.objects.create(code="1", name="Buyer")
        seller = Broker.objects.create(code="2", name="Seller")
        days = [date(2026, 12, 21), date(2026, 12, 22),
                date(2026, 12, 23)]
        # One unique candle series: 30 history days + the 3 signal days.
        # (Creating 30 history rows per signal day duplicated company+date
        # for consecutive days and raised IntegrityError.)
        for offset in range(30, -3, -1):
            DailyPrice.objects.create(
                company=company, date=days[0] - timedelta(days=offset),
                open=Decimal(100), high=Decimal(106),
                low=Decimal(99), close=Decimal(105),
                volume=30000)
        for n, day in enumerate(days):
            rate = Decimal(100)
            for i in range(30):
                rate += Decimal("0.2")
                FloorsheetContract.objects.create(
                    company=company, date=day,
                    contract_id=str(200000 + n * 1000 + i), buyer_broker=buyer,
                    seller_broker=seller, quantity=200, rate=rate)
        seen = []
        bulk = analyze_days_bulk(
            days, progress=lambda d, done, total, el:
            seen.append((d, done, total)))
        self.assertEqual(seen, [(days[0], 1, 3), (days[1], 2, 3),
                                (days[2], 3, 3)])
        for day in days:
            old = analyze_day(day)[0]
            new = bulk[day][0]
            for key in ("symbol", "score", "decision", "delta",
                        "cum_delta_pct" if "cum_delta_pct" in old else "delta_pct",
                        "poc", "close", "volume_ratio", "entry",
                        "stop", "target"):
                self.assertEqual(new[key], old[key], f"{day} {key}")


class InverseDiagnosticsTests(SimpleTestCase):
    def _rec(self, day, decision, score, fwd5, **row_kw):
        row = {"symbol": "AAA", "decision": decision, "score": score,
               "close": 100.0, "total_qty": 60000, "trades": 250,
               "supertrend_trend": 1, "supertrend_flip_days_ago": 9,
               "close_vs_multi_poc_pct": 1.0, "cum_delta_pct": 10,
               "volume_ratio": 1.0}
        row.update(row_kw)
        return {"day": day, "row": row,
                "fwd": {1: fwd5, 3: fwd5, 5: fwd5, 10: fwd5},
                "poc_limit": {"outcome": "timeout",
                              "return_pct": fwd5}}

    def test_forward_returns_net_of_cost(self):
        from .footprint_daily import forward_returns
        fut = [(None, 100, 101, 99, 101.0)] * 10
        out = forward_returns(100.0, fut)
        self.assertEqual(out[1], 0.4)   # +1% gross - 0.6% cost
        self.assertIsNone(forward_returns(100.0, fut[:2])[5])

    def test_inverse_lead_needs_train_and_test_positive(self):
        from datetime import date as _date
        from .footprint_daily import inverse_subsets
        recs = ([self._rec(_date(2026, 9, 1), "Strong Avoid", 20, 2.0)
                 for _ in range(60)]
                + [self._rec(_date(2026, 11, 2), "Strong Avoid", 20, -1.0)
                   for _ in range(60)])
        _out, leads = inverse_subsets(recs)
        self.assertEqual(leads, [])  # test period negative: no lead
        recs2 = ([self._rec(_date(2026, 9, 1), "Strong Avoid", 20, 2.0)
                  for _ in range(60)]
                 + [self._rec(_date(2026, 11, 2), "Strong Avoid", 20, 1.0)
                    for _ in range(60)])
        _out2, leads2 = inverse_subsets(recs2)
        self.assertTrue(any(l["subset"] == "Strong Avoid"
                            for l in leads2))

    def test_score_inversion_negative_correlation(self):
        from datetime import date as _date
        from .footprint_daily import score_inversion
        recs = [self._rec(_date(2026, 9, 1), "Buy Setup", 90, -3.0)
                for _ in range(20)] + [
                self._rec(_date(2026, 9, 1), "Strong Avoid", 20, 3.0)
                for _ in range(20)]
        out = score_inversion(recs, 5)
        self.assertLess(out["correlation"], -0.9)

    def test_combo_stack_filters_down(self):
        from datetime import date as _date
        from .footprint_daily import combo_filters
        good = [self._rec(_date(2026, 9, 1), "Buy Setup", 70, 1.0)
                for _ in range(10)]
        bad = [self._rec(_date(2026, 9, 1), "Buy Setup", 70, -1.0,
                         total_qty=1000, trades=10)
               for _ in range(10)]
        out, _leads = combo_filters(good + bad)
        self.assertEqual(
            out["Buy+StrongBuy (poc_limit)"]["signals"], 20)
        self.assertEqual(
            out["+ close 0-2% above POC"]["signals"], 10)


class ComboPaperTests(SimpleTestCase):
    def _row(self, **kw):
        row = {"symbol": "AAA", "decision": "Strong Buy Setup",
               "close": 100.0, "entry": 99.0, "stop": 95.0,
               "target": 110.0, "multi_poc": 98.0,
               "total_qty": 60000, "trades": 250,
               "supertrend_trend": 1, "supertrend_flip_days_ago": 9,
               "close_vs_multi_poc_pct": 1.0}
        row.update(kw); return row

    def test_combo_lead_pass_and_fail(self):
        from .footprint_daily import combo_check, simulate_variant
        fut = [(None, 100, 101, 97, 100.0)] * 10
        self.assertTrue(combo_check(self._row(), "combo_lead")[0])
        sim = simulate_variant(self._row(), fut, "combo_lead")
        self.assertEqual(sim["fill_status"], "filled")
        # SNORL-type: qty 22,892 / 183 trades fails lead gate
        snorl = self._row(total_qty=22892, trades=183)
        ok, fails = combo_check(snorl, "combo_lead")
        self.assertFalse(ok); self.assertEqual(len(fails), 2)
        sim2 = simulate_variant(snorl, fut, "combo_lead")
        self.assertEqual(sim2["outcome"], "ineligible")
        self.assertFalse(sim2["eligible"])

    def test_combo_full_extra_gates(self):
        from .footprint_daily import combo_check
        self.assertTrue(combo_check(self._row(), "combo_full")[0])
        self.assertFalse(combo_check(
            self._row(supertrend_flip_days_ago=1), "combo_full")[0])
        self.assertFalse(combo_check(
            self._row(close_vs_multi_poc_pct=4.0), "combo_full")[0])
        # lead still passes when only full gates fail
        self.assertTrue(combo_check(
            self._row(supertrend_flip_days_ago=1), "combo_lead")[0])

    def test_combo_pending_and_variants_listed(self):
        from .footprint_daily import PAPER_VARIANTS, simulate_variant
        self.assertIn("combo_lead", PAPER_VARIANTS)
        self.assertIn("combo_full", PAPER_VARIANTS)
        sim = simulate_variant(self._row(), [], "combo_full")
        self.assertEqual(sim["outcome"], "pending")
