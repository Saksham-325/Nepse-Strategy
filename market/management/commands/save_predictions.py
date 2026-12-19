from django.core.management.base import BaseCommand

from market.models import Prediction
from market.scanner import scan_ipo_stocks, scan_stocks


class Command(BaseCommand):
    help = "Save today's Top 3 predictions as paper portfolio"

    def handle(self, *args, **options):
        results = scan_stocks()
        ipo_stocks = scan_ipo_stocks()
        candidates = []

        for item in ipo_stocks:
            if (
                "Buy Signal" in item["ipo"]["stage"]
                and item["trade_plan"]
                and item["trade_plan"]["valid"]
            ):
                candidates.append(
                    {
                        "company": item["company"],
                        "source": item["ipo"]["stage"],
                        "score": item["score"],
                        "close": item["close"],
                        "date": item["date"],
                        "trade_plan": item["trade_plan"],
                        "reasons": item["reasons"],
                        "rank_score": item["score"]
                        + item["trade_plan"]["rr_1"] * 10,
                    }
                )

        for item in results:
            is_fresh = (
                item["supertrend_trend"] == 1
                and item["flip_age"] is not None
                and item["flip_age"] <= 2
            )
            is_sleeping_signal = (
                item["sleeping"]
                and item["sleeping"]["stage"]
                in ("Waking Up", "Breakout")
            )
            if (
                (is_fresh or is_sleeping_signal)
                and item["trade_plan"]
                and item["trade_plan"]["valid"]
            ):
                source = (
                    f"Sleeping {item['sleeping']['stage']}"
                    if is_sleeping_signal
                    else "Fresh SuperTrend Flip"
                )
                candidates.append(
                    {
                        "company": item["company"],
                        "source": source,
                        "score": item["score"],
                        "close": item["close"],
                        "date": item["date"],
                        "trade_plan": item["trade_plan"],
                        "reasons": item["reasons"],
                        "rank_score": item["score"]
                        + item["trade_plan"]["rr_1"] * 10,
                    }
                )

        candidates.sort(
            key=lambda item: item["rank_score"], reverse=True
        )

        top_3 = []
        seen = set()
        for item in candidates:
            if item["company"].symbol in seen:
                continue
            seen.add(item["company"].symbol)
            top_3.append(item)
            if len(top_3) == 3:
                break

        for item in top_3:
            plan = item["trade_plan"]
            prediction, created = Prediction.objects.update_or_create(
                company=item["company"],
                signal_date=item["date"],
                source=item["source"],
                defaults={
                    "score": item["score"],
                    "close_price": item["close"],
                    "buy_low": plan["buy_low"],
                    "buy_high": plan["buy_high"],
                    "entry_ref": plan["entry_ref"],
                    "stop_loss": plan["stop_loss"],
                    "target_1": plan["target_1"],
                    "target_2": plan["target_2"],
                    "units": plan["units"],
                    "reasons": " · ".join(item["reasons"]),
                },
            )
            print(
                "Saved" if created else "Updated",
                prediction.company.symbol,
                prediction.signal_date,
                prediction.source,
                prediction.status,
            )

        print(f"Top predictions saved: {len(top_3)}")