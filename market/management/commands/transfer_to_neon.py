"""Copy local market data to Neon Postgres in safe chunks.

Reads the target connection string from TARGET_DATABASE_URL (falling
back to DATABASE_URL/POSTGRES_URL) in the environment. The URL is a
secret and is never printed. Run from Alex's laptop, where the local
SQLite database holds the full price/broker history:

    python manage.py transfer_to_neon --migrate

Rows keep their primary keys, are copied parent-first in batches, and
conflicts are ignored by default, so re-running after an interruption
resumes safely instead of duplicating data. Auth, sessions and
contenttypes are intentionally excluded; create the live superuser
separately with createsuperuser against Neon.
"""

import os

from django.apps import apps
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from nepse_lab.settings import database_config_from_url

# Parent models first so foreign keys always resolve on the target.
MODEL_ORDER = [
    "Company",
    "Broker",
    "DailyPrice",
    "BrokerDailySummary",
    "Prediction",
    "PortfolioHolding",
    "HoldingPurchase",
    "MarketEvent",
    "FloorsheetContract",
    "ShareStructureSnapshot",
    "PrecomputedSnapshot",
]


class Command(BaseCommand):
    help = "Copy local market data to Neon Postgres (chunked, resumable)"

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=5000)
        parser.add_argument(
            "--migrate", action="store_true",
            help="Run migrations on the target before copying",
        )
        parser.add_argument(
            "--update", action="store_true",
            help="Update rows that already exist on the target "
                 "(default: ignore conflicts, safe to re-run)",
        )
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Only show source row counts; copy nothing",
        )
        parser.add_argument(
            "--verify", action="store_true",
            help="Compare source/target counts and broker date range; "
                 "copy nothing. Use before deleting any local copy.",
        )
        parser.add_argument(
            "--models", default="",
            help="Comma-separated subset, e.g. Company,Broker,DailyPrice",
        )

    def handle(self, *args, **options):
        batch_size = max(100, options["batch_size"])
        wanted = [m.strip() for m in options["models"].split(",") if m.strip()]
        names = [n for n in MODEL_ORDER if not wanted or n in wanted]
        unknown = set(wanted) - set(MODEL_ORDER)
        if unknown:
            raise CommandError(f"Unknown model(s): {', '.join(sorted(unknown))}")
        models = [apps.get_model("market", name) for name in names]

        if options["dry_run"]:
            for model in models:
                count = model.objects.using("default").count()
                self.stdout.write(f"{model.__name__}: {count:,} rows (dry run)")
            return "Dry run complete; nothing copied."

        url = (
            os.environ.get("TARGET_DATABASE_URL")
            or os.environ.get("DATABASE_URL")
            or os.environ.get("POSTGRES_URL")
        )
        if not url:
            raise CommandError(
                "Set TARGET_DATABASE_URL to the Neon connection string "
                "first (do not paste it in chat or commit it)."
            )
        target_config = database_config_from_url(url)
        source = connections["default"]
        if source.vendor == "postgresql" and not os.environ.get(
            "TARGET_DATABASE_URL"
        ):
            raise CommandError(
                "Default database is already Postgres. Set "
                "TARGET_DATABASE_URL explicitly if copying between "
                "two Postgres databases."
            )
        connections.databases["target"] = target_config
        target = connections["target"]

        if options["verify"]:
            return self._verify(models)

        if options["migrate"]:
            self.stdout.write("Running migrations on Neon target...")
            call_command("migrate", database="target", interactive=False)

        total = 0
        for model in models:
            source_qs = model.objects.using("default").order_by("pk")
            source_count = source_qs.count()
            copied = 0
            batch = []
            fields = [
                f.name for f in model._meta.fields if f.name != "id"
            ]
            for row in source_qs.iterator(chunk_size=batch_size):
                batch.append(row)
                if len(batch) >= batch_size:
                    copied += self._flush(model, batch, options["update"], fields)
                    batch = []
                    self.stdout.write(
                        f"{model.__name__}: {copied:,}/{source_count:,}"
                    )
            if batch:
                copied += self._flush(model, batch, options["update"], fields)
            target_count = model.objects.using("target").count()
            total += copied
            self.stdout.write(
                f"{model.__name__}: source {source_count:,}, "
                f"target {target_count:,}"
            )
            if target_count < source_count:
                self.stdout.write(self.style.WARNING(
                    f"WARNING: {model.__name__} target has fewer rows "
                    "than source; re-run the command to resume."
                ))

        self._reset_sequences(models, target)
        return (
            f"Transfer complete: {total:,} rows sent to Neon. "
            "Next: run precompute_phase1 against Neon, then redeploy."
        )

    def _verify(self, models):
        from django.db.models import Count, Max, Min

        mismatches = []
        for model in models:
            source_count = model.objects.using("default").count()
            target_count = model.objects.using("target").count()
            status = "OK" if source_count == target_count else "MISMATCH"
            if status != "OK":
                mismatches.append(model.__name__)
            self.stdout.write(
                f"{model.__name__}: local {source_count:,}, "
                f"Neon {target_count:,} [{status}]"
            )
        broker = apps.get_model("market", "BrokerDailySummary")
        for label, alias in (("local", "default"), ("Neon", "target")):
            agg = broker.objects.using(alias).aggregate(
                first=Min("date"), last=Max("date"),
                days=Count("date", distinct=True),
            )
            self.stdout.write(
                f"Broker history {label}: {agg['first']} to {agg['last']} "
                f"({agg['days']} trading days)"
            )
        if mismatches:
            return (
                "VERIFY FAILED for: " + ", ".join(mismatches)
                + ". Run transfer_to_neon again (resumable), then "
                "re-verify. Do NOT delete the local database yet."
            )
        return (
            "VERIFY OK: Neon matches local counts. Keep a Neon backup "
            "branch before deleting any local copy."
        )

    @staticmethod
    def _flush(model, batch, update, fields):
        if update:
            model.objects.using("target").bulk_create(
                batch, batch_size=len(batch),
                update_conflicts=True, unique_fields=["id"],
                update_fields=fields,
            )
        else:
            model.objects.using("target").bulk_create(
                batch, batch_size=len(batch), ignore_conflicts=True,
            )
        return len(batch)

    @staticmethod
    def _reset_sequences(models, target):
        # Explicit primary keys were copied; advance Postgres sequences
        # so future inserts do not collide with copied ids.
        if target.vendor != "postgresql":
            return
        statements = target.ops.sequence_reset_sql(
            __import__("django.core.management.color", fromlist=["no_style"]).no_style(),
            models,
        )
        with target.cursor() as cursor:
            for statement in statements:
                cursor.execute(statement)
