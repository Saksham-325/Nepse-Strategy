"""Compact footprint daily-summary sync (local -> Neon/live).

Raw floorsheet contracts are millions of rows and slow to push to
Neon. The chart only needs, per symbol per day: price levels with
buy/sell/delta, POC, totals and trade count. That summary is a few
MB for 75 days. Export it locally (where 75 days already exist),
import it on Neon with batch upsert. No raw contracts move.

Summary lives in its own table ``market_footprintsummary`` created
with raw SQL (no migration needed, works SQLite + Postgres).
pro_charts.footprint() reads it when contracts are absent (live).
"""
import gzip
import json
import re

TABLE = "market_footprintsummary"


def _contract_key(cid, pk):
    """Chronological contract order.

    Use ALL digit groups (e.g. 2026-12-28-001234 -> (2026,12,28,1234)),
    not just the first group: first-group-only made every same-date
    contract tie, leaving reverse-chronological insertion order.
    No digits: insertion was reverse-chronological, so -pk ascending
    = newest-inserted-last first = chronological.
    """
    groups = re.findall(r"\d+", str(cid or ""))
    return tuple(int(g) for g in groups) if groups else (-int(pk or 0),)


def summarise_rows(rows):
    """rows: iterable of (contract_id, id, quantity, rate) for one
    symbol+date, any order. Tick-rule side, same as pro_charts."""
    rows = sorted(rows, key=lambda r: _contract_key(r[0], r[1]))
    levels, prev, last_side = {}, None, None
    buy_total = sell_total = 0
    for _cid, _pk, qty, rate in rows:
        try:
            rate = float(rate); qty = int(qty or 0)
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        # Tick rule: uptick = aggressive buy, downtick = aggressive
        # sell, ZERO tick (same price) carries the previous side.
        # Old code used rate >= prev, so every same-price repeat trade
        # counted as buy: at round prices (most volume) delta was
        # always hugely positive, even on red candles. First trade
        # has no previous price: split neutrally, do not call it buy.
        if prev is None:
            buy_qty, sell_qty = qty // 2, qty - qty // 2
        elif rate > prev:
            last_side = "buy"; buy_qty, sell_qty = qty, 0
        elif rate < prev:
            last_side = "sell"; buy_qty, sell_qty = 0, qty
        elif last_side == "sell":
            buy_qty, sell_qty = 0, qty
        elif last_side == "buy":
            buy_qty, sell_qty = qty, 0
        else:  # still no price move yet: neutral
            buy_qty, sell_qty = qty // 2, qty - qty // 2
        prev = rate
        lv = levels.setdefault(rate, {"price": rate, "buy": 0, "sell": 0})
        lv["buy"] += buy_qty; lv["sell"] += sell_qty
        buy_total += buy_qty; sell_total += sell_qty
    out = sorted(levels.values(), key=lambda x: -x["price"])
    for lv in out:
        lv["total"] = lv["buy"] + lv["sell"]
        lv["delta"] = lv["buy"] - lv["sell"]
    poc = max(out, key=lambda x: x["total"])["price"] if out else None
    return {"levels": out, "poc": poc, "buy_total": buy_total,
            "sell_total": sell_total, "delta": buy_total - sell_total,
            "trades": len(rows)}


def ensure_table(cursor, vendor):
    cursor.execute(
        f"CREATE TABLE IF NOT EXISTS {TABLE} ("
        "symbol VARCHAR(32) NOT NULL, date VARCHAR(10) NOT NULL, "
        "levels TEXT NOT NULL, poc DOUBLE PRECISION, "
        "buy_total BIGINT NOT NULL DEFAULT 0, "
        "sell_total BIGINT NOT NULL DEFAULT 0, "
        "delta BIGINT NOT NULL DEFAULT 0, "
        "trades INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY (symbol, date))" if vendor == "postgresql" else
        f"CREATE TABLE IF NOT EXISTS {TABLE} ("
        "symbol VARCHAR(32) NOT NULL, date VARCHAR(10) NOT NULL, "
        "levels TEXT NOT NULL, poc REAL, "
        "buy_total INTEGER NOT NULL DEFAULT 0, "
        "sell_total INTEGER NOT NULL DEFAULT 0, "
        "delta INTEGER NOT NULL DEFAULT 0, "
        "trades INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY (symbol, date))")


def upsert_summaries(cursor, vendor, records, batch=500):
    """records: list of dicts. Returns count written. Batch upsert."""
    ph = "%s" if vendor == "postgresql" else "?"
    sql = (f"INSERT INTO {TABLE} (symbol,date,levels,poc,buy_total,"
           f"sell_total,delta,trades) VALUES ({','.join([ph]*8)}) "
           "ON CONFLICT(symbol,date) DO UPDATE SET "
           "levels=excluded.levels,poc=excluded.poc,"
           "buy_total=excluded.buy_total,sell_total=excluded.sell_total,"
           "delta=excluded.delta,trades=excluded.trades")
    rows = [(r["symbol"], str(r["date"]),
             json.dumps(r["levels"], separators=(",", ":")),
             r.get("poc"), r.get("buy_total", 0), r.get("sell_total", 0),
             r.get("delta", 0), r.get("trades", 0)) for r in records]
    for i in range(0, len(rows), batch):
        cursor.executemany(sql, rows[i:i + batch])
    return len(rows)


def write_export(path, records):
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r, separators=(",", ":")) + "\n")


def read_export(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def summary_dates(symbol):
    """Dates with a synced summary for symbol ([] if no table)."""
    try:
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute(f"SELECT date FROM {TABLE} WHERE symbol=%s "
                        "ORDER BY date" if connection.vendor == "postgresql"
                        else f"SELECT date FROM {TABLE} WHERE symbol=? "
                        "ORDER BY date", [symbol])
            return [str(r[0]) for r in cur.fetchall()]
    except Exception:
        return []


def summary_for(symbol, date):
    """One synced summary dict or None."""
    try:
        from django.db import connection
        ph = "%s" if connection.vendor == "postgresql" else "?"
        with connection.cursor() as cur:
            cur.execute(
                f"SELECT levels,poc,buy_total,sell_total,delta,trades "
                f"FROM {TABLE} WHERE symbol={ph} AND date={ph}",
                [symbol, str(date)])
            row = cur.fetchone()
        if not row:
            return None
        return {"levels": json.loads(row[0]), "poc": row[1],
                "buy_total": row[2], "sell_total": row[3],
                "delta": row[4], "trades": row[5]}
    except Exception:
        return None
