from django.db.models import Count, Max, OuterRef, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from .models import Company, DailyPrice, Prediction
from .indicators import ema, rsi, supertrend
from .models import Company, DailyPrice
from .scanner import scan_ipo_stocks, scan_stocks


def home(request):
    query = request.GET.get("q", "").strip()

    latest_close = (
        DailyPrice.objects.filter(company=OuterRef("pk"))
        .order_by("-date")
        .values("close")[:1]
    )

    companies = (
        Company.objects.filter(is_active=True)
        .annotate(
            candle_count=Count("prices"),
            latest_date=Max("prices__date"),
            latest_close=Subquery(latest_close),
        )
        .filter(candle_count__gt=0)
        .order_by("symbol")
    )

    if query:
        companies = companies.filter(
            symbol__icontains=query
        ) | companies.filter(name__icontains=query)

    return render(
        request,
        "market/home.html",
        {
            "companies": companies,
            "query": query,
            "total_companies": companies.count(),
        },
    )


def stock_detail(request, symbol):
    company = get_object_or_404(Company, symbol=symbol.upper())
    latest = company.prices.order_by("-date").first()

    return render(
        request,
        "market/stock.html",
        {
            "company": company,
            "latest": latest,
            "candle_count": company.prices.count(),
        },
    )


def resample_candles(daily_candles, timeframe):
    """Convert daily candles into weekly or monthly candles."""
    if timeframe == "daily":
        return daily_candles

    grouped = {}

    for candle in daily_candles:
        date = candle["date_object"]

        if timeframe == "weekly":
            key = date.fromordinal(date.toordinal() - date.weekday())
        else:
            key = date.replace(day=1)

        if key not in grouped:
            grouped[key] = {
                "time": key.isoformat(),
                "open": candle["open"],
                "high": candle["high"],
                "low": candle["low"],
                "close": candle["close"],
                "volume": candle["volume"],
            }
        else:
            group = grouped[key]
            group["high"] = max(group["high"], candle["high"])
            group["low"] = min(group["low"], candle["low"])
            group["close"] = candle["close"]
            group["volume"] += candle["volume"]

    return [grouped[key] for key in sorted(grouped.keys())]


def candles_api(request, symbol):
    company = get_object_or_404(Company, symbol=symbol.upper())

    timeframe = request.GET.get("timeframe", "daily").lower()
    if timeframe not in ("daily", "weekly", "monthly"):
        timeframe = "daily"

    try:
        limit = int(request.GET.get("limit", 1000))
    except ValueError:
        limit = 1000
    limit = max(10, min(limit, 5000))

    prices = company.prices.order_by("date")

    daily_candles = [
        {
            "time": price.date.isoformat(),
            "date_object": price.date,
            "open": float(price.open),
            "high": float(price.high),
            "low": float(price.low),
            "close": float(price.close),
            "volume": price.volume,
        }
        for price in prices
    ]

    all_candles = resample_candles(daily_candles, timeframe)

    for candle in all_candles:
        candle.pop("date_object", None)

    closes = [candle["close"] for candle in all_candles]
    ema20_values = ema(closes, 20)
    ema50_values = ema(closes, 50)
    ema200_values = ema(closes, 200)
    rsi_values = rsi(closes, 14)
    supertrend_values = supertrend(all_candles, period=10, factor=2.0)

    candles = all_candles[-limit:]
    start_index = len(all_candles) - len(candles)

    def line_points(values):
        points = []
        for index in range(start_index, len(all_candles)):
            if values[index] is not None:
                points.append(
                    {
                        "time": all_candles[index]["time"],
                        "value": round(values[index], 2),
                    }
                )
        return points

    supertrend_points = []
    for index in range(start_index, len(all_candles)):
        item = supertrend_values[index]
        if item is not None:
            supertrend_points.append(
                {
                    "time": all_candles[index]["time"],
                    "value": round(item["value"], 2),
                    "trend": item["trend"],
                }
            )

    return JsonResponse(
        {
            "symbol": company.symbol,
            "name": company.name,
            "timeframe": timeframe,
            "candles": candles,
            "indicators": {
                "ema20": line_points(ema20_values),
                "ema50": line_points(ema50_values),
                "ema200": line_points(ema200_values),
                "rsi14": line_points(rsi_values),
                "supertrend": supertrend_points,
            },
        }
    )


def scanner(request):
    results = scan_stocks()
    ipo_stocks = scan_ipo_stocks()
    top_candidates = []

    for item in ipo_stocks:
        if (
        "Buy Signal" in item["ipo"]["stage"]
        and item["trade_plan"]
        and item["trade_plan"]["valid"]):
            top_candidates.append(
            {
                "company": item["company"],
                "source": item["ipo"]["stage"],
                "score": item["score"],
                "close": item["close"],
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
        and item["sleeping"]["stage"] in ("Waking Up", "Breakout")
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
        top_candidates.append(
            {
                "company": item["company"],
                "source": source,
                "score": item["score"],
                "close": item["close"],
                "trade_plan": item["trade_plan"],
                "reasons": item["reasons"],
                "rank_score": item["score"]
                + item["trade_plan"]["rr_1"] * 10,
            }
        )

    top_candidates.sort(
    key=lambda item: item["rank_score"], reverse=True)
    top_3 = []
    seen_symbols = set()
    for item in top_candidates:
        if item["company"].symbol in seen_symbols:continue
        seen_symbols.add(item["company"].symbol)
        top_3.append(item)
        if len(top_3) == 3:
            break
    fresh_flips = [
        item
        for item in results
        if item["supertrend_trend"] == 1
        and item["flip_age"] is not None
        and item["flip_age"] <= 2
    ]

    sleeping_stocks = sorted(
        [
            item
            for item in results
            if item["sleeping"]
            and item["sleeping"]["stage"]
            in ("Sleeping", "Waking Up", "Breakout")
        ],
        key=lambda item: item["sleeping"]["score"],
        reverse=True,
    )[:30]

    top_green = [
        item for item in results if item["supertrend_trend"] == 1
    ][:30]

    return render(
        request,
        "market/scanner.html",
        {
            "fresh_flips": fresh_flips,
            "ipo_stocks": ipo_stocks,
            "top_3": top_3,
            "sleeping_stocks": sleeping_stocks,
            "top_green": top_green,
            "total_scanned": len(results),
        },
    )


def predictions(request):
    items = Prediction.objects.select_related("company").all()
    finished = [
        item for item in items
        if item.profit_percent is not None
        and item.status in (
            "target_1", "target_2", "stop_loss", "expired"
        )
    ]
    wins = [
        item for item in finished if item.profit_percent > 0
    ]
    win_rate = (
        len(wins) / len(finished) * 100 if finished else 0
    )
    average_profit = (
        sum(float(item.profit_percent) for item in finished)
        / len(finished)
        if finished else 0
    )

    return render(
        request,
        "market/predictions.html",
        {
            "predictions": items,
            "total_finished": len(finished),
            "win_rate": win_rate,
            "average_profit": average_profit,
        },
    )