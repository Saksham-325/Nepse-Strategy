from django.core.management.base import BaseCommand

from market.models import Company
from market.scanner import load_candles_by_company
from market.sleeping import sleeping_stock


class Command(BaseCommand):
    help = "Print sleeping detector numbers for given symbols"

    def add_arguments(self, parser):
        parser.add_argument("symbols", nargs="+")

    def handle(self, *args, **options):
        candles_by_company = load_candles_by_company(
            limit_per_company=900
        )
        by_symbol = {
            company.symbol: candles
            for company, candles in candles_by_company.items()
        }

        for symbol in options["symbols"]:
            symbol = symbol.upper()
            candles = by_symbol.get(symbol)

            if not candles:
                print(symbol, "not found")
                continue

            result = sleeping_stock(candles)
            print("\n", symbol, "close", candles[-1]["close"])
            for key, value in result.items():
                print(f"  {key}: {value}")