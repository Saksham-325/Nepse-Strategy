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


def resistance_warning(index_closes, rs_now, rs_5ago):
    """index_closes oldest first. Returns dict with warning flags."""
    if not index_closes:
        return {"available": False,
                "note": "Banking index history not stored; resistance "
                        "check unavailable — verify on chart."}
    last = index_closes[-1]
    high60 = max(index_closes[-60:])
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
            "high_60": round(high60, 2),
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
    return companies, {cid: b[-220:] for cid, b in bars.items()}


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
        return {}, None, None, dates
    now = snapshot(len(dates) - 1)
    ago = snapshot(len(dates) - 6) if len(dates) >= 26 else {}
    bank = next((s for s in sectors if is_commercial_bank(s)), None)
    return now, (now.get(bank, {}).get("rs20") if bank else None), \
        (ago.get(bank, {}).get("rs20") if bank else None), dates


def _contract_stats(bank_ids):
    """Median qty/trades 20 sessions + median daily POC 15, per company."""
    from collections import defaultdict
    from .models import FloorsheetContract
    per_day = defaultdict(lambda: {"qty": 0, "trades": 0, "levels": {}})
    rows = (FloorsheetContract.objects.filter(company_id__in=bank_ids)
            .order_by("-date")
            .values("company_id", "date", "quantity", "rate")[:400000])
    seen_dates = defaultdict(set)
    for r in rows:
        key = (r["company_id"], r["date"].isoformat())
        if len(seen_dates[r["company_id"]]) >= 20 and \
                key[1] not in seen_dates[r["company_id"]]:
            continue
        seen_dates[r["company_id"]].add(key[1])
        d = per_day[key]
        d["qty"] += int(r["quantity"] or 0)
        d["trades"] += 1
        if r["rate"] is not None:
            rate = float(r["rate"])
            d["levels"][rate] = d["levels"].get(rate, 0) + int(r["quantity"] or 0)
    stats = {}
    for cid in bank_ids:
        days = sorted([k for k in per_day if k[0] == cid],
                      key=lambda k: k[1])[-20:]
        if not days:
            stats[cid] = (None, None, None)
            continue
        qtys = [per_day[k]["qty"] for k in days]
        trades = [per_day[k]["trades"] for k in days]
        pocs = []
        for k in days[-15:]:
            levels = per_day[k]["levels"]
            if levels:
                pocs.append(max(levels, key=levels.get))
        stats[cid] = (statistics.median(qtys), statistics.median(trades),
                      statistics.median(pocs) if pocs else None)
    return stats


def _banking_index_closes():
    try:
        from .models import IndexDailyPrice
        rows = list(IndexDailyPrice.objects.filter(slug__icontains="bank")
                    .order_by("date").values_list("close", flat=True))
        return [float(c) for c in rows]
    except Exception:
        return []


def compute_payload():
    companies, bars = _load_bars()
    sector_rs, rs_now, rs_ago, dates = _sector_rs(companies, bars)
    latest = dates[-1] if dates else None
    banks = [c for c in companies.values() if is_commercial_bank(c.sector)]
    stats = _contract_stats([c.id for c in banks]) if banks else {}
    candidates, checked = [], []
    for c in banks:
        bl = bars.get(c.id, [])
        med_qty, med_trades, poc15 = stats.get(c.id, (None, None, None))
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
    return {
        "as_of": latest, "sector": "Commercial Banks",
        "candidates": candidates, "checked_banks": checked,
        "banking_warning": warning,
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
