"""Banking Sector RS Strategy (Commercial Banks only) — PAPER ONLY.

Rule (ablation lead, backtest Aug-Dec 2026, costs/demat included):
sector RS top quartile + stock ret20 > sector ret20 + EMA20 > EMA50
+ EMA20 pullback touch (last 3 sessions) with green close back above
EMA20 (not extended >3%) + liquidity median qty>=50k / trades>=200
(20 sessions, floorsheet contracts). POC-limit entry, stop swing-low/
1.5ATR (risk cap 6%, floor 2%), target 1.5R, hold 5 / 15 variants.

Backtest honesty: hold5 n=40 win 62.5% avg +1.49%; hold15 n=31
win 77.4% avg +2.55%; ~90% of trades were Commercial Banks and the
variant was found post-hoc (ablation), so bank-rotation luck and
overfitting are real risks. Paper-confirm on new data before any
real-money use. No profit is guaranteed.
"""

import statistics

SNAPSHOT_KEY = "banking-rs-v1"
PAPER_KEY = "banking-rs-paper-v1"
CAPITAL = 100000.0
RISK_PCT = 0.5
DEMAT_SESSIONS = 3
LIMIT_VALID_SESSIONS = 3
HOLDS = (5, 15)
HISTORY_MAX_SESSIONS = 250  # up to ~1 year of signal dates, if data exists

BACKTEST_STATS = [
    {"variant": "Hold 5 sessions", "trades": 40, "win_pct": 62.5,
     "avg_pct": 1.49},
    {"variant": "Hold 15 sessions", "trades": 31, "win_pct": 77.4,
     "avg_pct": 2.55},
]
HONESTY_NOTE = (
    "Paper only — not proven. Backtest Aug-Dec 2026 after costs and "
    "3-session demat delay; about 90% of backtest trades were "
    "Commercial Banks, so this may be bank-sector rotation luck. "
    "Paper-confirm on new data before real money. No profit is "
    "guaranteed."
)


def is_commercial_bank(sector):
    s = (sector or "").strip().lower()
    return "commercial" in s and "bank" in s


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
    return ema(trs, 14)[-1] if trs else 0.0


def evaluate_candidate(bars, sector_ret20, sector_rs_pctile,
                       med_qty20, med_trades20, poc15):
    """Pure rule check on daily bars (oldest first). Returns plan or None."""
    if len(bars) < 60:
        return None
    closes = [b["close"] for b in bars]
    last = bars[-1]
    if med_qty20 is None or med_trades20 is None:
        return None
    if med_qty20 < 50000 or med_trades20 < 200:
        return None
    if sector_rs_pctile is None or sector_rs_pctile < 0.75:
        return None
    if sector_ret20 is None or sector_ret20 <= 0:
        return None
    ret20 = (closes[-1] / closes[-21] - 1) * 100 if closes[-21] else None
    if ret20 is None or ret20 <= sector_ret20 or ret20 <= 0:
        return None
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    if e20[-1] <= e50[-1]:
        return None
    touched = any(bars[i]["low"] <= e20[i] * 1.02
                  for i in range(len(bars) - 3, len(bars)))
    if not touched:
        return None
    if not (e20[-1] <= last["close"] <= e20[-1] * 1.03):
        return None
    if last["close"] <= last["open"]:
        return None
    entry = min(poc15, last["close"]) if poc15 else last["close"]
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
    target = entry + 1.5 * risk
    qty = int((CAPITAL * RISK_PCT / 100.0) // risk)
    return {
        "close": round(last["close"], 2),
        "entry_limit": round(entry, 2),
        "stop": round(stop, 2),
        "target": round(target, 2),
        "risk_pct": round(risk_pct, 2),
        "reward_risk": 1.5,
        "qty_risk_based": qty,
        "capital_assumed": CAPITAL,
        "risk_pct_of_capital": RISK_PCT,
        "ret20_pct": round(ret20, 2),
        "sector_ret20_pct": round(sector_ret20, 2),
        "ema20": round(e20[-1], 2),
        "ema50": round(e50[-1], 2),
        "med_qty20": int(med_qty20),
        "med_trades20": int(med_trades20),
        "poc15": round(poc15, 2) if poc15 else None,
    }


def update_paper_positions(positions, bars_by_symbol, latest_date):
    """Advance paper positions; return (positions, sell_signals).

    Position: symbol, variant_hold, signal_date, entry_limit, stop,
    target, status pending/open/closed, fill_date, sessions_held.
    Sell only after DEMAT_SESSIONS; stop checked before target.
    """
    sells = []
    for p in positions:
        if p["status"] == "closed":
            continue
        bars = bars_by_symbol.get(p["symbol"], [])
        after = [b for b in bars if b["date"] > p["signal_date"]]
        if p["status"] == "pending":
            window = after[:LIMIT_VALID_SESSIONS]
            fill = next((b for b in window
                         if b["low"] <= p["entry_limit"]), None)
            if fill:
                p["status"] = "open"
                p["fill_date"] = fill["date"]
            elif len(after) >= LIMIT_VALID_SESSIONS:
                p["status"] = "closed"
                p["exit_reason"] = "limit_not_filled"
                continue
            else:
                continue
        if p["status"] == "open":
            held_bars = [b for b in bars if b["date"] >= p["fill_date"]]
            p["sessions_held"] = max(0, len(held_bars) - 1)
            reason = price = None
            for idx, b in enumerate(held_bars):
                if idx < DEMAT_SESSIONS:
                    continue
                if b["open"] <= p["stop"]:
                    reason, price = "stop_gap", b["open"]
                elif b["low"] <= p["stop"]:
                    reason, price = "stop", p["stop"]
                elif b["open"] >= p["target"]:
                    reason, price = "target_gap", b["open"]
                elif b["high"] >= p["target"]:
                    reason, price = "target", p["target"]
                elif idx >= p["variant_hold"]:
                    reason, price = "time_exit", b["close"]
                if reason:
                    p["exit_date"] = b["date"]
                    break
            if reason:
                p["status"] = "closed"
                p["exit_reason"] = reason
                p["exit_price"] = round(price, 2)
                p["return_pct"] = round(
                    (price / p["entry_limit"] - 1) * 100 - 0.94, 2)
                if p["exit_date"] == latest_date:
                    sells.append(dict(p))
    return positions, sells


def summarize_history(rows):
    """Closed-trade summary per hold variant from history rows."""
    out = []
    for hold in HOLDS:
        closed = [r for r in rows if r["variant_hold"] == hold
                   and r.get("status") == "closed"
                   and r.get("return_pct") is not None]
        wins = [r for r in closed if r["return_pct"] > 0]
        out.append({
            "variant_hold": hold, "closed": len(closed),
            "wins": len(wins), "losses": len(closed) - len(wins),
            "win_pct": round(len(wins) / len(closed) * 100, 1)
            if closed else None,
            "avg_pct": round(sum(r["return_pct"] for r in closed)
                             / len(closed), 2) if closed else None,
            "open": sum(1 for r in rows if r["variant_hold"] == hold
                        and r.get("status") in ("open", "pending")),
            "no_fill": sum(1 for r in rows if r["variant_hold"] == hold
                           and r.get("exit_reason") == "limit_not_filled"),
        })
    return out


def dedupe_history(rows):
    """Non-overlapping per symbol+variant: skip a signal that starts
    while an earlier accepted position for the same stock is still
    running (signal date <= its exit date, or it is still open)."""
    accepted, busy_until = [], {}
    for r in sorted(rows, key=lambda x: (x["signal_date"], x["symbol"],
                                         x["variant_hold"])):
        key = (r["symbol"], r["variant_hold"])
        until = busy_until.get(key)
        if until and r["signal_date"] <= until:
            continue
        accepted.append(r)
        busy_until[key] = r.get("exit_date") or "9999-12-31"
    return sorted(accepted, key=lambda x: (x["signal_date"], x["symbol"],
                                           x["variant_hold"]), reverse=True)


def resistance_warning(index_closes, rs_now, rs_5ago):
    """index_closes oldest first, ONE index series only.

    Sanity guard: a real index cannot have a 60-session high several
    times its last close. If the stored series looks mixed/corrupt
    (e.g. banking 673 vs high 5551), hide the numbers honestly
    instead of showing a wrong 231% distance.
    """
    closes = [float(c) for c in (index_closes or []) if c]
    if len(closes) < 20:
        return {"available": False,
                "note": "Banking index history not stored (or too "
                        "short); resistance check unavailable — "
                        "verify on chart."}
    window = closes[-60:]
    last = closes[-1]
    high60 = max(window)
    if min(window) <= 0 or high60 / min(window) > 1.6 or \
            high60 / last > 1.5:
        return {"available": False,
                "note": "Banking index series in the database looks "
                        "mixed/inconsistent, so the resistance check "
                        "is hidden rather than showing wrong numbers. "
                        "Verify banking resistance on the chart."}
    dist = (high60 / last - 1) * 100 if last else None
    weakening = (rs_now is not None and rs_5ago is not None
                 and rs_now < rs_5ago)
    near = dist is not None and dist <= 2.0
    warn = bool(near or weakening)
    if near and weakening:
        note = ("Banking index is near its 60-session high and sector "
                "relative strength is weakening — rotation risk is "
                "high; new BUY signals need extra caution.")
    elif near:
        note = ("Banking index is near its 60-session high "
                "(resistance zone) — breakouts can fail here.")
    elif weakening:
        note = ("Banking sector relative strength is weakening versus "
                "5 sessions ago — rotation may be starting.")
    else:
        note = "No banking resistance/RS-weakening warning today."
    return {"available": True, "index_close": round(last, 2),
            "high_60": round(high60, 2), "sessions": len(window),
            "distance_to_high_pct": round(dist, 2) if dist is not None else None,
            "rs_weakening": weakening, "warning": warn, "note": note}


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
            "close": float(r["close"]), "volume": int(r["volume"] or 0)})
    return companies, {cid: b[-520:] for cid, b in bars.items()}


def _sector_rs(companies, bars):
    """Sector median-return index RS20 percentile per sector (latest)."""
    by_sector_date = {}
    market_date = {}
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
    sec_idx = {}
    for s in sectors:
        sec_idx[s] = index_series(
            {d: statistics.median(by_sector_date[(s, d)])
             for d in dates if (s, d) in by_sector_date})

    def ret20(series, pos):
        if pos < 20:
            return None
        a, b = series[dates[pos - 20]], series[dates[pos]]
        return (b / a - 1) * 100 if a else None

    def snapshot(pos):
        m = ret20(mkt, pos)
        rs = {}
        for s in sectors:
            r = ret20(sec_idx[s], pos)
            if r is not None and m is not None:
                rs[s] = {"ret20": r, "rs20": r - m}
        ranked = sorted(rs, key=lambda s: rs[s]["rs20"])
        for i, s in enumerate(ranked):
            rs[s]["pctile"] = (i + 1) / len(ranked) if ranked else None
        return rs

    if len(dates) < 21:
        return {}, None, None, dates, {}
    now = snapshot(len(dates) - 1)
    ago = snapshot(len(dates) - 6) if len(dates) >= 26 else {}
    bank = next((s for s in sectors if is_commercial_bank(s)), None)
    # Snapshots for history signal dates (previous sessions, up to
    # HISTORY_MAX_SESSIONS before the latest date).
    start = max(20, len(dates) - 1 - HISTORY_MAX_SESSIONS)
    snapshots = {dates[pos]: snapshot(pos)
                 for pos in range(start, len(dates) - 1)}
    return now, (now.get(bank, {}).get("rs20") if bank else None), \
        (ago.get(bank, {}).get("rs20") if bank else None), dates, snapshots



def _contract_daily(bank_ids, min_date):
    """Per company per date: qty, trades, POC from floorsheet contracts.

    Bank stocks only, from min_date. Returns {cid: {date: {...}}}
    plus the sorted list of contract dates seen.
    """
    from collections import defaultdict
    from .models import FloorsheetContract
    per_day = {}
    levels = defaultdict(dict)
    rows = (FloorsheetContract.objects
            .filter(company_id__in=bank_ids, date__gte=min_date)
            .order_by("date")
            .values("company_id", "date", "quantity", "rate")
            .iterator(chunk_size=20000))
    for r in rows:
        d = r["date"].isoformat()
        key = (r["company_id"], d)
        day = per_day.get(key)
        if day is None:
            day = per_day[key] = {"qty": 0, "trades": 0, "poc": None}
        qty = int(r["quantity"] or 0)
        day["qty"] += qty
        day["trades"] += 1
        if r["rate"] is not None:
            rate = float(r["rate"])
            lv = levels[key]
            lv[rate] = lv.get(rate, 0) + qty
    daily, all_dates = {}, set()
    for (cid, d), day in per_day.items():
        lv = levels.get((cid, d), {})
        if lv:
            day["poc"] = max(lv, key=lv.get)
        daily.setdefault(cid, {})[d] = day
        all_dates.add(d)
    return daily, sorted(all_dates)


def _stats_asof(daily, cid, asof):
    """Median qty/trades (20 sessions) + median POC (15) as of a date.

    Requires a full 20 contract sessions up to that date; otherwise
    (None, None, None) so history never invents liquidity/POC.
    """
    days = sorted(d for d in daily.get(cid, {}) if d <= asof)[-20:]
    if len(days) < 20:
        return None, None, None
    qtys = [daily[cid][d]["qty"] for d in days]
    trades = [daily[cid][d]["trades"] for d in days]
    pocs = [daily[cid][d]["poc"] for d in days[-15:]
            if daily[cid][d]["poc"]]
    return (statistics.median(qtys), statistics.median(trades),
            statistics.median(pocs) if pocs else None)


def _banking_index_closes():
    """Closes of ONE banking index series only.

    Old bug: slug__icontains="bank" mixed several index series
    (banking ~673 with another series ~5551), giving a fake 231%
    distance to high. Now rows are grouped by slug, development-bank
    slugs are excluded, an exact banking slug is preferred, and the
    resistance sanity guard hides anything still inconsistent.
    """
    try:
        from .models import IndexDailyPrice
        rows = (IndexDailyPrice.objects.filter(slug__icontains="bank")
                .order_by("slug", "date")
                .values_list("slug", "date", "close"))
        by_slug = {}
        for slug, _date, close in rows:
            by_slug.setdefault((slug or "").strip().lower(), []).append(
                float(close))
    except Exception:
        return []
    candidates = {s: v for s, v in by_slug.items()
                  if "development" not in s and "dev" not in s.split("-")}
    if not candidates:
        return []
    preferred = ["banking", "banking-index", "commercial-banks",
                 "commercial-bank", "banks", "bank"]
    for name in preferred:
        if name in candidates:
            return candidates[name]
    # Fallback: the banking slug with the most rows (single series).
    return max(candidates.values(), key=len)


def _history(companies, bars, banks, snapshots, daily, dates, latest):
    """Previous BUY/SELL signals: run the exact rule on past dates.

    Signal dates are the previous sessions (up to ~1 year) for which
    sector-RS snapshots and a full 20 sessions of contract data
    exist. Each accepted (non-overlapping) signal is simulated with
    POC-limit fill, 3-session demat lock, stop before target and
    0.94% costs, so Alex can verify buy/sell dates and prices.
    """
    bars_by_symbol = {c.symbol: bars.get(c.id, []) for c in banks}
    evaluated, rows = [], []
    for signal_date in sorted(snapshots):
        sec_all = snapshots[signal_date]
        day_rows, any_stats = [], False
        for c in banks:
            bl = [b for b in bars.get(c.id, []) if b["date"] <= signal_date]
            if not bl or bl[-1]["date"] != signal_date:
                continue
            med_qty, med_trades, poc15 = _stats_asof(daily, c.id, signal_date)
            if med_qty is None:
                continue
            any_stats = True
            sec = sec_all.get((c.sector or "").strip(), {})
            plan = evaluate_candidate(bl, sec.get("ret20"),
                                      sec.get("pctile"), med_qty,
                                      med_trades, poc15)
            if plan:
                for hold in HOLDS:
                    day_rows.append({
                        "symbol": c.symbol, "variant_hold": hold,
                        "signal_date": signal_date,
                        "entry_limit": plan["entry_limit"],
                        "stop": plan["stop"], "target": plan["target"],
                        "status": "pending", "fill_date": None,
                        "sessions_held": 0})
        if any_stats:
            evaluated.append(signal_date)
            rows.extend(day_rows)
    rows, _sells = update_paper_positions(rows, bars_by_symbol, latest)
    for r in rows:
        r["buy_price"] = r["entry_limit"] if r.get("fill_date") else None
        r["buy_date"] = r.get("fill_date")
        r["sell_price"] = r.get("exit_price")
        r["sell_date"] = r.get("exit_date")
        r["result"] = ("WIN" if r.get("return_pct") is not None
                       and r["return_pct"] > 0 else
                       "LOSS" if r.get("return_pct") is not None else
                       "NO FILL" if r.get("exit_reason") == "limit_not_filled"
                       else "OPEN")
    rows = dedupe_history(rows)
    return {
        "rows": rows, "summary": summarize_history(rows),
        "evaluated_sessions": len(evaluated),
        "from_date": evaluated[0] if evaluated else None,
        "to_date": evaluated[-1] if evaluated else None,
        "note": ("Previous signals from the exact same rule, simulated "
                 "with POC-limit fill, 3-session demat lock and 0.94% "
                 "costs. Only dates with a full 20 sessions of "
                 "floorsheet contract data are evaluated, so the "
                 "history length depends on stored contracts "
                 "(currently about 75 trading days locally), not a "
                 "full year unless that data is backfilled. "
                 "Non-overlapping per stock. Paper only — verify "
                 "buy/sell prices on the chart."),
    }


def compute_payload():
    companies, bars = _load_bars()
    sector_rs, rs_now, rs_ago, dates, snapshots = _sector_rs(companies, bars)
    latest = dates[-1] if dates else None
    banks = [c for c in companies.values() if is_commercial_bank(c.sector)]
    # Contracts needed: 20 sessions before the first history date.
    hist_dates = sorted(snapshots)
    if hist_dates:
        pos = dates.index(hist_dates[0])
        min_date = dates[max(0, pos - 25)]
    else:
        min_date = dates[-25] if len(dates) >= 25 else (dates[0] if dates else None)
    daily, _contract_dates = ({}, [])
    if banks and min_date:
        daily, _contract_dates = _contract_daily([c.id for c in banks], min_date)
    candidates, checked = [], []
    for c in banks:
        bl = bars.get(c.id, [])
        med_qty, med_trades, poc15 = _stats_asof(daily, c.id, latest) \
            if latest else (None, None, None)
        sec = sector_rs.get((c.sector or "").strip(), {})
        plan = evaluate_candidate(bl, sec.get("ret20"), sec.get("pctile"),
                                  med_qty, med_trades, poc15)
        checked.append({"symbol": c.symbol,
                        "liquidity_ok": bool(med_qty and med_qty >= 50000
                                             and med_trades
                                             and med_trades >= 200),
                        "candidate": bool(plan)})
        if plan:
            candidates.append({"symbol": c.symbol, "name": c.name,
                               "signal": "BUY (paper)", **plan})
    candidates.sort(key=lambda r: r["symbol"])
    warning = resistance_warning(_banking_index_closes(), rs_now, rs_ago)
    history = _history(companies, bars, banks, snapshots, daily,
                       dates, latest) if banks else {
        "rows": [], "summary": summarize_history([]),
        "evaluated_sessions": 0, "from_date": None, "to_date": None,
        "note": "No Commercial Bank data stored."}
    return {
        "as_of": latest, "sector": "Commercial Banks",
        "candidates": candidates, "checked_banks": checked,
        "banking_warning": warning, "history": history,
        "sector_rs20": round(rs_now, 2) if rs_now is not None else None,
        "backtest_stats": BACKTEST_STATS, "honesty_note": HONESTY_NOTE,
        "empty_note": (None if candidates else
                       "No BUY candidate today. The rule is strict; "
                       "an empty list is a valid result — do not "
                       "force a trade."),
    }


def refresh_banking_rs(progress=None):
    from .models import PrecomputedSnapshot
    if progress:
        progress("Computing Banking Sector RS snapshot...")
    payload = compute_payload()
    companies, bars = _load_bars()
    bars_by_symbol = {companies[cid].symbol: bl
                      for cid, bl in bars.items() if cid in companies}
    snap = PrecomputedSnapshot.objects.filter(key=PAPER_KEY).first()
    positions = ((snap.payload or {}).get("positions", []) if snap else [])
    known = {(p["symbol"], p["signal_date"], p["variant_hold"])
             for p in positions}
    for cand in payload["candidates"]:
        for hold in HOLDS:
            key = (cand["symbol"], payload["as_of"], hold)
            if key not in known:
                positions.append({
                    "symbol": cand["symbol"], "variant_hold": hold,
                    "signal_date": payload["as_of"],
                    "entry_limit": cand["entry_limit"],
                    "stop": cand["stop"], "target": cand["target"],
                    "status": "pending", "fill_date": None,
                    "sessions_held": 0})
    positions, sells = update_paper_positions(
        positions, bars_by_symbol, payload["as_of"])
    payload["paper_positions"] = [p for p in positions
                                  if p["status"] in ("pending", "open")]
    payload["sell_signals"] = sells
    payload["closed_paper"] = [p for p in positions
                               if p["status"] == "closed"][-20:]
    PrecomputedSnapshot.objects.update_or_create(
        key=PAPER_KEY,
        defaults={"fingerprint": "banking-rs-paper-v1",
                  "payload": {"positions": positions,
                              "as_of": payload["as_of"]}})
    PrecomputedSnapshot.objects.update_or_create(
        key=SNAPSHOT_KEY,
        defaults={"fingerprint": payload["as_of"] or "none",
                  "payload": payload})
    if progress:
        progress(f"Banking RS ready: {len(payload['candidates'])} BUY "
                 f"candidate(s), {len(sells)} SELL signal(s), "
                 f"as of {payload['as_of']}.")
    return payload


def get_payload():
    from .models import PrecomputedSnapshot
    row = PrecomputedSnapshot.objects.filter(key=SNAPSHOT_KEY).first()
    if row and row.payload:
        return row.payload
    return refresh_banking_rs()
