from datetime import date, timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from market.management.commands import daily_update as daily_update_module
from market.management.commands.backfill_footprint import (
    missing_dates,
    prune_old_contracts,
    target_trading_days,
)
from market.models import Broker, Company, DailyPrice, FloorsheetContract


class FootprintBackfillTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(symbol="HDL", name="HDL")
        self.b1 = Broker.objects.create(code="1")
        self.b2 = Broker.objects.create(code="2")
        self.latest = date(2026, 12, 23)
        for i in range(15):
            DailyPrice.objects.create(
                company=self.company,
                date=self.latest - timedelta(days=i),
                open=100, high=110, low=90, close=105, volume=1000,
            )

    def _contract(self, day):
        return FloorsheetContract.objects.create(
            company=self.company, date=day, contract_id=str(day),
            buyer_broker=self.b1, seller_broker=self.b2,
            quantity=10, rate=100, amount=1000,
        )

    def test_target_days_and_missing_skip_existing(self):
        target = target_trading_days(10)
        self.assertEqual(len(target), 10)
        self.assertEqual(target[-1], self.latest)
        stored = {target[-1], target[-2]}
        missing = missing_dates(target, stored)
        self.assertEqual(len(missing), 8)
        self.assertNotIn(self.latest, missing)

    def test_backfill_skips_when_all_stored(self):
        for day in target_trading_days(10):
            self._contract(day)
        out = StringIO()
        call_command("backfill_footprint", days=10, stdout=out)
        self.assertIn("already have contract data", out.getvalue())

    def test_rolling_delete_keeps_60_days(self):
        self._contract(self.latest)
        self._contract(self.latest - timedelta(days=59))
        self._contract(self.latest - timedelta(days=61))
        self._contract(self.latest - timedelta(days=200))
        deleted, cutoff = prune_old_contracts(keep_days=60)
        self.assertEqual(deleted, 2)
        remaining = set(
            FloorsheetContract.objects.values_list("date", flat=True)
        )
        self.assertIn(self.latest, remaining)
        self.assertIn(self.latest - timedelta(days=59), remaining)

    def test_daily_update_saves_contracts(self):
        calls = []

        def fake(command, **kwargs):
            calls.append((command, kwargs))
            return None

        with patch.object(
            daily_update_module, "call_command", side_effect=fake
        ):
            call_command("daily_update", stdout=StringIO())
        floorsheet = [kw for cmd, kw in calls if cmd == "import_floorsheet"]
        self.assertEqual(floorsheet, [{"save_contracts": True}])


class FootprintDec22FixTests(FootprintBackfillTests):
    def test_detect_finds_day_with_candle_but_no_contracts(self):
        # All recent days have contracts except 2026-12-22, whose
        # candle was backfilled after the footprint backfill ran.
        for day in target_trading_days(15):
            if day != date(2026, 12, 22):
                self._contract(day)
        from market.management.commands.backfill_footprint import (
            detect_missing_contract_days,
        )
        self.assertEqual(detect_missing_contract_days(), [date(2026, 12, 22)])

    def test_date_option_skips_when_already_stored(self):
        self._contract(date(2026, 12, 22))
        out = StringIO()
        call_command("backfill_footprint", date="2026-12-22", stdout=out)
        self.assertIn("already have contract data", out.getvalue())

    def test_date_option_rejects_bad_date(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("backfill_footprint", date="22-12-2026",
                         stdout=StringIO())


class Footprint60DayTests(FootprintBackfillTests):
    def test_prune_keeps_75_trading_days_not_60_calendar(self):
        # 80 contract dates spread over >100 calendar days: a
        # 60-calendar-day prune would delete most of a 60-trading-day
        # backfill; trading-day prune keeps the newest 75 dates.
        for i in range(80):
            self._contract(self.latest - timedelta(days=i * 2))
        deleted, cutoff = prune_old_contracts(keep_trading_days=75)
        self.assertEqual(deleted, 5)
        remaining = set(
            FloorsheetContract.objects.values_list("date", flat=True))
        self.assertEqual(len(remaining), 75)
        self.assertIn(self.latest - timedelta(days=148), remaining)

    def test_dry_run_saves_nothing(self):
        out = StringIO()
        call_command("backfill_footprint", days=60, dry_run=True,
                     stdout=out)
        self.assertIn("Dry run", out.getvalue())
        self.assertEqual(FloorsheetContract.objects.count(), 0)
