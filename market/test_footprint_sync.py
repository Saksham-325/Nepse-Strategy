import sqlite3, tempfile
from pathlib import Path
from django.test import SimpleTestCase
from market.footprint_sync import (ensure_table, read_export,
    summarise_rows, upsert_summaries, write_export)

class FootprintSyncTests(SimpleTestCase):
    def test_summarise_tick_rule_poc(self):
        s = summarise_rows([("2",2,50,101),("1",1,100,100),("3",3,30,99)])
        self.assertEqual(s["poc"], 100.0)
        self.assertEqual((s["buy_total"], s["sell_total"], s["delta"]),
                         (100, 80, 20))  # first trade neutral
        self.assertEqual(s["trades"], 3)
    def test_export_import_upsert_idempotent(self):
        rec = {"symbol":"NABIL","date":"2027-01-01",
               **summarise_rows([("1",1,10,565)])}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"footprint_summary.json.gz"
            write_export(path, [rec])
            loaded = read_export(path)
        self.assertEqual(loaded[0]["poc"], 565.0)
        con = sqlite3.connect(":memory:"); cur = con.cursor()
        ensure_table(cur, "sqlite")
        upsert_summaries(cur, "sqlite", loaded)
        upsert_summaries(cur, "sqlite", loaded)  # re-run safe
        cur.execute("SELECT COUNT(*), poc FROM market_footprintsummary")
        self.assertEqual(cur.fetchone(), (1, 565.0))
