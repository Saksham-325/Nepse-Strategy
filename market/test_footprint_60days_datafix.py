from django.test import SimpleTestCase
from market.management.commands.backfill_footprint import KEEP_TRADING_DAYS, missing_dates
class DataFixTests(SimpleTestCase):
    def test_keep_75_trading_days(self): self.assertGreaterEqual(KEEP_TRADING_DAYS,75)
    def test_missing(self): self.assertEqual(missing_dates([1,2,3],{2}),[1,3])
