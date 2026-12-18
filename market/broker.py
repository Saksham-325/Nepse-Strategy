from collections import defaultdict

from django.db.models import Max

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