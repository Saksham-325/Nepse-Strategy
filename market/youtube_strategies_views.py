from django.http import Http404
from django.shortcuts import render

from .youtube_strategies import get_payload, get_strategy_payload


def strategy_signals(request):
    return render(request, "market/strategy_signals.html",
                  {"data": get_payload()})


def strategy_signal_detail(request, slug):
    data = get_strategy_payload(slug)
    if data is None:
        raise Http404("Unknown strategy")
    return render(request, "market/strategy_signal_detail.html",
                  {"data": data, "s": data["strategy"]})
