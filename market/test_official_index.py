from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase

from .charts import aggregate_footprint, classify_trades
from .final_complete import official_index_candles
from .index_data import import_index_history, match_indices, parse_history_record
from .models import IndexDailyPrice


class OfficialIndexTests(TestCase):
    def test_match_indices_excludes_sensitive_float(self):
        directory = [
            {"id": 58, "indexCode": "NEPSE", "indexName": "NEPSE Index"},
            {"id": 59, "indexCode": "SEN", "indexName": "Sensitive Index"},
            {"id": 60, "indexCode": "FLT", "indexName": "Float Index"},
            {"id": 61, "indexCode": "BNK", "indexName": "Banking SubIndex"},
            {"id": 62, "indexCode": "LIF", "indexName": "Life Insurance"},
            {"id": 63, "indexCode": "NLF", "indexName": "Non Life Insurance"},
            {"id": 64, "indexCode": "DEV", "indexName": "Development Bank Index"},
        ]
        matched = match_indices(directory)
        self.assertEqual(matched["nepse"][0], 58)
        self.assertEqual(matched["banking"][0], 61)
        self.assertEqual(matched["life-insurance"][0], 62)
        self.assertEqual(matched["non-life-insurance"][0], 63)
        self.assertEqual(matched["development-bank"][0], 64)
        self.assertNotIn(59, [v[0] for v in matched.values()])

    def test_parse_official_record_2576(self):
        row = parse_history_record("nepse", 58, {
            "businessDate": "2026-12-28", "openIndex": 2572.28,
            "highIndex": 2576.67, "lowIndex": 2546.46,
            "closingIndex": 2576.29, "turnoverVolume": 1000,
            "turnoverValue": 123456.0, "totalTransaction": 42,
            "absChange": 2.71, "perChange": 0.11})
        self.assertEqual(row["close"], 2576.29)
        self.assertEqual(row["date"], date(2026, 12, 28))

    def test_parse_rejects_invalid_ohlc(self):
        self.assertIsNone(parse_history_record("nepse", 58, {
            "businessDate": "2026-12-28", "openIndex": 100,
            "highIndex": 90, "lowIndex": 80, "closingIndex": 95}))

    def test_import_and_official_candles(self):
        class FakeClient:
            def indices_list(self):
                return [{"id": 58, "indexCode": "NEPSE",
                         "indexName": "NEPSE Index"}]

            def index_history(self, index_id, page=1, size=100):
                if page > 1:
                    return []
                return [{"businessDate": "2026-12-28", "openIndex": 2572.28,
                         "highIndex": 2576.67, "lowIndex": 2546.46,
                         "closingIndex": 2576.29, "turnoverVolume": 10}]

        summary = import_index_history(client=FakeClient(), slugs=["nepse"])
        self.assertEqual(summary["nepse"]["latest_close"], 2576.29)
        candles = official_index_candles("nepse")
        self.assertEqual(candles[-1]["close"], 2576.29)
        # Idempotent re-import: still one row.
        import_index_history(client=FakeClient(), slugs=["nepse"])
        self.assertEqual(IndexDailyPrice.objects.count(), 1)


class FootprintAuditTests(TestCase):
    TRADES = [(100, 10), (101, 20), (101, 5), (99, 30), (99, 7), (102, 3)]

    def test_totals_delta_poc_reconcile(self):
        levels = aggregate_footprint(self.TRADES, day_open=100)
        buy = sum(l["buying_qty"] for l in levels)
        sell = sum(l["selling_qty"] for l in levels)
        self.assertEqual(buy + sell, sum(q for _r, q in self.TRADES))
        self.assertEqual(buy - sell, 10 + 20 + 5 + 3 - 30 - 7)
        poc = max(levels, key=lambda l: l["total_qty"])
        self.assertEqual((poc["rate"], poc["total_qty"]), (99.0, 37))

    def test_bulk_removal_preserves_classified_side(self):
        # Removing a bulk trade must not re-run the tick rule on the
        # filtered sequence (that flips sides). Classify once, subset.
        classified = classify_trades(self.TRADES, day_open=100)
        subset = [t for t in classified if t[1] < 30]
        levels = aggregate_footprint(subset)
        buy = sum(l["buying_qty"] for l in levels)
        sell = sum(l["selling_qty"] for l in levels)
        self.assertEqual((buy, sell), (38, 7))

    def test_first_trade_vs_open(self):
        self.assertEqual(classify_trades([(99, 5)], day_open=100)[0][2],
                         "selling")
        self.assertEqual(classify_trades([(100, 5)], day_open=100)[0][2],
                         "buying")


class IndexImportRetryTests(TestCase):
    DIRECTORY = [
        {"id": 58, "indexCode": "NEPSE", "indexName": "NEPSE Index"},
        {"id": 61, "indexCode": "BNK", "indexName": "Banking SubIndex"},
    ]
    ROW = {"businessDate": "2026-12-28", "openIndex": 2572.28,
           "highIndex": 2576.67, "lowIndex": 2546.46,
           "closingIndex": 2576.29, "turnoverVolume": 10}

    def test_timeout_retries_then_succeeds(self):
        class FlakyClient:
            def __init__(self):
                self.calls = 0

            def indices_list(self):
                return IndexImportRetryTests.DIRECTORY

            def index_history(self, index_id, page=1, size=100):
                self.calls += 1
                if self.calls <= 2:
                    raise TimeoutError("read timed out")
                return [IndexImportRetryTests.ROW] if page == 1 else []

        summary = import_index_history(client=FlakyClient(),
                                       slugs=["nepse"],
                                       sleep=lambda _s: None)
        self.assertNotIn("error", summary["nepse"])
        self.assertEqual(summary["nepse"]["latest_close"], 2576.29)

    def test_one_index_failure_does_not_stop_rest(self):
        class HalfBrokenClient:
            def indices_list(self):
                return IndexImportRetryTests.DIRECTORY

            def index_history(self, index_id, page=1, size=100):
                if index_id == 61:
                    raise TimeoutError("read timed out")
                return [IndexImportRetryTests.ROW] if page == 1 else []

        summary = import_index_history(
            client=HalfBrokenClient(), slugs=["nepse", "banking"],
            attempts=2, sleep=lambda _s: None)
        self.assertEqual(summary["nepse"]["saved"], 1)
        self.assertIn("error", summary["banking"])

    def test_already_current_index_skipped_without_network(self):
        from .index_data import _expected_latest_day
        latest = _expected_latest_day()
        IndexDailyPrice.objects.bulk_create([
            IndexDailyPrice(slug="nepse", date=latest - timedelta(days=i),
                            open=1, high=1, low=1, close=2576.29)
            for i in range(120)])

        class ExplodingClient:
            def indices_list(self):
                raise AssertionError("network must not be called")

        summary = import_index_history(client=ExplodingClient(),
                                       slugs=["nepse"],
                                       sleep=lambda _s: None)
        self.assertTrue(summary["nepse"]["skipped"])
        self.assertEqual(summary["nepse"]["latest_close"], 2576.29)
