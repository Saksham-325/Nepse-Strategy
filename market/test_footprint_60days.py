from django.test import SimpleTestCase
from .pro_charts import _last_60_dates
class Footprint60DaysTests(SimpleTestCase):
    def test_last_60_unique_sorted(self):
        dates=[f"2026-{(i//28)+1:02d}-{(i%28)+1:02d}" for i in range(90)]
        out=_last_60_dates(dates+dates[:5])
        self.assertEqual(len(out),60)
        self.assertEqual(out,sorted(set(dates))[-60:])
    def test_fewer_than_60_honest(self):
        self.assertEqual(_last_60_dates(["2026-12-28","2026-12-28"]),["2026-12-28"])
