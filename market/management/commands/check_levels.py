from django.core.management.base import BaseCommand

from market.indicators import ema, supertrend
from market.levels import support_resistance
from market.scanner import load_candles_by_company
from market.sleeping import sleeping_stock


class Command(BaseCommand):
    help = "Print support/resistance zones for given symbols"

    def add_arguments(self, parser):
        parser.add_argument("symbols", nargs="+")

    def handle(self, *args, **options):
        candles_by_company = load_candles_by_company(
            limit_per_company=900
        )
        by_symbol = {
            company.symbol: candles
            for company, candles in candles_by_company.items()
        }

        for symbol in options["symbols"]:
            symbol = symbol.upper()
            candles = by_symbol.get(symbol)
            if not candles:
                print(symbol, "not found")
                continue

            closes = [candle["close"] for candle in candles]
            supertrend_values = supertrend(
                candles, period=10, factor=2.0
            )
            levels = support_resistance(
                candles,
                sleeping=sleeping_stock(candles),
                ema_values={
                    "EMA20": ema(closes, 20)[-1],
                    "EMA50": ema(closes, 50)[-1],
                    "EMA200": ema(closes, 200)[-1],
                },
                supertrend_value=(
                    supertrend_values[-1]["value"]
                    if supertrend_values[-1]
                    else None
                ),
            )

            print(f"\n{symbol} close {levels['close']} ATR {levels['atr']:.2f}")
            for name in (
                "support_1", "support_2",
                "resistance_1", "resistance_2",
            ):
                zone = levels[name]
                if zone:
                    print(
                        f"  {name}: {zone['low']}-{zone['high']} "
                        f"score {zone['score']} touches {zone['touches']} "
                        f"distance {zone['distance_percent']:.1f}% "
                        f"confluence {zone['confluence']}"
                    )
                else:
                    print(f"  {name}: none")