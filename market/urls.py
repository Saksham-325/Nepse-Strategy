from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("stocks/", views.home, name="home"),
    path("stock/<path:symbol>/", views.stock_detail, name="stock_detail"),
    path("api/candles/<path:symbol>/", views.candles_api, name="candles_api"),
    path("scanner/", views.scanner, name="scanner"),
    path("charts/", views.charts_home, name="charts_home"),
    path("charts/<path:symbol>/", views.chart_detail, name="chart_detail"),
    path("market/daily-candle-footprint/", views.daily_candle_footprint,
         name="daily_candle_footprint"),
    path("api/charts/<path:symbol>/footprint/", views.footprint_api, name="footprint_api"),
    path("broker-zone/", views.broker_zone, name="broker_zone"),
    path("events/", views.events, name="events"),
    path("case-studies/", views.case_studies, name="case_studies"),
    path("future-boom/", views.future_boom, name="future_boom"),
    path("ai-signals/", views.ai_signals, name="ai_signals"),
    path("fake-flow/", views.fake_flow, name="fake_flow"),
    path("bo-to-bo/", views.bo_to_bo, name="bo_to_bo"),
    path("broker-heatmap/", views.broker_heatmap, name="broker_heatmap"),
    path("ipo-strategy/", views.ipo_strategy, name="ipo_strategy"),
    path("breakout-scanner/", views.breakout_scanner, name="breakout_scanner"),
    path("sector-fundamentals/", views.sector_fundamentals, name="sector_fundamentals"),
    path("dividends-mutual-funds/", views.dividends_mutual_funds, name="dividends_mutual_funds"),
    path("predictions/", views.predictions, name="predictions"),
    path("portfolio/", views.portfolio, name="portfolio"),
    path("market/breadth/<str:direction>/", views.market_breadth,
         name="market_breadth"),
    path("phase1/<slug:slug>/", views.phase1_page, name="phase1_page"),
    path("broker/<str:code>/", views.broker_detail, name="broker_detail"),
]
