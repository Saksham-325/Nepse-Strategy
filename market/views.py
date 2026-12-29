from datetime import date, datetime
from decimal import Decimal

from django.core.paginator import Paginator

NEAR_HIGH_LOW_SLUGS = ("near-1y-low", "near-1y-high",
                       "near-alltime-low", "near-alltime-high")
from django.db.models import Count, Max, OuterRef, Subquery
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from .adjusted import adjusted_candles
from .ai_decision import decide
from .broker import (
    load_broker_analysis,
    load_broker_windows,
    load_multi_day_broker_flow,
)
from .broker_accum import AD_WINDOWS, load_broker_accum
from .broker_sections import DEFAULT_WINDOW as BS_DEFAULT
from .broker_sections import FAVORITE_WINDOWS as FAV_WINDOWS
from .broker_sections import WINDOWS as BS_WINDOWS
from .broker_sections import load_broker_sections
from .broker_agent import broker_agent_analysis
from .broker_zone import (
    WINDOWS,
    stock_broker_analysis,
    stored_broker_day_count,
    top_accumulation_stocks,
)
from .indicators import ema, rsi, supertrend
from .models import (
    Company,
    DailyPrice,
    HoldingPurchase,
    MarketEvent,
    PortfolioHolding,
    Prediction,
)
from .phase1 import TOP_WINDOWS, broker_detail as build_broker_detail
from .phase1 import market_breadth as build_market_breadth
from .phase1 import phase1_page as build_phase1_page
from .scanner import scan_ipo_stocks, scan_stocks
from .strategy_signals import strategy_analysis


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
    prices = list(company.prices.order_by("date"))
    candles = [
        {
            "date": price.date, "open": float(price.open),
            "high": float(price.high), "low": float(price.low),
            "close": float(price.close), "volume": price.volume,
        }
        for price in prices
    ]
    return render(
        request,
        "market/stock.html",
        {
            "company": company,
            "latest": latest,
            "candle_count": len(prices),
            "strategy": strategy_analysis(candles),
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
    # light=1: chart page only needs candles. Skip indicator/strategy
    # maths and fetch only the daily rows the timeframe can show, so
    # the response stays small and the chart moves smoothly.
    light = request.GET.get("light") == "1"
    if light:
        limit = min(limit, 500)
        daily_needed = {"daily": limit, "weekly": limit * 5 + 10,
                        "monthly": limit * 22 + 10}[timeframe]
        prices = list(company.prices.order_by("-date")[:daily_needed])[::-1]
    else:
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
            "per_change": (float(price.per_change)
                           if price.per_change is not None else None),
        }
        for price in prices
    ]

    adjusted = request.GET.get("adjusted", "1") != "0"
    events = []
    if adjusted:
        daily_candles, events = adjusted_candles(
            daily_candles, symbol=company.symbol)
    all_candles = resample_candles(daily_candles, timeframe)

    for candle in all_candles:
        candle.pop("date_object", None)

    if light:
        return JsonResponse({
            "symbol": company.symbol, "name": company.name,
            "timeframe": timeframe, "candles": all_candles[-limit:],
            "adjusted": adjusted,
            "adjustments": [
                {"date": e["date"], "gap_pct": e["gap_pct"]}
                for e in events],
        })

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
            "strategy": strategy_analysis(all_candles),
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
                    "broker": item.get("broker") or {},
                    "sleeping": item.get("sleeping") or {},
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
    for item in top_3:
        item["ai"] = decide(item)["decision"]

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




def portfolio(request):
    def decimal_or_none(name):
        value = request.POST.get(name, "").strip()
        return Decimal(value) if value else None

    if request.method == "POST":
        symbol = request.POST.get("symbol", "").strip().upper()
        company = Company.objects.filter(symbol=symbol).first()

        if company:
            holding, _ = PortfolioHolding.objects.get_or_create(
                company=company
            )

            manual_wacc = decimal_or_none("manual_wacc")
            target_price = decimal_or_none("target_price")
            stop_loss = decimal_or_none("stop_loss")
            note = request.POST.get("note", "").strip()

            if manual_wacc is not None:
                holding.manual_wacc = manual_wacc
            if target_price is not None:
                holding.target_price = target_price
            if stop_loss is not None:
                holding.stop_loss = stop_loss
            if note:
                holding.note = note
            holding.save()

            HoldingPurchase.objects.create(
                holding=holding,
                buy_date=request.POST.get("buy_date"),
                units=int(request.POST.get("units")),
                buy_price=Decimal(request.POST.get("buy_price")),
                buying_charges=(
                    decimal_or_none("buying_charges") or Decimal("0")
                ),
            )

        return redirect("portfolio")

    rows = []
    total_invested = Decimal("0")
    total_value = Decimal("0")

    holdings = (
        PortfolioHolding.objects.select_related("company")
        .prefetch_related("purchases")
        .all()
    )

    for holding in holdings:
        purchases = list(holding.purchases.all())
        units = sum(purchase.units for purchase in purchases)
        if units == 0:
            continue

        purchase_cost = sum(
            (
                purchase.units * purchase.buy_price
                + purchase.buying_charges
                for purchase in purchases
            ),
            Decimal("0"),
        )
        auto_wacc = purchase_cost / units
        wacc = holding.manual_wacc or auto_wacc
        invested = wacc * units

        latest = (
            DailyPrice.objects.filter(company=holding.company)
            .order_by("-date")
            .first()
        )
        current_price = latest.close if latest else wacc
        current_value = current_price * units
        profit_rs = current_value - invested
        profit_percent = (
            (current_price - wacc) / wacc * 100 if wacc else Decimal("0")
        )
        estimated_net_percent = profit_percent - Decimal("0.6")

        stop_percent = None
        if holding.stop_loss:
            stop_percent = (holding.stop_loss - wacc) / wacc * 100

        target_percent = None
        if holding.target_price:
            target_percent = (holding.target_price - wacc) / wacc * 100

        total_invested += invested
        total_value += current_value

        rows.append(
            {
                "holding": holding,
                "units": units,
                "auto_wacc": auto_wacc,
                "wacc": wacc,
                "wacc_type": "MeroShare" if holding.manual_wacc else "Auto",
                "current_price": current_price,
                "latest_date": latest.date if latest else None,
                "invested": invested,
                "current_value": current_value,
                "profit_rs": profit_rs,
                "profit_percent": profit_percent,
                "estimated_net_percent": estimated_net_percent,
                "stop_percent": stop_percent,
                "target_percent": target_percent,
            }
        )

    total_profit = total_value - total_invested
    total_profit_percent = (
        total_profit / total_invested * 100
        if total_invested
        else Decimal("0")
    )

    return render(
        request,
        "market/portfolio.html",
        {
            "rows": rows,
            "companies": Company.objects.filter(is_active=True).order_by(
                "symbol"
            ),
            "total_invested": total_invested,
            "total_value": total_value,
            "total_profit": total_profit,
            "total_profit_percent": total_profit_percent,
        },
    )

def dashboard(request):
    latest_date = DailyPrice.objects.aggregate(latest=Max("date"))["latest"]
    upcoming_events = MarketEvent.objects.filter(event_date__gte=date.today()).order_by("event_date")[:5]
    return render(request, "market/dashboard.html", {
        "latest_date": latest_date,
        "total_companies": Company.objects.filter(is_active=True).count(),
        "upcoming_events": upcoming_events,
    })


def broker_zone(request):
    try:
        days = int(request.GET.get("days", 30))
    except ValueError:
        days = 30
    if days not in WINDOWS:
        days = 30
    symbol = (request.GET.get("symbol") or request.GET.get("q") or "").strip().upper()
    broker_q = (request.GET.get("broker_q") or "").strip()
    tab = request.GET.get("tab") or "net_holders"
    if tab not in ("net_holders", "buyers", "sellers"):
        tab = "net_holders"
    def _parse_date(value):
        try:
            return datetime.strptime(value, "%Y-%m-%d").date() if value else None
        except ValueError:
            return None
    date_from = _parse_date(request.GET.get("from") or "")
    date_to = _parse_date(request.GET.get("to") or "")
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
    companies = Company.objects.filter(is_active=True).order_by("symbol")
    selected = None
    analysis = None
    agent = None
    not_found = ""
    if symbol:
        selected = companies.filter(symbol__iexact=symbol).first()
        if selected is None:
            selected = companies.filter(symbol__icontains=symbol).first()
        if selected is None:
            not_found = symbol
        else:
            analysis = stock_broker_analysis(selected, days=days, start_date=date_from, end_date=date_to)
            agent = broker_agent_analysis(selected, selected_days=days)
            if broker_q:
                q = broker_q.lower()
                analysis["filtered_brokers"] = [
                    b for b in analysis["all_brokers"]
                    if q in str(b["broker_code"]).lower() or q in b["broker_name"].lower()
                ]
            else:
                analysis["filtered_brokers"] = analysis["all_brokers"][:20]
    # Ranking/market-wide totals stay capped at 30D for performance; the
    # selected stock agent always calculates every 1-300D window.
    ranking_days = min(days, 30)
    flow = load_multi_day_broker_flow(days=ranking_days, limit=10)
    # Accumulation / Distribution ranking (precomputed snapshot).
    # Two selectors, labelled separately in the template: the top
    # "Stock Agent window" (1-300D, searched stock only) and the
    # "Ranking window" (1-30D, all-stocks ranking). Where they overlap
    # they sync: with no explicit ad_days, the ranking follows the
    # Stock Agent window when that window exists in the ranking.
    try:
        ad_days = int(request.GET["ad_days"])
    except (KeyError, ValueError):
        ad_days = days if days in AD_WINDOWS else 20
    if ad_days not in AD_WINDOWS:
        ad_days = days if days in AD_WINDOWS else 20
    ad_filter = request.GET.get("ad_filter") or "all"
    if ad_filter not in ("all", "accumulation", "distribution", "caution"):
        ad_filter = "all"
    ad_q = (request.GET.get("ad_q") or "").strip().upper()
    ad = load_broker_accum()["windows"][str(ad_days)]
    tone_map = {"accumulation": "positive", "distribution": "negative",
                "caution": "warning"}
    ad_rows = [r for r in ad["rows"]
               if ad_filter == "all" or r["tone"] == tone_map[ad_filter]]
    if ad_q:
        ad_rows = [r for r in ad_rows
                   if ad_q in r["symbol"] or ad_q in r["name"].upper()]
    # Rank by the selected side's score: accumulation filter by the
    # accumulation score, distribution by the distribution score,
    # all/two-sided by each row's labelled selected-side score.
    rank_key = {"accumulation": "accum_score",
                "distribution": "distrib_score"}.get(ad_filter, "score")
    ad_rows = sorted(ad_rows, key=lambda r: r.get(rank_key) or 0,
                     reverse=True)
    ad_total = len(ad_rows)
    ad_page = Paginator(ad_rows, 40).get_page(request.GET.get("ad_page"))
    ad_rows = ad_page
    return render(request, "market/broker_zone.html", {
        "days": days, "windows": WINDOWS, "symbol": symbol,
        "companies": companies, "selected": selected, "analysis": analysis,
        "agent": agent, "not_found": not_found, "ranking_days": ranking_days, "flow": flow,
        "stored_broker_days": stored_broker_day_count(),
        "broker_q": broker_q, "tab": tab, "ad": ad, "ad_rows": ad_rows,
        "ad_days": ad_days, "ad_windows": AD_WINDOWS,
        "ad_filter": ad_filter, "ad_q": ad_q, "ad_page": ad_page,
        "ad_total": ad_total,
        "date_from": date_from, "date_to": date_to,
    })



def events(request):
    today = date.today()
    upcoming = MarketEvent.objects.select_related("company").filter(event_date__gte=today).order_by("event_date")
    recent = MarketEvent.objects.select_related("company").filter(event_date__lt=today).order_by("-event_date")[:30]
    return render(request, "market/events.html", {"upcoming": upcoming, "recent": recent})


def case_studies(request):
    return render(request, "market/case_studies.html", {})


def future_boom(request):
    results = scan_stocks()
    candidates = sorted(
        [i for i in results if i.get("sleeping") and i["sleeping"]["stage"] in ("Sleeping", "Waking Up", "Breakout")],
        key=lambda i: i["sleeping"]["score"], reverse=True,
    )[:30]
    for item in candidates:
        item["ai"] = decide(item)["decision"]
    return render(request, "market/future_boom.html", {
        "candidates": candidates, "total_scanned": len(results),
    })


def ai_signals(request):
    results = scan_stocks()
    shortlist = []
    for item in results:
        if item.get("trade_plan") and item["trade_plan"].get("valid"):
            enriched = dict(item)
            enriched["ai"] = decide(item)["decision"]
            shortlist.append(enriched)
        if len(shortlist) >= 10:
            break
    return render(request, "market/ai_signals.html", {
        "signals": shortlist, "total_scanned": len(results),
    })


def _latest_broker_concentration(limit=20):
    """Latest-day broker concentration per company from stored summaries."""
    analysis = load_broker_analysis()
    if not analysis:
        return None, []
    companies = {
        c.id: c
        for c in Company.objects.filter(id__in=analysis.keys())
    }
    rows = []
    latest_date = None
    for company_id, data in analysis.items():
        company = companies.get(company_id)
        if not company:
            continue
        latest_date = data.get("date") or latest_date
        rows.append({"company": company, **data})
    rows.sort(key=lambda r: r["top_buyer_share"], reverse=True)
    return latest_date, rows[:limit]



def fake_flow(request):
    # Fake-Flow section removed (2026-12-28): old links go home.
    return redirect("dashboard")


def _broker_section(request, key, filters, sorts, default_sort):
    payload = load_broker_sections()
    try:
        window = int(request.GET.get("window", BS_DEFAULT))
    except (TypeError, ValueError):
        window = BS_DEFAULT
    if window not in BS_WINDOWS:
        window = BS_DEFAULT
    data = payload["windows"][str(window)]
    query = (request.GET.get("q") or "").strip().upper()
    filt = request.GET.get("filter") or ""
    if filt not in filters:
        filt = ""
    sort = request.GET.get("sort") or default_sort
    if sort not in sorts:
        sort = default_sort
    def match(r):
        hay = " ".join(str(r.get(k) or "") for k in
                       ("symbol", "name", "broker", "broker_name")).upper()
        return not query or query in hay
    rows = [r for r in data[key] if match(r)
            and (not filt or filters[filt](r))]
    rows = sorted(rows, key=sorts[sort],
                  reverse=sort not in ("symbol", "broker"))
    paginator = Paginator(rows, 40)
    page_obj = paginator.get_page(request.GET.get("page"))
    return {"window": window, "windows": BS_WINDOWS, "query": query,
            "filter": filt, "sort": sort, "counts": data.get("counts") or {},
            "latest_date": data.get("latest_date"),
            "days_available": data.get("days_available", 0),
            "filtered_total": len(rows), "page_obj": page_obj,
            "showing_from": page_obj.start_index() if rows else 0,
            "showing_to": page_obj.end_index() if rows else 0}


def bo_to_bo(request):
    ctx = _broker_section(
        request, "bo_proxy",
        {"both-sides": lambda r: bool(r["both_sides_brokers"])},
        {"score": lambda r: r["score"],
         "volume": lambda r: r["official_volume"],
         "symbol": lambda r: r["symbol"]}, "score")
    ctx["holding_data_available"] = False
    return render(request, "market/bo_to_bo.html", ctx)


def broker_heatmap(request):
    ctx = _broker_section(
        request, "heatmap",
        {"buying": lambda r: r["side"] == "buying",
         "selling": lambda r: r["side"] == "selling"},
        {"heat": lambda r: abs(r["heat"]), "net": lambda r: abs(r["net"]),
         "gross": lambda r: r["gross"],
         "broker": lambda r: str(r["broker"])}, "heat")
    return render(request, "market/broker_heatmap.html", ctx)


def broker_favorite(request):
    """Broker-first: one card per broker with its Top 5 favourite
    stocks. Windows 1-360D; counts always equal broker cards shown."""
    payload = load_broker_sections()
    try:
        window = int(request.GET.get("window", BS_DEFAULT))
    except (TypeError, ValueError):
        window = BS_DEFAULT
    if window not in FAV_WINDOWS:
        window = BS_DEFAULT
    data = (payload.get("favorite_windows") or {}).get(str(window)) \
        or payload["windows"][str(window)]
    query = (request.GET.get("q") or "").strip().upper()
    sort = request.GET.get("sort") or "value"
    if sort not in ("value", "broker", "concentration"):
        sort = "value"

    def match(r):
        hay = " ".join(str(r.get(k) or "") for k in
                       ("broker", "broker_name", "symbol", "name")).upper()
        return not query or query in hay

    rows = [r for r in data["favorite"] if match(r)]
    if sort == "broker":
        rows.sort(key=lambda r: str(r["broker"]).zfill(4))
    elif sort == "concentration":
        rows.sort(key=lambda r: r["top5_share_pct"], reverse=True)
    else:
        rows.sort(key=lambda r: r["total_net_value"], reverse=True)
    page_obj = Paginator(rows, 20).get_page(request.GET.get("page"))
    ctx = {"window": window, "windows": FAV_WINDOWS, "query": query,
           "sort": sort, "filter": "",
           "counts": data.get("counts") or {},
           "latest_date": data.get("latest_date"),
           "from_date": data.get("from_date"),
           "days_available": data.get("days_available", 0),
           "filtered_total": len(rows), "page_obj": page_obj,
           "showing_from": page_obj.start_index() if rows else 0,
           "showing_to": page_obj.end_index() if rows else 0}
    return render(request, "market/broker_favorite.html", ctx)


def ipo_strategy(request):
    stocks = scan_ipo_stocks()
    return render(request, "market/ipo_strategy.html", {
        "stocks": stocks, "total": len(stocks),
    })


def breakout_scanner(request):
    results = scan_stocks()
    breakouts, sideways, unusual = [], [], []
    support_buy, volume_watch = [], []
    for item in results:
        action = item.get("price_action") or {}
        sleeping = item.get("sleeping") or {}
        if action.get("breakout_20") or action.get("breakout_60") \
                or sleeping.get("stage") == "Breakout":
            breakouts.append(item)
        if sleeping.get("stage") in ("Sleeping", "Waking Up") \
                or "sideways" in (action.get("structure") or ""):
            sideways.append(item)
        if (item.get("volume_ratio") or 0) >= 2:
            unusual.append(item)
        strategy = item.get("strategy") or {}
        base = strategy.get("consolidation") or {}
        vol = strategy.get("volume") or {}
        if base.get("support_buy_watch"):
            support_buy.append(item)
        if vol.get("is_dry_up") or vol.get("is_climax") or base.get("confirmed_breakout"):
            volume_watch.append(item)
    unusual.sort(key=lambda i: i["volume_ratio"], reverse=True)
    return render(request, "market/breakout_scanner.html", {
        "breakouts": breakouts[:30],
        "sideways": sideways[:30],
        "unusual": unusual[:30],
        "support_buy": support_buy[:30],
        "volume_watch": volume_watch[:30],
        "total_scanned": len(results),
    })


def sector_fundamentals(request):
    rows = (
        Company.objects.filter(is_active=True)
        .values("sector")
        .annotate(total=Count("id"))
        .order_by("-total")
    )
    sectors = [
        {"sector": r["sector"] or "(blank — not imported yet)",
         "total": r["total"]}
        for r in rows
    ]
    blank = sum(r["total"] for r in rows if not r["sector"])
    return render(request, "market/sector_fundamentals.html", {
        "sectors": sectors,
        "blank_count": blank,
        "total_companies": Company.objects.filter(is_active=True).count(),
        "fundamental_data_available": False,
    })


def dividends_mutual_funds(request):
    today = date.today()
    dividend_events = (
        MarketEvent.objects.select_related("company")
        .filter(category__in=("dividend", "agm", "rights"))
        .order_by("-event_date")[:50]
    )
    return render(request, "market/dividends_mutual_funds.html", {
        "events": dividend_events,
        "today": today,
        "dividend_data_available": False,
        "mutual_fund_data_available": False,
    })


def phase1_page(request, slug):
    if slug == "broker-favorite":
        return broker_favorite(request)
    try:
        window = int(request.GET.get("window", 1))
    except (TypeError, ValueError):
        window = 1
    context = build_phase1_page(slug, window=window)
    if context is None:
        raise Http404("Unknown Phase 1 page")
    template = ("market/broker_top_buy_sell.html"
                if slug == "broker-top-buy-sell"
                else "market/market_overview.html" if slug == "market"
                else "market/market_toppers.html"
                if slug in ("market-toppers", "top-gainers-losers")
                else "market/near_high_low.html"
                if slug in NEAR_HIGH_LOW_SLUGS
                else "market/below_180.html"
                if slug == "below-180d-average"
                else "market/unusual_volume.html"
                if slug == "unusual-volume"
                else "market/volatility.html"
                if slug == "stock-volatility"
                else "market/circuit_coming_soon.html"
                if slug == "circuit-counts"
                else "market/rsi_screener.html"
                if slug == "rsi-screener"
                else "market/support_resistance.html"
                if slug == "support-resistance"
                else "market/sideways.html"
                if slug == "sideways-detector"
                else "market/breakout_breakdown.html"
                if slug == "breakout-breakdown"
                else "market/phase1_page.html")
    if slug == "breakout-breakdown":
        section = context["sections"][0]
        query = (request.GET.get("q") or "").strip().upper()
        bo_filter = request.GET.get("bo_filter") or ""
        bo_filters = {
            "breakouts": lambda r: r["bo"]["direction"] == "up",
            "breakdowns": lambda r: r["bo"]["direction"] == "down",
            "confirmed": lambda r: r["bo"]["volume_label"] == "Confirmed"
            and not r["bo"]["status"].startswith("False"),
            "retest": lambda r: r["bo"]["status"].startswith("Retest"),
            "long-window": lambda r: r["bo"]["window"] >= 120,
            "false": lambda r: r["bo"]["status"].startswith("False"),
            "extended": lambda r: r["bo"]["status"] == "Extended",
        }
        if bo_filter not in bo_filters:
            bo_filter = ""
        sort = request.GET.get("sort") or "score"
        sort_keys = {
            "score": lambda r: r["bo"]["score"],
            "window": lambda r: r["bo"]["window"],
            "distance": lambda r: r["bo"]["distance_pct"],
            "volume_ratio": lambda r: r["bo"]["volume_ratio"],
            "change": lambda r: r["change_pct"]
            if r["change_pct"] is not None else -999,
            "volume": lambda r: r["volume"],
            "symbol": lambda r: r["symbol"],
        }
        if sort not in sort_keys:
            sort = "score"

        def _bo_rows(rows):
            rows = [r for r in rows
                    if (not query or query in r["symbol"].upper()
                        or query in (r.get("name") or "").upper())
                    and (not bo_filter or bo_filters[bo_filter](r))]
            return sorted(rows, key=sort_keys[sort],
                          reverse=sort not in ("distance", "symbol"))[:50]

        context.update({
            "section": section, "query": query, "sort": sort,
            "bo_filter": bo_filter,
            "breakouts": _bo_rows(section["breakouts"]),
            "breakdowns": _bo_rows(section["breakdowns"]),
        })
    if slug == "rsi-screener":
        section = context["sections"][0]
        query = (request.GET.get("q") or "").strip().upper()
        def _match(r):
            return (not query or query in r["symbol"].upper()
                    or query in (r.get("name") or "").upper())
        section = dict(section)
        section["overbought"] = [r for r in section["overbought"] if _match(r)]
        section["oversold"] = [r for r in section["oversold"] if _match(r)]
        context.update({"section": section, "query": query,
                        "total": len(section["overbought"]) + len(section["oversold"])})
    if slug in NEAR_HIGH_LOW_SLUGS or slug in ("below-180d-average", "unusual-volume", "stock-volatility", "support-resistance", "sideways-detector"):
        section = context["sections"][0]
        query = (request.GET.get("q") or "").strip().upper()
        rows = section["rows"]
        if query:
            rows = [r for r in rows if query in r["symbol"].upper()
                    or query in (r.get("name") or "").upper()]
        sr_filter = ""
        if slug == "support-resistance":
            sr_filter = request.GET.get("sr_filter") or ""
            sr_filters = {
                "near-support": lambda r: r.get("sr_status") == "Near Support",
                "near-resistance": lambda r: r.get("sr_status") == "Near Resistance",
                "breakout-watch": lambda r: r.get("sr_status") in ("Breakout Watch", "Breakout"),
                "breakdown-watch": lambda r: r.get("sr_status") in ("Breakdown Watch", "Breakdown"),
                "strong-support": lambda r: bool(r.get("support_zone")) and r["support_zone"].get("strength") == "Strong",
                "strong-resistance": lambda r: bool(r.get("resistance_zone")) and r["resistance_zone"].get("strength") == "Strong",
            }
            if sr_filter in sr_filters:
                rows = [r for r in rows if sr_filters[sr_filter](r)]
            else:
                sr_filter = ""
        sw_filter = ""
        if slug == "sideways-detector":
            sw_filter = request.GET.get("sw_filter") or ""
            sw_filters = {
                "dur-3-6": lambda r: r["sideways"]["duration_bucket"] == "3-6",
                "dur-6-9": lambda r: r["sideways"]["duration_bucket"] == "6-9",
                "dur-9-12": lambda r: r["sideways"]["duration_bucket"] == "9-12",
                "breakout-watch": lambda r: r["sideways"]["status"] in ("Breakout Watch", "Breakout"),
                "near-top": lambda r: r["sideways"]["status"] == "Near Top",
                "near-bottom": lambda r: r["sideways"]["status"] == "Near Bottom",
                "breakdown-watch": lambda r: r["sideways"]["status"] in ("Breakdown Watch", "Breakdown"),
                "strong": lambda r: r["sideways"]["quality"] == "Strong",
            }
            if sw_filter in sw_filters:
                rows = [r for r in rows if sw_filters[sw_filter](r)]
            else:
                sw_filter = ""
        sort = request.GET.get("sort") or (
            "ratio" if slug == "unusual-volume"
            else "atr" if slug == "stock-volatility"
            else "nearest" if slug == "support-resistance"
            else "sw_score" if slug == "sideways-detector" else "distance")
        sort_keys = {
            "ratio": lambda r: r.get("volume_ratio") or 0,
            "distance": lambda r: r.get("dist_pct", r.get("ma180_dist_pct") or 0),
            "opposite": lambda r: r.get("opp_dist_pct") or 0,
            "change": lambda r: r["change_pct"] if r["change_pct"] is not None else -999,
            "volume": lambda r: r["volume"],
            "symbol": lambda r: r["symbol"],
            "atr": lambda r: r.get("atr_pct") or 0,
            "realized": lambda r: r.get("volatility") or 0,
            "range": lambda r: r.get("daily_range_pct") or 0,
            "percentile": lambda r: r.get("vol_percentile") or 0,
            "expansion": lambda r: r.get("expansion_ratio") or 0,
            "nearest": lambda r: r.get("sr_nearest_dist_pct") if r.get("sr_nearest_dist_pct") is not None else 999,
            "support_dist": lambda r: r.get("support_edge_dist_pct") if r.get("support_edge_dist_pct") is not None else 999,
            "resistance_dist": lambda r: r.get("resistance_edge_dist_pct") if r.get("resistance_edge_dist_pct") is not None else 999,
            "sw_score": lambda r: (r.get("sideways") or {}).get("score") or 0,
            "duration": lambda r: (r.get("sideways") or {}).get("duration_days") or 0,
            "width": lambda r: (r.get("sideways") or {}).get("width_pct") or 999,
            "position": lambda r: (r.get("sideways") or {}).get("position_pct") or 0,
            "strength": lambda r: max((r.get("support_zone") or {}).get("score") or 0,
                                      (r.get("resistance_zone") or {}).get("score") or 0),
        }
        if sort not in sort_keys:
            sort = ("ratio" if slug == "unusual-volume" else "atr" if slug == "stock-volatility" else "nearest" if slug == "support-resistance" else "sw_score" if slug == "sideways-detector" else "distance")
        rows = sorted(rows, key=sort_keys[sort],
                      reverse=sort in ("change", "volume", "opposite", "ratio", "atr", "realized", "range", "percentile", "expansion", "strength", "sw_score", "duration", "position"))
        page = Paginator(rows, 50).get_page(request.GET.get("page"))
        context.update({"section": section, "page_obj": page,
                        "query": query, "sort": sort, "total": len(rows),
                        "sr_filter": sr_filter, "sw_filter": sw_filter})
    if slug == "broker-top-buy-sell":
        query = (request.GET.get("q") or "").strip().upper()
        context["query"] = query
        if query and context.get("top"):
            top = dict(context["top"])
            for k in ("top_buyers", "top_sellers"):
                top[k] = [r for r in top[k] if query in str(r["broker"]).upper()
                          or query in (r.get("broker_name") or "").upper()]
            context["top"] = top
    return render(request, template, context)


def broker_detail(request, code):
    try:
        window = int(request.GET.get("window", 1))
    except (TypeError, ValueError):
        window = 1
    detail = build_broker_detail(code, window=window)
    if detail is None:
        raise Http404("Unknown broker")
    windows = [{"days": w, "active": w == detail["window"]}
               for w in TOP_WINDOWS]
    return render(request, "market/broker_detail.html",
                  {"detail": detail, "windows": windows})


def market_breadth(request, direction):
    context = build_market_breadth(direction)
    if context is None:
        raise Http404("Unknown market breadth list")
    query = (request.GET.get("q") or "").strip().upper()
    rows = context["rows"]
    if query:
        rows = [r for r in rows if query in r["symbol"].upper()
                or query in (r.get("name") or "").upper()]
    sort = request.GET.get("sort") or "change"
    sort_keys = {
        "change": lambda r: r["change_pct"] if r["change_pct"] is not None else -999,
        "volume": lambda r: r["volume"],
        "turnover": lambda r: r["turnover"],
        "symbol": lambda r: r["symbol"],
    }
    if sort not in sort_keys:
        sort = "change"
    # Declines by change: largest fall first. Other numeric sorts:
    # largest first. Symbol: A to Z.
    reverse = sort != "symbol" and not (
        sort == "change" and direction == "declines")
    rows = sorted(rows, key=sort_keys[sort], reverse=reverse)
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    titles = {"advances": "Advancing Stocks", "declines": "Declining Stocks",
              "unchanged": "Unchanged Stocks"}
    context.update({"title": titles[direction], "page_obj": page,
                    "query": query, "sort": sort, "total": len(rows)})
    return render(request, "market/market_breadth.html", context)


def charts_home(request):
    """Charts section landing: search a stock, open its chart."""
    query = request.GET.get("q", "").strip()
    companies = Company.objects.filter(is_active=True)
    if query:
        companies = companies.filter(symbol__icontains=query) | companies.filter(
            name__icontains=query
        )
    companies = companies.order_by("symbol")[:120]
    return render(request, "market/charts_home.html",
                  {"companies": companies, "query": query})


def chart_detail(request, symbol):
    """Per-stock chart: candles, volume, S/R zones, delta, footprint."""
    import json as _json

    from .charts import (
        big_candle_markers,
        floorsheet_footprint,
        support_resistance,
    )

    company = get_object_or_404(Company, symbol=symbol.upper())
    prices = list(company.prices.order_by("-date")[:500])[::-1]
    candles = [
        {"date": p.date, "open": float(p.open), "high": float(p.high),
         "low": float(p.low), "close": float(p.close), "volume": p.volume,
         "per_change": (float(p.per_change)
                        if p.per_change is not None else None)}
        for p in prices
    ]
    candles, adjustments = adjusted_candles(
        candles, symbol=company.symbol)
    supports, resistances = support_resistance(candles)
    candle_count = company.prices.count()
    context = {
        "company": company,
        "candle_count": candle_count,
        "short_history": candle_count < 30,
        "latest": prices[-1] if prices else None,
        "supports": supports,
        "resistances": resistances,
        "markers_json": _json.dumps(big_candle_markers(candles)),
        "zones_json": _json.dumps(
            [{"price": z["price"], "kind": "support"} for z in supports]
            + [{"price": z["price"], "kind": "resistance"} for z in resistances]
        ),
        "footprint": floorsheet_footprint(company),
        "adjustments": adjustments,
    }
    return render(request, "market/chart_detail.html", context)


def footprint_api(request, symbol):
    """Order-flow footprint JSON for one symbol on one day.

    GET /api/charts/<symbol>/footprint/?date=YYYY-MM-DD
    Without date, uses the latest date WITH stored contract data for
    this symbol (the latest candle may have no contracts imported
    yet, which made the on-chart panel look removed). Empty levels
    with an honest message when no contract floorsheet exists.
    """
    from datetime import date as _date

    from django.http import JsonResponse

    from .charts import footprint_for_date

    company = get_object_or_404(Company, symbol=symbol.upper())
    raw = request.GET.get("date", "").strip()
    if raw:
        try:
            day = _date.fromisoformat(raw)
        except ValueError:
            return JsonResponse(
                {"levels": [], "message": "Invalid date. Use YYYY-MM-DD."},
                status=400,
            )
    else:
        day = (
            company.floorsheet_contracts.order_by("-date")
            .values_list("date", flat=True).first()
        )
        if not day:
            latest = company.prices.order_by("-date").first()
            return JsonResponse(
                {"symbol": company.symbol,
                 "date": latest.date.isoformat() if latest else "",
                 "levels": [], "candle": None,
                 "message": "No floorsheet contract data stored for "
                            "this stock yet. It appears after the daily "
                            "update imports contract-level floorsheet."})
    return JsonResponse(footprint_for_date(company, day))


def daily_candle_footprint(request):
    """Daily Candle Footprint: footprint decision table for latest day."""
    from .footprint_daily import DISCLAIMER, get_snapshot

    # Precomputed snapshot: page load reads one stored row, never
    # scans contract history. Refreshed by daily_update/backfill.
    snapshot = get_snapshot()
    day = snapshot["day"]
    rows = snapshot["rows"]
    days_available = snapshot["days_available"]
    window = snapshot["window"]
    query = request.GET.get("q", "").strip().upper()
    # Six filters only (Alex 2026-12-29): All Decisions, Strong Buy,
    # Buy, Watch, Avoid, Strong Avoid. Counts match visible rows.
    FILTERS = [("", "All Decisions"), ("Strong Buy Setup", "Strong Buy"),
               ("Buy Setup", "Buy"), ("Watch", "Watch"),
               ("Avoid", "Avoid"), ("Strong Avoid", "Strong Avoid")]
    decision = request.GET.get("decision", "").strip()
    if decision not in dict(FILTERS):
        decision = ""
    if query:
        rows = [r for r in rows
                if query in r["symbol"] or query in r["name"].upper()]
    counts = {value: 0 for value, _ in FILTERS}
    for row in rows:
        counts[""] += 1
        if row["decision"] in counts:
            counts[row["decision"]] += 1
    total_rows = counts[decision]
    if decision:
        rows = [r for r in rows if r["decision"] == decision]
    return render(request, "market/daily_candle_footprint.html", {
        "day": day, "rows": rows, "total_rows": total_rows,
        "days_available": days_available, "window": window,
        "query": query, "decision": decision, "counts": counts,
        "accuracy": snapshot["accuracy"], "disclaimer": DISCLAIMER,
        "filters": [(value, label, counts[value]) for value, label in FILTERS],
    })
