from django.test import SimpleTestCase

from .strategy_signals import (
    consolidation_signals,
    fibonacci_retracement,
    volume_signals,
)


def candle(open_, high, low, close, volume=1000):
    return {
        "open": open_, "high": high, "low": low,
        "close": close, "volume": volume,
    }


class StrategySignalTests(SimpleTestCase):
    def test_fibonacci_up_impulse_levels_and_golden_pocket(self):
        candles = [candle(100, 101, 99, 100) for _ in range(30)]
        candles[5] = candle(100, 101, 100, 100)
        candles[20] = candle(190, 200, 189, 195)
        candles[-1] = candle(135, 142, 130, 140)
        result = fibonacci_retracement(candles)
        self.assertEqual(result["direction"], "up")
        levels = {round(x["ratio"], 3): x["price"] for x in result["levels"]}
        self.assertAlmostEqual(levels[0.382], 161.418)
        self.assertAlmostEqual(levels[0.5], 149.5)
        self.assertAlmostEqual(levels[0.618], 137.582)
        self.assertTrue(result["in_golden_pocket"])
        self.assertEqual(result["invalidation"], 99)

    def test_volume_dry_up_and_bullish_expansion(self):
        candles = [candle(100, 102, 98, 101, 1000) for _ in range(20)]
        candles += [candle(100, 101, 99, 100, 500) for _ in range(5)]
        candles.append(candle(100, 106, 99, 105, 2000))
        result = volume_signals(candles)
        self.assertTrue(result["is_dry_up"])
        self.assertGreaterEqual(result["volume_ratio"], 1.5)
        self.assertIn("Bullish volume expansion", result["labels"])

    def test_volume_climax_is_warning_not_buy_signal(self):
        candles = [candle(100, 102, 98, 101, 1000) for _ in range(25)]
        candles.append(candle(100, 115, 95, 101, 4000))
        result = volume_signals(candles)
        self.assertTrue(result["is_climax"])
        self.assertTrue(any("climax" in x.lower() for x in result["labels"]))

    def test_consolidation_confirmed_breakout(self):
        candles = []
        for i in range(70):
            price = 100 + (i % 10)
            candles.append(candle(price, price + 2, price - 2, price + 1, 1000))
        candles.append(candle(110, 116, 109, 115, 2500))
        result = consolidation_signals(candles)
        self.assertTrue(result["breakout_20"])
        self.assertTrue(result["confirmed_breakout"])
        self.assertGreaterEqual(result["support_touches_60"], 2)
