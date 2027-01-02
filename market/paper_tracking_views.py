from django.shortcuts import render

from .paper_tracking import get_payload


def paper_tracking(request):
    return render(request, "market/paper_tracking.html",
                  {"data": get_payload()})
