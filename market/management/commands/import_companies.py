from django.core.management.base import BaseCommand
from nepsepy import NepseClient

from market.models import Company


class Command(BaseCommand):
    help = "Import companies from NEPSE into the database"

    def handle(self, *args, **options):
        client = NepseClient()
        companies = client.companies()

        created_count = 0
        updated_count = 0
        skipped_count = 0

        for item in companies:
            symbol = (item.get("symbol") or "").strip().upper()
            if not symbol:
                skipped_count += 1
                continue

            name = item.get("securityName") or item.get("name") or symbol
            security_id = item.get("id")
            is_active = item.get("activeStatus") == "A"

            company, created = Company.objects.update_or_create(
                symbol=symbol,
                defaults={
                    "name": name,
                    "security_id": security_id,
                    "is_active": is_active,
                },
            )

            if created:
                created_count += 1
            else:
                updated_count += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Done. Created: {created_count}, "
                f"Updated: {updated_count}, "
                f"Skipped: {skipped_count}, "
                f"Total in database: {Company.objects.count()}"
            )
        )