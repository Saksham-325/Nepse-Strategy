from django.core.management.base import BaseCommand
from django.db.models import Count, Max, Min

from market.models import Company


class Command(BaseCommand):
    help = "List companies that look like new IPOs by candle count"

    def handle(self, *args, **options):
        companies = (
            Company.objects.filter(is_active=True)
            .annotate(
                candle_count=Count("prices"),
                first_date=Min("prices__date"),
                latest_date=Max("prices__date"),
            )
            .filter(candle_count__gte=10, candle_count__lte=300)
            .order_by("candle_count")
        )

        print("Companies with 10-300 candles:", companies.count())
        for company in companies:
            print(
                company.symbol,
                company.candle_count,
                company.first_date,
                company.latest_date,
                company.name,
            )