from django.shortcuts import render

from .banking_rs import get_payload


def banking_rs(request):
    return render(request, "market/banking_rs.html",
                  {"data": get_payload()})
