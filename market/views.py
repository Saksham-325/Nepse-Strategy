from django.db.models import Count, Max, OuterRef, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render

from .models import Company, DailyPrice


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
        companies = companies.filter(symbol__icontains=query) | companies.filter(
            name__icontains=query
        )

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


def candles_api(request, symbol):
    company = get_object_or_404(Company, symbol=symbol.upper())

    try:
        limit = int(request.GET.get("limit", 1000))
    except ValueError:
        limit = 1000
    limit = max(10, min(limit, 5000))

    prices = list(company.prices.order_by("-date")[:limit])
    prices.reverse()

    candles = [
        {
            "time": price.date.isoformat(),
            "open": float(price.open),
            "high": float(price.high),
            "low": float(price.low),
            "close": float(price.close),
            "volume": price.volume,
        }
        for price in prices
    ]

    return JsonResponse(
        {
            "symbol": company.symbol,
            "name": company.name,
            "candles": candles,
        }
    )