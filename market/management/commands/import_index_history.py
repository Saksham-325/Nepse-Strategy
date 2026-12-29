"""Import official NEPSE + sector index OHLC history.

Run once after applying the patch (DATABASE_URL set = Neon):
    python manage.py migrate
    python manage.py import_index_history
daily_update runs it again with fewer pages to stay current.

Safe to rerun after a timeout: indices already imported up to the
latest trading day are skipped, failed indices are retried with
backoff and never stop the rest. Use --force to reimport all.
"""
from django.core.management.base import BaseCommand

from market.index_data import import_index_history

from .import_floorsheet import CommandResult


class Command(BaseCommand):
    help = "Import official NEPSE/sector index OHLC from NEPSE (nepsepy)"

    def add_arguments(self, parser):
        parser.add_argument("--pages", type=int, default=10)
        parser.add_argument("--size", type=int, default=100)
        parser.add_argument("--slug", default="",
                            help="Only this index slug, e.g. nepse")
        parser.add_argument("--attempts", type=int, default=4,
                            help="Retries per network call (default 4)")
        parser.add_argument("--timeout", type=int, default=60,
                            help="HTTP timeout seconds (default 60)")
        parser.add_argument("--force", action="store_true",
                            help="Reimport even already-current indices")

    def handle(self, *args, **options):
        slugs = [options["slug"]] if options["slug"] else None
        summary = import_index_history(
            pages=max(1, options["pages"]), size=max(1, options["size"]),
            slugs=slugs, attempts=max(1, options["attempts"]),
            timeout=max(5, options["timeout"]), force=options["force"],
            progress=lambda msg: print(msg, flush=True))
        failed = [s for s, r in summary.items() if r.get("error")]
        skipped = [s for s, r in summary.items() if r.get("skipped")]
        total = sum(r["saved"] for r in summary.values())
        message = (
            f"Official index import done: {total} candles saved, "
            f"{len(summary) - len(failed)}/{len(summary)} indices OK"
            + (f", {len(skipped)} already current (skipped)"
               if skipped else ""))
        if failed:
            message += (
                f"\nWARNING: failed: {', '.join(failed)}"
                "\nRerun the same command to retry only the failed "
                "indices; imported ones will be skipped.")
        # Django writes handle()'s return value to stdout, so it must
        # be a string, never the summary dict (that crashed with
        # AttributeError after a successful import). CommandResult is
        # a str carrying the structured summary as .data, which
        # daily_update reads to flag a partial import.
        return CommandResult(message, {
            "complete": not failed,
            "stop_reason": (f"failed indices: {', '.join(failed)}"
                            if failed else ""),
            "summary": summary,
        })
