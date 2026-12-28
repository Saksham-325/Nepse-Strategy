"""Phase 1 possible-now features: market/broker/premium screeners.

All values come from stored DailyPrice + BrokerDailySummary rows only.
Nothing is invented: missing history is labelled, broker flow is clients
trading through a broker firm (not broker holding / smart-money identity).
Heavy work is DB aggregation + one grouped candle load, cached 30 minutes
keyed by a data fingerprint so daily_update invalidates stale results.
"""
import math
import statistics
import time
from collections import defaultdict
from datetime import timedelta

from django.core.cache import cache
from django.db import OperationalError, connection
from django.db.models import F, Case, Count, IntegerField, Max, Min, Q, Sum, When

from .indicators import rsi as rsi_series
from .adjusted import adjusted_candles
from .breakout import breakout_events
from .levels import support_resistance
from .models import Broker, BrokerDailySummary, Company, DailyPrice, PrecomputedSnapshot
from .scanner import is_ordinary_share

CACHE_TTL = 1800
CIRCUIT_PCT = 9.5  # NEPSE daily circuit is ~10%; 9.5 catches near-circuit closes
# Load candles/extremes in small company batches: one giant grouped query
# over Neon held a single SSL connection for minutes and Neon/the network
# closed it mid-load ("SSL connection has been closed unexpectedly"),
# killing precompute_phase1 twice. Short batched queries + retry on a
# fresh connection keep each round-trip brief. Results are unchanged:
# batches run in ascending company-id order, same rows, same order.
COMPANY_BATCH = 40


def _with_retry(fn, label, attempts=3):
    """Run a DB callable; on a dropped connection, reconnect and retry."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except OperationalError:
            if attempt == attempts:
                raise
            print(f"  connection dropped during {label}; "
                  f"retry {attempt}/{attempts - 1} on a fresh connection...",
                  flush=True)
            connection.close()
            time.sleep(2 * attempt)


def _save_snapshot(key, fingerprint, result):
    _with_retry(
        lambda: PrecomputedSnapshot.objects.update_or_create(
            key=key, defaults={"fingerprint": fingerprint, "payload": result}),
        f"saving snapshot {key}")


def _price_fingerprint():
    # Max(id) only: SQLite answers from the PK instantly, while
    # Max(id)+Max(date) together scanned 2.8M broker rows (0.33s).
    # Any insert/re-import raises max id, so staleness is still caught.
    return str(DailyPrice.objects.aggregate(m=Max("id"))["m"])


def _broker_fingerprint():
    return str(BrokerDailySummary.objects.aggregate(m=Max("id"))["m"])


def _jsonable(value):
    """Dates -> ISO strings so payloads survive JSON storage."""
    import datetime
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, datetime.date):
        return value.isoformat()
    return value


def _stored(key, fingerprint, compute, force=False):
    """Memory cache -> persistent PrecomputedSnapshot row -> compute once.

    Pages therefore never scan candle/broker tables after daily_update
    (or the first compute) has stored the snapshot.
    """
    cache_key = f"{key}:{fingerprint}"
    if force:
        # precompute must really recompute: code/filter changes do not
        # change the data fingerprint, so a fingerprint match alone
        # would keep serving the stale snapshot forever.
        result = _jsonable(compute())
        _save_snapshot(key, fingerprint, result)
        cache.set(cache_key, result, CACHE_TTL)
        return result
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    row = PrecomputedSnapshot.objects.filter(key=key).first()
    if row and row.fingerprint == fingerprint:
        cache.set(cache_key, row.payload, CACHE_TTL)
        return row.payload
    result = _jsonable(compute())
    _save_snapshot(key, fingerprint, result)
    cache.set(cache_key, result, CACHE_TTL)
    return result


def _pct(part, whole):
    return (part / whole * 100) if whole else 0.0


def _decision(verdict, action, why, risk):
    return {"verdict": verdict, "action": action, "why": why, "risk": risk}


def _percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(pct / 100 * (len(ordered) - 1))))
    return ordered[idx]


def sideways_base(candles, volume_ratio=0):
    """Sideways consolidation of ANY duration within the last ~1 year
    (Alex 2026-12-27, corrected): a 3, 6 or 11 month base all show,
    labelled/filterable by duration bucket (3-6 / 6-9 / 9-12 months).
    Not only near-1-year bases.

    The segment is searched within the last ~250 trading days and must
    span at least ~50 trading days (about 3 months). It is found by
    seeding the range band from the recent ~40 candles, then expanding
    backwards until price was sustainably outside that band, so a
    3-month base after a trend stops expanding at the trend (seeding
    from 100 candles would swallow the trend and miss the short base).
    Adjusted candles in; latest price is real. Returns dict or None.
    """
    window = candles[-250:]
    if len(window) < 50:
        return None
    seed = window[-40:]
    top_seed = _percentile([c["high"] for c in seed], 95)
    bottom_seed = _percentile([c["low"] for c in seed], 5)
    if not bottom_seed or _pct(top_seed - bottom_seed, bottom_seed) > 45:
        return None
    start = 0
    streak = 0
    for i in range(len(window) - 41, -1, -1):
        close = window[i]["close"]
        if close > top_seed * 1.02 or close < bottom_seed * 0.98:
            streak += 1
            if streak >= 5:
                start = i + streak
                break
        else:
            streak = 0
    segment = window[start:]
    duration_days = len(segment)
    if duration_days < 50:
        return None
    calendar_days = (segment[-1]["date"] - segment[0]["date"]).days
    # Bucket by trading days (~62/125/187/250 = 3/6/9/12 months) so a
    # base is not pushed into the wrong bucket by holidays.
    duration_bucket = ("3-6" if duration_days < 125 else
                       "6-9" if duration_days < 185 else "9-12")
    top = _percentile([c["high"] for c in segment], 97)
    bottom = _percentile([c["low"] for c in segment], 3)
    if not bottom or top <= bottom:
        return None
    width_pct = _pct(top - bottom, bottom)
    if width_pct > 45:
        return None
    closes = [c["close"] for c in segment]
    inside = sum(1 for c in closes if bottom * 0.98 <= c <= top * 1.02)
    inside_pct = inside / len(closes) * 100
    if inside_pct < 92:
        return None
    # Drift window adapts to short segments (20 days is most of a
    # 50-day base); long bases keep the original 20-day averages.
    n_avg = min(20, max(5, duration_days // 4))
    first_avg = statistics.mean(closes[:n_avg])
    last_avg = statistics.mean(closes[-n_avg:])
    drift_pct = _pct(last_avg - first_avg, first_avg)
    if abs(drift_pct) > 18:
        return None
    # Linear drift over the whole segment (trend filter).
    n = len(closes)
    mean_x = (n - 1) / 2
    mean_y = statistics.mean(closes)
    denom = sum((i - mean_x) ** 2 for i in range(n))
    slope = (sum((i - mean_x) * (closes[i] - mean_y) for i in range(n))
             / denom if denom else 0)
    trend_pct = _pct(slope * n, mean_y)
    if abs(trend_pct) > 25:
        return None
    def touches(key, level, above):
        count, last_idx = 0, -100
        for i, c in enumerate(segment):
            hit = c[key] >= level if above else c[key] <= level
            if not hit or i - last_idx < 10:
                continue
            window_ = segment[max(0, i - 5):i + 6]
            extreme = (max(w[key] for w in window_) if above
                       else min(w[key] for w in window_))
            if c[key] == extreme:
                count += 1
                last_idx = i
        return count
    touches_top = touches("high", top * 0.98, True)
    touches_bottom = touches("low", bottom * 1.02, False)
    if touches_top < 2 or touches_bottom < 2:
        return None
    vols = [c["volume"] or 0 for c in segment]
    # Early/recent windows adapt to short segments: comparing the first
    # 60 days of a 65-day base with its last 30 would mostly compare
    # the base with itself. Long bases keep first-60 vs last-30.
    early_n = min(60, max(10, duration_days // 3))
    recent_n = min(30, max(10, duration_days // 4))
    early_vol = statistics.mean(vols[:early_n]) if vols else 0
    recent_vol = statistics.mean(vols[-recent_n:]) if vols else 0
    contraction_ratio = (recent_vol / early_vol) if early_vol else None
    close = closes[-1]
    position_pct = max(0.0, min(100.0, _pct(close - bottom, top - bottom)))
    if close > top:
        status = "Breakout"
    elif close < bottom:
        status = "Breakdown"
    elif position_pct >= 85 and (volume_ratio or 0) >= 1.3:
        status = "Breakout Watch"
    elif position_pct <= 15 and (volume_ratio or 0) >= 1.3:
        status = "Breakdown Watch"
    elif position_pct >= 80:
        status = "Near Top"
    elif position_pct <= 20:
        status = "Near Bottom"
    else:
        status = "Mid-Range"
    # Duration score uses sqrt scaling so a clean 3-month base is not
    # heavily punished vs a 12-month one (65d earns ~16/30, not ~8/30);
    # longer bases still score higher.
    score = round(max(0, min(100,
        30 * math.sqrt(min(duration_days, 240) / 240)
        + max(0, 45 - width_pct) / 45 * 25
        + min(touches_top + touches_bottom, 10) / 10 * 20
        + inside_pct / 100 * 15
        + (10 if contraction_ratio is not None and contraction_ratio < 0.8
           else 5 if contraction_ratio is not None and contraction_ratio < 1
           else 0))))
    return {
        "range_low": round(bottom, 2), "range_high": round(top, 2),
        "width_pct": round(width_pct, 2),
        "duration_days": duration_days, "calendar_days": calendar_days,
        "duration_months": round(calendar_days / 30.44, 1),
        "duration_bucket": duration_bucket,
        "start_date": segment[0]["date"],
        "touches_top": touches_top, "touches_bottom": touches_bottom,
        "inside_pct": round(inside_pct, 1),
        "drift_pct": round(drift_pct, 2),
        "volume_contraction_ratio": (round(contraction_ratio, 2)
                                     if contraction_ratio is not None else None),
        "position_pct": round(position_pct, 1),
        "status": status, "score": score,
        "quality": ("Strong" if score >= 70 else
                    "Moderate" if score >= 50 else "Weak"),
    }

def load_snapshot():
    """Per-stock metrics; served from precomputed snapshot when fresh."""
    return _stored("phase1-snapshot-v9", _price_fingerprint(),
                   _load_snapshot_uncached)


def _load_snapshot_uncached():
    latest = DailyPrice.objects.aggregate(d=Max("date"))["d"]
    if not latest:
        return {"latest_date": None, "stocks": [], "market": {}}
    companies = {
        c.id: c for c in Company.objects.filter(is_active=True)
        if is_ordinary_share(c)
    }
    # Trading-day cutoffs from stored dates (not calendar guesses).
    dates = list(
        DailyPrice.objects.values_list("date", flat=True)
        .distinct().order_by("-date")[:285]
    )
    cutoff_260 = dates[-1] if dates else latest
    cutoff_180 = dates[179] if len(dates) > 179 else cutoff_260
    year_ago = latest - timedelta(days=365)

    company_ids = sorted(companies)
    batches = [company_ids[i:i + COMPANY_BATCH]
               for i in range(0, len(company_ids), COMPANY_BATCH)]

    # All-time + 1Y extremes via DB aggregation, batched by company.
    extremes, year_extremes = {}, {}
    for n, batch in enumerate(batches, 1):
        rows = _with_retry(lambda batch=batch: list(
            DailyPrice.objects.filter(company_id__in=batch).values(
                "company_id"
            ).annotate(
                at_low=Min("low"), at_high=Max("high"),
                first_date=Min("date"), total_days=Count("id"),
                y_low=Min("low", filter=Q(date__gte=year_ago)),
                y_high=Max("high", filter=Q(date__gte=year_ago)),
            )), f"extremes batch {n}/{len(batches)}")
        for row in rows:
            extremes[row["company_id"]] = row
            year_extremes[row["company_id"]] = row
        print(f"  extremes {n}/{len(batches)} batches", flush=True)

    # Grouped load of the last ~285 trading days (a true prior-250D
    # breakout window needs 250 prior candles + event lookback).
    # Only the columns the metrics use; ascending company order matches
    # the old single-query load exactly.
    grouped = defaultdict(list)
    for n, batch in enumerate(batches, 1):
        rows = _with_retry(lambda batch=batch: list(
            DailyPrice.objects.filter(
                company_id__in=batch, date__gte=cutoff_260
            )
            .order_by("company_id", "date")
            .values("company_id", "date", "open", "high", "low", "close",
                    "volume", "turnover", "per_change")
            .iterator(chunk_size=2000)
        ), f"candles batch {n}/{len(batches)}")
        for row in rows:
            grouped[row["company_id"]].append({
                "date": row["date"], "open": float(row["open"]),
                "high": float(row["high"]), "low": float(row["low"]),
                "close": float(row["close"]), "volume": row["volume"] or 0,
                "turnover": float(row["turnover"] or 0),
                "per_change": (float(row["per_change"])
                               if row["per_change"] is not None else None),
            })
        print(f"  candles {n}/{len(batches)} batches "
              f"({sum(len(v) for v in grouped.values()):,} rows)",
              flush=True)

    stocks = []
    for cid, candles in grouped.items():
        if not candles or candles[-1]["date"] != latest:
            continue  # not traded on latest stored day; stale, skip
        company = companies[cid]
        closes = [c["close"] for c in candles]
        volumes = [c["volume"] for c in candles]
        close = closes[-1]
        # Official per_change is vs the exchange adjusted previous close,
        # so it stays correct when an intermediate candle is missing from
        # stored history or a bonus/right adjustment happened overnight.
        # Computing from the previous *stored* candle showed multi-day
        # moves as one-day change (CREST -6.00% instead of -3.27%).
        official = candles[-1].get("per_change")
        prev_trading_day = dates[1] if len(dates) > 1 else None
        if official is not None and official > -100:
            change_pct = official
            prev = close / (1 + official / 100)
        elif (len(candles) > 1 and prev_trading_day is not None
              and candles[-2]["date"] == prev_trading_day):
            prev = closes[-2]
            change_pct = _pct(close - prev, prev)
        else:
            # No official % and previous stored candle is not the
            # immediate prior trading day: unavailable, never guessed.
            prev = None
            change_pct = None
        returns = [
            (closes[i] - closes[i - 1]) / closes[i - 1]
            for i in range(1, len(closes)) if closes[i - 1]
        ]
        vol20 = returns[-20:]
        volatility = (
            statistics.pstdev(vol20) * math.sqrt(250) * 100
            if len(vol20) >= 10 else None
        )
        trs = []
        for i in range(1, len(candles)):
            c, pc = candles[i], candles[i - 1]["close"]
            trs.append(max(c["high"] - c["low"],
                           abs(c["high"] - pc), abs(c["low"] - pc)))
        atr14 = statistics.mean(trs[-14:]) if len(trs) >= 14 else None
        atr_pct = _pct(atr14, close) if atr14 else None
        atr60 = statistics.mean(trs[-60:]) if len(trs) >= 30 else None
        expansion_ratio = (atr14 / atr60) if atr14 and atr60 else None
        daily_range_pct = _pct(candles[-1]["high"] - candles[-1]["low"], close)
        avg_vol20 = statistics.mean(volumes[-21:-1]) if len(volumes) > 21 else (
            statistics.mean(volumes[:-1]) if len(volumes) > 1 else 0)
        ma180_rows = [c["close"] for c in candles if c["date"] >= cutoff_180]
        ma180 = statistics.mean(ma180_rows[-180:]) if len(ma180_rows) >= 60 else None
        rsi_values = rsi_series(closes, 14)
        rsi_now = rsi_values[-1] if rsi_values else None
        rsi_prev = rsi_values[-6] if len(rsi_values) > 6 else None
        # Circuit counts over loaded window (~260 trading days).
        upper = sum(1 for r in returns[-260:] if r * 100 >= CIRCUIT_PCT)
        lower = sum(1 for r in returns[-260:] if r * 100 <= -CIRCUIT_PCT)
        # Sideways: 60D range tight + low drift.
        seg60 = candles[-60:]
        hi60 = max(c["high"] for c in seg60)
        lo60 = min(c["low"] for c in seg60)
        range_pct = _pct(hi60 - lo60, lo60)
        drift_pct = abs(_pct(close - seg60[0]["close"], seg60[0]["close"]))
        sideways_score = None
        if len(seg60) >= 40:
            sideways_score = max(0, round(
                100 - range_pct * 1.6 - drift_pct * 1.2))
        # Breakout / breakdown vs prior 60D extremes (excluding today).
        prior = candles[-61:-1]
        breakout = breakdown = False
        if len(prior) >= 40:
            breakout = close > max(c["high"] for c in prior)
            breakdown = close < min(c["low"] for c in prior)
        ext = extremes.get(cid, {})
        yext = year_extremes.get(cid, {})
        # S/R from ADJUSTED candles: bonus/right gaps in raw history
        # create fake swing levels (MAKAR/HLBSL lesson 2026-12-27).
        # Latest price is never scaled, so zones stay at real levels.
        adj_candles, _adj_events = adjusted_candles(
            candles, symbol=company.symbol)
        sr = support_resistance(adj_candles) if len(candles) >= 60 else None
        support = sr["support_1"]["center"] if sr and sr.get("support_1") else None
        resistance = (
            sr["resistance_1"]["center"]
            if sr and sr.get("resistance_1") else None
        )
        def _zone(key):
            z = sr.get(key) if sr else None
            if not z:
                return None
            width_pct = _pct(z["high"] - z["low"], z["center"])
            return {**z, "width_pct": round(width_pct, 2),
                    "strength": ("Strong" if z["score"] >= 70 else
                                 "Moderate" if z["score"] >= 45 else "Weak")}
        support_zone = _zone("support_1")
        resistance_zone = _zone("resistance_1")
        support2_zone = _zone("support_2")
        resistance2_zone = _zone("resistance_2")
        vol_ratio_now = (volumes[-1] / avg_vol20) if avg_vol20 else 0
        sideways = sideways_base(adj_candles, vol_ratio_now)
        breakout_detail, breakdown_detail = breakout_events(adj_candles)
        stocks.append({
            "symbol": company.symbol, "name": company.name,
            "sector": company.sector or "",
            "open": candles[-1]["open"], "close": close, "prev_close": prev, "change_pct": change_pct,
            "volume": volumes[-1], "turnover": candles[-1]["turnover"],
            "avg_volume_20": avg_vol20,
            "volume_ratio": (volumes[-1] / avg_vol20) if avg_vol20 else 0,
            "rsi": rsi_now,
            "rsi_trend": (rsi_now - rsi_prev)
            if rsi_now is not None and rsi_prev is not None else None,
            "volatility": volatility,
            "atr_pct": atr_pct, "daily_range_pct": daily_range_pct,
            "expansion_ratio": expansion_ratio,
            "ma180": ma180,
            "ma180_dist_pct": _pct(close - ma180, ma180) if ma180 else None,
            "year_low": float(yext["y_low"]) if yext.get("y_low") else None,
            "year_high": float(yext["y_high"]) if yext.get("y_high") else None,
            "alltime_low": float(ext["at_low"]) if ext.get("at_low") else None,
            "alltime_high": float(ext["at_high"]) if ext.get("at_high") else None,
            "circuit_upper": upper, "circuit_lower": lower,
            "history_days": len(candles),
            "history_first_date": ext.get("first_date"),
            "history_total_days": ext.get("total_days"),
            "range_60_pct": range_pct, "sideways_score": sideways_score,
            "base_low": lo60, "base_high": hi60,
            "breakout": breakout, "breakdown": breakdown,
            "support": support, "resistance": resistance,
            "support_dist_pct": _pct(close - support, support) if support else None,
            "resistance_dist_pct": _pct(resistance - close, close)
            if resistance else None,
            # Distance to the NEAREST EDGE of the zone (what price must
            # travel to test the level), not just the center.
            "support_edge_dist_pct": (
                _pct(close - support_zone["high"], close)
                if support_zone else None),
            "resistance_edge_dist_pct": (
                _pct(resistance_zone["low"] - close, close)
                if resistance_zone else None),
            "support_zone": support_zone,
            "resistance_zone": resistance_zone,
            "support2_zone": support2_zone,
            "resistance2_zone": resistance2_zone,
            "sideways": sideways,
            "breakout_detail": breakout_detail,
            "breakdown_detail": breakdown_detail,
        })
        s = stocks[-1]
        s["year_low_dist_pct"] = (
            _pct(close - s["year_low"], s["year_low"]) if s["year_low"] else None)
        s["year_high_dist_pct"] = (
            _pct(s["year_high"] - close, s["year_high"]) if s["year_high"] else None)
        s["alltime_low_dist_pct"] = (
            _pct(close - s["alltime_low"], s["alltime_low"])
            if s["alltime_low"] else None)
        s["alltime_high_dist_pct"] = (
            _pct(s["alltime_high"] - close, s["alltime_high"])
            if s["alltime_high"] else None)

    atr_sorted = sorted(s["atr_pct"] for s in stocks if s.get("atr_pct"))
    for s in stocks:
        if s.get("atr_pct") and len(atr_sorted) > 1:
            below = sum(1 for v in atr_sorted if v < s["atr_pct"])
            s["vol_percentile"] = round(below / (len(atr_sorted) - 1) * 100)
        else:
            s["vol_percentile"] = None
        r = s.get("expansion_ratio")
        s["vol_state"] = (
            None if r is None else
            "Squeeze" if r <= 0.7 else "Calm" if r <= 0.9 else
            "Normal" if r <= 1.2 else "Expansion" if r <= 1.6 else "Extreme")
        a = s.get("atr_pct")
        s["vol_risk"] = (
            None if a is None else
            "Low" if a < 2 else "Moderate" if a < 4 else
            "High" if a < 6 else "Very High")

    for s in stocks:
        sd = s.get("support_edge_dist_pct")
        rd = s.get("resistance_edge_dist_pct")
        vol_r = s.get("volume_ratio") or 0
        if s.get("breakout"):
            s["sr_status"] = "Breakout"
        elif s.get("breakdown"):
            s["sr_status"] = "Breakdown"
        elif rd is not None and rd <= 3 and vol_r >= 1.5:
            s["sr_status"] = "Breakout Watch"
        elif sd is not None and sd <= 3 and vol_r >= 1.5 and (s["change_pct"] or 0) < 0:
            s["sr_status"] = "Breakdown Watch"
        elif sd is not None and sd <= 3 and (rd is None or sd <= rd):
            s["sr_status"] = "Near Support"
        elif rd is not None and rd <= 3:
            s["sr_status"] = "Near Resistance"
        elif s.get("support_zone") or s.get("resistance_zone"):
            s["sr_status"] = "Mid-Range"
        else:
            s["sr_status"] = None
        dists = [d for d in (sd, rd) if d is not None]
        s["sr_nearest_dist_pct"] = min(dists) if dists else None

    adv = sum(1 for s in stocks if (s["change_pct"] or 0) > 0.05)
    dec = sum(1 for s in stocks if (s["change_pct"] or 0) < -0.05)
    market = {
        "advances": adv, "declines": dec,
        "unchanged": len(stocks) - adv - dec,
        "total_volume": sum(s["volume"] for s in stocks),
        "total_turnover": sum(s["turnover"] for s in stocks),
        "avg_change_pct": statistics.mean(
            [s["change_pct"] for s in stocks
             if s["change_pct"] is not None]) if any(
            s["change_pct"] is not None for s in stocks) else 0,
        "breadth_ratio": (adv / dec) if dec else float(adv),
        "stocks_traded": len(stocks),
    }
    if adv > dec * 1.5:
        market["decision"] = _decision(
            "Positive Market", "Buy Watch — selective",
            f"{adv} stocks rose and {dec} stocks fell. More stocks moved up, so buyers were stronger today.",
            "Market direction can change quickly. Use a stop-loss and do not chase circuit stocks.")
    elif dec > adv * 1.5:
        market["decision"] = _decision(
            "Negative Market", "Wait — be defensive",
            f"{dec} stocks fell and {adv} stocks rose. More stocks moved down, so sellers were stronger today.",
            "Do not buy without strong confirmation from the individual stock.")
    else:
        market["decision"] = _decision(
            "Mixed Market", "Wait for confirmation",
            f"{adv} stocks rose and {dec} stocks fell. The numbers are close, so the market has no clear direction today.",
            "Trade only clear individual setups with an entry, stop-loss and target.")
    return {"latest_date": latest, "stocks": stocks, "market": market}


# ---------- Broker features (DB aggregation, cached) ----------

def _broker_dates(limit=30):
    return list(
        BrokerDailySummary.objects.values_list("date", flat=True)
        .distinct().order_by("-date")[:limit]
    )[::-1]


def broker_features():
    return _stored("phase1-broker", _broker_fingerprint(),
                   _broker_features_uncached)


def precompute_phase1():
    """Force-refresh both snapshots (called by daily_update)."""
    cache.clear()
    print("precompute: stock snapshot...", flush=True)
    snap = _stored("phase1-snapshot-v9", _price_fingerprint(),
                   _load_snapshot_uncached, force=True)
    print(f"precompute: stock snapshot saved ({len(snap['stocks'])} stocks); "
          "broker snapshot...", flush=True)
    broker = _stored("phase1-broker", _broker_fingerprint(),
                     _broker_features_uncached, force=True)
    for w in TOP_WINDOWS:
        print(f"precompute: broker top buy/sell {w}D...", flush=True)
        broker_top_buy_sell(w)
    return {"stocks": len(snap["stocks"]), "broker_days": broker["days"],
            "top_windows": len(TOP_WINDOWS)}


def _broker_features_uncached():
    dates = _broker_dates(30)
    if not dates:
        return {"latest_date": None, "days": 0, "favorite": [],
                "top_buyers": [], "top_sellers": [], "entry": [], "exit": []}
    latest = dates[-1]
    # Broker Favorite: broker-client pairs with persistent 30D net buying.
    fav_rows = (
        BrokerDailySummary.objects.filter(date__gte=dates[0], date__lte=latest)
        .values("company__symbol", "broker__code", "broker__name")
        .annotate(
            net=Sum("net_quantity"), buy=Sum("buy_quantity"),
            sell=Sum("sell_quantity"),
            buy_days=Sum(Case(When(net_quantity__gt=0, then=1), default=0,
                              output_field=IntegerField())),
            active_days=Count("id"),
        )
        .filter(net__gt=0, buy_days__gte=max(3, len(dates) // 3))
        .order_by("-net")[:30]
    )
    favorite = [{
        "symbol": r["company__symbol"], "broker": r["broker__code"],
        "broker_name": r["broker__name"] or "", "net": r["net"],
        "buy": r["buy"], "sell": r["sell"],
        "buy_days": r["buy_days"], "active_days": r["active_days"],
        "decision": _decision(
            "Persistent Net Buying", "Watch — confirm price structure",
            f"Clients via broker {r['broker__code']} net bought "
            f"{r['net']:,} kitta on {r['buy_days']} of {r['active_days']} days.",
            "Broker flow is clients, not proof of holding; check fake-flow/bulk."),
    } for r in fav_rows]
    # Top Buy/Sell brokers on latest stored day.
    day_rows = (
        BrokerDailySummary.objects.filter(date=latest)
        .values("broker__code", "broker__name")
        .annotate(buy=Sum("buy_quantity"), sell=Sum("sell_quantity"),
                  net=Sum("net_quantity"), buy_amt=Sum("buy_amount"),
                  sell_amt=Sum("sell_amount"))
    )
    day = [{
        "broker": r["broker__code"], "broker_name": r["broker__name"] or "",
        "buy": r["buy"] or 0, "sell": r["sell"] or 0, "net": r["net"] or 0,
        "buy_amount": float(r["buy_amt"] or 0),
        "sell_amount": float(r["sell_amt"] or 0),
    } for r in day_rows]
    # Copies: same broker can be in both lists; shared dicts let the
    # selling verdict overwrite the buying verdict (Alex screenshot bug).
    top_buyers = [dict(r) for r in
                  sorted(day, key=lambda x: x["buy"], reverse=True)[:15]]
    top_sellers = [dict(r) for r in
                   sorted(day, key=lambda x: x["sell"], reverse=True)[:15]]
    for r in top_buyers:
        r["decision"] = _decision(
            "Heaviest Buying", "Observe — not a buy signal alone",
            f"Broker {r['broker']} clients bought {r['buy']:,} kitta today.",
            "One day of flow can be bulk/cross; confirm persistence.")
    for r in top_sellers:
        r["decision"] = _decision(
            "Heaviest Selling", "Caution on their heavy stocks",
            f"Broker {r['broker']} clients sold {r['sell']:,} kitta today.",
            "Selling may be profit booking, not distribution; check price effect.")
    # Entry/Exit: last 5D vs prior 25D, one conditional aggregation;
    # filtering + limiting in DB, never all pairs into Python.
    entry, exit_rows = [], []
    if len(dates) >= 10:
        recent_from = dates[-5]
        base = (
            BrokerDailySummary.objects.filter(
                date__gte=dates[0], date__lte=latest)
            .values("company__symbol", "broker__code")
            .annotate(
                net_5d=Sum(Case(When(date__gte=recent_from,
                                      then="net_quantity"), default=0,
                                 output_field=IntegerField())),
                net_prior=Sum(Case(When(date__lt=recent_from,
                                         then="net_quantity"), default=0,
                                    output_field=IntegerField())),
            )
        )
        entry = [{"symbol": r["company__symbol"], "broker": r["broker__code"],
                  "net_5d": r["net_5d"], "net_prior": r["net_prior"]}
                 for r in base.filter(net_5d__gte=1000, net_prior__lte=0)
                 .order_by("-net_5d")[:30]]
        exit_rows = [{"symbol": r["company__symbol"],
                      "broker": r["broker__code"],
                      "net_5d": r["net_5d"], "net_prior": r["net_prior"]}
                     for r in base.filter(net_5d__lte=-1000, net_prior__gt=0)
                     .order_by("net_5d")[:30]]
        for r in entry:
            r["decision"] = _decision(
                "Broker Entry", "Buy Watch — confirm breakout/support",
                f"Broker {r['broker']} clients turned net buyers of "
                f"{r['symbol']} (+{r['net_5d']:,} in 5D after "
                f"{r['net_prior']:+,} before).",
                "New flow can be one bulk client; verify contracts/volume.")
        for r in exit_rows:
            r["decision"] = _decision(
                "Broker Exit Warning", "Avoid / Reduce Watch",
                f"Broker {r['broker']} clients flipped to net selling "
                f"{r['symbol']} ({r['net_5d']:,} in 5D after "
                f"+{r['net_prior']:,} accumulation).",
                "Exit after accumulation often precedes weakness; check support.")
    return {"latest_date": latest, "days": len(dates), "favorite": favorite,
            "top_buyers": top_buyers, "top_sellers": top_sellers,
            "entry": entry, "exit": exit_rows}


# ---------- Broker Top Buy/Sell with windows + top stocks ----------
TOP_WINDOWS = [1, 2, 5, 7, 30, 50, 100, 200, 300, 360]


def _exclude_mutual_funds(qs):
    """Drop mutual-fund stocks (Alex: they must not appear here).

    Identified from stored company data only: sector mentioning
    mutual fund, or a fund name. Ordinary companies are untouched.
    """
    return qs.exclude(
        Q(company__sector__icontains="mutual")
        | Q(company__name__icontains="mutual fund")
        | Q(company__name__icontains=" fund")
        | Q(company__name__iendswith="fund"))


def _net_fields(row):
    row["net_label"] = "Net Buy" if row["net"] >= 0 else "Net Sell"
    row["net_abs"] = abs(row["net"])
    return row


def _top_verdict(row, side, window_label):
    net = row["net"]
    why = (f"{window_label}: {row['buy']:,} units bought, "
           f"{row['sell']:,} units sold, {row['net_label'].lower()} "
           f"{row['net_abs']:,} units.")
    risk = "Confirm price, volume and support before entry."
    if side == "buy":
        if net > 0:
            return _decision("Net Buying", "Review top bought stocks", why, risk)
        return _decision("Heavy Buying, Net Selling", "Caution", why, risk)
    if net < 0:
        return _decision("Net Selling", "Caution on top sold stocks", why, risk)
    return _decision("Heavy Selling, Net Buying",
                     "Review top bought stocks", why, risk)


def broker_top_buy_sell(window=1):
    """Top buying/selling brokers for a trading-day window, precomputed."""
    if window not in TOP_WINDOWS:
        window = 1
    # v3: professional English layout, side-specific stock lists;
    # old snapshots must not serve the previous payload.
    return _stored(f"broker-top-v4-{window}", _broker_fingerprint(),
                   lambda: _broker_top_uncached(window))


def _broker_top_uncached(window):
    dates = _broker_dates(360)
    stored_days = BrokerDailySummary.objects.values("date").distinct().count()
    if not dates:
        return {"window": window, "actual_days": 0, "stored_days": 0,
                "latest_date": None, "from_date": None,
                "top_buyers": [], "top_sellers": [], "decision": None}
    actual = min(window, len(dates))
    from_date, latest = dates[-actual], dates[-1]
    label = f"{actual} trading day" + ("s" if actual != 1 else "")
    base = _exclude_mutual_funds(BrokerDailySummary.objects.filter(
        date__gte=from_date, date__lte=latest))
    totals = list(base.values("broker_id", "broker__code", "broker__name")
                  .annotate(buy=Sum("buy_quantity"),
                            sell=Sum("sell_quantity"),
                            net=Sum(F("buy_quantity") - F("sell_quantity"))))
    def _row(r):
        return _net_fields({"broker": r["broker__code"],
                "broker_name": r["broker__name"] or "",
                "buy": r["buy"] or 0, "sell": r["sell"] or 0,
                "net": r["net"] or 0})
    top_buyers = [_row(r) for r in
                  sorted(totals, key=lambda x: x["buy"] or 0,
                         reverse=True)[:15]]
    top_sellers = [_row(r) for r in
                   sorted(totals, key=lambda x: x["sell"] or 0,
                          reverse=True)[:15]]
    # Top-5 bought/sold stocks per listed broker: ONE grouped query for
    # the union of listed brokers (<=30), filtered in DB.
    codes = {r["broker"] for r in top_buyers + top_sellers}
    per_stock = defaultdict(list)
    if codes:
        for r in (base.filter(broker__code__in=codes)
                  .values("broker__code", "company__symbol",
                          "company__name")
                  .annotate(buy=Sum("buy_quantity"),
                            sell=Sum("sell_quantity"),
                            net=Sum(F("buy_quantity") - F("sell_quantity")))):
            per_stock[r["broker__code"]].append(_net_fields({
                "symbol": r["company__symbol"],
                "name": r["company__name"] or "",
                "buy": r["buy"] or 0, "sell": r["sell"] or 0,
                "net": r["net"] or 0}))
    for rows, side in ((top_buyers, "buy"), (top_sellers, "sell")):
        for row in rows:
            stocks = per_stock.get(row["broker"], [])
            if side == "buy":
                row["top_bought"] = sorted(
                    stocks, key=lambda x: x["buy"], reverse=True)[:5]
                row["top_sold"] = []
            else:
                row["top_bought"] = []
                row["top_sold"] = sorted(
                    stocks, key=lambda x: x["sell"], reverse=True)[:5]
            row["decision"] = _top_verdict(row, side, label)
    # Decision card: short window vs long window for the same top brokers.
    decision = _top_decision(window, dates, codes, top_buyers, top_sellers)
    return {"window": window, "actual_days": actual,
            "stored_days": stored_days, "latest_date": latest,
            "from_date": from_date, "top_buyers": top_buyers,
            "top_sellers": top_sellers, "decision": decision}


def _top_decision(window, dates, codes, top_buyers, top_sellers):
    if not codes or not top_buyers:
        return None
    short_n = min(window, 7, len(dates))
    long_n = min(100, len(dates))
    def _net(n):
        rows = (_exclude_mutual_funds(BrokerDailySummary.objects.filter(
                    broker__code__in=codes,
                    date__gte=dates[-n], date__lte=dates[-1]))
                .aggregate(net=Sum(F("buy_quantity") - F("sell_quantity"))))
        return rows["net"] or 0
    short_net, long_net = _net(short_n), _net(long_n)
    top = top_buyers[0]
    risk = "Confirm price, volume and support before entry."
    if short_net > 0 and long_net > 0:
        verdict, action = "Accumulation Continuing", "Buy Watch"
        why = (f"Top brokers: net buy {short_net:,} units ({short_n}D) "
               f"and {long_net:,} units ({long_n}D). "
               f"Broker {top['broker']} leads buying.")
    elif short_net > 0:
        verdict, action = "Fresh Buying After Distribution", "Watch"
        why = (f"Top brokers: net buy {short_net:,} units ({short_n}D) "
               f"against net sell {abs(long_net):,} units ({long_n}D). "
               "Confirmation is still required.")
    elif long_net > 0:
        verdict, action = "Profit Booking Warning", "Caution"
        why = (f"Top brokers: net buy {long_net:,} units ({long_n}D), "
               f"but net sell {abs(short_net):,} units ({short_n}D).")
    else:
        verdict, action = "Distribution Continuing", "Avoid / Wait"
        why = (f"Top brokers: net sell {abs(short_net):,} units "
               f"({short_n}D) and {abs(long_net):,} units ({long_n}D).")
    return _decision(verdict, action, why, risk)


def broker_detail(code, window=1):
    """One broker across all windows; snapshot-cached, MF excluded."""
    broker = Broker.objects.filter(code=str(code)).first()
    if broker is None:
        return None
    if window not in TOP_WINDOWS:
        window = 1
    return _stored(f"broker-detail-v1-{broker.code}-{window}",
                   _broker_fingerprint(),
                   lambda: _broker_detail_uncached(broker, window))


def _broker_detail_uncached(broker, window):
    dates = _broker_dates(360)
    stored_days = BrokerDailySummary.objects.values("date").distinct().count()
    if not dates:
        return {"broker": broker.code, "broker_name": broker.name or "",
                "window": window, "actual_days": 0,
                "stored_days": 0, "latest_date": None, "from_date": None,
                "windows": [], "top_bought": [], "top_sold": []}
    actual = min(window, len(dates))
    from_date, latest = dates[-actual], dates[-1]
    base = _exclude_mutual_funds(BrokerDailySummary.objects.filter(
        broker=broker, date__gte=dates[0], date__lte=latest))
    # One conditional aggregation for every window total.
    agg = {}
    for w in TOP_WINDOWS:
        start = dates[-min(w, len(dates))]
        for field, col in (("buy", "buy_quantity"),
                           ("sell", "sell_quantity"),
                           ("net", "net_quantity")):
            agg[f"{field}_{w}"] = Sum(
                Case(When(date__gte=start, then=col), default=0,
                     output_field=IntegerField()))
    totals = base.aggregate(**agg)
    windows = []
    for w in TOP_WINDOWS:
        row = _net_fields({
            "days": w, "actual_days": min(w, len(dates)),
            "buy": totals[f"buy_{w}"] or 0,
            "sell": totals[f"sell_{w}"] or 0,
            "net": totals[f"net_{w}"] or 0})
        windows.append(row)
    selected = next(r for r in windows if r["days"] == window)
    stocks = [_net_fields({
        "symbol": r["company__symbol"], "name": r["company__name"] or "",
        "buy": r["buy"] or 0, "sell": r["sell"] or 0,
        "net": r["net"] or 0})
        for r in (base.filter(date__gte=from_date)
                  .values("company__symbol", "company__name")
                  .annotate(buy=Sum("buy_quantity"),
                            sell=Sum("sell_quantity"),
                            net=Sum(F("buy_quantity") - F("sell_quantity"))))]
    return {"broker": broker.code, "broker_name": broker.name or "",
            "window": window, "actual_days": actual,
            "stored_days": stored_days, "latest_date": latest,
            "from_date": from_date, "selected": selected,
            "windows": windows,
            "top_bought": sorted(stocks, key=lambda x: x["buy"],
                                 reverse=True)[:10],
            "top_sold": sorted(stocks, key=lambda x: x["sell"],
                               reverse=True)[:10]}


# ---------- Page definitions ----------

def _stock_rows(stocks, predicate, sort_key, reverse=False, limit=40):
    rows = [s for s in stocks if predicate(s)]
    rows.sort(key=sort_key, reverse=reverse)
    return rows[:limit]


def _near_low_decision(s, label):
    if (s["change_pct"] or 0) > 0 and (s["volume_ratio"] or 0) >= 1.5:
        return _decision("Near Low + Reversal Interest", "Buy Watch",
                         f"Only {s[label]:.1f}% above the low with green close "
                         f"and {s['volume_ratio']:.1f}x volume.",
                         "Near-low stocks can fall further; stop below the low.")
    return _decision("Near Low — No Confirmation Yet", "Wait",
                     f"Only {s[label]:.1f}% above the low; cheap is not a signal.",
                     "Falling knife risk until reversal candle + volume confirm.")


def _near_high_decision(s, label):
    if (s["volume_ratio"] or 0) >= 1.5 and (s["change_pct"] or 0) > 0:
        return _decision("Near High + Momentum", "Buy Watch on breakout/retest",
                         f"Only {s[label]:.1f}% below the high with "
                         f"{s['volume_ratio']:.1f}x volume.",
                         "Do not chase extended candles; wait for retest.")
    return _decision("Near High — Extended", "Wait / Avoid chasing",
                     f"Only {s[label]:.1f}% below the high without volume push.",
                     "Resistance rejection risk is high near highs.")


def market_breadth(direction):
    """All latest-day stocks in one breadth group, from the snapshot."""
    snap = load_snapshot()
    if direction == "advances":
        rows = [s for s in snap["stocks"] if (s["change_pct"] or 0) > 0.05]
    elif direction == "declines":
        rows = [s for s in snap["stocks"] if (s["change_pct"] or 0) < -0.05]
    elif direction == "unchanged":
        rows = [s for s in snap["stocks"] if s["change_pct"] is not None and -0.05 <= s["change_pct"] <= 0.05]
    else:
        return None
    return {"latest_date": snap["latest_date"], "market": snap["market"],
            "direction": direction, "rows": rows}


PAGES = {}


def _page(slug, title, category, description, builder):
    PAGES[slug] = {"slug": slug, "title": title, "category": category,
                   "description": description, "builder": builder}


def _sections_market(snap, broker):
    m = snap["market"]
    stocks = snap["stocks"]
    return [
        {"title": "Market Breadth", "kind": "market", "rows": [m]},
        {"title": "Top Turnover", "kind": "market_table", "side": "left",
         "rows": _stock_rows(stocks, lambda s: s["turnover"] > 0,
                             lambda s: s["turnover"], True, 10)},
        {"title": "Top Volume", "kind": "market_table", "side": "right",
         "rows": _stock_rows(stocks, lambda s: s["volume"] > 0,
                             lambda s: s["volume"], True, 10)},
    ]


def _sections_toppers(snap, broker):
    stocks = snap["stocks"]
    return [
        {"title": "Top Gainers", "kind": "market_table", "side": "left",
         "rows": _stock_rows(stocks, lambda s: (s["change_pct"] or 0) > 0,
                             lambda s: s["change_pct"], True, 15)},
        {"title": "Top Losers", "kind": "market_table", "side": "right",
         "rows": _stock_rows(stocks, lambda s: (s["change_pct"] or 0) < 0,
                             lambda s: s["change_pct"], False, 15)},
        {"title": "Top Turnover", "kind": "market_table", "side": "left",
         "rows": _stock_rows(stocks, lambda s: s["turnover"] > 0,
                             lambda s: s["turnover"], True, 15)},
        {"title": "Top Volume", "kind": "market_table", "side": "right",
         "rows": _stock_rows(stocks, lambda s: s["volume"] > 0,
                             lambda s: s["volume"], True, 15)},
    ]


def _near_high_low_page(dist_key, low_key, high_key, limit_pct,
                        low_label, high_label, dist_label, risk_line,
                        opp_label, opp_from_high,
                        display_low_key=None, display_high_key=None):
    """Clean Near High/Low list: ordinary shares only (snapshot already
    filters mutual funds/promoter/debentures), no AI Decision block.

    Selection/distance use dist_key (stored all-time on the all-time
    pages); displayed range columns may differ (1 Year Low/High there,
    per Alex 2026-12-26 — no Stored All-Time price columns)."""
    display_low_key = display_low_key or low_key
    display_high_key = display_high_key or high_key

    def builder(snap, broker):
        rows = []
        for s in snap["stocks"]:
            dist = s.get(dist_key)
            if dist is None or dist > limit_pct:
                continue
            row = dict(s)
            row["range_low"] = s.get(display_low_key)
            row["range_high"] = s.get(display_high_key)
            row["dist_pct"] = dist
            # Opposite-extreme distance: % below the high (low pages,
            # e.g. 63% below 52W high) or % above the low (high pages).
            if opp_from_high:
                row["opp_dist_pct"] = (
                    _pct(row["range_high"] - s["close"], row["range_high"])
                    if row["range_high"] else None)
            else:
                row["opp_dist_pct"] = (
                    _pct(s["close"] - row["range_low"], row["range_low"])
                    if row["range_low"] else None)
            rows.append(row)
        rows.sort(key=lambda s: s["dist_pct"])
        return [{"title": "Stocks", "kind": "near_high_low", "rows": rows,
                 "low_label": low_label, "high_label": high_label,
                 "dist_label": dist_label, "risk_line": risk_line,
                 "opp_label": opp_label,
                 "show_history": dist_key.startswith("alltime")}]
    return builder


def _below_180_page(snap, broker):
    """Informational page (Alex 2026-12-27): clean professional table
    like Near 1Y/All-Time pages — no AI Decision box, no RSI/Verdict/
    Why-Risk columns, one concise risk line."""
    rows = [dict(s) for s in snap["stocks"]
            if s.get("ma180_dist_pct") is not None
            and s["ma180_dist_pct"] < 0]
    rows.sort(key=lambda s: s["ma180_dist_pct"])
    return [{"title": "Stocks", "kind": "below_180", "rows": rows,
             "risk_line": "Below long-term average — downtrend risk "
                          "until a base and reversal confirmation form."}]


def _unusual_volume_page(snap, broker):
    """Informational page (Alex 2026-12-27): clean professional table
    like Near/Below-180 pages — no AI Decision box, no RSI/Verdict/
    Why-Risk columns, one concise risk line."""
    rows = [dict(s) for s in snap["stocks"]
            if (s.get("volume_ratio") or 0) >= 2
            and (s.get("volume") or 0) >= 1000]
    rows.sort(key=lambda s: s["volume_ratio"], reverse=True)
    return [{"title": "Stocks", "kind": "unusual_volume", "rows": rows,
             "risk_line": "Unusual volume can be distribution or bulk/"
                          "cross contracts — check price direction and "
                          "Broker Zone before acting."}]


def _volatility_page(snap, broker):
    """Distinct volatility dashboard: summary + heatmap + badges.
    Informational - no AI Decision, no RSI/Verdict. Stored candles only."""
    rows = [dict(s) for s in snap["stocks"] if s.get("atr_pct")]
    rows.sort(key=lambda s: s["atr_pct"], reverse=True)
    atrs = sorted(s["atr_pct"] for s in rows)
    top = [dict(s) for s in rows[:12]]
    max_atr = top[0]["atr_pct"] if top else 1
    for s in top:
        s["heat_width"] = round(s["atr_pct"] / max_atr * 100)
    summary = {
        "median_atr_pct": statistics.median(atrs) if atrs else None,
        "most_volatile": rows[0] if rows else None,
        "squeeze_count": sum(1 for s in rows if s.get("vol_state") == "Squeeze"),
        "expansion_count": sum(1 for s in rows
                               if s.get("vol_state") in ("Expansion", "Extreme")),
        "high_risk_count": sum(1 for s in rows
                               if s.get("vol_risk") in ("High", "Very High")),
        "total": len(rows),
    }
    return [{"title": "Stocks", "kind": "volatility", "rows": rows,
             "summary": summary, "heatmap": top,
             "risk_line": "High ATR% means wide daily swings - stops get "
                          "hit easily; size positions by volatility."}]


def _rsi_screener_page(snap, broker):
    """Professional two-panel RSI screener (Alex 2026-12-27): left
    Overbought RSI>70 sorted high first, right Oversold RSI<30 sorted
    low first. Informational - no AI Decision box, one risk line.
    Snapshot already holds ordinary shares only with RSI(14)."""
    overbought = [dict(s) for s in snap["stocks"]
                  if s.get("rsi") is not None and s["rsi"] > 70]
    oversold = [dict(s) for s in snap["stocks"]
                if s.get("rsi") is not None and s["rsi"] < 30]
    overbought.sort(key=lambda s: s["rsi"], reverse=True)
    oversold.sort(key=lambda s: s["rsi"])
    for s in overbought + oversold:
        s["rsi_bar"] = max(0, min(100, round(s["rsi"])))
    return [{"title": "RSI Screener", "kind": "rsi_screener",
             "rows": overbought + oversold,
             "overbought": overbought, "oversold": oversold,
             "guide_line": "RSI(14) measures momentum from 0 to 100. "
                           "Above 70 = overbought (price rose fast, "
                           "pullback risk). Below 30 = oversold (price "
                           "fell fast, bounce possible). RSI alone is "
                           "not a buy or sell signal.",
             "risk_line": "Overbought stocks can keep rising and "
                          "oversold stocks can keep falling - confirm "
                          "with price structure and volume before acting."}]


def _sr_page(snap, broker):
    """Professional Support/Resistance table: pivot-cluster zones from
    adjusted candles (snapshot), strength from touches/volume/recency/
    confluence, edge distance, breakout/breakdown watch. No invented
    levels - stocks without a zone are excluded, never guessed."""
    rows = [dict(s) for s in snap["stocks"]
            if s.get("support_zone") or s.get("resistance_zone")]
    rows.sort(key=lambda s: s["sr_nearest_dist_pct"]
              if s.get("sr_nearest_dist_pct") is not None else 999)
    def count(status):
        return sum(1 for s in rows if s.get("sr_status") == status)
    summary = {
        "total": len(rows),
        "near_support": count("Near Support"),
        "near_resistance": count("Near Resistance"),
        "breakout_watch": count("Breakout Watch") + count("Breakout"),
        "breakdown_watch": count("Breakdown Watch") + count("Breakdown"),
        "strong_support": sum(1 for s in rows if s.get("support_zone")
                              and s["support_zone"]["strength"] == "Strong"),
        "strong_resistance": sum(1 for s in rows if s.get("resistance_zone")
                                 and s["resistance_zone"]["strength"] == "Strong"),
    }
    return [{"title": "Stocks", "kind": "support_resistance",
             "rows": rows, "summary": summary,
             "risk_line": "Levels are zones, not exact prices - a daily "
                          "close through the zone with volume "
                          "invalidates it. Confirm before acting."}]



def _sideways_page(snap, broker):
    """Sideways bases of any duration within the last ~1 year
    (3-6 / 6-9 / 9-12 months; see sideways_base). No AI Decision."""
    rows = [dict(s) for s in snap["stocks"] if s.get("sideways")]
    rows.sort(key=lambda s: s["sideways"]["score"], reverse=True)
    def count(status):
        return sum(1 for s in rows if s["sideways"]["status"] == status)
    def count_bucket(bucket):
        return sum(1 for s in rows
                   if s["sideways"]["duration_bucket"] == bucket)
    summary = {
        "total": len(rows),
        "dur_3_6": count_bucket("3-6"),
        "dur_6_9": count_bucket("6-9"),
        "dur_9_12": count_bucket("9-12"),
        "breakout_watch": count("Breakout Watch") + count("Breakout"),
        "near_top": count("Near Top"),
        "near_bottom": count("Near Bottom"),
        "breakdown_watch": count("Breakdown Watch") + count("Breakdown"),
        "strong": sum(1 for s in rows
                      if s["sideways"]["quality"] == "Strong"),
        "longest": max((s["sideways"]["duration_months"] for s in rows),
                       default=None),
    }
    return [{"title": "Stocks", "kind": "sideways", "rows": rows,
             "summary": summary,
             "guide_line": "Consolidation of any duration within the "
                           "last 1 year is shown - a 3, 6 or 11 month "
                           "base all appear. Use the duration cards to "
                           "filter 3-6, 6-9 or 9-12 month bases.",
             "risk_line": "A sideways base can break down as well as "
                          "up - wait for a daily close outside the "
                          "range with volume, and keep a stop below "
                          "the range."}]


def _breakout_page(snap, broker):
    """Breakout left / Breakdown right: 20/60/120/250D windows on
    adjusted candles, last-10-session events with Fresh / Holding /
    Retest / Extended / False status (see breakout.py). No AI
    Decision box; each row carries its own status and action."""
    def rows(key):
        out = []
        for s in snap["stocks"]:
            detail = s.get(key)
            if detail:
                out.append(dict(s, bo=detail))
        out.sort(key=lambda s: s["bo"]["score"], reverse=True)
        return out
    breakouts = rows("breakout_detail")
    breakdowns = rows("breakdown_detail")
    both = breakouts + breakdowns
    summary = {
        "total": len(both),
        "breakouts": len(breakouts),
        "breakdowns": len(breakdowns),
        "confirmed": sum(1 for s in both
                         if s["bo"]["volume_label"] == "Confirmed"
                         and not s["bo"]["status"].startswith("False")),
        "retest": sum(1 for s in both
                      if s["bo"]["status"].startswith("Retest")),
        "long_window": sum(1 for s in both if s["bo"]["window"] >= 120),
        "false_events": sum(1 for s in both
                            if s["bo"]["status"].startswith("False")),
        "extended": sum(1 for s in both
                        if s["bo"]["status"] == "Extended"),
    }
    return [{"title": "Stocks", "kind": "breakout", "rows": both,
             "breakouts": breakouts, "breakdowns": breakdowns,
             "summary": summary,
             "guide_line": "20, 60, 120 and 250-day range breakouts "
                           "and breakdowns from the last 10 sessions - "
                           "not only 60 days. A longer window broken "
                           "is a stronger signal.",
             "risk_line": "A breakout that closes back below its "
                          "level has failed. Do not chase Extended "
                          "stocks far beyond the level."}]


def _generic_stock_page(predicate, sort_key, reverse, decision_fn):
    def builder(snap, broker):
        rows = _stock_rows(snap["stocks"], predicate, sort_key, reverse)
        out = []
        for s in rows:
            row = dict(s)
            row["decision"] = decision_fn(s)
            out.append(row)
        return [{"title": "Stocks", "kind": "stock", "rows": out}]
    return builder


_page("market", "Market Overview", "Market Information",
      "Advances, declines, turnover and volume with a clear market decision.",
      _sections_market)
_page("market-toppers", "Market Toppers", "Market Information",
      "Top gainers, losers, turnover and volume of the latest stored day.",
      _sections_toppers)
_page("top-gainers-losers", "Top Gainers / Losers", "Market Information",
      "Biggest movers. Circuit movers need next-day confirmation, not chasing.",
      lambda snap, broker: _sections_toppers(snap, broker)[:2])
_page("near-1y-low", "Near 1 Year Low", "Premium Services",
      "Stocks within 10% of their 52-week low.",
      _near_high_low_page(
          "year_low_dist_pct", "year_low", "year_high", 10,
          "52W Low", "52W High", "Above 52W Low",
          "Falling knife risk until reversal candle plus volume confirmation.",
          "Below 52W High", True))
_page("near-1y-high", "Near 1 Year High", "Premium Services",
      "Stocks within 10% of their 52-week high.",
      _near_high_low_page(
          "year_high_dist_pct", "year_low", "year_high", 10,
          "52W Low", "52W High", "Below 52W High",
          "Resistance rejection risk near highs until a volume-backed breakout holds.",
          "Above 52W Low", False))
_page("near-alltime-low", "Near All-Time Low", "Premium Services",
      "Stocks within 15% of their stored all-time low (full stored history; History Since shows where our data starts).",
      _near_high_low_page(
          "alltime_low_dist_pct", "alltime_low", "alltime_high", 15,
          "1 Year Low", "1 Year High", "Above All-Time Low",
          "Falling knife risk until reversal candle plus volume confirmation.",
          "Below 1 Year High", True,
          display_low_key="year_low", display_high_key="year_high"))
_page("near-alltime-high", "Near All-Time High", "Premium Services",
      "Stocks within 15% of their stored all-time high (full stored history; History Since shows where our data starts).",
      _near_high_low_page(
          "alltime_high_dist_pct", "alltime_low", "alltime_high", 15,
          "1 Year Low", "1 Year High", "Below All-Time High",
          "Resistance rejection risk near highs until a volume-backed breakout holds.",
          "Above 1 Year Low", False,
          display_low_key="year_low", display_high_key="year_high"))
_page("below-180d-average", "Below 180-Day Average", "Premium Services",
      "Stocks trading below their 180-day average price.",
      _below_180_page)
_page("unusual-volume", "Unusual Volume", "Premium Services",
      "Stocks trading at least 2x their 20-day average volume.",
      _unusual_volume_page)
_page("stock-volatility", "Stock Volatility", "Premium Services",
      "ATR%, realised volatility, percentile rank and squeeze/expansion state from stored candles.",
      _volatility_page)
_page("circuit-counts", "Circuit Counts", "Premium Services",
      "Live upper/lower circuit stocks and circuit counts during "
      "market hours. Service coming soon.",
      lambda snap, broker: [])
_page("rsi-screener", "RSI Screener", "Premium Services",
      "Overbought RSI above 70 on the left, oversold RSI below 30 on the right.",
      _rsi_screener_page)
_page("support-resistance", "Support / Resistance Table", "Premium Services",
      "Nearest support/resistance zones from adjusted candles: strength, "
      "distance and breakout/breakdown watch.",
      _sr_page)
_page("sideways-detector", "Sideways Stock Detector", "Premium Services",
      "Stocks consolidating sideways within the last 1 year - any "
      "duration from about 3 to 12 months: range, duration, touches, "
      "volume contraction and breakout watch.",
      _sideways_page)
_page("breakout-breakdown", "Breakout / Breakdown Stocks", "Premium Services",
      "20/60/120/250-day range breakouts and breakdowns: level, "
      "volume confirmation, retest and false-breakout status.",
      _breakout_page)
_page("broker-favorite", "Broker Favorite", "Broker Zone",
      "Broker-client pairs with persistent net buying over stored 30 days.",
      lambda snap, broker: [{"title": "Persistent Net Buying (30D)",
                             "kind": "broker_stock",
                             "rows": broker["favorite"]}])
_page("broker-top-buy-sell", "Broker Top Buy / Sell", "Broker Zone",
      "",
      lambda snap, broker: [
          {"title": f"Top Buying Brokers ({broker['top']['actual_days']}D)",
           "kind": "broker_day", "side": "left",
           "rows": broker["top"]["top_buyers"]},
          {"title": f"Top Selling Brokers ({broker['top']['actual_days']}D)",
           "kind": "broker_day", "side": "right",
           "rows": broker["top"]["top_sellers"]}])
_page("broker-entry-exit", "Broker Entry / Exit", "Broker Zone",
      "Broker-client flow flipping direction: last 5D vs prior 25D.",
      lambda snap, broker: [
          {"title": "Broker Entry (new net buying)", "kind": "broker_stock",
           "rows": broker["entry"]},
          {"title": "Broker Exit (accumulation flipping to selling)",
           "kind": "broker_stock", "rows": broker["exit"]}])

MENU = [
    ("Market Information", [
        ("Market Overview", "market"), ("Market Toppers", "market-toppers"),
        ("Top Gainers / Losers", "top-gainers-losers"),
        ("Daily Candle Footprint", "daily-candle-footprint"),
    ]),
    ("Broker Zone", [
        ("Accumulation / Distribution", None),  # existing broker_zone
        ("Broker Favorite", "broker-favorite"),
        ("Broker HeatMap", "broker-heatmap-existing"),
        ("Broker Top Buy / Sell", "broker-top-buy-sell"),
        ("Broker Entry / Exit", "broker-entry-exit"),
    ]),
    ("Premium Services", [
        ("Near 1 Year Low", "near-1y-low"),
        ("Near 1 Year High", "near-1y-high"),
        ("Near All-Time Low", "near-alltime-low"),
        ("Near All-Time High", "near-alltime-high"),
        ("Below 180-Day Average", "below-180d-average"),
        ("Unusual Volume", "unusual-volume"),
        ("Stock Volatility", "stock-volatility"),
        ("Circuit Counts", "circuit-counts"),
        ("RSI Screener", "rsi-screener"),
        ("Support / Resistance Table", "support-resistance"),
        ("Sideways Detector", "sideways-detector"),
        ("Breakout / Breakdown", "breakout-breakdown"),
    ]),
]


def phase1_page(slug, window=1):
    page = PAGES.get(slug)
    if not page:
        return None
    # Stock pages never touch broker tables and vice versa: the old code
    # ran BOTH heavy scans on every one of the 18 pages.
    needs_broker = page["category"] == "Broker Zone"
    # Coming-soon pages show no data; skip the snapshot scan entirely.
    snap = ({"latest_date": None, "stocks": [], "market": {}}
            if needs_broker or slug == "circuit-counts"
            else load_snapshot())
    broker = (broker_features() if needs_broker else
              {"latest_date": None, "days": 0, "favorite": [],
               "top_buyers": [], "top_sellers": [], "entry": [], "exit": []})
    windows = None
    if slug == "broker-top-buy-sell":
        broker = dict(broker)
        broker["top"] = broker_top_buy_sell(window)
        windows = [{"days": w, "active": w == broker["top"]["window"],
                    "capped": w > broker["top"]["stored_days"]}
                   for w in TOP_WINDOWS]
    sections = page["builder"](snap, broker)
    # Page-level decision: first row decision or market decision.
    page_decision = (None if slug in ("market", "market-toppers",
                                       "top-gainers-losers", "near-1y-low",
                                       "near-1y-high", "near-alltime-low",
                                       "near-alltime-high", "below-180d-average",
                                       "unusual-volume", "stock-volatility",
                                       "circuit-counts", "rsi-screener",
                                       "support-resistance",
                                       "sideways-detector",
                                       "breakout-breakdown")
                     else snap["market"].get("decision"))
    if slug == "broker-top-buy-sell" and broker.get("top", {}).get("decision"):
        page_decision = broker["top"]["decision"]
    for section in sections if slug != "broker-top-buy-sell" else []:
        for row in section["rows"]:
            if isinstance(row, dict) and row.get("decision"):
                page_decision = row["decision"]
                break
        else:
            continue
        break
    return {
        "page": page, "sections": sections,
        "latest_date": snap["latest_date"] or broker["latest_date"],
        "broker_date": broker["latest_date"], "broker_days": broker["days"],
        "market": snap["market"], "page_decision": page_decision,
        "menu": MENU, "windows": windows,
        "top": broker.get("top") if needs_broker else None,
    }
