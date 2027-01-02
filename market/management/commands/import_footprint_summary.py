"""Import footprint summary into Neon/live (batch upsert, fast).

Set DATABASE_URL first. Creates market_footprintsummary if needed.
Idempotent: re-running updates the same symbol+date rows.
"""
import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from market.footprint_sync import (TABLE, ensure_table, read_export,
                                   upsert_summaries)


class Command(BaseCommand):
    help = "Import footprint_summary.json.gz into current database (Neon)"

    def add_arguments(self, parser):
        parser.add_argument("--in", dest="inp",
                            default="footprint_summary.json.gz")

    def handle(self, *args, **options):
        live = bool(os.environ.get("DATABASE_URL"))
        self.stdout.write(
            "DATABASE_URL set: importing to Neon (LIVE)." if live else
            "DATABASE_URL not set: importing to LOCAL SQLite.")
        path = Path(options["inp"])
        if not path.is_absolute():
            path = Path(settings.BASE_DIR) / path
        if not path.exists():
            raise CommandError(f"File not found: {path}. Run "
                               "export_footprint_summary locally first.")
        records = read_export(path)
        with transaction.atomic():
            with connection.cursor() as cur:
                ensure_table(cur, connection.vendor)
                written = upsert_summaries(cur, connection.vendor, records)
                # Prune to last 75 distinct dates kept in summary.
                cur.execute(f"SELECT DISTINCT date FROM {TABLE} "
                            "ORDER BY date DESC")
                keep = [str(r[0]) for r in cur.fetchall()[:75]]
                if keep:
                    ph = "%s" if connection.vendor == "postgresql" else "?"
                    cur.execute(
                        f"DELETE FROM {TABLE} WHERE date < {ph}",
                        [min(keep)])
        dates = sorted({r["date"] for r in records})
        self.stdout.write(self.style.SUCCESS(
            f"Imported {written:,} symbol-days, {len(dates)} days "
            f"({dates[0]} .. {dates[-1]}). Live footprint now shows "
            "synced history. Hard-refresh the chart."))
