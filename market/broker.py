from collections import defaultdict

from django.core.cache import cache
from django.db.models import Max, Sum

from .broker_zone import CACHE_TTL, _summary_fingerprint, available_broker_dates
from .models import BrokerDailySummary


def load_broker_analysis():
    """
    Latest-day broker accumulation per company.
    Returns dict: company_id -> broker metrics.
    """
    latest_date = BrokerDailySummary.objects.aggregate(
        latest=Max("date")
    )["latest"]

    if latest_date is None:
        return {}

    rows = (
        BrokerDailySummary.objects.filter(date=latest_date)
        .select_related("broker")
        .values(
            "company_id",
            "broker__code",
            "broker__name",
            "buy_quantity",
            "sell_quantity",
            "net_quantity",
            "net_amount",
        )
    )

    grouped = defaultdict(list)
    for row in rows:
        grouped[row["company_id"]].append(row)

    result = {}

    for company_id, items in grouped.items():
        total_buy = sum(item["buy_quantity"] for item in items)
        if total_buy <= 0:
            continue

        buyers = sorted(
            [item for item in items if item["net_quantity"] > 0],
            key=lambda item: item["net_quantity"],
            reverse=True,
        )
        sellers = sorted(
            [item for item in items if item["net_quantity"] < 0],
            key=lambda item: item["net_quantity"],
        )

        top_buyer = buyers[0] if buyers else None
        top_seller = sellers[0] if sellers else None

        top_buyer_share = (
            top_buyer["net_quantity"] / total_buy * 100
            if top_buyer
            else 0
        )
        top_seller_share = (
            abs(top_seller["net_quantity"]) / total_buy * 100
            if top_seller
            else 0
        )
        top3_buyer_share = (
            sum(item["net_quantity"] for item in buyers[:3])
            / total_buy
            * 100
        )

        result[company_id] = {
            "date": latest_date,
            "total_buy_quantity": total_buy,
            "top_buyer_code": (
                top_buyer["broker__code"] if top_buyer else None
            ),
            "top_buyer_name": (
                top_buyer["broker__name"] if top_buyer else ""
            ),
            "top_buyer_net": (
                top_buyer["net_quantity"] if top_buyer else 0
            ),
            "top_buyer_share": top_buyer_share,
            "top_seller_code": (
                top_seller["broker__code"] if top_seller else None
            ),
            "top_seller_name": (
                top_seller["broker__name"] if top_seller else ""
            ),
            "top_seller_net": (
                top_seller["net_quantity"] if top_seller else 0
            ),
            "top_seller_share": top_seller_share,
            "top3_buyer_share": top3_buyer_share,
            "net_buyer_count": len(buyers),
            "net_seller_count": len(sellers),
        }

    return result

def _available_dates(limit=30):
    return available_broker_dates(limit=limit)


def load_multi_day_broker_flow(days=20, limit=20):
    """Top net buyer/seller brokers over the last N available summary days.

    Aggregated in the database per broker+day (a few thousand rows) instead
    of loading every company row into Python, and cached per latest stored
    date.  Uses stored BrokerDailySummary rows only; if fewer days exist,
    the result says how many were actually available; nothing is invented.
    """
    dates = _available_dates(limit=max(days, 1))
    if not dates:
        return {"days_requested": days, "days_available": 0, "dates": [], "buyers": [], "sellers": []}
    key = f"broker-flow:{days}:{limit}:{_summary_fingerprint()}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    rows = (
        BrokerDailySummary.objects.filter(date__gte=dates[0], date__lte=dates[-1])
        .values("broker__code", "broker__name", "date")
        .order_by()
        .annotate(
            total_buy=Sum("buy_quantity"),
            total_sell=Sum("sell_quantity"),
            total_net=Sum("net_quantity"),
        )
    )
    agg = {}
    for row in rows:
        code = row["broker__code"]
        item = agg.setdefault(code, {
            "broker_code": code, "broker_name": row["broker__name"] or "",
            "buy_quantity": 0, "sell_quantity": 0, "net_quantity": 0,
            "positive_days": 0, "negative_days": 0, "active_days": 0,
            "daily_net": {},
        })
        item["buy_quantity"] += row["total_buy"] or 0
        item["sell_quantity"] += row["total_sell"] or 0
        item["net_quantity"] += row["total_net"] or 0
        item["daily_net"][row["date"]] = (
            item["daily_net"].get(row["date"], 0) + (row["total_net"] or 0)
        )
    for item in agg.values():
        nets = [item["daily_net"].get(d, 0) for d in dates]
        item["positive_days"] = sum(1 for n in nets if n > 0)
        item["negative_days"] = sum(1 for n in nets if n < 0)
        item["active_days"] = sum(1 for n in nets if n != 0)
        item["persistence"] = round(item["positive_days"] / len(dates) * 100, 1) if dates else 0
        # Rotation: first half vs second half direction change.
        half = max(1, len(nets) // 2)
        first, second = sum(nets[:half]), sum(nets[half:])
        if first > 0 and second < 0:
            item["rotation"] = "Accumulation → Distribution"
        elif first < 0 and second > 0:
            item["rotation"] = "Distribution → Accumulation"
        elif second > 0:
            item["rotation"] = "Persistent accumulation"
        elif second < 0:
            item["rotation"] = "Persistent distribution"
        else:
            item["rotation"] = "Neutral"
        item.pop("daily_net", None)
    ordered = sorted(agg.values(), key=lambda x: x["net_quantity"], reverse=True)
    result = {
        "days_requested": days,
        "days_available": len(dates),
        "dates": dates,
        "latest_date": dates[-1] if dates else None,
        "buyers": [x for x in ordered if x["net_quantity"] > 0][:limit],
        "sellers": [x for x in reversed(ordered) if x["net_quantity"] < 0][:limit],
    }
    cache.set(key, result, CACHE_TTL)
    return result


def load_broker_windows():
    return {days: load_multi_day_broker_flow(days=days, limit=10) for days in (5, 10, 20, 30)}
