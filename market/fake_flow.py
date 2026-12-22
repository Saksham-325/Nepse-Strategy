"""Contract-level broker fake-flow filter.

Pure functions only: no database or network access.  A large contract is
labelled suspicious for verification, never as proven fake/manipulation.
Broker flow aggregates all clients of a broker firm; it is not a holding
register and does not identify a beneficial owner.
"""

from collections import Counter, defaultdict
from statistics import median

BUCKETS = [
    (100, "<=100"),
    (500, "101-500"),
    (1000, "501-1000"),
    (2000, "1001-2000"),
    (5000, "2001-5000"),
    (None, ">5000"),
]
BULK_THRESHOLD = 2000
BULK_WEIGHT = 0.25


def bucket_label(quantity):
    q = abs(int(quantity or 0))
    for limit, label in BUCKETS:
        if limit is None or q <= limit:
            return label
    return ">5000"


def _qty(contract):
    return int(contract.get("quantity") or 0)


def _buyer(contract):
    return str(contract.get("buyer") or contract.get("buyer_broker") or "")


def _seller(contract):
    return str(contract.get("seller") or contract.get("seller_broker") or "")


def contract_structure(contracts):
    contracts = list(contracts or [])
    quantities = [_qty(c) for c in contracts if _qty(c) > 0]
    volume = sum(quantities)
    bucket_qty = Counter()
    bucket_count = Counter()
    pair_qty = Counter()
    cross_qty = 0
    round_qty = 0
    largest = None
    for c in contracts:
        q = _qty(c)
        if q <= 0:
            continue
        label = bucket_label(q)
        bucket_qty[label] += q
        bucket_count[label] += 1
        pair_qty[(_buyer(c), _seller(c))] += q
        if _buyer(c) and _buyer(c) == _seller(c):
            cross_qty += q
        if q % 1000 == 0:
            round_qty += q
        if largest is None or q > _qty(largest):
            largest = c
    top_pair, top_pair_qty = (None, 0)
    if pair_qty:
        top_pair, top_pair_qty = pair_qty.most_common(1)[0]
    def pct(value):
        return round(value / volume * 100, 2) if volume else 0.0
    return {
        "volume": volume,
        "contract_count": len(quantities),
        "median_contract": median(quantities) if quantities else 0,
        "mean_contract": round(volume / len(quantities), 2) if quantities else 0,
        "bucket_quantity": {label: bucket_qty.get(label, 0) for _, label in BUCKETS},
        "bucket_count": {label: bucket_count.get(label, 0) for _, label in BUCKETS},
        "bulk_over_2000_quantity": sum(q for q in quantities if q > 2000),
        "bulk_over_2000_share": pct(sum(q for q in quantities if q > 2000)),
        "bulk_over_5000_quantity": sum(q for q in quantities if q > 5000),
        "bulk_over_5000_share": pct(sum(q for q in quantities if q > 5000)),
        "largest_contract": largest,
        "largest_quantity": _qty(largest) if largest else 0,
        "top_pair": top_pair,
        "top_pair_quantity": top_pair_qty,
        "top_pair_share": pct(top_pair_qty),
        "same_broker_cross_quantity": cross_qty,
        "same_broker_cross_share": pct(cross_qty),
        "round_quantity": round_qty,
        "round_quantity_share": pct(round_qty),
    }


def broker_flow(contracts, broker_code):
    """Raw, small-contract and adjusted net flow for one broker."""
    code = str(broker_code)
    buy = sell = buy_small = sell_small = 0
    buy_bulk = sell_bulk = cross = 0
    counterparties_buy = set()
    counterparties_sell = set()
    pair_net = Counter()
    bucket_net = Counter()
    largest = []
    for c in contracts or []:
        q = _qty(c)
        if q <= 0:
            continue
        buyer, seller = _buyer(c), _seller(c)
        if buyer == code:
            buy += q
            counterparties_buy.add(seller)
            pair_net[seller] -= q  # negative = supplied this broker
            bucket_net[bucket_label(q)] += q
            if q > BULK_THRESHOLD:
                buy_bulk += q
            else:
                buy_small += q
            largest.append(c)
        if seller == code:
            sell += q
            counterparties_sell.add(buyer)
            pair_net[buyer] += q  # positive = absorbed from this broker
            bucket_net[bucket_label(q)] -= q
            if q > BULK_THRESHOLD:
                sell_bulk += q
            else:
                sell_small += q
            if buyer != code:
                largest.append(c)
        if buyer == code and seller == code:
            cross += q
    raw_net = buy - sell
    small_net = buy_small - sell_small
    bulk_net = buy_bulk - sell_bulk
    adjusted = small_net + bulk_net * BULK_WEIGHT
    gross = buy + sell
    bulk_gross_share = round((buy_bulk + sell_bulk) / gross * 100, 2) if gross else 0.0
    if raw_net > 0 and small_net <= 0:
        label = "Bulk-created net buying — suspicious, verify"
    elif raw_net < 0 and small_net >= 0:
        label = "Bulk-created net selling — suspicious, verify"
    elif raw_net > 0 and bulk_gross_share >= 40:
        label = "Accumulation with suspicious bulk/cross churn — verify"
    elif raw_net > 0:
        label = "Genuine accumulation likely"
    elif raw_net < 0 and bulk_gross_share >= 40:
        label = "Distribution with suspicious bulk churn — verify"
    elif raw_net < 0:
        label = "Genuine distribution likely"
    else:
        label = "Neutral flow"
    return {
        "broker": code,
        "buy_quantity": buy,
        "sell_quantity": sell,
        "raw_net": raw_net,
        "net_le_2000": small_net,
        "net_over_2000": bulk_net,
        "adjusted_genuine_net": round(adjusted, 2),
        "adjusted_excluding_bulk": small_net,
        "bulk_gross_share": bulk_gross_share,
        "same_broker_cross_quantity": cross,
        "distinct_counterparties_buy": len(counterparties_buy - {""}),
        "distinct_counterparties_sell": len(counterparties_sell - {""}),
        "bucket_net": {label: bucket_net.get(label, 0) for _, label in BUCKETS},
        "top_counterparties": pair_net.most_common(5),
        "largest_contracts": sorted(largest, key=_qty, reverse=True)[:5],
        "label": label,
    }


def analyse_contracts(contracts, focus_brokers=None):
    contracts = list(contracts or [])
    brokers = focus_brokers
    if brokers is None:
        codes = set()
        for c in contracts:
            codes.add(_buyer(c)); codes.add(_seller(c))
        brokers = sorted(c for c in codes if c)
    flows = [broker_flow(contracts, code) for code in brokers]
    return {
        "structure": contract_structure(contracts),
        "broker_flows": flows,
        "net_sum": sum(f["raw_net"] for f in flows) if focus_brokers is None else None,
        "warning": "Suspicious bulk/pair flow means verify; it is not proof of fake trading or manipulation.",
    }
