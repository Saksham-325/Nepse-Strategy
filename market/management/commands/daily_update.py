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
    # Official NEPSE/sector index OHLC (published index points).
    ("import_index_history", "Importing official NEPSE/sector indices",
     {"pages": 2, "size": 50}),
    # save_contracts: contract rows power the order-flow footprint;
    # without them only broker summaries are stored and past-day
    # footprint stays empty.
    ("import_floorsheet", "Importing broker floorsheet + contracts",
     {"save_contracts": True}),
    ("update_predictions", "Updating old predictions"),
    ("save_predictions", "Saving today's Top 3 predictions"),
    ("precompute_phase1", "Precomputing Phase 1 screeners (fast pages)"),
    ("precompute_footprint", "Precomputing Daily Footprint (fast page)"),
    ("precompute_broker_zone", "Precomputing Broker Accumulation/Distribution"),
    ("precompute_broker_sections", "Precomputing Broker Heatmap/Favourite/Top/BO proxy"),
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

        for index, step in enumerate(STEPS, start=1):
            command, label = step[0], step[1]
            kwargs = step[2] if len(step) > 2 else {}
            print(f"\n{index}. {label}...", flush=True)
            try:
                result = call_command(command, **kwargs)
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

        # Rolling delete: keep last 75 trading days of contract rows
        # (60 signal days + 15 footprint history; ~105 calendar days)
        # so footprint storage never grows without bound. Broker
        # summaries and candles are never deleted.
        try:
            from .backfill_footprint import prune_old_contracts
            deleted, cutoff = prune_old_contracts(keep_trading_days=75)
            if cutoff is not None:
                print(f"\nContract rolling delete: removed {deleted:,} "
                      f"rows older than {cutoff} (keeping last 75 trading days).")
        except Exception as exc:
            warnings.append("prune_old_contracts")
            print(f"WARNING: contract rolling delete failed: {exc}")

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
