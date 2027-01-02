"""Strategy Signals — high-return YouTube concepts, PAPER ONLY.

Six strategies from the 2026-12-31 NEPSE backtests
(NEPSE-All-Concepts / NEPSE-Flexible-Hold reports), exact rules:

1. Top-Down Combined: breadth >=40% above SMA50, sector RS20 top
   quartile & >0, stock ret20 > sector & >0, EMA20>EMA50, weekly
   proxy (close>EMA50, EMA50 rising vs 5 ago, close>close 25 ago),
   EMA20 pullback, AOI (close<=POC15*1.03 or Fib 50-61.8% of
   60-session swing), green upper-half confirmation. POC-limit.
   Hold20: n=10, win 80.0%, avg +3.74% (all banks, regime-selected).
2. Footprint Combo: EMA20>EMA50, 10d cumulative delta %>0,
   latest delta >0, close 0-2% above POC15. POC-limit.
   Hold20: n=31, win 80.6%, avg +3.01%.
3. Sector RS + EMA20 pullback. POC-limit.
   Hold20: n=26, win 73.1%, avg +2.95%.
4. SMC Fib50: top-30 median-turnover watchlist, EMA20>EMA50,
   green upper-half, BOS within prior 15 sessions, pullback held
   at Fib50 of impulse leg. Entry limit = Fib50.
   Hold20: n=24, win 70.8%, avg +2.56%.
5. S/R Role Reversal: resistance = max high sessions -40..-11,
   close above it in -10..-3, retest held today, green. POC-limit.
   Hold20: n=23, win 65.2%, avg +1.57%.
6. Weekly EMA+MACD (secondary): completed-week EMA10>20>50,
   weekly MACD>0, weekly close>EMA20w, daily EMA20 continuation.
   POC-limit. Hold20: n=50, win 60.0%, avg +0.85%.

Common: liquidity 20-session median qty>=50k and trades>=200
(floorsheet contracts; SMC also top-30 turnover), limit valid
3 sessions, no chase; stop min(10d swing low*0.995,
entry-1.5ATR), risk cap 6% (skipped above), floor 2%; target
1.5R; flexible exit max 20 sessions (target/stop early, else
session-20 close); 3-session demat lock; stop before target;
gap exits at open; costs 0.94%. Non-overlapping per
symbol+strategy; sector cap max 2 open per sector per strategy.

Honesty: PAPER ONLY, not proven, no profit guaranteed. Small
samples; Commercial Banks drove most profit in Nov-Dec 2026
rotation. Paper-confirm 4-6 weeks / 30+ new signals.
Paper Tracking page is untouched and keeps working separately.
"""

import statistics

SNAPSHOT_KEY = "strategy-signals-youtube-v1"
RECORDS_KEY = "strategy-signals-youtube-records-v1"
MAX_HOLD = 20
DEMAT_SESSIONS = 3
LIMIT_VALID_SESSIONS = 3
COST_PCT = 0.94
SECTOR_CAP = 2
HISTORY_SESSIONS = 90

STRATEGIES = [
    {"rank": 1, "key": "top_down", "slug": "top-down-combined", "name": "Top-Down Combined (Breadth + Sector RS + AOI)",
     "backtest": {"trades": 10, "win_pct": 80.0, "avg_pct": 3.74, "pf": 6.53,
                  "note": "Hold-20 backtest, after costs. Only 10 trades, all Commercial Banks, zero train trades - regime-selected, not proven."}},
    {"rank": 2, "key": "footprint_combo", "slug": "footprint-combo", "name": "Footprint Combo",
     "backtest": {"trades": 31, "win_pct": 80.6, "avg_pct": 3.01, "pf": 4.24,
                  "note": "Hold-20 backtest Aug-Dec 2026, after costs. Banks + Hydro; small sample."}},
    {"rank": 3, "key": "sector_rs_ema20", "slug": "sector-rs-ema20", "name": "Sector RS + EMA20 Pullback",
     "backtest": {"trades": 26, "win_pct": 73.1, "avg_pct": 2.95, "pf": 3.30,
                  "note": "Hold-20 backtest, after costs. About 90% Commercial Banks; rotation risk."}},
    {"rank": 4, "key": "smc_fib50", "slug": "smc-fib50", "name": "SMC Fib50 Pullback (Top Turnover)",
     "backtest": {"trades": 24, "win_pct": 70.8, "avg_pct": 2.56, "pf": 2.43,
                  "note": "Hold-20 backtest, after costs. Entry limit at Fibonacci 50% of impulse leg."}},
    {"rank": 5, "key": "sr_role_reversal", "slug": "sr-role-reversal", "name": "S/R Role Reversal",
     "backtest": {"trades": 23, "win_pct": 65.2, "avg_pct": 1.57, "pf": 1.64,
                  "note": "Hold-20 backtest, after costs. Broken resistance retested as support."}},
    {"rank": 6, "key": "weekly_ema_macd", "slug": "weekly-ema-macd", "name": "Weekly EMA + MACD (Secondary)",
     "backtest": {"trades": 50, "win_pct": 60.0, "avg_pct": 0.85, "pf": 1.33,
                  "note": "Hold-20 backtest, after costs. Secondary confirmation strategy, weaker edge."}},
]
HONESTY_NOTE = (
    "Paper only - not proven, no profit is guaranteed. These are the "
    "highest-return YouTube concepts from the 2026-12-31 NEPSE "
    "backtests (hold 20 sessions, after 0.94% costs), but samples "
    "are small (10-50 trades) and Commercial Banks drove most of "
    "the profit during the Nov-Dec 2026 sector rotation. An empty "
    "BUY list is a valid result - do not force a trade. Paper-"
    "confirm on new data for 4-6 weeks / 30+ new signals before "
    "any real money. Sector cap: max 2 open per sector/strategy.")


STRATEGY_SLUGS = {s["slug"]: s for s in STRATEGIES}


def strategy_by_slug(slug):
    """Return strategy dict for URL slug, or None."""
    return STRATEGY_SLUGS.get(slug)


def enrich_payload(payload):
    """Add slug to strategies in old snapshots that lack it."""
    by_key = {s["key"]: s for s in STRATEGIES}
    for s in (payload or {}).get("strategies", []):
        base = by_key.get(s.get("key"))
        if base:
            s.setdefault("slug", base["slug"])
            s.setdefault("rank", base["rank"])
            s.setdefault("name", base["name"])
    return payload


def get_strategy_payload(slug):
    """Payload for one strategy detail page, or None if unknown slug."""
    strat = strategy_by_slug(slug)
    if strat is None:
        return None
    payload = enrich_payload(get_payload())
    for s in payload.get("strategies", []):
        if s.get("slug") == slug or s.get("key") == strat["key"]:
            return {"as_of": payload.get("as_of"),
                    "max_hold": payload.get("max_hold", MAX_HOLD),
                    "honesty_note": payload.get("honesty_note", HONESTY_NOTE),
                    "strategy": s,
                    "all_strategies": payload.get("strategies", [])}
    # Snapshot missing this strategy: honest empty detail.
    empty = {**strat, "candidates": [], "open_positions": [],
             "sell_signals": [], "closed": [],
             "summary": {"closed": 0, "win_pct": None, "avg_pct": None,
                         "pf": None, "open": 0, "pending": 0, "no_fill": 0},
             "empty_note": "No BUY candidate today. Run precompute_youtube_strategies after daily_update."}
    return {"as_of": payload.get("as_of"), "max_hold": MAX_HOLD,
            "honesty_note": HONESTY_NOTE, "strategy": empty,
            "all_strategies": payload.get("strategies", [])}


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


def _green_upper_half(bar):
    rng = bar["high"] - bar["low"]
    return bar["close"] > bar["open"] and rng > 0 and \
        (bar["close"] - bar["low"]) >= 0.5 * rng


def _sector_leader(sector, closes):
    if not sector or sector.get("pctile") is None or sector["pctile"] < 0.75:
        return None
    if sector.get("rs20") is None or sector["rs20"] <= 0:
        return None
    if sector.get("ret20") is None or not closes[-21]:
        return None
    ret20 = (closes[-1] / closes[-21] - 1) * 100
    if ret20 <= sector["ret20"] or ret20 <= 0:
        return None
    return ret20


def _ema20_pullback(bars, e20):
    last = bars[-1]
    touched = any(bars[i]["low"] <= e20[i] * 1.02
                  for i in range(len(bars) - 3, len(bars)))
    return touched and e20[-1] <= last["close"] <= e20[-1] * 1.03 \
        and last["close"] > last["open"]


def _weekly_ema_macd_ok(bars):
    """Completed ISO weeks only (current week excluded)."""
    import datetime as _dt
    weeks = {}
    for b in bars:
        d = _dt.date.fromisoformat(b["date"])
        weeks.setdefault(d.isocalendar()[:2], []).append(b)
    keys = sorted(weeks)
    if len(keys) < 27:
        return False
    closes = [weeks[k][-1]["close"] for k in keys[:-1]]  # completed
    if len(closes) < 26:
        return False
    e10, e20, e50 = ema(closes, 10), ema(closes, 20), ema(closes, 50)
    macd = ema(closes, 12)[-1] - ema(closes, 26)[-1]
    return e10[-1] > e20[-1] > e50[-1] and macd > 0 \
        and closes[-1] > e20[-1]


def _smc_fib50(bars):
    """BOS in prior 15 sessions; Fib50 of impulse leg; pullback held."""
    n = len(bars)
    bos = None
    for i in range(n - 15, n):
        if i < 20:
            continue
        prior_high = max(b["high"] for b in bars[i - 20:i])
        e20_i = ema([b["close"] for b in bars[:i + 1]], 20)[-1]
        if bars[i]["close"] > prior_high and bars[i]["close"] > e20_i:
            bos = i
    if bos is None:
        return None
    leg_low = min(b["low"] for b in bars[max(0, bos - 20):bos + 1])
    leg_high = max(b["high"] for b in bars[bos:])
    if leg_high <= leg_low:
        return None
    fib50 = (leg_low + leg_high) / 2
    last = bars[-1]
    if last["low"] <= fib50 * 1.02 and fib50 <= last["close"] <= fib50 * 1.04:
        return fib50
    return None


def _sr_role_reversal(bars):
    if len(bars) < 41:
        return None
    resistance = max(b["high"] for b in bars[-40:-10])
    broke = any(b["close"] > resistance for b in bars[-10:-2])
    last = bars[-1]
    if broke and last["low"] <= resistance * 1.015 \
            and resistance <= last["close"] <= resistance * 1.05 \
            and last["close"] > last["open"]:
        return resistance
    return None


def evaluate(strategy_key, bars, sector, stats, context=None):
    """Pure rule check. bars oldest-first up to signal date inclusive.

    sector: {ret20, rs20, pctile} or {} ; stats: {med_qty20,
    med_trades20, poc15, delta10_pct, latest_delta} (None = unknown,
    never invented). context: {breadth_pct, top_turnover}.
    Returns plan dict (with why) or None.
    """
    context = context or {}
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
    entry = None
    why = ""
    if strategy_key == "footprint_combo":
        if stats.get("delta10_pct") is None or stats["delta10_pct"] <= 0:
            return None
        if stats.get("latest_delta") is None or stats["latest_delta"] <= 0:
            return None
        dist = (last["close"] / poc15 - 1) * 100
        if not (0 <= dist <= 2):
            return None
        why = (f"EMA20>EMA50, 10d delta {stats['delta10_pct']:.1f}%, "
               f"latest delta positive, close {dist:.1f}% above POC15")
    elif strategy_key == "sector_rs_ema20":
        ret20 = _sector_leader(sector, closes)
        if ret20 is None or not _ema20_pullback(bars, e20):
            return None
        why = (f"Sector RS top quartile, stock +{ret20:.1f}% in 20d "
               f"beating sector, EMA20 pullback held, green close")
    elif strategy_key == "top_down":
        breadth = context.get("breadth_pct")
        if breadth is None or breadth < 40:
            return None
        ret20 = _sector_leader(sector, closes)
        if ret20 is None:
            return None
        if not (last["close"] > e50[-1] and e50[-1] > e50[-6]
                and last["close"] > closes[-26]):
            return None
        if not _ema20_pullback(bars, e20):
            return None
        swing = bars[-60:]
        hi = max(b["high"] for b in swing)
        lo = min(b["low"] for b in swing)
        fib_hi = hi - 0.5 * (hi - lo)
        fib_lo = hi - 0.618 * (hi - lo)
        aoi = last["close"] <= poc15 * 1.03 or fib_lo <= last["close"] <= fib_hi
        if not aoi or not _green_upper_half(last):
            return None
        why = (f"Breadth {breadth:.0f}% above SMA50, sector RS top "
               f"quartile, stock +{ret20:.1f}%/20d, weekly uptrend, "
               f"EMA20 pullback in AOI, green confirmation")
    elif strategy_key == "smc_fib50":
        if not context.get("top_turnover"):
            return None
        if not _green_upper_half(last):
            return None
        fib50 = _smc_fib50(bars)
        if fib50 is None:
            return None
        entry = fib50
        why = (f"Top-30 turnover, BOS in prior 15 sessions, pullback "
               f"held at Fib50 {fib50:.2f}, green upper-half close")
    elif strategy_key == "sr_role_reversal":
        resistance = _sr_role_reversal(bars)
        if resistance is None:
            return None
        why = (f"Resistance {resistance:.2f} broken, retested as "
               f"support and held, green close")
    elif strategy_key == "weekly_ema_macd":
        if not _weekly_ema_macd_ok(bars):
            return None
        touched = any(bars[i]["low"] <= e20[i] * 1.02
                      for i in range(len(bars) - 3, len(bars)))
        if not (touched and e20[-1] <= last["close"] <= e20[-1] * 1.03
                and e20[-1] > e20[-6] and last["close"] > last["open"]):
            return None
        why = ("Weekly EMA10>20>50, weekly MACD>0, daily EMA20 "
               "continuation pullback held, green close")
    else:
        return None
    if entry is None:
        entry = min(poc15, last["close"])
    plan = make_plan(bars, entry)
    if not plan:
        return None
    plan.update({"why": why, "close": round(last["close"], 2),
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
        levels, total_qty, delta, turnover = {}, 0, 0, 0.0
        prev_rate, sign = None, 0
        for _cid, _id, rate, qty in items:
            if prev_rate is not None:
                if rate > prev_rate:
                    sign = 1
                elif rate < prev_rate:
                    sign = -1
            delta += sign * qty
            total_qty += qty
            turnover += rate * qty
            levels[rate] = levels.get(rate, 0) + qty
            prev_rate = rate
        daily.setdefault(cid, {})[d] = {
            "qty": total_qty, "trades": len(items),
            "poc": max(levels, key=levels.get) if levels else None,
            "delta": delta, "turnover": turnover}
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
        "med_turnover20": statistics.median(
            [daily[cid][d].get("turnover", 0) for d in last20]),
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

    # Market breadth per eval date: % symbols above SMA50.
    breadth = {}
    for date in eval_dates:
        above = total = 0
        for bl in bars.values():
            upto = [b for b in bl if b["date"] <= date]
            if len(upto) >= 50 and upto[-1]["date"] == date:
                total += 1
                sma50 = sum(b["close"] for b in upto[-50:]) / 50
                if upto[-1]["close"] > sma50:
                    above += 1
        breadth[date] = above / total * 100 if total else None
    records, blocked = [], 0
    busy_until = {}  # (strategy, symbol) -> date string
    for date in eval_dates:
        snap = snapshots.get(date, {})
        # Top-30 by 20-session median turnover (SMC watchlist).
        turn = []
        for cid in cand_ids:
            st = _stats_asof(daily, cid, date)
            if st and st.get("med_turnover20"):
                turn.append((st["med_turnover20"], cid))
        top_turnover = {cid for _t, cid in
                        sorted(turn, reverse=True)[:30]}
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
                plan = evaluate(
                    skey, bl, snap.get(sector_name, {}), stats,
                    context={"breadth_pct": breadth.get(date),
                             "top_turnover": cid in top_turnover})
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


def refresh_strategy_signals(progress=None):
    from .models import PrecomputedSnapshot
    if progress:
        progress("Computing strategy signals (6 YouTube strategies, 20-session flexible hold)...")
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
        progress(f"Strategy signals ready: {buys} BUY candidate(s), "
                 f"{sells} SELL signal(s), as of {latest}.")
    return payload


def get_payload():
    from .models import PrecomputedSnapshot
    row = PrecomputedSnapshot.objects.filter(key=SNAPSHOT_KEY).first()
    if row and row.payload:
        return enrich_payload(row.payload)
    return enrich_payload(refresh_strategy_signals())
