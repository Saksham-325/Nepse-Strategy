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

from django.db.models import Avg, Count, Q, Sum

from .broker_zone import _pct, _summary_fingerprint, available_broker_dates
from .models import BrokerDailySummary, Company, DailyPrice, PrecomputedSnapshot
from .scanner import is_ordinary_share

AD_WINDOWS = (1, 5, 10, 20, 30)
SNAPSHOT_KEY = "broker-accum-v1"
TOP_N = 40


def _score(conc, persistence, dominance, price_ok, days_available):
    score = min(45, conc * 1.5) + persistence * 0.35
    score += 10 if dominance else 0
    score += 10 if price_ok else 0
    if days_available < 5:
        score = min(score, 45)
    return round(score, 1)


def _classify(buy_conc, sell_conc, buy_pers, sell_pers, price_return):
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
        strong = buy_conc >= 25 and buy_pers >= 70
        reasons.append(f"Top-3 buying brokers net-absorbed {buy_conc:.1f}% of "
                       f"traded volume; top buyer net-bought on {buy_pers:.0f}% of days.")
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
        strong = sell_conc >= 25 and sell_pers >= 70
        reasons.append(f"Top-3 selling brokers net-supplied {sell_conc:.1f}% of "
                       f"traded volume; top seller net-sold on {sell_pers:.0f}% of days.")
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
        .annotate(total_buy=Sum("buy_quantity"), total_sell=Sum("sell_quantity"),
                  total_net=Sum("net_quantity"),
                  buy_amount=Sum("buy_amount"), sell_amount=Sum("sell_amount"),
                  positive_days=Count("id", filter=Q(net_quantity__gt=0)),
                  negative_days=Count("id", filter=Q(net_quantity__lt=0)))
    )
    by_company = defaultdict(list)
    for row in agg_rows:
        by_company[row["company_id"]].append(row)
    companies = {c.id: c for c in Company.objects.filter(
        id__in=by_company.keys(), is_active=True)}
    first_close, last_close = {}, {}
    for cid, close in (DailyPrice.objects.filter(
            date__gte=dates[0], date__lte=dates[-1])
            .order_by("company_id", "date").values_list("company_id", "close")):
        first_close.setdefault(cid, float(close))
        last_close[cid] = float(close)
    # Volume context: window average vs prior-20-session average.
    win_avg = {r["company_id"]: float(r["a"] or 0) for r in
               DailyPrice.objects.filter(date__gte=dates[0], date__lte=dates[-1])
               .values("company_id").annotate(a=Avg("volume"))}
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
        total_volume = sum(i["total_buy"] or 0 for i in items)
        if total_volume < min_volume:
            continue
        ordered = sorted(items, key=lambda x: x["total_net"] or 0, reverse=True)
        buyers = [i for i in ordered if (i["total_net"] or 0) > 0]
        sellers = [i for i in reversed(ordered) if (i["total_net"] or 0) < 0]
        if not buyers and not sellers:
            continue
        buy_conc = _pct(sum(i["total_net"] for i in buyers[:3]), total_volume)
        sell_conc = _pct(abs(sum(i["total_net"] for i in sellers[:3])), total_volume)
        buy_pers = _pct(buyers[0]["positive_days"] or 0, len(dates)) if buyers else 0
        sell_pers = _pct(sellers[0]["negative_days"] or 0, len(dates)) if sellers else 0
        price_return = None
        if cid in first_close and first_close[cid]:
            price_return = round((last_close[cid] / first_close[cid] - 1) * 100, 2)
        label, tone, action, reasons = _classify(
            buy_conc, sell_conc, buy_pers, sell_pers, price_return)
        if tone == "neutral":
            continue  # ranking shows only meaningful flow
        accum_score = _score(buy_conc, buy_pers, buy_conc > sell_conc,
                             (price_return or 0) > 0, len(dates))
        distrib_score = _score(sell_conc, sell_pers, sell_conc > buy_conc,
                               (price_return or 0) < 0, len(dates))
        score = accum_score if tone == "positive" else (
            distrib_score if tone == "negative" else max(accum_score, distrib_score))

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
            }

        vol_ratio = None
        if win_avg.get(cid) and prior_avg.get(cid):
            vol_ratio = round(win_avg[cid] / prior_avg[cid], 2)
        rows.append({
            "symbol": company.symbol, "name": company.name,
            "sector": company.sector or "",
            "label": label, "tone": tone, "action": action,
            "reasons": reasons, "score": score,
            "accum_score": accum_score, "distrib_score": distrib_score,
            "buy_concentration": buy_conc, "sell_concentration": sell_conc,
            "total_volume": total_volume,
            "price_return": price_return,
            "latest_close": last_close.get(cid),
            "volume_ratio": vol_ratio,
            "broker_count": len(items),
            "top_buyer": broker_payload(buyers[0], "buy") if buyers else None,
            "top_seller": broker_payload(sellers[0], "sell") if sellers else None,
        })
    rows.sort(key=lambda r: r["score"], reverse=True)
    counts = {
        "accumulation": sum(1 for r in rows if r["tone"] == "positive"),
        "distribution": sum(1 for r in rows if r["tone"] == "negative"),
        "caution": sum(1 for r in rows if r["tone"] == "warning"),
        "total": len(rows),
    }
    return {"days": days, "days_available": len(dates),
            "latest_date": dates[-1].isoformat(), "rows": rows[:TOP_N * 3],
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
