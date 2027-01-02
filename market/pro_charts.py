"""Professional Charts: NEPSE index by default, stocks/sectors switchable.

Original implementation. Reuses existing models only; no new tables.
Footprint side classification is a tick-rule approximation.
Index footprint levels are estimated inside the candle and labelled so.
"""
import re
import time
from collections import defaultdict

_FP_CACHE={}
_FP_TTL=300

def _last_60_dates(dates):
    uniq=sorted({str(d) for d in dates if d})
    return uniq[-60:]

def _cache_get(k):
    v=_FP_CACHE.get(k)
    return v[1] if v and time.time()-v[0]<_FP_TTL else None

def _cache_put(k,v):
    _FP_CACHE[k]=(time.time(),v); return v


INDEX_SLUGS = ["nepse", "nepse-index", "nepal-stock-exchange"]


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _bar(date, o, h, l, c, v=0):
    return {"date": str(date), "open": _f(o), "high": _f(h), "low": _f(l),
            "close": _f(c), "volume": int(v or 0)}


def index_series(slug=None):
    """Return (slug, name, bars) for ONE index series, NEPSE preferred."""
    try:
        from .models import IndexDailyPrice
    except Exception:
        return None, "NEPSE", []
    try:
        qs = IndexDailyPrice.objects.all().order_by("slug", "date")
        fields = {f.name for f in IndexDailyPrice._meta.get_fields()}
        cols = [c for c in ("slug", "name", "date", "open", "high", "low",
                            "close", "volume") if c in fields]
        rows = list(qs.values(*cols))
    except Exception:
        return None, "NEPSE", []
    by_slug = defaultdict(list)
    names = {}
    for r in rows:
        s = (r.get("slug") or "").strip().lower()
        if not s or _f(r.get("close")) is None:
            continue
        by_slug[s].append(r)
        if r.get("name"):
            names[s] = r["name"]
    if not by_slug:
        return None, "NEPSE", []
    chosen = None
    if slug and slug.lower() in by_slug:
        chosen = slug.lower()
    else:
        for cand in INDEX_SLUGS:
            if cand in by_slug:
                chosen = cand
                break
        if chosen is None:  # slug containing nepse but not a sub-index
            cands = [s for s in by_slug if "nepse" in s]
            chosen = max(cands, key=lambda s: len(by_slug[s])) if cands \
                else max(by_slug, key=lambda s: len(by_slug[s]))
    bars = [_bar(r["date"], r.get("open", r["close"]), r.get("high", r["close"]),
                 r.get("low", r["close"]), r["close"], r.get("volume", 0))
            for r in by_slug[chosen]]
    return chosen, names.get(chosen, chosen.replace("-", " ").title()), bars


def _adjust_bars(bars, symbol=None):
    """Adjusted OHLC via existing per_change method (market.adjusted).

    Falls back to an equivalent per_change factor calculation so bonus /
    right-share sharp falls do not appear as false crashes. Latest bar
    stays at real traded price; earlier bars are scaled.
    """
    try:
        from .adjusted import adjusted_candles
        out, events = adjusted_candles([dict(b) for b in bars], symbol=symbol)
        return out, events
    except Exception:
        pass
    events, factor = [], 1.0
    # Walk backwards: factor applies to bars before an adjustment event.
    factors = [1.0] * len(bars)
    for i in range(len(bars) - 1, 0, -1):
        cur, prev = bars[i], bars[i - 1]
        pc = cur.get("per_change")
        if pc is not None and pc > -100 and prev.get("close"):
            adj_prev = cur["close"] / (1 + pc / 100)
            f = adj_prev / prev["close"]
            if f <= 0.98:
                factor *= f
                events.append({"date": cur["date"], "factor": f})
        factors[i - 1] = factor
    out = []
    for b, f in zip(bars, factors):
        nb = dict(b)
        for k in ("open", "high", "low", "close"):
            if nb.get(k) is not None:
                nb[k] = round(nb[k] * f, 4)
        out.append(nb)
    return out, events


def stock_series(symbol):
    from .models import Company, DailyPrice
    comp = Company.objects.filter(symbol__iexact=symbol).first()
    if not comp:
        return None, []
    fields = {f.name for f in DailyPrice._meta.get_fields()}
    cols = [c for c in ("date", "open", "high", "low", "close", "volume",
                        "per_change") if c in fields]
    rows = (DailyPrice.objects.filter(company=comp).order_by("date")
            .values(*cols))
    bars = []
    for r in rows:
        b = _bar(r["date"], r["open"], r["high"], r["low"],
                 r["close"], r["volume"])
        if "per_change" in cols:
            b["per_change"] = _f(r.get("per_change"))
        bars.append(b)
    bars, _events = _adjust_bars(bars, symbol=comp.symbol)
    for b in bars:
        b["adjusted"] = True
    return comp, bars


def symbol_list():
    """Indices first (NEPSE default), then sectors as index slugs, stocks."""
    items = []
    try:
        from .models import IndexDailyPrice
        slugs = sorted({(s or "").strip().lower() for s in
                        IndexDailyPrice.objects.values_list("slug", flat=True)
                        if s})
    except Exception:
        slugs = []
    ordered = [s for s in INDEX_SLUGS if s in slugs] + \
              [s for s in slugs if s not in INDEX_SLUGS]
    for s in ordered:
        items.append({"symbol": "INDEX:" + s,
                      "label": s.replace("-", " ").upper() + " (Index)",
                      "kind": "index"})
    try:
        from .models import Company
        for sym, name, sector in Company.objects.filter(is_active=True) \
                .order_by("symbol").values_list("symbol", "name", "sector"):
            items.append({"symbol": sym, "label": f"{sym} — {name}",
                          "kind": "stock", "sector": sector or ""})
    except Exception:
        pass
    return items


def _contract_key(cid, pk):
    m = re.search(r"(\d+)", str(cid or ""))
    return int(m.group(1)) if m else -int(pk or 0)


def _summary_payload(comp, date, s, sd):
    """Footprint payload from synced summary (live, no raw contracts)."""
    from .models import DailyPrice
    price_dates = list(DailyPrice.objects.filter(company=comp)
                       .values_list("date", flat=True)
                       .order_by("-date")[:60])[::-1]
    available = _last_60_dates([str(d) for d in price_dates]) or _last_60_dates(sd)
    stored_set = set(sd)
    missing = [d for d in available if d not in stored_set]
    return {"symbol": comp.symbol, "date": str(date),
            "levels": s["levels"], "available_dates": available,
            "stored_dates": [d for d in available if d in stored_set],
            "missing_dates": missing,
            "footprint_days_stored": len(sd),
            "footprint_days_target": 60,
            "footprint_history_note": (
                f"Footprint history stored: {len(sd)} day(s) for this "
                "symbol (target 60, synced summary). " + (
                    "60-day history available." if len(sd) >= 60 else
                    f"Missing {len(missing)} of last 60 price days.")),
            "poc": s["poc"], "buy_total": s["buy_total"],
            "sell_total": s["sell_total"], "delta": s["delta"],
            "trades": s["trades"],
            "note": "Tick-rule approximation (synced daily summary)."}


def footprint(symbol, date=None):
    """Tick-rule footprint table for a stock on one date (latest default)."""
    from .models import Company, FloorsheetContract
    comp = Company.objects.filter(symbol__iexact=symbol).first()
    if not comp:
        return {"error": "Symbol not found"}
    qs = FloorsheetContract.objects.filter(company=comp)
    if date:
        qs = qs.filter(date=date)
        if not qs.exists():
            from .footprint_sync import summary_dates, summary_for
            s = summary_for(comp.symbol, date)
            if s:
                return _summary_payload(comp, date, s, summary_dates(comp.symbol))
    else:
        latest = qs.order_by("-date").values_list("date", flat=True).first()
        if not latest:
            from .footprint_sync import summary_dates, summary_for
            sd = summary_dates(comp.symbol)
            if sd:
                s = summary_for(comp.symbol, sd[-1])
                if s:
                    return _summary_payload(comp, sd[-1], s, sd)
            from .models import DailyPrice
            pd = list(DailyPrice.objects.filter(company=comp)
                      .values_list("date", flat=True).order_by("-date")[:60])[::-1]
            avail = _last_60_dates(pd)
            return {"symbol": comp.symbol, "date": avail[-1] if avail else None,
                    "levels": [], "available_dates": avail, "stored_dates": [],
                    "missing_dates": avail, "footprint_days_stored": 0,
                    "footprint_days_target": 60, "poc": None,
                    "buy_total": 0, "sell_total": 0, "delta": 0, "trades": 0,
                    "footprint_history_note": "Footprint history stored: 0 "
                    "day(s) for this symbol (target 60). Run: python "
                    "manage.py backfill_footprint --days 75 --refresh-cache "
                    "(local) to collect 60+ days.",
                    "note": "No floorsheet contracts stored for this symbol yet."}
        from .footprint_sync import summary_dates, summary_for
        sd = summary_dates(comp.symbol)
        if sd and sd[-1] > str(latest):
            s = summary_for(comp.symbol, sd[-1])
            if s:
                return _summary_payload(comp, sd[-1], s, sd)
        qs = qs.filter(date=latest)
        date = latest
    _ck=(comp.symbol,str(date))
    _hit=_cache_get(_ck)
    if _hit is not None:
        return _hit
    rows = list(qs.values("id", "contract_id", "quantity", "rate"))
    rows.sort(key=lambda r: _contract_key(r["contract_id"], r["id"]))
    levels = {}
    prev = None
    buy_total = sell_total = 0
    for r in rows:
        rate, qty = _f(r["rate"]), int(r["quantity"] or 0)
        if rate is None or qty <= 0:
            continue
        side = "buy" if prev is None or rate >= prev else "sell"
        prev = rate
        lv = levels.setdefault(rate, {"price": rate, "buy": 0, "sell": 0})
        lv[side] += qty
        if side == "buy":
            buy_total += qty
        else:
            sell_total += qty
    out = sorted(levels.values(), key=lambda x: -x["price"])
    for lv in out:
        lv["total"] = lv["buy"] + lv["sell"]
        lv["delta"] = lv["buy"] - lv["sell"]
    poc = max(out, key=lambda x: x["total"])["price"] if out else None
    all_dates = list(FloorsheetContract.objects.filter(company=comp)
                     .values_list("date", flat=True).distinct()
                     .order_by("date"))
    stored_days = len(all_dates)
    # Missing = last 60 price dates with no contracts for this symbol.
    try:
        from .models import DailyPrice
        price_dates = list(DailyPrice.objects.filter(company=comp)
                           .values_list("date", flat=True)
                           .order_by("-date")[:60])[::-1]
    except Exception:
        price_dates = []
    from .footprint_sync import summary_dates as _sd
    stored_set = {str(d) for d in all_dates} | set(_sd(comp.symbol))
    stored_days = len(stored_set)
    missing_dates = [str(d) for d in price_dates
                     if str(d) not in stored_set]
    # Selector always shows last 60 trading days (price dates), even
    # when contracts for some/all of them are not stored yet.
    available = _last_60_dates([str(d) for d in price_dates]) or \
        _last_60_dates([str(d) for d in all_dates])
    stored_dates = [d for d in available if d in stored_set]
    return _cache_put(_ck, {"symbol": comp.symbol, "date": str(date), "levels": out,
            "available_dates": available, "stored_dates": stored_dates,
            "missing_dates": missing_dates,
            "footprint_days_stored": stored_days,
            "footprint_days_target": 60,
            "footprint_history_note": (
                f"Footprint history stored: {stored_days} day(s) for this "
                f"symbol (target 60). " + (
                    "60-day history available." if stored_days >= 60 else
                    "Sync from local: export_footprint_summary then "
                    "import_footprint_summary on Neon. "
                    f"Missing {len(missing_dates)} of last 60 price days.")),
            "poc": poc, "buy_total": buy_total, "sell_total": sell_total,
            "delta": buy_total - sell_total, "trades": len(rows),
            "note": "Tick-rule approximation: aggressive side estimated "
                    "from price movement between contracts."})


def index_footprint(slug, date=None):
    """Estimated index footprint levels inside the candle (labelled)."""
    chosen, name, bars = index_series(slug)
    if not bars:
        return {"error": "Index data not stored yet"}
    bar = None
    for b in bars:
        if date is None or b["date"] == str(date):
            bar = b
    if bar is None:
        bar = bars[-1]
    lo, hi = bar["low"], bar["high"]
    if lo is None or hi is None or hi <= lo:
        lo = hi = bar["close"]
    steps = 10
    levels = []
    # Estimated distribution: weight toward close/POC area, inside candle.
    for i in range(steps + 1):
        price = hi - (hi - lo) * i / steps if hi > lo else hi
        dist = abs(price - bar["close"]) / (hi - lo) if hi > lo else 0
        weight = max(0.05, 1.0 - dist)
        total = round(weight * 100)
        buy_share = 0.62 if bar["close"] >= bar["open"] else 0.38
        buy = round(total * buy_share)
        levels.append({"price": round(price, 2), "buy": buy,
                       "sell": total - buy, "total": total,
                       "delta": buy - (total - buy), "estimated": True})
    poc = max(levels, key=lambda x: x["total"])["price"]
    avail = _last_60_dates([b["date"] for b in bars])
    return {"symbol": "INDEX:" + (chosen or slug or "nepse"),
            "name": name, "date": bar["date"], "levels": levels,
            "available_dates": avail, "stored_dates": avail,
            "missing_dates": [],
            "footprint_history_note": (
                f"Estimated index footprint for last {len(avail)} trading "
                "day(s) (target 60). Index levels are estimated inside "
                "the candle, not real order flow."),
            "footprint_days_stored": len(avail),
            "footprint_days_target": 60,
            "poc": poc, "estimated": True,
            "buy_total": sum(l["buy"] for l in levels),
            "sell_total": sum(l["sell"] for l in levels),
            "delta": sum(l["delta"] for l in levels),
            "note": "Estimated levels inside the index candle. An index "
                    "does not trade; this is not real order flow."}


def sr_zones(bars):
    """Accurate support/resistance zones (mirrors chart JS).

    Swing high/low clustering with touch count, volume and volume-profile
    POC confluence, ATR-based zone width. Only strongest 2 support zones
    below last close and 2 resistance zones above it.
    """
    bars = [b for b in bars if b.get("close") is not None]
    if len(bars) < 40:
        return []
    look = bars[-250:]
    off = len(bars) - len(look)
    last = bars[-1]
    # ATR(14)
    atr, a = None, None
    for i, b in enumerate(bars):
        p = bars[i - 1] if i else None
        tr = (max(b["high"] - b["low"], abs(b["high"] - p["close"]),
                  abs(b["low"] - p["close"])) if p else b["high"] - b["low"])
        a = tr if a is None else (a * 13 + tr) / 14
        if i >= 13:
            atr = a
    atr = atr or last["close"] * 0.02
    tol = max(atr * 0.55, last["close"] * 0.008)
    pivots = []
    n = 5
    for i in range(n, len(bars) - n):
        if i < off:
            continue
        win = bars[i - n:i + n + 1]
        if bars[i]["high"] == max(x["high"] for x in win):
            pivots.append({"price": bars[i]["high"], "index": i,
                           "kind": "Resistance"})
        if bars[i]["low"] == min(x["low"] for x in win):
            pivots.append({"price": bars[i]["low"], "index": i,
                           "kind": "Support"})
    hi_p = max(b["high"] for b in look)
    lo_p = min(b["low"] for b in look)
    bins = [0.0] * 40
    for b in look:
        tp = (b["high"] + b["low"] + b["close"]) / 3
        bi = max(0, min(39, int((tp - lo_p) / ((hi_p - lo_p) or 1) * 40)))
        bins[bi] += b.get("volume") or 0
    poc_price = lo_p + (bins.index(max(bins)) + 0.5) / 40 * (hi_p - lo_p)
    clusters = []
    for p in sorted(pivots, key=lambda x: x["price"]):
        c = next((c for c in clusters if abs(c["price"] - p["price"]) <= tol),
                 None)
        if c is None:
            c = {"price": p["price"], "touches": 0, "vol": 0,
                 "last_index": p["index"]}
            clusters.append(c)
        c["price"] = (c["price"] * c["touches"] + p["price"]) / (c["touches"] + 1)
        c["touches"] += 1
        c["vol"] += bars[p["index"]].get("volume") or 0
        c["last_index"] = max(c["last_index"], p["index"])
    max_vol = max([c["vol"] for c in clusters] or [1]) or 1
    for c in clusters:
        dist = abs(c["price"] - last["close"]) / last["close"]
        c["score"] = (c["touches"] * 2 + 2 * (c["vol"] / max_vol)
                      + (1.5 if abs(c["price"] - poc_price) <= tol else 0)
                      + max(0, 1 - (len(bars) - 1 - c["last_index"]) / 250)
                      - min(3, dist * 18))
        c["half"] = max(atr * 0.32, last["close"] * 0.0035)

    def pick(arr, kind):
        out = []
        for c in sorted(arr, key=lambda x: -x["score"]):
            if any(abs(x["price"] - c["price"]) <= tol * 1.6 for x in out):
                continue
            out.append({**c, "kind": kind})
            if len(out) == 2:
                break
        return out

    strong = [c for c in clusters if c["touches"] >= 2]
    zones = (pick([c for c in strong
                   if c["price"] < last["close"] - tol * 0.4], "Support")
             + pick([c for c in strong
                     if c["price"] > last["close"] + tol * 0.4], "Resistance"))
    return sorted(zones, key=lambda z: -z["price"])
