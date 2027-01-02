from urllib.parse import unquote

from django.http import JsonResponse
from django.shortcuts import render

from . import pro_charts


def pro_charts_page(request, symbol=None):
    """Charts opens NEPSE index chart by default (not a stock list)."""
    return render(request, "market/pro_charts.html",
                  {"initial_symbol": symbol or "INDEX:nepse"})


def _norm(symbol):
    s = unquote(str(symbol or "")).strip()
    # Vercel may keep %3A encoded: INDEX%3Anepse -> INDEX:nepse
    if s.upper().startswith("INDEX%3A"):
        s = "INDEX:" + s[8:]
    return s


def pro_chart_api(request, symbol):
    symbol = _norm(symbol)
    if symbol.upper().startswith("INDEX:"):
        slug, name, bars = pro_charts.index_series(symbol.split(":", 1)[1])
        return JsonResponse({"symbol": "INDEX:" + (slug or "nepse"),
                             "name": name, "kind": "index", "bars": bars,
                             "sr_zones": pro_charts.sr_zones(bars)})
    comp, bars = pro_charts.stock_series(symbol)
    if comp is None:  # maybe an index slug typed directly
        slug, name, bars = pro_charts.index_series(symbol)
        if bars:
            return JsonResponse({"symbol": "INDEX:" + slug, "name": name,
                                 "kind": "index", "bars": bars})
        return JsonResponse({"error": "Symbol not found"}, status=404)
    return JsonResponse({"symbol": comp.symbol, "name": comp.name,
                         "sector": comp.sector or "", "kind": "stock",
                         "adjusted": True, "bars": bars,
                         "sr_zones": pro_charts.sr_zones(bars)})


def pro_chart_symbols_api(request):
    return JsonResponse({"symbols": pro_charts.symbol_list()})


def pro_footprint_api(request, symbol):
    symbol = _norm(symbol)
    date = request.GET.get("date") or None
    if symbol.upper().startswith("INDEX:"):
        return JsonResponse(
            pro_charts.index_footprint(symbol.split(":", 1)[1], date))
    data = pro_charts.footprint(symbol, date)
    if data.get("error"):
        # Sector/index slug typed without INDEX: prefix
        idx = pro_charts.index_footprint(symbol, date)
        if not idx.get("error"):
            return JsonResponse(idx)
    return JsonResponse(data)
