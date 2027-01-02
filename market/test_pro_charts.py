from django.test import SimpleTestCase

from market import pro_charts


class ProChartsPureTests(SimpleTestCase):
    def test_contract_key_numeric_order(self):
        self.assertLess(pro_charts._contract_key("C9", 1),
                        pro_charts._contract_key("C10", 2))

    def test_bar_shape(self):
        b = pro_charts._bar("2026-12-31", 10, 12, 9, 11, 100)
        self.assertEqual(b["close"], 11.0)
        self.assertEqual(b["volume"], 100)

    def test_index_footprint_estimated_inside_candle(self):
        orig = pro_charts.index_series
        pro_charts.index_series = lambda slug=None: (
            "nepse", "NEPSE",
            [{"date": "2026-12-31", "open": 2600, "high": 2650,
              "low": 2580, "close": 2640, "volume": 0}])
        try:
            out = pro_charts.index_footprint("nepse")
        finally:
            pro_charts.index_series = orig
        self.assertTrue(out["estimated"])
        self.assertTrue(all(2580 <= l["price"] <= 2650
                            for l in out["levels"]))
        self.assertIn("estimated", out["note"].lower())


class TradingViewStyleChartTests(SimpleTestCase):
    def _text(self):
        from pathlib import Path
        return Path(__file__).with_name("templates").joinpath(
            "market", "pro_charts.html").read_text(encoding="utf-8")

    def test_lightweight_charts_local_with_cdn_fallback(self):
        text = self._text()
        self.assertIn("lightweight-charts.standalone.production.js", text)
        self.assertIn("unpkg.com/lightweight-charts@4.2.0", text)
        self.assertIn("LightweightCharts.createChart", text)
        self.assertIn("addCandlestickSeries", text)
        self.assertNotIn("Muse", text)

    def test_crosshair_pan_zoom_touchpad(self):
        text = self._text()
        self.assertIn("subscribeCrosshairMove", text)
        self.assertIn("two-finger touchpad scroll", text)
        self.assertIn("pressedMouseMove:true", text)
        self.assertIn("cursor-centred", text)
        self.assertIn("tvLegend", text)

    def test_indicators_popup_search(self):
        text = self._text()
        for needle in ("tvIndSearch", "SuperTrend 10:2", "Bollinger Bands",
                       "Anchored VWAP", "Ichimoku Cloud", "Parabolic SAR",
                       "Stochastic", "SMC (Smart Money Concept)"):
            self.assertIn(needle, text)

    def test_drawing_tools_flyout(self):
        text = self._text()
        for needle in ("Trend Line", "Ray", "Extended Line", "Horizontal Line",
                       "Vertical Line", "Cross Line", "Parallel Channel",
                       "Regression Trend", "Fib Retracement", "tv-fly"):
            self.assertIn(needle, text)

    def test_footprint_right_side_poc_selected_candle(self):
        text = self._text()
        self.assertIn("miniCandle(bar)", text)
        self.assertIn("Selected candle", text)
        self.assertIn("POC (Point of Control)", text)
        self.assertIn("poc-badge", text)

    def test_no_ai_smart_clean_default_sr_only(self):
        text = self._text()
        self.assertNotIn("AI Smart", text)
        self.assertNotIn("tvAiBtn", text)
        self.assertNotIn("Entry/Stop/Target", text)
        # Clean default: volume + S/R zones only, no EMA/SuperTrend default
        self.assertIn('activeInd=new Set(["volume","sr"])', text)
        self.assertIn("Support / Resistance Zones", text)
        self.assertIn("drawSrZones", text)
        self.assertIn("touches", text)
        # AI Trendline is user-applied from Indicators, not default
        self.assertIn('["aitrend","AI Trendline"]', text)
        self.assertNotIn('"aitrend","volume"', text)

    def test_magnet_delete_clear_explained_clickable(self):
        text = self._text()
        self.assertIn("Magnet (snap to candle price)", text)
        self.assertIn("Delete selected", text)
        self.assertIn("first click a drawing", text)
        self.assertIn("Clear drawings: remove all drawings", text)

    def test_smc_legend_plain_labels(self):
        text = self._text()
        for needle in ("how to see smart money", "Bullish Order Block",
                       "Bearish Order Block", "Liquidity Sweep",
                       "CHoCH", "Premium", "Discount"):
            self.assertIn(needle, text)

    def test_sr_zones_synthetic_range(self):
        import math
        bars = []
        for i in range(220):
            mid = 110 + 9 * math.sin(i / 9)
            bars.append({"date": "2026-01-01", "open": mid,
                         "high": min(121, mid + 2.5),
                         "low": max(99, mid - 2.5), "close": mid,
                         "volume": 100000})
        bars[-1]["close"] = 110
        zones = pro_charts.sr_zones(bars)
        self.assertTrue(any(z["kind"] == "Support" and 97 < z["price"] < 106
                            for z in zones))
        self.assertTrue(any(z["kind"] == "Resistance"
                            and 114 < z["price"] < 124 for z in zones))
        self.assertLessEqual(
            len([z for z in zones if z["kind"] == "Support"]), 2)
        self.assertLessEqual(
            len([z for z in zones if z["kind"] == "Resistance"]), 2)

    def test_adjusted_per_change_fallback(self):
        bars = [
            {"date": "2026-01-01", "open": 930, "high": 938, "low": 926,
             "close": 930, "volume": 1, "per_change": -1.48},
            {"date": "2026-01-04", "open": 875, "high": 875, "low": 875,
             "close": 875, "volume": 1, "per_change": 0.34},
        ]
        out, events = pro_charts._adjust_bars(bars)
        # Bonus gap adjusted away: previous close near 872, not 930.
        self.assertLess(out[0]["close"], 890)
        self.assertEqual(out[1]["close"], 875)

    def test_footprint_60_day_note(self):
        import inspect
        src = inspect.getsource(pro_charts.footprint)
        self.assertIn("footprint_days_target", src)
        self.assertIn("backfill_footprint --days 75", src)
