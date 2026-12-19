from decimal import Decimal

from django.core.management.base import BaseCommand

from market.models import DailyPrice, Prediction


ROUND_TRIP_COST = Decimal("1.1")
MAX_HOLD_DAYS = 20


class Command(BaseCommand):
    help = "Update paper prediction entry, target, stop and profit"

    def handle(self, *args, **options):
        predictions = Prediction.objects.exclude(
            status__in=[
                "target_2", "stop_loss", "expired", "no_entry"
            ]
        ).select_related("company")

        for prediction in predictions:
            candles = list(
                DailyPrice.objects.filter(
                    company=prediction.company,
                    date__gt=prediction.signal_date,
                ).order_by("date")
            )

            if not candles:
                print(
                    prediction.company.symbol,
                    "waiting for next trading day",
                )
                continue

            # Entry check on first day after signal.
            if prediction.status == "pending":
                first = candles[0]
                if first.open > prediction.buy_high:
                    prediction.status = "no_entry"
                    prediction.exit_date = first.date
                    prediction.profit_percent = Decimal("0")
                    prediction.save()
                    print(
                        prediction.company.symbol,
                        "NO ENTRY - opened above buy range, FOMO avoided",
                    )
                    continue

                prediction.entry_date = first.date
                prediction.entry_price = min(
                    max(first.open, prediction.buy_low),
                    prediction.buy_high,
                )
                prediction.status = "active"

            entry = prediction.entry_price
            highest = prediction.highest_price or entry
            lowest = prediction.lowest_price or entry

            for candle in candles:
                if candle.date < prediction.entry_date:
                    continue

                highest = max(highest, candle.high)
                lowest = min(lowest, candle.low)

                # Conservative: stop counted before target same day.
                if candle.low <= prediction.stop_loss:
                    prediction.status = "stop_loss"
                    prediction.exit_date = candle.date
                    prediction.exit_price = prediction.stop_loss
                    break

                if candle.high >= prediction.target_2:
                    prediction.status = "target_2"
                    prediction.exit_date = candle.date
                    prediction.exit_price = prediction.target_2
                    break

                if candle.high >= prediction.target_1:
                    prediction.status = "target_1"
                    prediction.exit_date = candle.date
                    prediction.exit_price = prediction.target_1
                    # Keep tracking for target 2 in future runs
                    # by not breaking permanently here.
                    # For simple paper result, T1 is booked.
                    break

            prediction.highest_price = highest
            prediction.lowest_price = lowest

            trading_days = len(
                [
                    candle for candle in candles
                    if candle.date >= prediction.entry_date
                ]
            )

            if (
                prediction.status == "active"
                and trading_days >= MAX_HOLD_DAYS
            ):
                last = candles[-1]
                prediction.status = "expired"
                prediction.exit_date = last.date
                prediction.exit_price = last.close

            if prediction.exit_price and entry:
                gross = (
                    (prediction.exit_price - entry) / entry * 100
                )
                prediction.profit_percent = gross - ROUND_TRIP_COST

            prediction.save()
            print(
                prediction.company.symbol,
                prediction.status,
                "entry", prediction.entry_price,
                "exit", prediction.exit_price,
                "profit %", prediction.profit_percent,
            )

        print("Prediction update finished")