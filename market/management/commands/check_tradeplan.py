from django.core.management.base import BaseCommand

from market.indicators import ema, supertrend
from market.levels import support_resistance
from market.scanner import load_candles_by_company
from market.sleeping import sleeping_stock
from market.tradeplan import make_trade_plan


class Command(BaseCommand):
    help = "Print trade plan for given symbols"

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
            sleeping = sleeping_stock(candles)
            levels = support_resistance(
                candles,
                sleeping=sleeping,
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
            strategy = (
                "sleeping_breakout"
                if sleeping and sleeping["stage"] == "Breakout"
                else "fresh_flip"
            )
            plan = make_trade_plan(
                candles, levels,
                sleeping=sleeping,
                strategy_type=strategy,
            )

            print(f"\n{symbol} close {plan['close']} strategy {strategy}")
            print(
                f"  Buy range: {plan['buy_low']}-{plan['buy_high']} "
                f"entry ref {plan['entry_ref']}"
            )
            print(
                f"  Stop: {plan['stop_loss']} "
                f"risk {plan['risk_percent']:.1f}% "
                f"net loss {plan['net_loss_percent']:.1f}%"
            )
            print(
                f"  T1: {plan['target_1']} "
                f"net profit {plan['net_profit_1_percent']:.1f}% "
                f"RR {plan['rr_1']:.2f}"
            )
            print(
                f"  T2: {plan['target_2']} "
                f"net profit {plan['net_profit_2_percent']:.1f}% "
                f"RR {plan['rr_2']:.2f}"
            )
            print(
                f"  Units for Rs.1 lakh, 1% risk: {plan['units']} "
                f"investment {plan['investment']} "
                f"risk amount {plan['risk_amount']}"
            )
            print(
                f"  Estimated days to T1: "
                f"{plan['estimated_days_low']}-{plan['estimated_days_high']}"
            )
            print(
                f"  Valid: {plan['valid']} "
                f"{plan['invalid_reasons']}"
            )
            print(f"  FOMO: {plan['fomo_rule']}")