"""Paper Tracking (20-session flexible hold) — PAPER ONLY.

Two strategies, exact rules from the 2026-12-31 backtests
(NEPSE-All-Concepts / NEPSE-Flexible-Hold reports, part4 rules):

1. Footprint Combo proxy: EMA20>EMA50, 10-day cumulative tick-rule
   delta % > 0, latest-day delta > 0, close 0-2% above POC15
   (15-session median of daily POC). POC-limit entry.
   Backtest hold20: n=31, win 80.6%, avg +3.01% after costs.
2. Sector RS + EMA20 pullback: sector RS20 top quartile & >0,
   stock ret20 > sector ret20 & >0, EMA20>EMA50, EMA20 pullback
   touch within 3 sessions, green close in [EMA20, EMA20*1.03].
   POC-limit entry. Backtest hold20: n=26, win 73.1%, avg +2.95%.

Common: liquidity 20-session median qty>=50k and trades>=200
(floorsheet contracts), entry limit min(POC15, signal close) valid
3 sessions, no chase; stop min(10d swing low*0.995, entry-1.5ATR),
risk cap 6% (signal skipped above), floor 2%; target 1.5R;
flexible exit: target/stop hit = sell early, else sell at session
20 close; no exit in first 3 sessions (demat lock); stop before
target same day; gap exits at open; costs 0.94% round trip.
Non-overlapping per symbol+strategy; sector cap max 2 open
positions per sector per strategy.

Honesty: small samples, Nov-Dec 2026 Commercial Bank rotation is
the main driver. Paper-confirm 4-6 weeks / 30+ new signals.
No profit is guaranteed. Real money: not yet.
"""

import statistics

SNAPSHOT_KEY = "paper-tracking-20day-v1"
RECORDS_KEY = "paper-tracking-20day-records-v1"
MAX_HOLD = 20
DEMAT_SESSIONS = 3
LIMIT_VALID_SESSIONS = 3
COST_PCT = 0.94
SECTOR_CAP = 2
HISTORY_SESSIONS = 90

STRATEGIES = [
    {"key": "footprint_combo", "name": "Footprint Combo",
     "backtest": {"trades": 31, "win_pct": 80.6, "avg_pct": 3.01,
                  "note": "Hold-20 backtest Aug-Dec 2026, after costs. "
                          "Banks + Hydro; small sample."}},
    {"key": "sector_rs_ema20", "name": "Sector RS + EMA20 Pullback",
     "backtest": {"trades": 26, "win_pct": 73.1, "avg_pct": 2.95,
                  "note": "Hold-20 backtest Aug-Dec 2026, after costs. "
                          "About 90% Commercial Banks; rotation risk."}},
]
HONESTY_NOTE = (
    "Paper only — not proven. Backtest samples are small (31 and 26 "
    "trades) and Commercial Banks drove most of the profit during "
    "the Nov-Dec 2026 sector rotation. Sector cap: max 2 open "
    "positions per sector per strategy. Paper-confirm on new data "
    "for 4-6 weeks / 30+ new signals before any real money. "
    "No profit is guaranteed.")


# ------------------------------------------------------------- pure logic
def ema(values, span):
    if not values:
        return []
    k = 2.0 / (span + 1)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(out[-1] + k * (float(v) - out[-1]))
    return out


def atr14(bars):
    if len(bars) < 2:
        return 0.0
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    # Wilder smoothing alpha=1/14, same as backtest (ewm alpha=1/14)
    out = trs[0]
    for v in trs[1:]:
        out += (v - out) / 14.0
    return out


def make_plan(bars, entry):
    """Stop/target from entry; None if risk > 6% (signal skipped)."""
    swing_low10 = min(b["low"] for b in bars[-10:])
    stop = min(swing_low10 * 0.995, entry - 1.5 * atr14(bars))
    risk = entry - stop
    if risk <= 0:
        return None
    risk_pct = risk / entry * 100
    if risk_pct > 6.0:
        return None
    if risk_pct < 2.0:
        stop = entry * 0.98
        risk = entry - stop
        risk_pct = 2.0
    return {"entry_limit": round(entry, 2), "stop": round(stop, 2),
            "target": round(entry + 1.5 * risk, 2),
            "risk_pct": round(risk_pct, 2), "reward_risk": 1.5}


def evaluate(strategy_key, bars, sector, stats):
    """Pure rule check. bars oldest-first up to signal date inclusive.

    sector: {ret20, rs20, pctile} or {} ; stats: {med_qty20,
    med_trades20, poc15, delta10_pct, latest_delta} (None = unknown,
    never invented). Returns plan dict or None.
    """
    if len(bars) < 60 or not stats:
        return None
    if (stats.get("med_qty20") is None or stats.get("med_trades20") is None
            or stats["med_qty20"] < 50000 or stats["med_trades20"] < 200):
        return None
    poc15 = stats.get("poc15")
    if not poc15:
        return None
    closes = [b["close"] for b in bars]
    last = bars[-1]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    if e20[-1] <= e50[-1]:
        return None
    if strategy_key == "footprint_combo":
        if stats.get("delta10_pct") is None or stats["delta10_pct"] <= 0:
            return None
        if stats.get("latest_delta") is None or stats["latest_delta"] <= 0:
            return None
        dist = (last["close"] / poc15 - 1) * 100
        if not (0 <= dist <= 2):
            return None
    elif strategy_key == "sector_rs_ema20":
        if not sector or sector.get("pctile") is None \
                or sector["pctile"] < 0.75:
            return None
        if sector.get("rs20") is None or sector["rs20"] <= 0:
            return None
        if sector.get("ret20") is None or not closes[-21]:
            return None
        ret20 = (closes[-1] / closes[-21] - 1) * 100
        if ret20 <= sector["ret20"] or ret20 <= 0:
            return None
        touched = any(bars[i]["low"] <= e20[i] * 1.02
                      for i in range(len(bars) - 3, len(bars)))
        if not touched:
            return None
        if not (e20[-1] <= last["close"] <= e20[-1] * 1.03):
            return None
        if last["close"] <= last["open"]:
            return None
    else:
        return None
    entry = min(poc15, last["close"])
    plan = make_plan(bars, entry)
    if not plan:
        return None
    plan.update({"close": round(last["close"], 2),
                 "poc15": round(poc15, 2),
                 "med_qty20": int(stats["med_qty20"]),
                 "med_trades20": int(stats["med_trades20"])})
    return plan


def simulate_record(rec, bars):
    """Advance one paper record using bars after its signal date.

    Mutates and returns rec. Status: pending / open / closed /
    no_fill. Exit: target/stop (early), else session-20 close.
    """
    after = [b for b in bars if b["date"] > rec["signal_date"]]
    if rec["status"] in ("closed", "no_fill"):
        return rec
    if rec["status"] == "pending":
        fill = next((b for b in after[:LIMIT_VALID_SESSIONS]
                     if b["low"] <= rec["entry_limit"]), None)
        if fill:
            rec["status"] = "open"
            rec["buy_date"] = fill["date"]
            rec["buy_price"] = rec["entry_limit"]
        elif len(after) >= LIMIT_VALID_SESSIONS:
            rec["status"] = "no_fill"
            rec["exit_reason"] = "limit_not_filled"
            return rec
        else:
            return rec
    held = [b for b in bars if b["date"] >= rec["buy_date"]]
    rec["sessions_held"] = max(0, len(held) - 1)
    for idx, b in enumerate(held):
        if idx < DEMAT_SESSIONS:
            continue
        reason = price = None
        if b["open"] <= rec["stop"]:
            reason, price = "stop_gap", b["open"]
        elif b["low"] <= rec["stop"]:
            reason, price = "stop", rec["stop"]
        elif b["open"] >= rec["target"]:
            reason, price = "target_gap", b["open"]
        elif b["high"] >= rec["target"]:
            reason, price = "target", rec["target"]
        elif idx >= MAX_HOLD:
            reason, price = "time_exit", b["close"]
        if reason:
            rec["status"] = "closed"
            rec["exit_reason"] = reason
            rec["sell_date"] = b["date"]
            rec["sell_price"] = round(price, 2)
            rec["sessions_held"] = idx
            rec["return_pct"] = round(
                (price / rec["buy_price"] - 1) * 100 - COST_PCT, 2)
            rec["result"] = "WIN" if rec["return_pct"] > 0 else "LOSS"
            break
    return rec


def sector_open_count(records, strategy_key, sector, on_date):
    """Open/pending positions in one sector+strategy on a date."""
    n = 0
    for r in records:
        if r["strategy"] != strategy_key or r.get("sector") != sector:
            continue
        if r["signal_date"] > on_date:
            continue
        if r["status"] == "no_fill":
            continue
        if r["status"] == "closed" and r.get("sell_date", "") <= on_date:
            continue
        n += 1
    return n


def summarize(records, strategy_key):
    rows = [r for r in records if r["strategy"] == strategy_key]
    closed = [r for r in rows if r["status"] == "closed"
              and r.get("return_pct") is not None]
    wins = [r for r in closed if r["return_pct"] > 0]
    losses = [r for r in closed if r["return_pct"] <= 0]
    pf = None
    if losses and sum(r["return_pct"] for r in losses) != 0:
        pf = round(sum(r["return_pct"] for r in wins)
                   / abs(sum(r["return_pct"] for r in losses)), 2)
    return {
        "closed": len(closed), "wins": len(wins),
        "losses": len(losses),
        "win_pct": round(len(wins) / len(closed) * 100, 1)
        if closed else None,
        "avg_pct": round(sum(r["return_pct"] for r in closed)
                         / len(closed), 2) if closed else None,
        "pf": pf,
        "open": sum(1 for r in rows if r["status"] == "open"),
        "pending": sum(1 for r in rows if r["status"] == "pending"),
        "no_fill": sum(1 for r in rows if r["status"] == "no_fill"),
    }


# ---------------------------------------------------------------- DB layer
def _load_bars():
    from .models import Company, DailyPrice
    companies = {c.id: c for c in Company.objects.filter(is_active=True)}
    bars = {}
    rows = (DailyPrice.objects.filter(company_id__in=list(companies))
            .order_by("company_id", "date")
            .values("company_id", "date", "open", "high", "low",
                    "close", "volume"))
    for r in rows:
        bars.setdefault(r["company_id"], []).append({
            "date": r["date"].isoformat(), "open": float(r["open"]),
            "high": float(r["high"]), "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": int(r["volume"] or 0)})
    return companies, {cid: b[-520:] for cid, b in bars.items()}


def _sector_snapshots(companies, bars, wanted_dates):
    """Sector RS20 percentile snapshots for wanted dates only."""
    by_sector_date, market_date = {}, {}
    for cid, bl in bars.items():
        sector = (companies[cid].sector or "").strip()
        for i in range(1, len(bl)):
            if bl[i - 1]["close"]:
                ret = (bl[i]["close"] / bl[i - 1]["close"] - 1) * 100
                if sector:
                    by_sector_date.setdefault(
                        (sector, bl[i]["date"]), []).append(ret)
                market_date.setdefault(bl[i]["date"], []).append(ret)
    dates = sorted(market_date)

    def index_series(daily):
        idx, out = 1.0, {}
        for d in dates:
            if d in daily:
                idx *= 1 + daily[d] / 100
            out[d] = idx
        return out

    mkt = index_series({d: statistics.median(v)
                        for d, v in market_date.items()})
    sectors = sorted({s for s, _ in by_sector_date})
    sec_idx = {s: index_series(
        {d: statistics.median(by_sector_date[(s, d)])
         for d in dates if (s, d) in by_sector_date}) for s in sectors}

    def ret20(series, pos):
        if pos < 20:
            return None
        a, b = series[dates[pos - 20]], series[dates[pos]]
        return (b / a - 1) * 100 if a else None

    snapshots = {}
    pos_of = {d: i for i, d in enumerate(dates)}
    for d in wanted_dates:
        pos = pos_of.get(d)
        if pos is None or pos < 20:
            snapshots[d] = {}
            continue
        m = ret20(mkt, pos)
        rs = {}
        for s in sectors:
            r = ret20(sec_idx[s], pos)
            if r is not None and m is not None:
                rs[s] = {"ret20": r, "rs20": r - m}
        ranked = sorted(rs, key=lambda s: rs[s]["rs20"])
        for i, s in enumerate(ranked):
            rs[s]["pctile"] = (i + 1) / len(ranked) if ranked else None
        snapshots[d] = rs
    return dates, snapshots


def _contract_daily(company_ids, min_date):
    """Per company-date qty/trades/POC/tick-delta from contracts.

    Tick rule oldest-first (numeric contract_id ascending, blank ids
    reverse DB id — floorsheet API import is newest-first).
    """
    from collections import defaultdict
    from .models import FloorsheetContract
    raw = defaultdict(list)
    rows = (FloorsheetContract.objects
            .filter(company_id__in=company_ids, date__gte=min_date,
                    rate__isnull=False)
            .values_list("company_id", "date", "rate", "quantity",
                         "contract_id", "id")
            .iterator(chunk_size=20000))
    for cid, date, rate, qty, contract_id, row_id in rows:
        raw[(cid, date.isoformat())].append(
            (contract_id, row_id, float(rate), int(qty or 0)))

    def key(item):
        digits = "".join(ch for ch in str(item[0] or "") if ch.isdigit())
        return (0, int(digits), item[1]) if digits else (1, 0, -item[1])

    daily = {}
    for (cid, d), items in raw.items():
        items.sort(key=key)
        levels, total_qty, delta = {}, 0, 0
        prev_rate, sign = None, 0
        for _cid, _id, rate, qty in items:
            if prev_rate is not None:
                if rate > prev_rate:
                    sign = 1
                elif rate < prev_rate:
                    sign = -1
            delta += sign * qty
            total_qty += qty
            levels[rate] = levels.get(rate, 0) + qty
            prev_rate = rate
        daily.setdefault(cid, {})[d] = {
            "qty": total_qty, "trades": len(items),
            "poc": max(levels, key=levels.get) if levels else None,
            "delta": delta}
    return daily


def _stats_asof(daily, cid, asof):
    """Liquidity/POC/delta stats; full 20 contract sessions required."""
    days = sorted(d for d in daily.get(cid, {}) if d <= asof)
    if len(days) < 20 or asof not in daily.get(cid, {}):
        return None
    last20 = days[-20:]
    pocs = [daily[cid][d]["poc"] for d in days[-15:]
            if daily[cid][d]["poc"]]
    last10 = days[-10:]
    qty10 = sum(daily[cid][d]["qty"] for d in last10)
    delta10 = sum(daily[cid][d]["delta"] for d in last10)
    return {
        "med_qty20": statistics.median(
            [daily[cid][d]["qty"] for d in last20]),
        "med_trades20": statistics.median(
            [daily[cid][d]["trades"] for d in last20]),
        "poc15": statistics.median(pocs) if pocs else None,
        "delta10_pct": delta10 / qty10 * 100 if qty10 else None,
        "latest_delta": daily[cid][asof]["delta"],
    }


def compute_records():
    companies, bars = _load_bars()
    all_dates = sorted({b["date"] for bl in bars.values() for b in bl})
    if not all_dates:
        return [], None, []
    latest = all_dates[-1]
    eval_dates = all_dates[-(HISTORY_SESSIONS + 1):]
    _dates, snapshots = _sector_snapshots(companies, bars, eval_dates)
    # Prefilter: only companies that could pass 50k median qty
    # (DailyPrice volume proxy, generous 30k) — exact contract
    # liquidity is still checked in evaluate().
    cand_ids = []
    for cid, bl in bars.items():
        vols = [b["volume"] for b in bl[-140:]]
        ok = False
        for i in range(20, len(vols) + 1):
            if statistics.median(vols[i - 20:i]) >= 30000:
                ok = True
                break
        if ok:
            cand_ids.append(cid)
    pos = all_dates.index(eval_dates[0])
    min_date = all_dates[max(0, pos - 30)]
    daily = _contract_daily(cand_ids, min_date) if cand_ids else {}

    records, blocked = [], 0
    busy_until = {}  # (strategy, symbol) -> date string
    for date in eval_dates:
        snap = snapshots.get(date, {})
        for strat in STRATEGIES:
            skey = strat["key"]
            todays = []
            for cid in cand_ids:
                c = companies[cid]
                bl = [b for b in bars.get(cid, []) if b["date"] <= date]
                if not bl or bl[-1]["date"] != date:
                    continue
                stats = _stats_asof(daily, cid, date)
                sector_name = (c.sector or "").strip()
                plan = evaluate(skey, bl, snap.get(sector_name, {}), stats)
                if plan:
                    todays.append((c, sector_name, plan))
            for c, sector_name, plan in sorted(
                    todays, key=lambda x: x[0].symbol):
                bkey = (skey, c.symbol)
                if busy_until.get(bkey, "") >= date:
                    continue  # non-overlapping per symbol+strategy
                if sector_open_count(records, skey, sector_name,
                                     date) >= SECTOR_CAP:
                    blocked += 1
                    continue
                rec = {"strategy": skey, "symbol": c.symbol,
                       "sector": sector_name, "signal_date": date,
                       "status": "pending", "buy_date": None,
                       "buy_price": None, "sell_date": None,
                       "sell_price": None, "exit_reason": None,
                       "return_pct": None, "result": None,
                       "sessions_held": 0, **plan}
                simulate_record(rec, bars.get(c.id, []))
                records.append(rec)
                if rec["status"] == "closed":
                    busy_until[bkey] = rec["sell_date"]
                elif rec["status"] == "no_fill":
                    busy_until[bkey] = date  # busy through signal+window
                    after = [b["date"] for b in bars.get(c.id, [])
                             if b["date"] > date]
                    if len(after) >= LIMIT_VALID_SESSIONS:
                        busy_until[bkey] = after[LIMIT_VALID_SESSIONS - 1]
                else:
                    busy_until[bkey] = "9999-12-31"
    return records, latest, blocked


def build_payload(records, latest, blocked):
    strategies = []
    for strat in STRATEGIES:
        skey = strat["key"]
        rows = [r for r in records if r["strategy"] == skey]
        candidates = [r for r in rows if r["signal_date"] == latest
                      and r["status"] in ("pending", "open")]
        open_pos = [r for r in rows if r["status"] in ("pending", "open")
                    and r["signal_date"] != latest]
        sells = [r for r in rows if r["status"] == "closed"
                 and r.get("sell_date") == latest]
        closed = sorted([r for r in rows if r["status"] == "closed"],
                        key=lambda r: r["sell_date"], reverse=True)
        strategies.append({
            **strat, "candidates": candidates,
            "open_positions": open_pos, "sell_signals": sells,
            "closed": closed[:60], "summary": summarize(records, skey),
            "empty_note": (None if candidates else
                           "No BUY candidate today. The rule is strict; "
                           "an empty list is a valid result — do not "
                           "force a trade.")})
    return {"as_of": latest, "max_hold": MAX_HOLD,
            "sector_cap": SECTOR_CAP,
            "blocked_sector_cap": blocked,
            "honesty_note": HONESTY_NOTE, "strategies": strategies}


def refresh_paper_tracking(progress=None):
    from .models import PrecomputedSnapshot
    if progress:
        progress("Computing paper tracking (20-session flexible hold)...")
    records, latest, blocked = compute_records()
    # Durable idempotent merge: preserve first_seen_as_of.
    snap = PrecomputedSnapshot.objects.filter(key=RECORDS_KEY).first()
    old = {}
    if snap and snap.payload:
        for r in snap.payload.get("records", []):
            old[(r["strategy"], r["symbol"], r["signal_date"])] = r
    for r in records:
        prev = old.get((r["strategy"], r["symbol"], r["signal_date"]))
        r["first_seen_as_of"] = (prev.get("first_seen_as_of")
                                 if prev else latest)
    payload = build_payload(records, latest, blocked)
    PrecomputedSnapshot.objects.update_or_create(
        key=RECORDS_KEY,
        defaults={"fingerprint": latest or "none",
                  "payload": {"records": records, "as_of": latest}})
    PrecomputedSnapshot.objects.update_or_create(
        key=SNAPSHOT_KEY,
        defaults={"fingerprint": latest or "none", "payload": payload})
    if progress:
        buys = sum(len(s["candidates"]) for s in payload["strategies"])
        sells = sum(len(s["sell_signals"]) for s in payload["strategies"])
        progress(f"Paper tracking ready: {buys} BUY candidate(s), "
                 f"{sells} SELL signal(s), as of {latest}.")
    return payload


def get_payload():
    from .models import PrecomputedSnapshot
    row = PrecomputedSnapshot.objects.filter(key=SNAPSHOT_KEY).first()
    if row and row.payload:
        return row.payload
    return refresh_paper_tracking()
