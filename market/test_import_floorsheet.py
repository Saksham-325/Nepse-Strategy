"""Regression tests: floorsheet API 404 must not crash daily update.

Real failure (2026-12-23): API returned 404 at page 26 of 85,
import_floorsheet raised, daily_update crashed, nothing was saved.
"""

from datetime import date
from io import StringIO
from unittest.mock import MagicMock, patch

import httpx
from django.core.management import call_command
from django.test import TestCase

from .management.commands import daily_update as daily_update_module
from .management.commands import import_floorsheet as import_module
from .models import BrokerDailySummary, Company

DATE = "2026-12-23"


def http_error(status):
    request = httpx.Request("POST", "https://nepalstock.com.np/api/floorsheet")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(
        f"HTTP {status}", request=request, response=response
    )


def row(contract_id, qty=100, buyer="58", seller="44", rate=500):
    return {
        "stockSymbol": "NABIL",
        "businessDate": DATE,
        "contractId": contract_id,
        "contractQuantity": qty,
        "contractRate": rate,
        "contractAmount": qty * rate,
        "buyerMemberId": buyer,
        "sellerMemberId": seller,
        "buyerBrokerName": f"Broker {buyer}",
        "sellerBrokerName": f"Broker {seller}",
    }


def payload(rows, total_pages, total_elements=None):
    return {"floorsheets": {
        "content": rows,
        "totalPages": total_pages,
        "totalElements": (
            total_elements if total_elements is not None else len(rows)
        ),
    }}


class ImportFloorsheetRobustnessTests(TestCase):
    def setUp(self):
        Company.objects.create(symbol="NABIL", name="Nabil Bank")

    def run_import(self, fake_client, **kwargs):
        kwargs.setdefault("retries", 1)
        kwargs.setdefault("retry_delay", 0)
        out = StringIO()
        with patch.object(
            import_module, "NepseClient", return_value=fake_client
        ):
            result = call_command("import_floorsheet", stdout=out, **kwargs)
        return result.data, out.getvalue()

    def test_404_mid_pagination_saves_partial_without_crashing(self):
        client = MagicMock()
        client.floorsheets.side_effect = [
            payload([row(1), row(2)], total_pages=85, total_elements=42500),
            payload([row(3)], total_pages=85, total_elements=42500),
            http_error(404), http_error(404),  # initial + 1 retry
        ]
        result, output = self.run_import(client)

        self.assertFalse(result["complete"])
        self.assertEqual(result["pages_fetched"], 2)
        self.assertEqual(result["trades_seen"], 3)
        self.assertIn("404", result["stop_reason"])
        self.assertIn("PARTIAL", output)
        summary = BrokerDailySummary.objects.get(
            company__symbol="NABIL", broker__code="58", date=date(2026, 12, 23)
        )
        self.assertEqual(summary.buy_quantity, 300)
        self.assertEqual(summary.buy_trades, 3)

    def test_transient_503_is_retried_then_completes(self):
        client = MagicMock()
        client.floorsheets.side_effect = [
            payload([row(1)], total_pages=2, total_elements=2),
            http_error(503),
            payload([row(2)], total_pages=2, total_elements=2),
        ]
        result, output = self.run_import(client, retries=2)

        self.assertTrue(result["complete"])
        self.assertEqual(result["trades_seen"], 2)
        self.assertIn("retry 1/2", output)
        self.assertIn("COMPLETE", output)
        self.assertIn("validation OK", output)

    def test_rerun_idempotent_and_partial_never_downgrades_fuller(self):
        full = MagicMock()
        full.floorsheets.side_effect = [
            payload([row(1, qty=1000), row(2, qty=1000)],
                    total_pages=1, total_elements=2),
        ]
        self.run_import(full)
        # Re-run with identical data: no duplication.
        full2 = MagicMock()
        full2.floorsheets.side_effect = [
            payload([row(1, qty=1000), row(2, qty=1000)],
                    total_pages=1, total_elements=2),
        ]
        self.run_import(full2)
        summary = BrokerDailySummary.objects.get(
            company__symbol="NABIL", broker__code="58"
        )
        self.assertEqual(summary.buy_quantity, 2000)
        self.assertEqual(BrokerDailySummary.objects.count(), 2)

        # Later partial fetch (smaller) must not overwrite fuller data.
        partial = MagicMock()
        partial.floorsheets.side_effect = [
            payload([row(9, qty=10)], total_pages=85, total_elements=42500),
            http_error(404), http_error(404),
        ]
        result, output = self.run_import(partial)
        self.assertEqual(result["dates_kept_existing"], [DATE])
        self.assertIn("keeping existing fuller data", output)
        summary.refresh_from_db()
        self.assertEqual(summary.buy_quantity, 2000)

    def test_duplicate_contract_counted_once(self):
        client = MagicMock()
        client.floorsheets.side_effect = [
            payload([row(1), row(2)], total_pages=2, total_elements=3),
            payload([row(2), row(3)], total_pages=2, total_elements=3),
        ]
        result, _ = self.run_import(client)
        self.assertTrue(result["complete"])
        self.assertEqual(result["duplicates_skipped"], 1)
        self.assertEqual(result["trades_seen"], 3)
        summary = BrokerDailySummary.objects.get(broker__code="58")
        self.assertEqual(summary.buy_quantity, 300)

    def test_first_page_404_saves_nothing_and_does_not_crash(self):
        client = MagicMock()
        client.floorsheets.side_effect = [http_error(404), http_error(404)]
        result, output = self.run_import(client)
        self.assertFalse(result["complete"])
        self.assertEqual(result["summaries_saved"], 0)
        self.assertIn("no usable data", output)
        self.assertEqual(BrokerDailySummary.objects.count(), 0)


class DailyUpdateRobustnessTests(TestCase):
    def test_floorsheet_failure_does_not_stop_remaining_steps(self):
        calls = []

        def fake_call_command(name, *args, **kwargs):
            calls.append(name)
            if name == "import_floorsheet":
                raise http_error(404)
            return None

        with patch.object(
            daily_update_module, "call_command", side_effect=fake_call_command
        ):
            result = call_command("daily_update", stdout=StringIO()).data

        self.assertEqual(calls, [
            "update_daily", "import_floorsheet",
            "update_predictions", "save_predictions", "precompute_phase1",
            "precompute_footprint", "precompute_broker_zone",
            "precompute_broker_sections",
        ])
        self.assertEqual(result["failures"], ["import_floorsheet"])

    def test_partial_floorsheet_reported_as_warning(self):
        def fake_call_command(name, *args, **kwargs):
            if name == "import_floorsheet":
                return {"complete": False, "stop_reason": "404 at page 26"}
            return None

        with patch.object(
            daily_update_module, "call_command", side_effect=fake_call_command
        ):
            result = call_command("daily_update", stdout=StringIO()).data

        self.assertEqual(result["failures"], [])
        self.assertEqual(result["partial"], ["import_floorsheet"])
