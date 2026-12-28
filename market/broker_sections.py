"""Verified Broker Zone sections: BO-to-BO proxy, Heatmap, Top Buy/Sell,
Broker Favourite.

Honesty rules (shown on every page):
* Broker flow = all clients through a broker firm, never a holding,
  never one person/institution.
* Net is always recomputed buy - sell; stored net_quantity is ignored.
* Shares divide by OFFICIAL DailyPrice volume, with a coverage flag when
  broker summaries do not match official volume (incomplete backfill).
* Price return compounds official per_change (bonus-adjusted).
* BO-to-BO: no broker holding-change data exists in this app, so a real
  off-market transfer CANNOT be verified. That page is an honest
  concentration proxy labelled "verify" / coming soon for the holding
  check -- it never claims a transfer happened.
Results are precomputed into PrecomputedSnapshot; pages read one JSON row.
"""
from collections import defaultdict

from django.db.models import Count, F, Q, Sum

from .broker_zone import _pct, _summary_fingerprint, available_broker_dates
from .models import BrokerDailySummary, Company, DailyPrice, PrecomputedSnapshot
from .scanner import is_ordinary_share

WINDOWS = (1, 5, 10, 20, 30)
DEFAULT_WINDOW = 20
SNAPSHOT_KEY = "broker-sections-v3"  # v3: favourite grouped by company


def _price_context(cid, dates):
    rows = list(DailyPrice.objects.filter(
        company_id=cid, date__gte=dates[0], date__lte=dates[-1])
        .order_by("date").values_list("close", "per_change", "volume"))
    if not rows:
        return None, None, 0
    official = sum(r[2] or 0 for r in rows)
    close = float(rows[-1][0])
    factor, seen = 1.0, False
    for _, pc, _ in rows:
        if pc is not None:
            factor *= 1 + float(pc) / 100
            seen = True
    ret = round((factor - 1) * 100, 2) if seen else None
    return close, ret, official


def compute_window(days):
    dates = available_broker_dates(limit=max(days, 1))
    empty = {"days": days, "days_available": 0, "latest_date": None,
             "from_date": None, "favorite": [], "heatmap": [],
             "top_buyers": [], "top_sellers": [], "bo_proxy": [],
             "counts": {}}
    if not dates:
        return empty
    agg = (BrokerDailySummary.objects.filter(
        date__gte=dates[0], date__lte=dates[-1])
        .values("company_id", "broker__code", "broker__name")
        .order_by()
        .annotate(buy=Sum("buy_quantity"), sell=Sum("sell_quantity"),
                  net=Sum(F("buy_quantity") - F("sell_quantity")),
                  buy_amt=Sum("buy_amount"), sell_amt=Sum("sell_amount"),
                  buy_days=Count("id", filter=Q(
                      buy_quantity__gt=F("sell_quantity"))),
                  sell_days=Count("id", filter=Q(
                      buy_quantity__lt=F("sell_quantity"))),
                  traded_days=Count("id", filter=Q(buy_quantity__gt=0)
                                    | Q(sell_quantity__gt=0))))
    by_company, pairs = defaultdict(list), []
    companies = {c.id: c for c in Company.objects.filter(is_active=True)}
    ctx = {}
    for r in agg:
        comp = companies.get(r["company_id"])
        if not comp or not is_ordinary_share(comp):
            continue
        if comp.id not in ctx:
            ctx[comp.id] = _price_context(comp.id, dates)
        close, ret, official = ctx[comp.id]
        if not official:
            continue  # no official volume: share cannot be verified
        buy, sell, net = r["buy"] or 0, r["sell"] or 0, r["net"] or 0
        pair = {
            "symbol": comp.symbol, "name": comp.name,
            "sector": comp.sector or "",
            "broker": r["broker__code"], "broker_name": r["broker__name"] or "",
            "buy": buy, "sell": sell, "net": net,
            "net_label": "Net Buy" if net >= 0 else "Net Sell",
            "net_abs": abs(net),
            "share": _pct(net, official),
            "buy_share": _pct(buy, official), "sell_share": _pct(sell, official),
            "avg_buy": round(float(r["buy_amt"] or 0) / buy, 2) if buy else None,
            "avg_sell": round(float(r["sell_amt"] or 0) / sell, 2) if sell else None,
            "buy_days": r["buy_days"] or 0, "sell_days": r["sell_days"] or 0,
            "traded_days": r["traded_days"] or 0, "market_days": len(dates),
            "persistence": _pct(r["buy_days"] or 0, len(dates)),
            "close": close, "price_return": ret, "official_volume": official,
        }
        pairs.append(pair)
        by_company[comp.id].append(pair)
    # coverage per company
    for cid, items in by_company.items():
        official = items[0]["official_volume"]
        cov = _pct(sum(i["buy"] for i in items), official)
        for i in items:
            i["coverage"] = cov
            i["coverage_incomplete"] = cov < 95 or cov > 105
    # --- Broker Favourite: persistent net buying, meaningful share ---
    favorite = []
    for p in pairs:
        if p["net"] <= 0 or p["share"] < 2:
            continue
        if len(dates) >= 5 and p["persistence"] < 50:
            continue
        score = round(min(45, p["share"] * 1.5)
                      + p["persistence"] * 0.35
                      + (10 if p["share"] >= 10 else 5 if p["share"] >= 5 else 0)
                      + (10 if (p["price_return"] or 0) >= -2 else 0), 1)
        if len(dates) < 5:
            score = min(score, 45)
        favorite.append({**p, "score": score,
                         "label": "Strong Favourite" if score >= 70
                         and len(dates) >= 5 else "Favourite Watch"})
    favorite.sort(key=lambda x: x["score"], reverse=True)
    # Group pairs into ONE row per company: DOLTI appears once, with every
    # interested broker listed separately (own net buy + avg buy price).
    grouped = {}
    for p in favorite:
        g = grouped.setdefault(p["symbol"], {
            "symbol": p["symbol"], "name": p["name"], "sector": p["sector"],
            "close": p["close"], "price_return": p["price_return"],
            "coverage": p["coverage"],
            "coverage_incomplete": p["coverage_incomplete"],
            "official_volume": p["official_volume"],
            "market_days": p["market_days"], "brokers": [],
            "net": 0, "share": 0.0, "score": 0, "persistence": 0})
        g["brokers"].append({k: p[k] for k in (
            "broker", "broker_name", "net", "share", "avg_buy", "score",
            "label", "persistence", "buy_days", "market_days")})
        g["net"] += p["net"]
        g["share"] = round(g["share"] + p["share"], 2)
        g["score"] = max(g["score"], p["score"])
        g["persistence"] = max(g["persistence"], p["persistence"])
    favorite_pairs = favorite
    favorite = []
    for g in grouped.values():
        g["brokers"].sort(key=lambda x: x["score"], reverse=True)
        g["broker_count"] = len(g["brokers"])
        # Compatibility fields so search/sort keep working unchanged.
        g["broker"] = ", ".join(str(b["broker"]) for b in g["brokers"])
        g["broker_name"] = ", ".join(b["broker_name"] for b in g["brokers"])
        g["label"] = ("Strong Favourite" if g["score"] >= 70
                      and len(dates) >= 5 else "Favourite Watch")
        favorite.append(g)
    favorite.sort(key=lambda x: x["score"], reverse=True)
    # --- Heatmap: broker-level net heat across all ordinary stocks ---
    daily = (BrokerDailySummary.objects.filter(
        date__gte=dates[0], date__lte=dates[-1])
        .values("broker__code", "date")
        .annotate(net=Sum(F("buy_quantity") - F("sell_quantity"))))
    broker_days = defaultdict(lambda: [0, 0])
    for d in daily:
        if (d["net"] or 0) > 0:
            broker_days[d["broker__code"]][0] += 1
        elif (d["net"] or 0) < 0:
            broker_days[d["broker__code"]][1] += 1
    brokers = {}
    for p in pairs:
        b = brokers.setdefault(p["broker"], {
            "broker": p["broker"], "broker_name": p["broker_name"],
            "buy": 0, "sell": 0, "net": 0, "stocks": 0,
            "top_stocks": []})
        b["buy"] += p["buy"]; b["sell"] += p["sell"]; b["net"] += p["net"]
        b["stocks"] += 1; b["top_stocks"].append(p)
    heatmap = []
    for b in brokers.values():
        gross = b["buy"] + b["sell"]
        if gross < 5000:
            continue
        pos, neg = broker_days[b["broker"]]
        b["gross"] = gross
        b["heat"] = _pct(b["net"], gross)
        b["heat_abs"] = abs(b["heat"])  # -100..100 direction strength
        b["buy_days"], b["sell_days"] = pos, neg
        b["market_days"] = len(dates)
        b["persistence"] = _pct(pos, len(dates))
        b["side"] = "buying" if b["net"] > 0 else "selling" if b["net"] < 0 else "flat"
        b["label"] = ("Strong Buying Heat" if b["heat"] >= 20 else
                      "Buying Heat" if b["heat"] > 5 else
                      "Strong Selling Heat" if b["heat"] <= -20 else
                      "Selling Heat" if b["heat"] < -5 else "Balanced")
        b["top_bought"] = sorted(
            [p for p in b.pop("top_stocks") if p["net"] > 0],
            key=lambda x: x["net"], reverse=True)[:5]
        heatmap.append(b)
    # top sold needs pairs again
    for b in heatmap:
        b["top_sold"] = sorted(
            [p for p in pairs if p["broker"] == b["broker"] and p["net"] < 0],
            key=lambda x: x["net"])[:5]
        for k in ("top_bought", "top_sold"):
            b[k] = [{kk: p[kk] for kk in
                     ("symbol", "name", "buy", "sell", "net", "share")}
                    for p in b[k]]
    heatmap.sort(key=lambda x: abs(x["heat"]), reverse=True)
    top_buyers = sorted([dict(b) for b in heatmap],
                        key=lambda x: x["buy"], reverse=True)[:20]
    top_sellers = sorted([dict(b) for b in heatmap],
                         key=lambda x: x["sell"], reverse=True)[:20]
    # --- BO-to-BO proxy: concentration only, holding check unavailable ---
    bo = []
    for cid, items in by_company.items():
        ordered = sorted(items, key=lambda x: x["net"], reverse=True)
        buyer, seller = ordered[0], ordered[-1]
        if buyer["share"] < 10 and seller["share"] > -10:
            continue
        both = [i for i in items if i["buy_share"] >= 10
                and i["sell_share"] >= 10]
        bo.append({
            "symbol": buyer["symbol"], "name": buyer["name"],
            "close": buyer["close"], "price_return": buyer["price_return"],
            "official_volume": buyer["official_volume"],
            "coverage": buyer["coverage"],
            "coverage_incomplete": buyer["coverage_incomplete"],
            "top_buyer": {k: buyer[k] for k in
                          ("broker", "broker_name", "net", "share",
                           "avg_buy", "buy_days", "market_days")},
            "top_seller": {k: seller[k] for k in
                           ("broker", "broker_name", "net", "share",
                            "avg_sell", "sell_days", "market_days")},
            "both_sides_brokers": [i["broker"] for i in both],
            "label": "Concentration — verify (holding data unavailable)",
            "score": round(min(100, max(buyer["share"], -seller["share"]) * 2), 1),
        })
    bo.sort(key=lambda x: x["score"], reverse=True)
    # Favourite rows are BROKER-STOCK PAIRS, not companies: one company
    # (e.g. DOLTI) appears once per qualifying broker, so the pair count
    # can be in the thousands while distinct companies are far fewer.
    strong = [r for r in favorite if r["label"] == "Strong Favourite"]
    strong_pairs = [r for r in favorite_pairs
                    if r["label"] == "Strong Favourite"]
    counts = {
        "favorite": len(favorite),  # companies (one row each)
        "favorite_pairs": len(favorite_pairs),
        "favorite_companies": len(favorite),
        "favorite_brokers": len({r["broker"] for r in favorite_pairs}),
        "favorite_strong": len(strong),
        "favorite_strong_pairs": len(strong_pairs),
        "favorite_strong_companies": len(strong),
        "heatmap": len(heatmap),
        "buying_heat": sum(1 for r in heatmap if r["side"] == "buying"),
        "selling_heat": sum(1 for r in heatmap if r["side"] == "selling"),
        "bo_proxy": len(bo),
        "bo_both_sides": sum(1 for r in bo if r["both_sides_brokers"]),
    }
    return {"days": days, "days_available": len(dates),
            "latest_date": dates[-1].isoformat(),
            "from_date": dates[0].isoformat(),
            "favorite": favorite, "heatmap": heatmap,
            "top_buyers": top_buyers, "top_sellers": top_sellers,
            "bo_proxy": bo, "counts": counts}


def compute_all():
    return {"windows": {str(d): compute_window(d) for d in WINDOWS}}


def precompute_broker_sections():
    payload = compute_all()
    PrecomputedSnapshot.objects.update_or_create(
        key=SNAPSHOT_KEY,
        defaults={"fingerprint": _summary_fingerprint(), "payload": payload})
    return payload


def load_broker_sections():
    snap = PrecomputedSnapshot.objects.filter(key=SNAPSHOT_KEY).first()
    if snap and snap.fingerprint == _summary_fingerprint():
        return snap.payload
    return precompute_broker_sections()
