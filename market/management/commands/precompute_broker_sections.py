from django.core.management.base import BaseCommand

from market.broker_sections import precompute_broker_sections


class Command(BaseCommand):
    help = "Precompute Broker Heatmap/Favourite/Top/BO-to-BO proxy sections"

    def handle(self, *args, **options):
        payload = precompute_broker_sections()
        for key, w in payload["windows"].items():
            c = w.get("counts") or {}
            print(f"{key}D: favourite {c.get('favorite', 0)}, "
                  f"heatmap brokers {c.get('heatmap', 0)}, "
                  f"BO proxy {c.get('bo_proxy', 0)} "
                  f"(data as of {w.get('latest_date')})")
        print("Broker section pages now read precomputed data.")
