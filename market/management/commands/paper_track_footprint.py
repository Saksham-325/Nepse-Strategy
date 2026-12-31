"""Paper-only Daily Footprint variant tracking (live rules fixed)."""
from django.core.management.base import BaseCommand
from market.footprint_daily import paper_tracking_report

class Command(BaseCommand):
    help = "Paper-track footprint variants incl combo_lead/combo_full + index regime."
    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)
    def handle(self, *args, **options):
        r = paper_tracking_report(max_days=options["days"])
        self.stdout.write(f"Contract days: {r['contract_days']}  Buy signals: {r['signals']}  Unique stocks: {r['unique_symbols']}")
        for name, v in r["variants"].items():
            line = (f"{name}: samples={v['samples']} win={v['win_rate']}% "
                    f"avg={v['avg_pct']}% target={v['target_hits']} "
                    f"stop={v['stop_hits']} timeout={v['timeouts']} "
                    f"no_fill={v['no_fill']}")
            line += (f" | total={v['total_signals']} "
                     f"eligible={v['eligible']} filled={v['filled']} "
                     f"no_fill={v['no_fill']} "
                     f"invalid_fill={v['invalid_fill']} "
                     f"pending={v['pending']} "
                     f"ineligible={v['ineligible']}")
            if name == "cooldown":
                line += (f" | kept={v['signals_kept']} "
                         f"skipped={v['signals_skipped']} "
                         f"calendar={v['calendar']} "
                         f"cooldown_sessions={v['cooldown_sessions']}")
            self.stdout.write(line)
        rec = r.get("records", {})
        self.stdout.write(
            f"paper records: total={rec.get('total')} new={rec.get('new')} "
            f"updated={rec.get('updated')} saved={rec.get('saved')} "
            f"key={rec.get('key')}")
        if r["index_note"]:
            self.stdout.write(self.style.WARNING(f"Official index regime unavailable: {r['index_note']}"))
        for name, v in r["regime"].items():
            b = v["baseline"]
            line = (f"regime {name}: signals={v['signals']} "
                    f"baseline samples={b['samples']} "
                    f"win={b['win_rate']}% avg={b['avg_pct']}%")
            if v.get("caution"):
                line += f" | CAUTION: {v['caution']}"
            self.stdout.write(line)
        for row in r.get("combo_current_candidates", []):
            self.stdout.write(f"COMBO candidate {row['symbol']} {row['signal_date']} {row['decision']} close={row['close']} POC={row['multi_poc']} qty={row['total_qty']} trades={row['trades']} combo_lead={row['combo_lead']} combo_full={row['combo_full']} score={row['score']}")
        if not r.get("combo_current_candidates"):
            self.stdout.write("COMBO candidate: none passing qty>=50k + trades>=200 today")
        for row in r["current_strong_buy_paper"]:
            self.stdout.write(f"PAPER Strong Buy {row['symbol']} {row['signal_date']} close={row['close']} entry={row['entry']} stop={row['stop']} target={row['target']} POC={row['multi_poc']} score={row['score']} qty={row.get('total_qty')} trades={row.get('trades')} combo_lead={row.get('combo_lead')} combo_full={row.get('combo_full')} fail={row.get('combo_fail')}")
        self.stdout.write(self.style.WARNING(r["note"]))
