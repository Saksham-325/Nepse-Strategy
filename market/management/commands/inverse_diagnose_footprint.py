from django.core.management.base import BaseCommand

from market.footprint_daily import inverse_diagnostics_report


class Command(BaseCommand):
    help = ("Inverse/horizon/combo Daily Footprint diagnostics: "
            "Avoid/Strong Avoid forward returns, high-score/fresh-"
            "flip exhaustion, 1/3/5/10-session horizons, stacked "
            "POC-limit combo filters, score inversion. Read-only; "
            "live rules unchanged.")

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=75)

    def handle(self, *args, **options):
        def progress(day, done, total, elapsed):
            eta = elapsed / done * (total - done) if done else 0
            self.stdout.write(
                f"[{done}/{total}] {day} analysed "
                f"({elapsed:.0f}s elapsed, ETA ~{eta:.0f}s)")
            self.stdout.flush()
        r = inverse_diagnostics_report(max_days=options["days"],
                                       progress=progress)
        self.stdout.write(
            f"Contract days: {r['contract_days']}  "
            f"All-decision records: {r['records']}")
        self.stdout.write("\n== INVERSE / HORIZON subsets "
                          "(net of 0.6% cost) ==")
        for name, s in r["subsets"].items():
            h = s["horizons"]
            self.stdout.write(
                f"{name:26s} sig={s['signals']:5d} | "
                + " | ".join(
                    f"{k}d n={h[k]['samples']} win={h[k]['win_pct']}% "
                    f"avg={h[k]['avg_pct']}%" for k in ("1", "3", "5", "10"))
                + f" | 5d train avg={s['train']['5']['avg_pct']}% "
                  f"test avg={s['test']['5']['avg_pct']}%")
        self.stdout.write("\n== SCORE INVERSION (correlation "
                          "score vs forward return) ==")
        for h, s in r["score_inversion"].items():
            self.stdout.write(
                f"{h}d: n={s['samples']} correlation={s['correlation']}")
        self.stdout.write("\n== COMBO FILTERS (POC-limit entry, "
                          "stacked) ==")
        for name, s in r["combos"].items():
            p, tr, te = s["poc_limit"], s["train"], s["test"]
            self.stdout.write(
                f"{name:32s} sig={s['signals']:5d} poc n={p['samples']} "
                f"win={p['win_pct']}% avg={p['avg_pct']}% "
                f"PF={p['profit_factor']} | train n={tr['samples']} "
                f"avg={tr['avg_pct']}% | test n={te['samples']} "
                f"avg={te['avg_pct']}%")
        self.stdout.write("\n== LEADS (avg>0, n>=50, positive "
                          "train AND test) ==")
        if r["inverse_leads"] or r["combo_leads"]:
            for lead in r["inverse_leads"]:
                self.stdout.write(
                    f"INVERSE LEAD {lead['subset']} {lead['horizon']}d: "
                    f"n={lead['stats']['samples']} "
                    f"avg={lead['stats']['avg_pct']}% "
                    f"train={lead['train']['avg_pct']}% "
                    f"test={lead['test']['avg_pct']}%")
            for lead in r["combo_leads"]:
                self.stdout.write(
                    f"COMBO LEAD {lead['combo']}: "
                    f"n={lead['poc_limit']['samples']} "
                    f"avg={lead['poc_limit']['avg_pct']}% "
                    f"train={lead['train']['avg_pct']}% "
                    f"test={lead['test']['avg_pct']}%")
        else:
            self.stdout.write(
                "NONE. No inverse/combo subset is positive after "
                "costs in both train and test. Do not tune live "
                "rules on this data.")
        self.stdout.write("\n" + r["warning"])
        self.stdout.write(
            "Saved snapshot: daily-footprint-inverse-diagnostics-v1. "
            "Paper only; live rules fixed.")
