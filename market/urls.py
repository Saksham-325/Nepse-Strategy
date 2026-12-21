from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("stock/<path:symbol>/", views.stock_detail, name="stock_detail"),
    path(
        "api/candles/<path:symbol>/",
        views.candles_api,
        name="candles_api",
    ),
    path("scanner/", views.scanner, name="scanner"),
    path("predictions/", views.predictions, name="predictions"),
    path("portfolio/", views.portfolio, name="portfolio"),
]