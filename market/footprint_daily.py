"""Daily Candle Footprint: decision analysis from floorsheet contracts.

For one trading day, every stock with stored contract-level floorsheet
rows is analysed from its footprint (tick-rule buying/selling per price
level) plus its daily candle. Pure scoring functions stay unit-testable;
DB access is batched (one contract query, one price query, one recent
volume query) so the page never runs per-stock heavy scans.

Accuracy honesty: no win-rate is claimed until enough contract history
exists to backtest. See backtest_footprint() and the
backtest_daily_footprint management command.
"""

from datetime import timedelta

from django.db.models import Max

from .charts import aggregate_footprint
from .models import Company, DailyPrice, FloorsheetContract, PrecomputedSnapshot
from .scanner import is_ordinary_share

MIN_TRADES = 20
MIN_QTY = 500
BACKTEST_MIN_DAYS = 10
BACKTEST_MIN_SIGNALS = 20

ACCURACY_NOTE = (
    "Accuracy: not enough history yet — backtest pending, "
    "do not trade on this alone."
)
DISCLAIMER = (
    "After-close analysis only. Buying/selling is classified by the tick "
    "rule from floorsheet contracts, not exchange tick data. No profit "
    "is guaranteed. Backtest and paper trade before real money."
)


def _absorption(levels, candle):
    """Volume concentrated at one end of the range, close at the other."""
    if not candle or candle["high"] <= candle["low"]:
        return None, 0.0, 0.0
    rng = candle["high"] - candle["low"]
    low_zone = candle["low"] + rng / 3
    high_zone = candle["high"] - rng / 3
    total = sum(l["total_qty"] for l in levels) or 1
    low_share = sum(l["total_qty"] for l in levels if l["rate"] <= low_zone) / total
    high_share = sum(l["total_qty"] for l in levels if l["rate"] >= high_zone) / total
    close_pos = (candle["close"] - candle["low"]) / rng
    if low_share >= 0.35 and close_pos >= 0.55:
        return "Buying absorption at lows", low_share, high_share
    if high_share >= 0.35 and close_pos <= 0.45:
        return "Selling absorption at highs", low_share, high_share
    return None, low_share, high_share


def analyze_stock(levels, candle, volume_ratio=None):
    """Score one stock's footprint + candle. Returns decision dict."""
    total_buying = sum(l["buying_qty"] for l in levels)
    total_selling = sum(l["selling_qty"] for l in levels)
    total_qty = total_buying + total_selling
    trades = sum(l["trades"] for l in levels)
    delta = total_buying - total_selling
    delta_pct = round(delta / total_qty * 100, 1) if total_qty else 0.0
    buy_pct = round(total_buying / total_qty * 100, 1) if total_qty else 50.0
    poc_level = max(levels, key=lambda l: l["total_qty"]) if levels else None
    poc = poc_level["rate"] if poc_level else None

    score = 50.0
    reasons = []

    # Delta pressure: main signal, +-25.
    score += max(-25, min(25, delta_pct * 0.8))
    if delta_pct >= 15:
        reasons.append(f"Strong buying pressure: delta +{delta_pct}% of volume")
    elif delta_pct >= 5:
        reasons.append(f"Buying pressure: delta +{delta_pct}% of volume")
    elif delta_pct <= -15:
        reasons.append(f"Strong selling pressure: delta {delta_pct}% of volume")
    elif delta_pct <= -5:
        reasons.append(f"Selling pressure: delta {delta_pct}% of volume")
    else:
        reasons.append(f"Balanced flow: delta {delta_pct}% of volume")

    close = candle["close"] if candle else None
    if candle and candle["open"]:
        body_pct = (candle["close"] - candle["open"]) / candle["open"] * 100
        score += max(-10, min(10, body_pct * 3))
        if body_pct >= 1:
            reasons.append(f"Green candle body +{body_pct:.1f}%")
        elif body_pct <= -1:
            reasons.append(f"Red candle body {body_pct:.1f}%")
        rng = candle["high"] - candle["low"]
        if rng > 0:
            close_pos = (candle["close"] - candle["low"]) / rng
            if close_pos >= 0.75:
                score += 5
                reasons.append("Closed near day high")
            elif close_pos <= 0.25:
                score -= 5
                reasons.append("Closed near day low")

    if poc and close:
        vs_poc = (close - poc) / poc * 100
        score += max(-10, min(10, vs_poc * 4))
        if vs_poc >= 0.5:
            reasons.append(f"Close {vs_poc:.1f}% above POC {poc:,.1f} (value accepted higher)")
        elif vs_poc <= -0.5:
            reasons.append(f"Close {abs(vs_poc):.1f}% below POC {poc:,.1f} (value accepted lower)")

    absorption, low_share, high_share = _absorption(levels, candle)
    if absorption == "Buying absorption at lows":
        score += 10
        reasons.append(
            f"Buying absorption: {low_share * 100:.0f}% volume at lows, close recovered")
    elif absorption == "Selling absorption at highs":
        score -= 10
        reasons.append(
            f"Selling absorption: {high_share * 100:.0f}% volume at highs, close rejected")

    if volume_ratio:
        if volume_ratio >= 1.5 and delta_pct > 0:
            score += 5
            reasons.append(f"Volume {volume_ratio:.1f}x recent average confirms buying")
        elif volume_ratio >= 1.5 and delta_pct < 0:
            score -= 5
            reasons.append(f"Volume {volume_ratio:.1f}x recent average confirms selling")
        elif volume_ratio < 0.5:
            reasons.append(f"Low volume {volume_ratio:.1f}x recent average — weak signal")

    score = max(0, min(100, round(score)))
    liquid = trades >= MIN_TRADES and total_qty >= MIN_QTY
    if not liquid:
        reasons.append(f"Low liquidity ({trades} trades) — decision capped at Watch")

    if score >= 75:
        decision = "Strong Buy Setup"
    elif score >= 62:
        decision = "Buy Setup"
    elif score >= 45:
        decision = "Watch"
    elif score >= 32:
        decision = "Avoid"
    else:
        decision = "Strong Avoid"
    if not liquid and decision in ("Strong Buy Setup", "Buy Setup"):
        decision = "Watch"

    entry = stop = target = None
    if decision in ("Strong Buy Setup", "Buy Setup") and close:
        entry = round(close, 2)
        anchor = min(poc, candle["low"]) if poc and candle else (poc or close)
        stop = round(anchor * 0.98, 2)
        target = round(max(candle["high"] * 1.05, close * 1.08), 2) if candle \
            else round(close * 1.08, 2)

    return {
        "score": score, "decision": decision, "reasons": reasons,
        "total_buying": total_buying, "total_selling": total_selling,
        "total_qty": total_qty, "trades": trades,
        "delta": delta, "delta_pct": delta_pct, "buy_pct": buy_pct,
        "sell_pct": round(100 - buy_pct, 1),
        "poc": poc, "close": close,
        "close_vs_poc_pct": round((close - poc) / poc * 100, 2)
        if poc and close else None,
        "absorption": absorption,
        "volume_ratio": round(volume_ratio, 2) if volume_ratio else None,
        "entry": entry, "stop": stop, "target": target,
    }


def latest_contract_date():
    return FloorsheetContract.objects.aggregate(d=Max("date"))["d"]


def contract_dates(limit=None):
    dates = list(
        FloorsheetContract.objects.order_by("-date")
        .values_list("date", flat=True).distinct()
    )
    return dates[:limit] if limit else dates


def _ordinary_companies():
    """Ordinary shares only: no mutual funds, debentures, promoter
    shares or bonds (same exclusion as scanner/near pages)."""
    return {
        c.id: c for c in Company.objects.all()
        if is_ordinary_share(c) and "mutual" not in (c.sector or "").lower()
    }


def analyze_day(day):
    """Decision rows for every ordinary stock with contract data on `day`."""
    companies = _ordinary_companies()
    trades_by_company = {}
    rows = (
        FloorsheetContract.objects.filter(
            date=day, rate__isnull=False, company_id__in=companies)
        .order_by("company_id", "id")
        .values_list("company_id", "rate", "quantity")
    )
    for company_id, rate, quantity in rows.iterator(chunk_size=5000):
        trades_by_company.setdefault(company_id, []).append((rate, quantity))
    if not trades_by_company:
        return []

    prices = {
        p.company_id: p
        for p in DailyPrice.objects.filter(date=day, company_id__in=trades_by_company)
    }
    # Fallback: some symbols traded (contracts exist) but have no candle
    # stored exactly on the contract day (import gap / new listing).
    # Use their latest candle on/before that day so Close, Close vs POC,
    # Volume vs Avg and Entry/Stop/Target are not blank dashes. The
    # candle date is reported in the row/reasons, never hidden.
    missing_ids = [cid for cid in trades_by_company if cid not in prices]
    if missing_ids:
        fallback_rows = (
            DailyPrice.objects.filter(
                company_id__in=missing_ids,
                date__lte=day, date__gte=day - timedelta(days=60))
            .order_by("company_id", "-date")
        )
        for p in fallback_rows.iterator(chunk_size=5000):
            prices.setdefault(p.company_id, p)
    # Recent volume average: one batched query, last 20 sessions before day.
    recent_volumes = {}
    vol_rows = (
        DailyPrice.objects.filter(
            company_id__in=trades_by_company,
            date__lt=day, date__gte=day - timedelta(days=45))
        .order_by("company_id", "date")
        .values_list("company_id", "volume")
    )
    for company_id, volume in vol_rows.iterator(chunk_size=5000):
        recent_volumes.setdefault(company_id, []).append(volume or 0)

    results = []
    for company_id, trades in trades_by_company.items():
        company = companies.get(company_id)
        if not company:
            continue
        price = prices.get(company_id)
        candle = None
        if price:
            candle = {"open": float(price.open), "high": float(price.high),
                      "low": float(price.low), "close": float(price.close),
                      "volume": int(price.volume or 0)}
        levels = aggregate_footprint(
            trades, day_open=price.open if price else None)
        volume_ratio = None
        past = recent_volumes.get(company_id, [])[-20:]
        if past and sum(past) > 0:
            # Exact-day candle volume when stored; otherwise today's
            # contract quantity (real traded qty) vs the average.
            today_volume = candle["volume"] if price and price.date == day \
                else sum(qty for _, qty in trades)
            if today_volume:
                volume_ratio = today_volume / (sum(past) / len(past))
        row = analyze_stock(levels, candle, volume_ratio)
        if price and price.date != day:
            row["reasons"].append(
                f"No candle stored on {day.isoformat()} — close/entry "
                f"from latest stored candle {price.date.isoformat()}")
        elif not price:
            row["reasons"].append(
                "No stored candle price on or before the contract day — "
                "close/entry unavailable")
        row.update({"symbol": company.symbol, "name": company.name,
                    "sector": company.sector,
                    "price_date": price.date.isoformat() if price else None})
        results.append(row)
    results.sort(key=lambda r: -r["score"])
    return results


def backtest_footprint(max_days=30):
    """Win rate of Buy signals on past contract days.

    For each past day with contract data, Buy Setup / Strong Buy Setup
    signals are checked against next-day and 5-day close returns.
    Returns honest counts; callers must not quote a win rate when
    signals are too few.
    """
    dates = contract_dates(limit=max_days + 1)
    signal_days = dates[1:]  # exclude latest: no future candle yet
    signals = []
    for day in signal_days:
        for row in analyze_day(day):
            if row["decision"] in ("Buy Setup", "Strong Buy Setup") and row["close"]:
                signals.append((day, row))
    if not signals:
        return {"contract_days": len(dates), "signals": 0,
                "next_day_win_rate": None, "five_day_win_rate": None,
                "avg_next_day_pct": None, "avg_five_day_pct": None}

    symbols = {row["symbol"] for _, row in signals}
    future = {}
    price_rows = (
        DailyPrice.objects.filter(company__symbol__in=symbols,
                                  date__gt=min(d for d, _ in signals))
        .order_by("company__symbol", "date")
        .values_list("company__symbol", "date", "close")
    )
    for symbol, date, close in price_rows.iterator(chunk_size=5000):
        future.setdefault(symbol, []).append((date, float(close)))

    next_returns, five_returns = [], []
    for day, row in signals:
        ahead = [c for d, c in future.get(row["symbol"], []) if d > day]
        if ahead:
            next_returns.append((ahead[0] - row["close"]) / row["close"] * 100)
        if len(ahead) >= 5:
            five_returns.append((ahead[4] - row["close"]) / row["close"] * 100)

    def stats(returns):
        if not returns:
            return None, None
        wins = sum(1 for r in returns if r > 0)
        return round(wins / len(returns) * 100, 1), round(
            sum(returns) / len(returns), 2)

    next_win, next_avg = stats(next_returns)
    five_win, five_avg = stats(five_returns)
    return {
        "contract_days": len(dates), "signals": len(signals),
        "next_day_samples": len(next_returns),
        "five_day_samples": len(five_returns),
        "next_day_win_rate": next_win, "five_day_win_rate": five_win,
        "avg_next_day_pct": next_avg, "avg_five_day_pct": five_avg,
    }


def accuracy_summary():
    """Honest accuracy text for the page; never invents a win rate."""
    days = FloorsheetContract.objects.values("date").distinct().count()
    if days < BACKTEST_MIN_DAYS:
        return {"contract_days": days, "note": ACCURACY_NOTE, "backtest": None}
    result = backtest_footprint()
    if result["signals"] < BACKTEST_MIN_SIGNALS:
        return {"contract_days": days, "note": ACCURACY_NOTE, "backtest": result}
    note = (
        f"Backtest on {result['signals']} past Buy signals: "
        f"next-day win rate {result['next_day_win_rate']}% "
        f"(avg {result['avg_next_day_pct']}%), "
        f"5-day win rate {result['five_day_win_rate']}% "
        f"(avg {result['avg_five_day_pct']}%). Past results do not "
        f"guarantee future returns."
    )
    return {"contract_days": days, "note": note, "backtest": result}


MULTI_DAY_WINDOW = 10


def _decision_for(score, liquid=True):
    if score >= 75:
        decision = "Strong Buy Setup"
    elif score >= 62:
        decision = "Buy Setup"
    elif score >= 45:
        decision = "Watch"
    elif score >= 32:
        decision = "Avoid"
    else:
        decision = "Strong Avoid"
    if not liquid and decision in ("Strong Buy Setup", "Buy Setup"):
        decision = "Watch"
    return decision


def combine_multi_day(day_rows):
    """Combine per-day analyze_stock rows (oldest first) into one row.

    Score = 55% latest day + 45% multi-day trend score. Trend score
    uses cumulative delta, delta trend (recent half vs older half),
    POC migration, repeated absorption and positive-delta day ratio.
    """
    latest = dict(day_rows[-1])
    days_used = len(day_rows)
    total_buying = sum(r["total_buying"] for r in day_rows)
    total_selling = sum(r["total_selling"] for r in day_rows)
    total_qty = total_buying + total_selling
    cum_delta = total_buying - total_selling
    cum_delta_pct = round(cum_delta / total_qty * 100, 1) if total_qty else 0.0
    positive_days = sum(1 for r in day_rows if r["delta"] > 0)
    buy_abs_days = sum(1 for r in day_rows
                       if r["absorption"] == "Buying absorption at lows")
    sell_abs_days = sum(1 for r in day_rows
                        if r["absorption"] == "Selling absorption at highs")
    pocs = [r["poc"] for r in day_rows if r["poc"]]
    poc_migration_pct = (round((pocs[-1] - pocs[0]) / pocs[0] * 100, 2)
                         if len(pocs) >= 2 and pocs[0] else None)
    half = max(1, days_used // 2)
    older = day_rows[:-half] if days_used > 1 else []
    recent = day_rows[-half:]
    def _avg_delta_pct(rows):
        qty = sum(r["total_qty"] for r in rows)
        return (sum(r["delta"] for r in rows) / qty * 100) if qty else 0.0
    delta_trend = round(_avg_delta_pct(recent) - _avg_delta_pct(older), 1) \
        if older else 0.0

    trend_score = 50.0
    trend_score += max(-25, min(25, cum_delta_pct * 0.8))
    trend_score += max(-10, min(10, delta_trend * 0.5))
    if poc_migration_pct is not None:
        trend_score += max(-8, min(8, poc_migration_pct * 2))
    trend_score += min(8, buy_abs_days * 4) - min(8, sell_abs_days * 4)
    if days_used >= 3:
        trend_score += (positive_days / days_used - 0.5) * 16
    trend_score = max(0, min(100, trend_score))

    reasons = list(latest["reasons"])
    if days_used == 1:
        reasons.append("Only 1 of 10 footprint days available — "
                       "multi-day trend not active yet")
        combined = latest["score"]
    else:
        combined = round(latest["score"] * 0.55 + trend_score * 0.45)
        reasons.append(
            f"{days_used}-day cumulative delta {cum_delta_pct:+.1f}% "
            f"({positive_days}/{days_used} days buying-dominant)")
        if delta_trend >= 5:
            reasons.append("Buying pressure increasing over recent days")
        elif delta_trend <= -5:
            reasons.append("Buying pressure decreasing / selling increasing")
        if poc_migration_pct is not None and abs(poc_migration_pct) >= 1:
            direction = "rising" if poc_migration_pct > 0 else "falling"
            reasons.append(
                f"POC {direction} {abs(poc_migration_pct):.1f}% over "
                f"{days_used} days (value migrating {direction})")
        if buy_abs_days >= 2:
            reasons.append(f"Repeated buying absorption on {buy_abs_days} days")
        if sell_abs_days >= 2:
            reasons.append(f"Repeated selling absorption on {sell_abs_days} days")

    liquid = not any("Low liquidity" in r for r in latest["reasons"])
    decision = _decision_for(combined, liquid)
    latest.update({
        "score": combined, "decision": decision, "reasons": reasons,
        "latest_day_score": day_rows[-1]["score"],
        "trend_score": round(trend_score),
        "days_used": days_used,
        "cum_delta": cum_delta, "cum_delta_pct": cum_delta_pct,
        "positive_days": positive_days,
        "delta_trend": delta_trend,
        "poc_migration_pct": poc_migration_pct,
        "buy_absorption_days": buy_abs_days,
        "sell_absorption_days": sell_abs_days,
    })
    if decision not in ("Strong Buy Setup", "Buy Setup"):
        latest["entry"] = latest["stop"] = latest["target"] = None
    return latest


def analyze_multi_day(window=MULTI_DAY_WINDOW):
    """Decision rows combining up to `window` latest contract days.

    Returns (rows, days_available, window). Stocks need data on the
    latest day; older days strengthen/weaken the decision.
    """
    dates = contract_dates(limit=window)  # newest first
    if not dates:
        return [], 0, window
    per_symbol = {}
    latest_day_symbols = set()
    for day in reversed(dates):  # oldest first
        for row in analyze_day(day):
            per_symbol.setdefault(row["symbol"], []).append(row)
            if day == dates[0]:
                latest_day_symbols.add(row["symbol"])
    rows = [combine_multi_day(day_rows)
            for symbol, day_rows in per_symbol.items()
            if symbol in latest_day_symbols]
    rows.sort(key=lambda r: -r["score"])
    return rows, len(dates), window


SNAPSHOT_KEY = "daily-footprint-v2"


def _snapshot_fingerprint():
    """Cheap staleness check: latest contract date + newest row id.

    One aggregate query over indexed columns. Any new contract import
    (daily_update or backfill, any day) changes max id, so the stored
    snapshot is refreshed exactly once after new data arrives.
    """
    agg = FloorsheetContract.objects.aggregate(d=Max("date"), i=Max("id"))
    return f"{agg['d']}:{agg['i']}"


def compute_snapshot_payload():
    """Heavy path: 10-day analysis + accuracy backtest. Run once."""
    day = latest_contract_date()
    rows, days_available, window = analyze_multi_day() if day else ([], 0, MULTI_DAY_WINDOW)
    return {
        "day": day.isoformat() if day else None,
        "rows": rows,
        "days_available": days_available,
        "window": window,
        "accuracy": accuracy_summary(),
    }


def refresh_snapshot():
    """Compute and store the Daily Footprint snapshot. Returns payload."""
    payload = compute_snapshot_payload()
    PrecomputedSnapshot.objects.update_or_create(
        key=SNAPSHOT_KEY,
        defaults={"fingerprint": _snapshot_fingerprint(), "payload": payload},
    )
    return payload


def get_snapshot():
    """Fast path for the page: read the stored snapshot row only.

    The heavy analysis (scanning ~10 days of contracts plus the
    accuracy backtest) runs once after new contract data arrives --
    in daily_update / backfill_footprint / precompute_footprint, or
    on the first page load if no fresh snapshot exists yet. Normal
    page loads are a single indexed row read.
    """
    fingerprint = _snapshot_fingerprint()
    row = PrecomputedSnapshot.objects.filter(key=SNAPSHOT_KEY).first()
    if row and row.fingerprint == fingerprint:
        return row.payload
    return refresh_snapshot()
