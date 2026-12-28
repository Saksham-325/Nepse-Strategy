"""Market-wide broker accumulation / distribution ranking.

Research basis (principles only, original implementation):
* ShareHub-style broker analysis: net quantity, accumulation % and
  average rate per broker, several windows, volume vs turnover views.
* Wyckoff effort-vs-result: heavy concentrated buying with little price
  rise can mean absorption; persistent selling into rising price can
  mean distribution. Price/volume context is therefore shown with flow.
* Professional screeners: summary cards that filter, one clear table,
  data-as-of, methodology and limits on the page.

Honesty rules: broker flow = all clients through a broker firm, never a
holding or a person. Summary data cannot prove bulk/cross/fake flow, so
two-sided concentration is flagged "verify", never called fake. No
BO/holding data is invented. Results are precomputed into
PrecomputedSnapshot; the page reads one JSON row.
"""

from collections import defaultdict

from django.db.models import Avg, Count, F, Q, Sum

from .broker_zone import _pct, _summary_fingerprint, available_broker_dates
from .models import BrokerDailySummary, Company, DailyPrice, PrecomputedSnapshot
from .scanner import is_ordinary_share

AD_WINDOWS = (1, 5, 10, 20, 30)
SNAPSHOT_KEY = "broker-accum-v5"
TOP_N = 40


def _price_context(side, price_return):
    """Price-context points T (0-10); magnitude matters, missing = 0.

    Accumulation: flat price under concentrated buying = absorption
    (full points); a moderate rise = markup (points taper as the move
    extends); price falling despite buying = weakness/supply overhead.
    Distribution: selling into a rising price = distribution into
    strength; price falling with the selling = weakness confirmed;
    very extended moves either way taper (already priced / absorbed).
    """
    if price_return is None:
        return 0, "Price data missing — no price points"
    r = price_return
    if side == "accumulation":
        if -2 <= r <= 2:
            return 10, "Absorption — buying without price running away"
        if 2 < r <= 10:
            return round(10 - (r - 2) * 0.5, 1), "Markup — price confirming buying"
        if r > 10:
            return round(max(0, 6 - (r - 10) * 0.3), 1), \
                "Extended markup — chasing risk"
        if r >= -10:
            return round(max(0, 10 - (abs(r) - 2) * 1.0), 1), \
                "Weakness — price falling despite buying"
        return 0, "Weakness — price falling despite buying"
    if 0 < r <= 5:
        return 10, "Distribution into strength — selling into rising price"
    if 5 < r <= 15:
        return round(10 - (r - 5) * 0.5, 1), \
            "Distribution into strength — selling into rising price"
    if r > 15:
        return round(max(0, 5 - (r - 15) * 0.25), 1), \
            "Demand absorbing supply — price still rising strongly"
    if -2 <= r <= 0:
        return 7, "Flat price — supply absorbed for now"
    if r >= -10:
        return round(min(10, 7 + (abs(r) - 2) * 0.375), 1), \
            "Weakness confirmed — price falling with selling"
    return round(max(0, 10 - (abs(r) - 10) * 0.5), 1), \
        "Extended decline — much selling already priced"


def _score_parts(conc, persistence, dominance, side, price_return,
                 days_available):
    """Exact C/P/D/T components; T is scaled price context, not binary."""
    t_points, t_label = _price_context(side, price_return)
    parts = {
        "c": round(min(45, conc * 1.5), 1),
        "p": round(persistence * 0.35, 1),
        "d": 10 if dominance else 0,
        "t": t_points,
        "t_label": t_label,
        "capped": days_available < 5,
    }
    total = parts["c"] + persistence * 0.35 + parts["d"] + parts["t"]
    if parts["capped"]:
        total = min(total, 45)
    parts["total"] = round(total, 1)
    return parts


def _score(conc, persistence, dominance, side, price_return, days_available):
    return _score_parts(conc, persistence, dominance, side, price_return,
                        days_available)["total"]


def _group_persistence(company_id, broker_codes, dates, side):
    """Days the top-3 group together was net buying (or net selling)."""
    if not broker_codes:
        return {"net_days": 0, "market_days": len(dates), "percent": 0}
    daily = (BrokerDailySummary.objects.filter(
        company_id=company_id, broker__code__in=broker_codes,
        date__gte=dates[0], date__lte=dates[-1])
        .values("date")
        .annotate(net=Sum(F("buy_quantity") - F("sell_quantity"))))
    if side == "buy":
        net_days = sum(1 for d in daily if (d["net"] or 0) > 0)
    else:
        net_days = sum(1 for d in daily if (d["net"] or 0) < 0)
    return {"net_days": net_days, "market_days": len(dates),
            "percent": _pct(net_days, len(dates))}


def _fill_group_persistence(rows, dates):
    """One batched query for all rows' top-3 group persistence."""
    if not rows:
        return
    daily = {}
    qs = (BrokerDailySummary.objects.filter(
        date__gte=dates[0], date__lte=dates[-1])
        .values("company_id", "broker__code", "date")
        .annotate(net=Sum(F("buy_quantity") - F("sell_quantity"))))
    for r in qs:
        daily[(r["company_id"], r["broker__code"], r["date"])] = r["net"] or 0
    for row in rows:
        for side, codes in (("buy", row.pop("_buy_codes")),
                            ("sell", row.pop("_sell_codes"))):
            net_days = 0
            for d in dates:
                total = sum(daily.get((row["_cid"], c, d), 0) for c in codes)
                if (side == "buy" and total > 0) or (side == "sell" and total < 0):
                    net_days += 1
            row[f"{side}_group_persistence"] = {
                "net_days": net_days, "market_days": len(dates),
                "percent": _pct(net_days, len(dates))}
        row.pop("_cid")


def _classify(buy_conc, sell_conc, buy_pers, sell_pers, price_return,
              days_available=99):
    """Return (label, tone, action, reasons)."""
    reasons = []
    if buy_conc >= 20 and sell_conc >= 20:
        reasons.append(
            f"Top-3 buyers absorbed {buy_conc:.1f}% and top-3 sellers supplied "
            f"{sell_conc:.1f}% of volume — a few brokers dominate both sides.")
        reasons.append("Summary data cannot prove bulk/cross contracts; verify "
                       "in the stock detail before calling this genuine.")
        return ("Two-sided concentration — verify", "warning",
                "Wait / verify contracts first", reasons)
    if buy_conc >= 15 and buy_conc >= sell_conc * 1.15 and buy_pers >= 50:
        strong = buy_conc >= 25 and buy_pers >= 70 and days_available >= 5
        reasons.append(f"Top-3 buying brokers net-absorbed {buy_conc:.1f}% of "
                       f"traded volume; top buyer net-bought on {buy_pers:.0f}% of market days.")
        if price_return is not None and price_return <= 2:
            reasons.append("Price has not run away yet — buying looks like "
                           "absorption, not chasing (effort vs result).")
        elif price_return is not None:
            reasons.append(f"Price already rose {price_return:.1f}% in the window; "
                           "do not chase without a pullback plan.")
        return ("Strong accumulation" if strong else "Accumulation watch",
                "positive",
                "Watchlist — confirm trend/S-R, paper-trade first", reasons)
    if sell_conc >= 15 and sell_conc >= buy_conc * 1.15 and sell_pers >= 50:
        strong = sell_conc >= 25 and sell_pers >= 70 and days_available >= 5
        reasons.append(f"Top-3 selling brokers net-supplied {sell_conc:.1f}% of "
                       f"traded volume; top seller net-sold on {sell_pers:.0f}% of market days.")
        if price_return is not None and price_return > 0:
            reasons.append("Price rose while supply came — classic distribution "
                           "into strength; demand is absorbing for now.")
        elif price_return is not None:
            reasons.append(f"Price fell {abs(price_return):.1f}% with the selling; "
                           "no sign supply is finished yet.")
        return ("Strong distribution" if strong else "Distribution watch",
                "negative",
                "Avoid new entry / protect existing position", reasons)
    reasons.append("Net buying and selling are spread across many brokers; "
                   "no broker-client group clearly dominates.")
    return ("Mixed / broad flow", "neutral", "No broker-flow edge — wait", reasons)


def compute_window(days):
    dates = available_broker_dates(limit=max(days, 1))
    if not dates:
        return {"days": days, "days_available": 0, "latest_date": None,
                "rows": [], "counts": {}}
    agg_rows = (
        BrokerDailySummary.objects.filter(date__gte=dates[0], date__lte=dates[-1])
        .values("company_id", "broker__code", "broker__name")
        .order_by()
        # Net is always recomputed as buy - sell; the stored
        # net_quantity column is never trusted.
        .annotate(total_buy=Sum("buy_quantity"), total_sell=Sum("sell_quantity"),
                  total_net=Sum(F("buy_quantity") - F("sell_quantity")),
                  buy_amount=Sum("buy_amount"), sell_amount=Sum("sell_amount"),
                  positive_days=Count(
                      "id", filter=Q(buy_quantity__gt=F("sell_quantity"))),
                  negative_days=Count(
                      "id", filter=Q(buy_quantity__lt=F("sell_quantity"))),
                  traded_days=Count(
                      "id", filter=Q(buy_quantity__gt=0) |
                      Q(sell_quantity__gt=0)))
    )
    by_company = defaultdict(list)
    for row in agg_rows:
        by_company[row["company_id"]].append(row)
    companies = {c.id: c for c in Company.objects.filter(
        id__in=by_company.keys(), is_active=True)}
    first_close, last_close, price_returns = {}, {}, {}
    _chain, _seen = {}, {}
    for cid, close, per_change in (DailyPrice.objects.filter(
            date__gte=dates[0], date__lte=dates[-1])
            .order_by("company_id", "date")
            .values_list("company_id", "close", "per_change")):
        first_close.setdefault(cid, float(close))
        last_close[cid] = float(close)
        # Adjusted return: compound official per_change (bonus/right safe).
        # 1D window uses that day's per_change; longer windows compound
        # every day after the first stored close in the window.
        if _seen.get(cid, 0) == 0 and len(dates) > 1:
            _chain[cid] = 1.0
        elif per_change is None:
            _chain[cid] = None
        elif cid not in _chain or _chain[cid] is not None:
            _chain[cid] = _chain.get(cid, 1.0) * (1 + float(per_change) / 100)
        _seen[cid] = _seen.get(cid, 0) + 1
    for cid, factor in _chain.items():
        if factor is not None:
            price_returns[cid] = round((factor - 1) * 100, 2)
    # Volume context: window average vs prior-20-session average.
    win_avg = {r["company_id"]: float(r["a"] or 0) for r in
               DailyPrice.objects.filter(date__gte=dates[0], date__lte=dates[-1])
               .values("company_id").annotate(a=Avg("volume"))}
    official_volume = {r["company_id"]: int(r["v"] or 0) for r in
                       DailyPrice.objects.filter(
                           date__gte=dates[0], date__lte=dates[-1])
                       .values("company_id").annotate(v=Sum("volume"))}
    prior_avg = {}
    prior_rows = (DailyPrice.objects.filter(date__lt=dates[0])
                  .order_by("company_id", "-date")
                  .values_list("company_id", "volume"))
    seen = defaultdict(list)
    for cid, vol in prior_rows:
        if len(seen[cid]) < 20:
            seen[cid].append(vol or 0)
    for cid, vols in seen.items():
        if vols:
            prior_avg[cid] = sum(vols) / len(vols)

    min_volume = 1000 if days > 1 else 500
    rows = []
    for cid, items in by_company.items():
        company = companies.get(cid)
        if not company or not is_ordinary_share(company):
            continue
        broker_volume = sum(i["total_buy"] or 0 for i in items)
        # Broker summaries can be incomplete. Using their own total as the
        # denominator would inflate concentration when data is missing.
        total_volume = official_volume.get(cid)
        if not total_volume:
            continue
        volume_coverage = (_pct(broker_volume, total_volume)
                           if total_volume else None)
        volume_incomplete = volume_coverage is None or not 95 <= volume_coverage <= 105
        if total_volume < min_volume:
            continue
        ordered = sorted(items, key=lambda x: x["total_net"] or 0, reverse=True)
        buyers = [i for i in ordered if (i["total_net"] or 0) > 0]
        sellers = [i for i in reversed(ordered) if (i["total_net"] or 0) < 0]
        if not buyers and not sellers:
            continue
        buy_conc = _pct(sum(i["total_net"] for i in buyers[:3]), total_volume)
        sell_conc = _pct(abs(sum(i["total_net"] for i in sellers[:3])), total_volume)
        # Score/classify persistence = single top broker (group of 3 is
        # net-positive most days and inflated scores); group is extra info.
        buy_pers = _pct(buyers[0]["positive_days"] or 0, len(dates)) if buyers else 0
        sell_pers = _pct(sellers[0]["negative_days"] or 0, len(dates)) if sellers else 0
        price_return = price_returns.get(cid)
        if price_return is None and len(dates) > 1 and first_close.get(cid):
            price_return = round((last_close[cid] / first_close[cid] - 1) * 100, 2)
        label, tone, action, reasons = _classify(
            buy_conc, sell_conc, buy_pers, sell_pers, price_return, len(dates))
        if len(dates) < 5 and tone in ("positive", "negative"):
            reasons.append(f"Only {len(dates)} trading day(s) in this window — "
                           "label capped at Watch, never Strong.")
        if tone == "neutral":
            continue  # ranking shows only meaningful flow
        accum_parts = _score_parts(buy_conc, buy_pers, buy_conc > sell_conc,
                                   "accumulation", price_return, len(dates))
        distrib_parts = _score_parts(sell_conc, sell_pers,
                                     sell_conc > buy_conc, "distribution",
                                     price_return, len(dates))
        accum_score = accum_parts["total"]
        distrib_score = distrib_parts["total"]
        if tone == "positive":
            score_side = "accumulation"
        elif tone == "negative":
            score_side = "distribution"
        else:  # two-sided: selected side is the stronger score, labelled
            score_side = ("accumulation" if accum_score >= distrib_score
                          else "distribution")
        score = accum_score if score_side == "accumulation" else distrib_score
        score_parts = (accum_parts if score_side == "accumulation"
                       else distrib_parts)
        # Same broker firm large on BOTH sides (gross buy and gross sell
        # each >=10% of official volume): rotation / two-way client flow,
        # possible cross activity — flag it, never call it proof.
        both_sides = [{
            "code": i["broker__code"], "name": i["broker__name"] or "",
            "buy": i["total_buy"] or 0, "sell": i["total_sell"] or 0,
            "buy_share": _pct(i["total_buy"] or 0, total_volume),
            "sell_share": _pct(i["total_sell"] or 0, total_volume),
        } for i in items
            if _pct(i["total_buy"] or 0, total_volume) >= 10
            and _pct(i["total_sell"] or 0, total_volume) >= 10]
        if both_sides:
            codes = ", ".join(str(b["code"]) for b in both_sides)
            reasons.append(
                f"Broker {codes} is large on both sides (gross buy and "
                "gross sell each at least 10% of volume) — two-way client "
                "flow / rotation; verify contracts before trusting the net.")
        if volume_incomplete:
            reasons.append(
                "Broker-summary coverage is incomplete vs official volume "
                f"({volume_coverage:.1f}%); concentration may be understated."
                if volume_coverage is not None else
                "Official volume missing; concentration uses broker volume.")

        def broker_payload(item, side):
            if not item:
                return None
            qty = item["total_buy"] if side == "buy" else item["total_sell"]
            amount = float(item["buy_amount"] or 0) if side == "buy" \
                else float(item["sell_amount"] or 0)
            gross = (item["total_buy"] or 0) + (item["total_sell"] or 0)
            return {
                "code": item["broker__code"], "name": item["broker__name"] or "",
                "net": item["total_net"] or 0,
                "buy": item["total_buy"] or 0, "sell": item["total_sell"] or 0,
                "avg_price": round(amount / qty, 2) if qty else None,
                "accum_percent": _pct(abs(item["total_net"] or 0), qty),
                "buy_share": _pct(item["total_buy"] or 0, gross),
                "persistence": _pct(
                    (item["positive_days"] if side == "buy"
                     else item["negative_days"]) or 0, len(dates)),
                "active_days": (item["positive_days"] if side == "buy"
                                else item["negative_days"]) or 0,
                "net_days": (item["positive_days"] if side == "buy"
                             else item["negative_days"]) or 0,
                "traded_days": item.get("traded_days") or 0,
                "market_days": len(dates),
            }

        vol_ratio = None
        if win_avg.get(cid) and prior_avg.get(cid):
            vol_ratio = round(win_avg[cid] / prior_avg[cid], 2)
        rows.append({
            "symbol": company.symbol, "name": company.name,
            "sector": company.sector or "",
            "label": label, "tone": tone, "action": action,
            "reasons": reasons, "score": score,
            "score_side": score_side,
            "score_label": ("Accumulation score" if score_side == "accumulation"
                            else "Distribution score"),
            "score_parts": score_parts,
            "accum_parts": accum_parts, "distrib_parts": distrib_parts,
            "accum_score": accum_score, "distrib_score": distrib_score,
            "broker_volume": broker_volume,
            "volume_coverage": volume_coverage,
            "volume_incomplete": volume_incomplete,
            "same_broker_both_sides": both_sides,
            "_cid": cid,
            "_buy_codes": [i["broker__code"] for i in buyers[:3]],
            "_sell_codes": [i["broker__code"] for i in sellers[:3]],
            "buy_concentration": buy_conc, "sell_concentration": sell_conc,
            "total_volume": total_volume,
            "price_return": price_return,
            "latest_close": last_close.get(cid),
            "volume_ratio": vol_ratio,
            "broker_count": len(items),
            "top_buyer": broker_payload(buyers[0], "buy") if buyers else None,
            "top_seller": broker_payload(sellers[0], "sell") if sellers else None,
        })
    _fill_group_persistence(rows, dates)
    rows.sort(key=lambda r: r["score"], reverse=True)
    counts = {
        "accumulation": sum(1 for r in rows if r["tone"] == "positive"),
        "distribution": sum(1 for r in rows if r["tone"] == "negative"),
        "caution": sum(1 for r in rows if r["tone"] == "warning"),
        "total": len(rows),
    }
    return {"days": days, "days_available": len(dates),
            "latest_date": dates[-1].isoformat(), "rows": rows,  # all rows: card counts must match visible/filterable rows
            "counts": counts}


def compute_all():
    return {"windows": {str(d): compute_window(d) for d in AD_WINDOWS}}


def precompute_broker_accum():
    payload = compute_all()
    PrecomputedSnapshot.objects.update_or_create(
        key=SNAPSHOT_KEY,
        defaults={"fingerprint": _summary_fingerprint(), "payload": payload})
    return payload


def load_broker_accum():
    """Snapshot read; recompute once if stale/missing."""
    snap = PrecomputedSnapshot.objects.filter(key=SNAPSHOT_KEY).first()
    if snap and snap.fingerprint == _summary_fingerprint():
        return snap.payload
    return precompute_broker_accum()
