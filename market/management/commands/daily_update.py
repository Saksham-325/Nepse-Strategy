"""Full after-close daily update.

Each step is isolated: if one step fails (for example the NEPSE
floorsheet API returning 404 mid-pagination), the remaining steps
still run and the final summary lists what needs a re-run, instead
of the whole update crashing with a traceback.
"""

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connection

from .import_floorsheet import CommandResult

STEPS = [
    ("update_daily", "Updating daily prices"),
    ("import_floorsheet", "Importing broker floorsheet"),
    ("update_predictions", "Updating old predictions"),
    ("save_predictions", "Saving today's Top 3 predictions"),
    ("precompute_phase1", "Precomputing Phase 1 screeners (fast pages)"),
]


class Command(BaseCommand):
    help = "Run full after-close daily update"

    def handle(self, *args, **options):
        # Server (Neon) is the master database. Make the destination
        # unmistakable so a forgotten DATABASE_URL never silently
        # writes the day's data to a local SQLite file instead.
        if connection.vendor == "postgresql":
            print("Database: Neon Postgres (server) - daily data "
                  "will be written to the server.")
        else:
            print("WARNING: Database is LOCAL SQLite. Set DATABASE_URL "
                  "to the Neon connection string in this terminal "
                  "first if today's data must go to the server.")
        failures = []
        warnings = []

        for index, (command, label) in enumerate(STEPS, start=1):
            print(f"\n{index}. {label}...")
            try:
                result = call_command(command)
            except Exception as exc:  # one step must not kill the rest
                failures.append((command, exc))
                print(
                    f"WARNING: step '{command}' failed: {exc}. "
                    "Continuing with the remaining steps; "
                    f"re-run `python manage.py {command}` later."
                )
                continue
            data = getattr(result, "data", None)
            if not isinstance(data, dict):
                data = result if isinstance(result, dict) else {}
            if data.get("complete") is False:
                warnings.append(command)
                print(
                    f"WARNING: step '{command}' finished PARTIAL"
                    + (
                        f" ({data['stop_reason']})"
                        if data.get("stop_reason") else ""
                    )
                    + f". Re-run `python manage.py {command}` later to "
                    "complete it; re-running is safe."
                )

        summary = {"failures": [c for c, _ in failures], "partial": warnings}
        if failures or warnings:
            print("\nDaily update finished WITH WARNINGS.")
            for command, exc in failures:
                print(f"- FAILED: {command}: {exc}")
            for command in warnings:
                print(f"- PARTIAL: {command} (re-run to complete)")
        else:
            print("\nDaily update finished successfully")

        return CommandResult(
            "Daily update finished"
            + (" WITH WARNINGS" if failures or warnings else " successfully"),
            summary,
        )
