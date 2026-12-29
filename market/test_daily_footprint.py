from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase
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
        self.assertContains(response, "buying pressure")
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
        self.assertContains(menu, "Daily Candle Footprint")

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
                    buyer_broker=self.buyer, seller_broker=self.seller,
                    quantity=200, rate=rate)

    def test_multi_day_combines_days_and_reports_honestly(self):
        from .footprint_daily import analyze_multi_day
        rows, days_available, window = analyze_multi_day()
        self.assertEqual((days_available, window), (3, 10))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["days_used"], 3)
        self.assertGreater(row["cum_delta_pct"], 0)
        self.assertEqual(row["positive_days"], 3)
        self.assertIsNotNone(row["poc_migration_pct"])
        self.assertTrue(any("3-day cumulative delta" in r
                            for r in row["reasons"]))

    def test_page_shows_days_of_window(self):
        response = self.client.get(reverse("daily_candle_footprint"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "3 of 10")
        self.assertContains(response, "3/10")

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
        self.assertIn(row["decision"], ("Buy Setup", "Strong Buy Setup"))
        self.assertIsNotNone(row["entry"])
        self.assertLess(row["stop"], row["entry"])
        self.assertGreater(row["target"], row["entry"])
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
