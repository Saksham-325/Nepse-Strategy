from django.core.management.base import BaseCommand

from market.banking_rs import refresh_banking_rs


class Command(BaseCommand):
    help = ("Precompute Banking Sector RS (Commercial Banks only) "
            "paper BUY/SELL signals. Run after daily_update.")

    def handle(self, *args, **options):
        payload = refresh_banking_rs(progress=self.stdout.write)
        for c in payload["candidates"]:
            self.stdout.write(
                f"BUY (paper) {c['symbol']} limit={c['entry_limit']} "
                f"stop={c['stop']} target={c['target']} "
                f"qty={c['qty_risk_based']}")
        for s in payload["sell_signals"]:
            self.stdout.write(
                f"SELL (paper) {s['symbol']} hold={s['variant_hold']} "
                f"reason={s['exit_reason']} exit={s['exit_price']} "
                f"return={s['return_pct']}%")
        if not payload["candidates"]:
            self.stdout.write("No BUY candidate today (valid result).")
        self.stdout.write(payload["banking_warning"]["note"])
