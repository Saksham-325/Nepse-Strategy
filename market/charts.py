"""Charts section analysis: support/resistance zones, big-candle delta
estimate and floorsheet order-flow footprint.

Pure functions over daily candles (oldest first, dicts with
open/high/low/close/volume) so they stay fast and unit-testable.
The footprint reads stored FloorsheetContract rows only; when no
contract data exists it returns None instead of inventing numbers.
"""

from django.db.models import Count, Sum

PIVOT_WINDOW = 10
ZONE_TOLERANCE = 0.015
NEAR_ZONE = 0.03
BIG_BODY_MIN = 1.0
VOLUME_MULT = 1.5
MARKER_WINDOW = 90   # only label big candles in the most recent 90 candles
MARKER_MAX = 12      # hard cap so labels never clutter the chart


def _cluster(prices):
    zones = []
    for price in sorted(prices):
        if zones and abs(price - zones[-1]["price"]) / zones[-1]["price"] <= ZONE_TOLERANCE:
            zone = zones[-1]
            zone["price"] = (zone["price"] * zone["touches"] + price) / (zone["touches"] + 1)
            zone["touches"] += 1
        else:
            zones.append({"price": float(price), "touches": 1})
    for zone in zones:
        zone["price"] = round(zone["price"], 2)
        zone["strength"] = (
            "Strong" if zone["touches"] >= 3
            else "Medium" if zone["touches"] == 2
            else "Weak"
        )
    return zones


def support_resistance(candles):
    """Nearest clean zones only: up to 2 supports and 2 resistances."""
    if len(candles) < PIVOT_WINDOW * 2 + 1:
        return [], []
    highs, lows = [], []
    for i in range(PIVOT_WINDOW, len(candles) - PIVOT_WINDOW):
        window = candles[i - PIVOT_WINDOW:i + PIVOT_WINDOW + 1]
        if candles[i]["high"] == max(c["high"] for c in window):
            highs.append(candles[i]["high"])
        if candles[i]["low"] == min(c["low"] for c in window):
            lows.append(candles[i]["low"])
    last_close = candles[-1]["close"]
    supports = [z for z in _cluster(lows) if z["price"] < last_close]
    resistances = [z for z in _cluster(highs) if z["price"] > last_close]
    supports.sort(key=lambda z: -z["price"])
    resistances.sort(key=lambda z: z["price"])
    # Downtrend/uptrend: the most recent swing is not a confirmed pivot
    # yet (needs PIVOT_WINDOW candles after it), so a stock making new
    # lows can show resistance but no support. Fall back to the recent
    # range low/high so the nearest level always exists and is drawn.
    if not supports:
        recent_low = min(c["low"] for c in candles[-120:])
        if recent_low < last_close:
            supports = [{"price": round(float(recent_low), 2),
                         "touches": 1, "strength": "Weak"}]
    if not resistances:
        recent_high = max(c["high"] for c in candles[-120:])
        if recent_high > last_close:
            resistances = [{"price": round(float(recent_high), 2),
                            "touches": 1, "strength": "Weak"}]
    return supports[:2], resistances[:2]


def delta_estimate(candle):
    """Buy%/Sell% estimate from where the candle closed in its range."""
    rng = candle["high"] - candle["low"]
    if rng <= 0:
        return 50.0
    clv = ((candle["close"] - candle["low"]) - (candle["high"] - candle["close"])) / rng
    return round((1 + clv) / 2 * 100, 1)


def big_candle_markers(candles):
    """Markers for big-body, high-volume candles with delta labels."""
    markers = []
    start = max(20, len(candles) - MARKER_WINDOW)
    for i, candle in enumerate(candles):
        if i < start or not candle["open"]:
            continue
        body_pct = abs(candle["close"] - candle["open"]) / candle["open"] * 100
        avg_vol = sum(c["volume"] for c in candles[i - 20:i]) / 20
        if body_pct < BIG_BODY_MIN or not avg_vol or candle["volume"] < avg_vol * VOLUME_MULT:
            continue
        buy_pct = delta_estimate(candle)
        markers.append({
            "index": i,
            "date": candle["date"].isoformat(),
            "buy_pct": buy_pct,
            "sell_pct": round(100 - buy_pct, 1),
            "green": candle["close"] > candle["open"],
        })
    return markers[-MARKER_MAX:]


def chart_signal(candles, supports, resistances):
    """Decision wording for the signal table."""
    if not candles:
        return {"signal": "No Data", "action": "No price history available yet.",
                "buyers_pct": None, "sellers_pct": None,
                "support": None, "resistance": None, "stop_loss": None}
    last = candles[-1]
    buy_pct = delta_estimate(last)
    support = supports[0]["price"] if supports else None
    resistance = resistances[0]["price"] if resistances else None
    near_support = support and 0 < (last["close"] - support) / last["close"] <= NEAR_ZONE
    near_resistance = resistance and 0 < (resistance - last["close"]) / last["close"] <= NEAR_ZONE
    markers = big_candle_markers(candles[-60:])
    big_today = bool(markers) and markers[-1]["index"] == len(candles[-60:]) - 1

    if big_today and buy_pct >= 65 and near_support:
        signal, action = "Buy Setup", "Big green candle near support with strong buying. Plan entry with the stop loss below."
    elif big_today and buy_pct >= 65:
        signal, action = "Buyers Strong", "Strong buying candle, but price is away from support. Do not chase; wait for a pullback."
    elif big_today and buy_pct <= 35 and near_resistance:
        signal, action = "Avoid / Exit Warning", "Big red candle near resistance with strong selling. No new entry."
    elif big_today and buy_pct <= 35:
        signal, action = "Sellers Strong", "Strong selling candle. Wait until selling pressure cools down."
    elif near_support:
        signal, action = "Watch", "Price is near support. Enter only after a big green candle with volume confirms."
    elif near_resistance:
        signal, action = "Caution", "Price is near resistance. Enter only after a confirmed breakout."
    else:
        signal, action = "No Setup", "No clear setup right now. Wait for price to reach support or resistance."
    return {
        "signal": signal, "action": action,
        "buyers_pct": buy_pct, "sellers_pct": round(100 - buy_pct, 1),
        "support": support, "resistance": resistance,
        "stop_loss": round(support * 0.98, 2) if support else None,
    }


def floorsheet_footprint(company):
    """Latest stored floorsheet day aggregated by price level.

    Returns None when no contract rows exist for the company, so the
    page can show an honest placeholder instead of invented data.
    """
    latest_date = (
        company.floorsheet_contracts.order_by("-date")
        .values_list("date", flat=True).first()
    )
    if not latest_date:
        return None
    rows = (
        company.floorsheet_contracts.filter(date=latest_date, rate__isnull=False)
        .values("rate")
        .annotate(quantity=Sum("quantity"), trades=Count("id"))
        .order_by("-rate")
    )
    levels = [
        {"rate": float(row["rate"]), "quantity": row["quantity"], "trades": row["trades"]}
        for row in rows[:40]
    ]
    if not levels:
        return None
    max_qty = max(level["quantity"] for level in levels) or 1
    for level in levels:
        level["width_pct"] = round(level["quantity"] / max_qty * 100, 1)
    return {"date": latest_date, "levels": levels}


def chronological_trades(rows):
    """Rows (contract_id, id, rate, qty) -> oldest-first [(rate, qty)].

    Floorsheet API sort is contractId DESC, so stored id order is
    reverse-chronological; tick rule on that order inverts delta.
    """
    def _key(item):
        cid = str(item[0] or "").strip()
        return (0, int(cid), item[1]) if cid.isdigit() else (1, 0, -item[1])
    return [(r, q) for _, _, r, q in sorted(rows, key=_key)]


def classify_trades(trades, day_open=None):
    """Chronological trades -> [(rate, qty, side)] tick-rule classified.

    Classify ONCE on the full sequence. Subsets (e.g. bulk/cross
    removed for adjusted delta) must keep these sides: re-running
    the tick rule on a filtered sequence flips sides because the
    previous-rate comparison jumps over removed trades.
    """
    classified, prev_rate, side = [], None, "buying"
    for rate, quantity in trades:
        rate = float(rate)
        if prev_rate is None:
            if day_open is not None:
                side = "buying" if rate >= float(day_open) else "selling"
        elif rate > prev_rate:
            side = "buying"
        elif rate < prev_rate:
            side = "selling"
        prev_rate = rate
        classified.append((rate, int(quantity), side))
    return classified


def aggregate_footprint(trades, day_open=None):
    """Tick-rule footprint from ordered trades [(rate, quantity), ...].

    Aggressor side: rate above previous trade = buying, below =
    selling, equal carries the previous side. First trade compares
    to the day open when available, else counts as buying.
    Returns price levels (descending) with selling/buying quantity.
    """
    levels = {}
    # Accept (rate, qty) or pre-classified (rate, qty, side).
    classified = (trades if trades and len(trades[0]) == 3
                  else classify_trades(trades, day_open=day_open))
    for rate, quantity, side in classified:
        level = levels.setdefault(
            rate, {"rate": rate, "selling_qty": 0, "buying_qty": 0, "trades": 0})
        level[side + "_qty"] += int(quantity)
        level["trades"] += 1
    rows = [levels[rate] for rate in sorted(levels, reverse=True)]
    for row in rows:
        row["total_qty"] = row["selling_qty"] + row["buying_qty"]
    return rows


def footprint_for_date(company, day):
    """Footprint for one symbol on one day from stored contracts.

    Returns dict with levels/totals/delta, or empty levels with an
    honest message when no contract rows were imported that day.
    """
    trades = chronological_trades(list(
        company.floorsheet_contracts.filter(date=day, rate__isnull=False)
        .values_list("contract_id", "id", "rate", "quantity")
    ))
    price = company.prices.filter(date=day).first()
    candle = None
    if price:
        candle = {
            "open": float(price.open), "high": float(price.high),
            "low": float(price.low), "close": float(price.close),
            "volume": int(price.volume or 0),
            "green": float(price.close) >= float(price.open),
        }
    if not trades:
        return {
            "symbol": company.symbol, "date": day.isoformat(), "levels": [],
            "candle": candle,
            "message": "No floorsheet data for this day. Contract-level "
                       "floorsheet is stored only for days imported with "
                       "the save-contracts option.",
        }
    levels = aggregate_footprint(trades, day_open=price.open if price else None)
    total_buying = sum(level["buying_qty"] for level in levels)
    total_selling = sum(level["selling_qty"] for level in levels)
    max_qty = max((max(l["selling_qty"], l["buying_qty"]) for l in levels), default=1) or 1
    for level in levels:
        level["selling_intensity"] = round(level["selling_qty"] / max_qty, 3)
        level["buying_intensity"] = round(level["buying_qty"] / max_qty, 3)
    return {
        "symbol": company.symbol, "date": day.isoformat(), "levels": levels,
        "candle": candle,
        "total_buying": total_buying, "total_selling": total_selling,
        "delta": total_buying - total_selling,
        "total_qty": total_buying + total_selling,
        "trades": sum(level["trades"] for level in levels),
        "message": "",
    }


def footprint_overview(company, days=10):
    """Last N candle footprint overview for the chart page.

    One batched contract query for the symbol's latest `days` stored
    contract dates, tick-rule aggregated per day. Returns rows newest
    first: date, buy/sell qty + %, delta, POC (price with most
    quantity), close. Empty list when no contract data stored.
    """
    dates = list(
        company.floorsheet_contracts.order_by("-date")
        .values_list("date", flat=True).distinct()[:days]
    )
    if not dates:
        return []
    trades_by_date = {day: [] for day in dates}
    rows = (
        company.floorsheet_contracts.filter(date__in=dates, rate__isnull=False)
        .values_list("date", "contract_id", "id", "rate", "quantity")
    )
    raw_by_date = {day: [] for day in dates}
    for day, cid, row_id, rate, quantity in rows:
        raw_by_date[day].append((cid, row_id, rate, quantity))
    for day in dates:
        trades_by_date[day] = chronological_trades(raw_by_date[day])
    prices = {
        p.date: p
        for p in company.prices.filter(date__in=dates)
    }
    overview = []
    for day in dates:  # newest first
        trades = trades_by_date.get(day) or []
        if not trades:
            continue
        price = prices.get(day)
        levels = aggregate_footprint(
            trades, day_open=price.open if price else None)
        total_buying = sum(level["buying_qty"] for level in levels)
        total_selling = sum(level["selling_qty"] for level in levels)
        total = total_buying + total_selling
        poc_level = max(levels, key=lambda level: level["total_qty"])
        overview.append({
            "date": day,
            "buy_qty": total_buying,
            "sell_qty": total_selling,
            "buy_pct": round(total_buying / total * 100, 2) if total else 0,
            "sell_pct": round(total_selling / total * 100, 2) if total else 0,
            "delta": total_buying - total_selling,
            "poc": poc_level["rate"],
            "close": float(price.close) if price else None,
            "trades": sum(level["trades"] for level in levels),
        })
    return overview
