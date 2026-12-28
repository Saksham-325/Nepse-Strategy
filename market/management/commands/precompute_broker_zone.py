from django.core.management.base import BaseCommand

from market.broker_accum import precompute_broker_accum


class Command(BaseCommand):
    help = "Precompute Broker Zone accumulation/distribution ranking (fast page)"

    def handle(self, *args, **options):
        payload = precompute_broker_accum()
        for days, window in payload["windows"].items():
            counts = window.get("counts") or {}
            print(f"{days}D: {counts.get('accumulation', 0)} accumulation, "
                  f"{counts.get('distribution', 0)} distribution, "
                  f"{counts.get('caution', 0)} caution "
                  f"(data as of {window.get('latest_date')})")
        print("Broker Zone page now reads precomputed data.")
