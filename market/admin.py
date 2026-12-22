from django.contrib import admin

from .models import (
    Broker,
    BrokerDailySummary,
    Company,
    DailyPrice,
    HoldingPurchase,
    MarketEvent,
    PortfolioHolding,
    Prediction,
)

admin.site.register(Company)
admin.site.register(DailyPrice)
admin.site.register(Broker)
admin.site.register(BrokerDailySummary)
admin.site.register(Prediction)
admin.site.register(PortfolioHolding)
admin.site.register(HoldingPurchase)


@admin.register(MarketEvent)
class MarketEventAdmin(admin.ModelAdmin):
    list_display = ("event_date", "title", "category", "company", "impact", "verified")
    list_filter = ("category", "impact", "verified", "event_date")
    search_fields = ("title", "summary", "sector", "company__symbol")
