from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("stocks/", views.home, name="home"),
    path("stock/<path:symbol>/", views.stock_detail, name="stock_detail"),
    path("api/candles/<path:symbol>/", views.candles_api, name="candles_api"),
    path("scanner/", views.scanner, name="scanner"),
    path("broker-zone/", views.broker_zone, name="broker_zone"),
    path("events/", views.events, name="events"),
    path("case-studies/", views.case_studies, name="case_studies"),
    path("future-boom/", views.future_boom, name="future_boom"),
    path("ai-signals/", views.ai_signals, name="ai_signals"),
    path("predictions/", views.predictions, name="predictions"),
    path("portfolio/", views.portfolio, name="portfolio"),
]
