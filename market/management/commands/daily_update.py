from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Run full after-close daily update"

    def handle(self, *args, **options):
        print("1. Updating daily prices...")
        call_command("update_daily")

        print("\n2. Importing broker floorsheet...")
        call_command("import_floorsheet")

        print("\n3. Updating old predictions...")
        call_command("update_predictions")

        print("\n4. Saving today's Top 3 predictions...")
        call_command("save_predictions")

        print("\nDaily update finished successfully")