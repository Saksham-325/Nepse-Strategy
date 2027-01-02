from django.core.management.base import BaseCommand

from market.youtube_strategies import refresh_strategy_signals


class Command(BaseCommand):
    help = ("Precompute Strategy Signals (6 high-return YouTube "
            "strategies, max hold 20 sessions). Run after daily_update.")

    def handle(self, *args, **options):
        payload = refresh_strategy_signals(progress=self.stdout.write)
        for s in payload["strategies"]:
            bt = s["backtest"]
            self.stdout.write(
                f"== {s['name']} (paper only; backtest n={bt['trades']} "
                f"win={bt['win_pct']}% avg=+{bt['avg_pct']}%) ==")
            for c in s["candidates"]:
                self.stdout.write(
                    f"BUY (paper) {c['symbol']} [{c['sector']}] "
                    f"limit={c['entry_limit']} stop={c['stop']} "
                    f"target={c['target']} risk={c['risk_pct']}% "
                    f"why: {c.get('why', '')}")
            if not s["candidates"]:
                self.stdout.write("No BUY candidate today (valid result).")
            for p in s["open_positions"]:
                self.stdout.write(
                    f"OPEN (paper) {p['symbol']} status={p['status']} "
                    f"held={p['sessions_held']}/20 sessions "
                    f"stop={p['stop']} target={p['target']}")
            for x in s["sell_signals"]:
                self.stdout.write(
                    f"SELL (paper) {x['symbol']} "
                    f"reason={x['exit_reason']} exit={x['sell_price']} "
                    f"return={x['return_pct']}%")
            sm = s["summary"]
            self.stdout.write(
                f"Summary: closed={sm['closed']} win={sm['win_pct']}% "
                f"avg={sm['avg_pct']}% PF={sm['pf']} "
                f"open={sm['open']} pending={sm['pending']} "
                f"no_fill={sm['no_fill']}")
        self.stdout.write(payload["honesty_note"])
