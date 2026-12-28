from django.core.management.base import BaseCommand

from market.broker import load_broker_analysis
from market.models import Prediction
from market.scanner import (
    load_candles_by_company,
    scan_ipo_stocks,
    scan_stocks,
)


class Command(BaseCommand):
    help = "Save today's Top 3 predictions as paper portfolio"

    def handle(self, *args, **options):
        # Load candles + broker data ONCE and share between both
        # scans. Previously each scan re-read every candle from
        # Neon, so this step looked hung for 10+ minutes.
        print("Loading latest candles (once)...", flush=True)
        candles = load_candles_by_company(limit_per_company=900)
        print(f"Loaded {len(candles)} companies; "
              "scanning stocks...", flush=True)
        broker = load_broker_analysis()
        results = scan_stocks(
            candles_by_company=candles, broker_analysis=broker
        )
        print(f"Stock scan done ({len(results)} results); "
              "scanning IPOs...", flush=True)
        ipo_stocks = scan_ipo_stocks(
            candles_by_company=candles, broker_by_company=broker
        )
        print(f"IPO scan done ({len(ipo_stocks)} results).",
              flush=True)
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