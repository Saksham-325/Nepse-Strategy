from django.core.management.base import BaseCommand

from market.footprint_daily import diagnostics_report


class Command(BaseCommand):
    help = ("Segment Daily Footprint Buy/Strong Buy signals (decision, "
            "score, delta, volume, liquidity, SuperTrend, Fibonacci, "
            "sector, month, train Aug-Oct vs test Nov-Dec) to find "
            "where losses come from. Read-only; live rules unchanged.")

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=75)
        parser.add_argument("--force", action="store_true",
                            help="ignore cached diagnostics snapshot")

    def handle(self, *args, **options):
        def progress(day, done, total, elapsed):
            if day == "cached":
                self.stdout.write(
                    "Using cached diagnostics snapshot (no new "
                    "contracts since last run). --force to recompute.")
                return
            eta = elapsed / done * (total - done) if done else 0
            self.stdout.write(
                f"[{done}/{total}] {day} analysed "
                f"({elapsed:.0f}s elapsed, ETA ~{eta:.0f}s)")
            self.stdout.flush()
        report = diagnostics_report(max_days=options["days"],
                                    progress=progress,
                                    force=options["force"])
        o, p = report["overall_baseline"], report["overall_poc_limit"]
        self.stdout.write(
            f"Contract days: {report['contract_days']}  "
            f"Signals: {report['signals']}")
        self.stdout.write(
            f"OVERALL baseline: samples={o['samples']} "
            f"win={o['win_pct']}% avg={o['avg_pct']}% "
            f"PF={o['profit_factor']} target={o['target']} "
            f"stop={o['stop']} timeout={o['timeout']}")
        self.stdout.write(
            f"OVERALL poc_limit: samples={p['samples']} "
            f"win={p['win_pct']}% avg={p['avg_pct']}% "
            f"PF={p['profit_factor']}")
        for name, labels in report["segments"].items():
            self.stdout.write(f"\n== {name} ==")
            for label, s in labels.items():
                b, poc = s["baseline"], s["poc_limit"]
                tr, te = s["train"], s["test"]
                self.stdout.write(
                    f"{label:22s} n={b['samples']:4d} "
                    f"win={b['win_pct']}% avg={b['avg_pct']}% "
                    f"PF={b['profit_factor']} "
                    f"T/S/TO={b['target']}/{b['stop']}/{b['timeout']} | "
                    f"poc n={poc['samples']} avg={poc['avg_pct']}% | "
                    f"train n={tr['samples']} avg={tr['avg_pct']}% | "
                    f"test n={te['samples']} avg={te['avg_pct']}%")
        self.stdout.write("\n== POSITIVE LEADS (avg>0, n>=50, "
                          "positive train AND test) ==")
        if report["leads"]:
            for lead in report["leads"]:
                b = lead["baseline"]
                self.stdout.write(
                    f"LEAD {lead['segment']}={lead['label']}: "
                    f"n={b['samples']} win={b['win_pct']}% "
                    f"avg={b['avg_pct']}% PF={b['profit_factor']} "
                    f"train avg={lead['train']['avg_pct']}% "
                    f"test avg={lead['test']['avg_pct']}%")
        else:
            self.stdout.write(
                "NONE. No subset is positive after costs with enough "
                "samples in both train and test. Do not tune live "
                "rules on this data.")
        self.stdout.write("\n" + report["warning"])
        self.stdout.write(
            "Saved snapshot: daily-footprint-diagnostics-v1. "
            "Paper only; live rules fixed.")
