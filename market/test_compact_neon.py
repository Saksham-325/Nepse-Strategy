"""compact_neon safety tests (no live Postgres needed).

The compaction itself is verified against a real Postgres instance
during development; these tests lock in the safety contract: it
refuses to run without a Postgres target, never touches SQLite, and
its drop-list never includes PK/unique/broker-date indexes.
"""

import os
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from market.management.commands.compact_neon import (
    DROP_INDEXES,
    INT_COLUMNS,
    SLIM_INDEX_SQL,
)


class CompactNeonSafetyTests(SimpleTestCase):
    def test_refuses_without_postgres_target(self):
        env = {
            k: v for k, v in os.environ.items()
            if k not in ("TARGET_DATABASE_URL", "DATABASE_URL", "POSTGRES_URL")
        }
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(CommandError):
                call_command("compact_neon")

    def test_drop_list_keeps_essential_indexes(self):
        kept = {
            "unique_company_broker_date_summary",
            "unique_company_date_price",
            "market_brok_broker__e0a4a7_idx",   # (broker, -date)
            "market_dail_date_7893cd_idx",      # price (date)
            "price_company_low_high_idx",
        }
        self.assertTrue(kept.isdisjoint(DROP_INDEXES))

    def test_slim_index_covers_quantity_windows_only(self):
        self.assertIn("(date, broker_id)", SLIM_INDEX_SQL)
        self.assertIn("buy_quantity", SLIM_INDEX_SQL)
        self.assertNotIn("amount", SLIM_INDEX_SQL)

    def test_int_columns_are_ids_and_quantities_only(self):
        for _table, column in INT_COLUMNS:
            self.assertTrue(
                column == "id"
                or column.endswith("_id")
                or column.endswith("_quantity")
                or column == "volume",
                column,
            )
