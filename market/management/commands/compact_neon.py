"""Compact the live Neon Postgres database so full history fits 1 GB.

Server is the master database; the laptop must not hold the data
long-term. Measured on synthetic Postgres data (400k broker rows):

* current schema:  ~427 bytes/broker row -> 2.83M rows ~= 1.21 GB
  (plus ~137 MB prices) = over the Neon free 1 GB limit.
* compact schema:  ~217 bytes/broker row -> 2.83M rows ~= 615 MB
  (plus ~78 MB prices) = ~700 MB total, all 223 broker days kept.

What compaction does, on Neon only (local SQLite schema untouched,
no rows deleted, counts verified before/after):

1. Drop redundant indexes. BrokerDailySummary had 8 indexes: PK,
   unique(company,broker,date), (company,-date), (broker,-date),
   (date), a wide covering index including 3 amount + 2 trade
   columns, and two single-column FK indexes. The unique index
   already serves company-first queries and (broker,-date) serves
   broker-first queries, so (company,-date) and the FK indexes are
   pure bloat. The wide covering index is replaced by one slim
   (date, broker) INCLUDE (buy/sell/net quantity) index, which keeps
   market-wide broker-window aggregation index-only; amount/trade
   aggregation reads the heap for the selected company/date range
   only. DailyPrice similarly drops (company,-date) + FK index
   (unique(company,date) serves company-first queries).
2. Shrink bigint columns to int where values cannot approach
   2.1 billion: primary keys, foreign keys, quantities, volume.
   A max-value guard refuses if any value would overflow.
3. VACUUM ANALYZE so freed space is reusable.

Pages stay fast: Phase 1 / Broker Top Buy-Sell read precomputed
snapshots; Broker Agent / ShareHub filter by company (unique index);
broker detail filters by broker ((broker,-date) index); market-wide
windows use the slim covering index.

Usage (connection string only in the terminal, never in chat/Git):

    python manage.py compact_neon            # report only
    python manage.py compact_neon --yes      # apply compaction

Reads TARGET_DATABASE_URL, falling back to DATABASE_URL/POSTGRES_URL.
Idempotent: re-running after success only reports sizes.
"""

import os
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from nepse_lab.settings import database_config_from_url

# Indexes that duplicate a kept index's leading column(s) or carry
# wide INCLUDE payloads. Kept: PKs, unique constraints,
# market_brok_broker__e0a4a7_idx (broker,-date),
# market_dail_date_7893cd_idx (date), price_company_low_high_idx.
DROP_INDEXES = [
    "broker_summary_cover_idx",          # wide covering (amounts+trades)
    "market_brok_company_e23176_idx",    # (company,-date) < unique prefix
    "market_brok_date_457453_idx",       # (date) < slim (date,broker)
    "market_dail_company_6df56e_idx",    # (company,-date) < unique prefix
]

SLIM_INDEX = "broker_date_broker_qty_idx"
SLIM_INDEX_SQL = (
    f"CREATE INDEX IF NOT EXISTS {SLIM_INDEX} "
    "ON market_brokerdailysummary (date, broker_id) "
    "INCLUDE (buy_quantity, sell_quantity, net_quantity)"
)

# bigint columns whose values are ids/quantities far below 2^31.
# (table, column); guarded by a MAX() check before altering.
INT_COLUMNS = [
    ("market_company", "id"),
    ("market_broker", "id"),
    ("market_dailyprice", "id"),
    ("market_dailyprice", "company_id"),
    ("market_dailyprice", "volume"),
    ("market_brokerdailysummary", "id"),
    ("market_brokerdailysummary", "company_id"),
    ("market_brokerdailysummary", "broker_id"),
    ("market_brokerdailysummary", "buy_quantity"),
    ("market_brokerdailysummary", "sell_quantity"),
    ("market_brokerdailysummary", "net_quantity"),
    ("market_prediction", "id"),
    ("market_prediction", "company_id"),
    ("market_portfolioholding", "id"),
    ("market_portfolioholding", "company_id"),
    ("market_holdingpurchase", "id"),
    ("market_holdingpurchase", "holding_id"),
    ("market_marketevent", "id"),
    ("market_marketevent", "company_id"),
    ("market_floorsheetcontract", "id"),
    ("market_floorsheetcontract", "company_id"),
    ("market_floorsheetcontract", "buyer_broker_id"),
    ("market_floorsheetcontract", "seller_broker_id"),
    ("market_sharestructuresnapshot", "id"),
    ("market_sharestructuresnapshot", "company_id"),
    ("market_precomputedsnapshot", "id"),
]

REPORT_TABLES = [
    "market_company",
    "market_broker",
    "market_dailyprice",
    "market_brokerdailysummary",
    "market_prediction",
    "market_precomputedsnapshot",
]

INT_MAX = 2_147_483_647
_SINGLE_COL_FK = re.compile(
    r"USING btree \((company_id|broker_id|holding_id|"
    r"buyer_broker_id|seller_broker_id)\)$"
)


def _target_connection():
    url = (
        os.environ.get("TARGET_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or os.environ.get("POSTGRES_URL")
    )
    if url:
        connections.databases["compact_target"] = database_config_from_url(url)
        return connections["compact_target"]
    default = connections["default"]
    if default.vendor == "postgresql":
        return default
    raise CommandError(
        "Set TARGET_DATABASE_URL to the Neon connection string first "
        "(terminal only; never paste it in chat or commit it)."
    )


class Command(BaseCommand):
    help = "Compact Neon Postgres (indexes + int columns); deletes no rows"

    def add_arguments(self, parser):
        parser.add_argument(
            "--yes", action="store_true",
            help="Apply compaction (default: report sizes/counts only)",
        )

    def handle(self, *args, **options):
        conn = _target_connection()
        if conn.vendor != "postgresql":
            raise CommandError("compact_neon only runs against Postgres (Neon).")
        conn.ensure_connection()
        # DDL + VACUUM must not run inside a transaction block.
        conn.set_autocommit(True)

        before = self._report(conn, "Before")
        if not options["yes"]:
            return (
                "Report only; nothing changed. Re-run with --yes to "
                "compact. No rows are deleted by compaction."
            )

        with conn.cursor() as cur:
            self._drop_redundant_indexes(cur)
            self._shrink_int_columns(cur)
            self.stdout.write(f"Creating slim index {SLIM_INDEX}...")
            cur.execute(SLIM_INDEX_SQL)
            for table in REPORT_TABLES:
                cur.execute(f'VACUUM ANALYZE "{table}"')

        after = self._report(conn, "After")
        for table, (count_before, _) in before.items():
            count_after = after[table][0]
            if count_after != count_before:
                raise CommandError(
                    f"Row count changed for {table}: "
                    f"{count_before:,} -> {count_after:,}. "
                    "Restore from the Neon backup branch and investigate."
                )
        total_before = sum(size for _, size in before.values())
        total_after = sum(size for _, size in after.values())
        return (
            f"Compaction complete: {total_before / 1e6:.0f} MB -> "
            f"{total_after / 1e6:.0f} MB, all row counts unchanged. "
            "Next: transfer_to_neon (copies only missing rows), then "
            "transfer_to_neon --verify."
        )

    def _report(self, conn, label):
        result = {}
        with conn.cursor() as cur:
            for table in REPORT_TABLES:
                cur.execute(
                    "SELECT to_regclass(%s)", [f"public.{table}"]
                )
                if cur.fetchone()[0] is None:
                    self.stdout.write(f"{label}: {table} (missing)")
                    result[table] = (0, 0)
                    continue
                cur.execute(f'SELECT count(*) FROM "{table}"')
                count = cur.fetchone()[0]
                cur.execute("SELECT pg_total_relation_size(%s)", [table])
                size = cur.fetchone()[0]
                result[table] = (count, size)
                self.stdout.write(
                    f"{label}: {table}: {count:,} rows, {size / 1e6:.1f} MB"
                )
            cur.execute("SELECT pg_database_size(current_database())")
            self.stdout.write(
                f"{label}: whole database "
                f"{cur.fetchone()[0] / 1e6:.1f} MB"
            )
        return result

    def _drop_redundant_indexes(self, cur):
        for name in DROP_INDEXES:
            self.stdout.write(f"Dropping redundant index {name} (if present)...")
            cur.execute(f'DROP INDEX IF EXISTS "{name}"')
        # Single-column FK indexes (auto-named by Django) duplicate the
        # leading column of a kept composite index on the big tables.
        cur.execute(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename IN "
            "('market_brokerdailysummary', 'market_dailyprice')"
        )
        for name, definition in cur.fetchall():
            if _SINGLE_COL_FK.search(definition):
                self.stdout.write(f"Dropping FK index {name}...")
                cur.execute(f'DROP INDEX IF EXISTS "{name}"')

    def _shrink_int_columns(self, cur):
        pending = []
        for table, column in INT_COLUMNS:
            cur.execute(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s "
                "AND column_name = %s",
                [table, column],
            )
            row = cur.fetchone()
            if row is None or row[0] != "bigint":
                continue
            cur.execute(f'SELECT max("{column}") FROM "{table}"')
            maximum = cur.fetchone()[0]
            if maximum is not None and abs(maximum) > INT_MAX:
                raise CommandError(
                    f"{table}.{column} max {maximum:,} exceeds int range; "
                    "refusing to shrink. No columns were altered in "
                    "this step."
                )
            pending.append((table, column))

        if not pending:
            self.stdout.write("Int columns already compact; skipping.")
            return

        # FK constraints block altering referenced PK types: capture,
        # drop, alter, then re-add exactly as they were.
        cur.execute(
            "SELECT conname, conrelid::regclass::text, "
            "pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE contype = 'f' AND connamespace = 'public'::regnamespace "
            "AND conrelid::regclass::text LIKE 'market\\_%'"
        )
        fks = cur.fetchall()
        for name, table, _ in fks:
            cur.execute(f'ALTER TABLE "{table}" DROP CONSTRAINT "{name}"')
        try:
            by_table = {}
            for table, column in pending:
                by_table.setdefault(table, []).append(column)
            for table, columns in by_table.items():
                alters = ", ".join(
                    f'ALTER COLUMN "{c}" TYPE integer' for c in columns
                )
                self.stdout.write(
                    f"Shrinking {table} ({', '.join(columns)}) to int..."
                )
                cur.execute(f'ALTER TABLE "{table}" {alters}')
        finally:
            for name, table, definition in fks:
                cur.execute(
                    f'ALTER TABLE "{table}" ADD CONSTRAINT "{name}" '
                    f"{definition}"
                )
