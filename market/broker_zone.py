"""Stock-first Broker Zone calculations.

Important definitions (shown in the UI as well):
* Broker flow = all clients trading through a broker firm.  It is NOT the
  broker firm's own holding and it does not identify a person/institution.
* "Accumulation" here means concentrated, persistent net buying by clients
  of one/few brokers.  It is evidence to investigate, not proof of smart
  money and never a buy recommendation by itself.
* Raw flow comes from BrokerDailySummary.  Genuine/adjusted flow is only
  calculated when FloorsheetContract rows exist for the same window.
* Holding/float/public shares are only shown from a verified
  ShareStructureSnapshot.  They are never inferred from traded volume.
"""

from collections import defaultdict
from statistics import mean

from django.core.cache import cache
from django.db.models import Count, Max, Q, Sum

from .fake_flow import analyse_contracts
from .models import (
    BrokerDailySummary,
    Company,
    DailyPrice,
    FloorsheetContract,
    ShareStructureSnapshot,
)

WINDOWS = (1, 2, 5, 7, 10, 20, 30, 50, 100, 200, 300)


def _pct(part, whole):
    return round(part / whole * 100, 2) if whole else 0.0


CACHE_TTL = 1800  # 30 min; keys include latest stored date, so a daily
# update (new latest date) automatically misses and recomputes.


def latest_broker_date():
    return BrokerDailySummary.objects.aggregate(latest=Max("date"))["latest"]


def _summary_fingerprint():
    """Cheap global fingerprint: re-imports/backfills create new row ids,
    so max(id) changes whenever stored summaries change."""
    # Separate single-column MAX queries: each is an index endpoint lookup,
    # while one aggregate with two MAX columns scans the whole table.
    latest = latest_broker_date()
    max_id = BrokerDailySummary.objects.aggregate(m=Max("id"))["m"] or 0
    return f"{latest.isoformat() if latest else 'none'}:{max_id}"


def available_broker_dates(limit=300):
    latest = latest_broker_date()
    if latest is None:
        return []
    key = f"broker-dates:{_summary_fingerprint()}:{limit}"
    dates = cache.get(key)
    if dates is None:
        dates = list(
            BrokerDailySummary.objects.order_by("-date")
            .values_list("date", flat=True)
            .distinct()[:limit]
        )[::-1]
        cache.set(key, dates, CACHE_TTL)
    return list(dates)


def stored_broker_day_count():
    latest = latest_broker_date()
    if latest is None:
        return 0
    key = f"broker-day-count:{_summary_fingerprint()}"
    count = cache.get(key)
    if count is None:
        count = BrokerDailySummary.objects.values("date").distinct().count()
        cache.set(key, count, CACHE_TTL)
    return count


def _add_row_to_agg(agg, row):
    code = row["broker__code"]
    item = agg.setdefault(code, {
        "broker_code": code,
        "broker_name": row["broker__name"] or "",
        "buy_quantity": 0, "sell_quantity": 0, "net_quantity": 0,
        "buy_amount": 0.0, "sell_amount": 0.0, "net_amount": 0.0,
        "buy_trades": 0, "sell_trades": 0,
        "daily_net": defaultdict(int),
    })
    for field in ("buy_quantity", "sell_quantity", "net_quantity",
                  "buy_trades", "sell_trades"):
        item[field] += row[field] or 0
    for field in ("buy_amount", "sell_amount", "net_amount"):
        item[field] += float(row[field] or 0)
    item["daily_net"][row["date"]] += row["net_quantity"] or 0
    return item


def _aggregate_brokers(rows, dates):
    agg = {}
    for row in rows:
        _add_row_to_agg(agg, row)
    return _finalize_brokers(agg, dates)


def _finalize_brokers(agg, dates):
    """Add derived metrics to a raw per-broker aggregate (mutates items)."""
    total_volume = sum(i["buy_quantity"] for i in agg.values())
    for item in agg.values():
        nets = [item["daily_net"].get(d, 0) for d in dates]
        item["positive_days"] = sum(1 for n in nets if n > 0)
        item["negative_days"] = sum(1 for n in nets if n < 0)
        item["active_days"] = sum(1 for n in nets if n != 0)
        item["buy_persistence"] = _pct(item["positive_days"], len(dates))
        item["sell_persistence"] = _pct(item["negative_days"], len(dates))
        item["net_share_of_volume"] = _pct(item["net_quantity"], total_volume)
        item["gross_share_of_volume"] = _pct(
            item["buy_quantity"] + item["sell_quantity"], total_volume * 2
        )
        gross = item["buy_quantity"] + item["sell_quantity"]
        item["buy_share_percent"] = _pct(item["buy_quantity"], gross)
        item["sell_share_percent"] = _pct(item["sell_quantity"], gross)
        item["buy_percent_of_total"] = _pct(item["buy_quantity"], total_volume)
        item["sell_percent_of_total"] = _pct(item["sell_quantity"], total_volume)
        item["net_percent_of_total"] = _pct(item["net_quantity"], total_volume)
        item["net_percent_of_buy"] = _pct(item["net_quantity"], item["buy_quantity"])
        item["net_percent_of_sell"] = _pct(item["net_quantity"], item["sell_quantity"])
        item["total_amount"] = round(item["buy_amount"] + item["sell_amount"], 2)
        item["matched_quantity"] = None  # only from contract rows, never estimated
        item["avg_buy_price"] = (
            round(item["buy_amount"] / item["buy_quantity"], 2)
            if item["buy_quantity"] else None
        )
        item["avg_sell_price"] = (
            round(item["sell_amount"] / item["sell_quantity"], 2)
            if item["sell_quantity"] else None
        )
        half = max(1, len(nets) // 2)
        first, second = sum(nets[:half]), sum(nets[half:])
        if first > 0 and second < 0:
            item["rotation"] = "Buying → Selling"
        elif first < 0 and second > 0:
            item["rotation"] = "Selling → Buying"
        elif second > 0:
            item["rotation"] = "Persistent buying"
        elif second < 0:
            item["rotation"] = "Persistent selling"
        else:
            item["rotation"] = "Neutral / inactive"
        item["daily_net"] = nets
    return agg, total_volume


def _verdict(buyers, sellers, total_volume, price_return, days_available, stored_days_total=None):
    """Plain-language client-flow verdict with explicit confidence limits."""
    top3_buy = sum(i["net_quantity"] for i in buyers[:3])
    top3_sell = abs(sum(i["net_quantity"] for i in sellers[:3]))
    buy_conc = _pct(top3_buy, total_volume)
    sell_conc = _pct(top3_sell, total_volume)
    top_buyer_persistence = buyers[0]["buy_persistence"] if buyers else 0
    top_seller_persistence = sellers[0]["sell_persistence"] if sellers else 0

    if not total_volume or days_available == 0:
        return {"label": "No broker-flow data", "tone": "neutral",
                "explanation": "No stored broker summary exists for this stock/window.",
                "buy_concentration": 0, "sell_concentration": 0}
    if buy_conc >= 15 and buy_conc >= sell_conc * 1.15 and top_buyer_persistence >= 50:
        label, tone = "Client-flow accumulation", "positive"
        explanation = (
            "Clients of the top buying brokers absorbed a concentrated share of "
            "traded volume on most days. This can be smart-money-like behaviour, "
            "but broker data cannot identify who they are."
        )
    elif sell_conc >= 15 and sell_conc >= buy_conc * 1.15 and top_seller_persistence >= 50:
        label, tone = "Client-flow distribution", "negative"
        explanation = (
            "Clients of the top selling brokers supplied a concentrated share of "
            "traded volume on most days. Buyers are absorbing supply; that is not "
            "the same as accumulation until selling pressure fades."
        )
    elif buy_conc >= 25 or sell_conc >= 25:
        label, tone = "Concentrated two-sided flow — verify", "warning"
        explanation = (
            "A few brokers dominate both sides. Check bulk/cross contracts before "
            "calling this genuine accumulation or distribution."
        )
    else:
        label, tone = "Broad / mixed public flow", "neutral"
        explanation = (
            "Net buying and selling are spread across many brokers. No single "
            "broker-client group clearly dominates this window."
        )
    if days_available < 5:
        total = stored_days_total if stored_days_total is not None else days_available
        if total > days_available:
            explanation += (
                f" Note: this card uses only the selected {days_available}-day window, "
                f"so it is a short-term signal. Total stored broker history is {total} "
                "trading days — check the 30D/50D windows above for the stronger verdict."
            )
        else:
            explanation += (
                f" Only {total} broker-summary day(s) are stored in total, "
                "so confidence is low until more history is imported."
            )
    if price_return is not None:
        if tone == "positive" and price_return < 0:
            explanation += " Price fell during the window, so buying has not yet lifted price."
        elif tone == "negative" and price_return > 0:
            explanation += " Price rose despite distribution, so demand is absorbing supply for now."
    return {"label": label, "tone": tone, "explanation": explanation,
            "buy_concentration": buy_conc, "sell_concentration": sell_conc}


def stock_broker_analysis(company, days=20, start_date=None, end_date=None):
    fp = BrokerDailySummary.objects.filter(company=company).aggregate(
        max_id=Max("id"), buy=Sum("buy_quantity"), net=Sum("net_quantity")
    )
    contract_fp = FloorsheetContract.objects.filter(company=company).aggregate(
        max_id=Max("id"), qty=Sum("quantity")
    )
    snapshot_fp = ShareStructureSnapshot.objects.filter(
        company=company
    ).aggregate(max_id=Max("id"))["max_id"]
    key = (
        f"broker-stock:{company.pk}:{days}:{start_date}:{end_date}:"
        f"{_summary_fingerprint()}:{fp['max_id'] or 0}:{fp['buy'] or 0}:"
        f"{fp['net'] or 0}:{contract_fp['max_id'] or 0}:"
        f"{contract_fp['qty'] or 0}:{snapshot_fp or 0}"
    )
    result = cache.get(key)
    if result is None:
        result = _stock_broker_analysis_uncached(
            company, days=days, start_date=start_date, end_date=end_date
        )
        cache.set(key, result, CACHE_TTL)
    return dict(result)  # view adds filtered_brokers; never mutate cached dict


def _stock_broker_analysis_uncached(company, days=20, start_date=None, end_date=None):
    if start_date or end_date:
        qs = BrokerDailySummary.objects.filter(company=company)
        if start_date:
            qs = qs.filter(date__gte=start_date)
        if end_date:
            qs = qs.filter(date__lte=end_date)
        dates = list(qs.order_by("date").values_list("date", flat=True).distinct())
    else:
        dates = available_broker_dates(limit=max(days, 1))
    rows = list(
        BrokerDailySummary.objects.filter(company=company, date__in=dates)
        .values("broker__code", "broker__name", "date", "buy_quantity",
                "sell_quantity", "net_quantity", "buy_amount", "sell_amount",
                "net_amount", "buy_trades", "sell_trades")
    ) if dates else []
    agg, total_volume = _aggregate_brokers(rows, dates)
    ordered = sorted(agg.values(), key=lambda x: x["net_quantity"], reverse=True)
    buyers = [i for i in ordered if i["net_quantity"] > 0]
    sellers = [i for i in reversed(ordered) if i["net_quantity"] < 0]
    total_sell = sum(i["sell_quantity"] for i in agg.values())
    total_trades = sum(i["buy_trades"] for i in agg.values())
    net_sum = sum(i["net_quantity"] for i in agg.values())

    prices = list(
        DailyPrice.objects.filter(company=company, date__lte=dates[-1])
        .order_by("-date")[:max(days + 30, 90)]
    )[::-1] if dates else []
    window_prices = [p for p in prices if p.date in set(dates)]
    price_return = None
    latest_close = None
    if window_prices:
        latest_close = float(window_prices[-1].close)
        if len(window_prices) > 1 and float(window_prices[0].close):
            price_return = round(
                (latest_close / float(window_prices[0].close) - 1) * 100, 2
            )
    prior_volumes = [p.volume for p in prices if p.date not in set(dates)][-20:]
    window_volumes = [p.volume for p in window_prices]
    volume_ratio = (
        round(mean(window_volumes) / mean(prior_volumes), 2)
        if window_volumes and prior_volumes and mean(prior_volumes) else None
    )

    rows_by_date = defaultdict(list)
    for r in rows:
        rows_by_date[r["date"]].append(r)
    price_by_date = {p.date: p for p in window_prices}
    daily = []
    max_daily_volume = 1
    for d in dates:
        day_rows = rows_by_date.get(d, [])
        volume = sum(r["buy_quantity"] for r in day_rows)
        max_daily_volume = max(max_daily_volume, volume)
        day_buyers = sorted(
            (r for r in day_rows if r["net_quantity"] > 0),
            key=lambda r: r["net_quantity"], reverse=True,
        )
        day_sellers = sorted(
            (r for r in day_rows if r["net_quantity"] < 0),
            key=lambda r: r["net_quantity"],
        )
        price = price_by_date.get(d)
        daily.append({
            "date": d, "volume": volume,
            "close": float(price.close) if price else None,
            "top_buyer": (
                f'{day_buyers[0]["broker__code"]} +{day_buyers[0]["net_quantity"]:,}'
                if day_buyers else "—"
            ),
            "top_seller": (
                f'{day_sellers[0]["broker__code"]} {day_sellers[0]["net_quantity"]:,}'
                if day_sellers else "—"
            ),
            "top_buyer_share": _pct(
                day_buyers[0]["net_quantity"] if day_buyers else 0, volume
            ),
        })
    for item in daily:
        item["volume_bar"] = round(item["volume"] / max_daily_volume * 100)

    # Contract-level genuine/adjusted flow: only when rows really exist.
    contract_dates = dates[-30:]
    contracts = list(
        FloorsheetContract.objects.filter(company=company, date__in=contract_dates)
        .values("quantity", "buyer_broker__code", "seller_broker__code")
    ) if dates else []
    contract_analysis = None
    if contracts:
        normalised = [{
            "quantity": c["quantity"],
            "buyer": c["buyer_broker__code"],
            "seller": c["seller_broker__code"],
        } for c in contracts]
        raw = analyse_contracts(normalised)
        flows = sorted(raw["broker_flows"], key=lambda x: x["adjusted_genuine_net"], reverse=True)
        names = {i["broker_code"]: i["broker_name"] for i in agg.values()}
        for flow in flows:
            flow["broker_name"] = names.get(flow["broker"], "")
        structure = raw["structure"]
        suspicious = (
            structure["bulk_over_2000_quantity"]
            + structure["same_broker_cross_quantity"]
        )
        contract_analysis = {
            "structure": structure,
            "buyers": [f for f in flows if f["adjusted_genuine_net"] > 0][:10],
            "sellers": [f for f in reversed(flows) if f["adjusted_genuine_net"] < 0][:10],
            "contract_volume": structure["volume"],
            "coverage_percent": _pct(structure["volume"], total_volume),
            "contract_days": len(contract_dates),
            "contract_window_capped": len(dates) > len(contract_dates),
            "small_contract_volume": structure["volume"] - structure["bulk_over_2000_quantity"],
            "small_contract_share": _pct(
                structure["volume"] - structure["bulk_over_2000_quantity"],
                structure["volume"],
            ),
            "suspicious_note": (
                "Bulk (>2,000) and same-broker cross quantity can overlap; "
                "they are shown separately and never added as proven fake volume."
            ),
            "suspicious_quantity_upper_bound": min(suspicious, structure["volume"]),
        }

    structure_snapshot = (
        ShareStructureSnapshot.objects.filter(company=company, verified=True)
        .order_by("-as_of").first()
    )
    share_structure = None
    if structure_snapshot:
        float_shares = structure_snapshot.tradable_float_shares
        share_structure = {
            "snapshot": structure_snapshot,
            "promoter_percent": _pct(structure_snapshot.promoter_shares or 0,
                                     structure_snapshot.listed_shares or 0),
            "public_percent": _pct(structure_snapshot.public_shares or 0,
                                   structure_snapshot.listed_shares or 0),
            "float_percent": _pct(float_shares or 0,
                                  structure_snapshot.listed_shares or 0),
            "window_volume_percent_of_float": (
                _pct(total_volume, float_shares) if float_shares else None
            ),
            "top_buyer_net_percent_of_float": (
                _pct(buyers[0]["net_quantity"], float_shares)
                if buyers and float_shares else None
            ),
        }

    # --- ShareHub-style broker analysis (original layout) ---
    total_amount = round(sum(i["buy_amount"] for i in agg.values()), 2)
    total_sell_amount = round(sum(i["sell_amount"] for i in agg.values()), 2)
    # matched/cross quantity only when contract rows exist for full window
    if contracts and len(contract_dates) == len(dates):
        cross = defaultdict(int)
        for c in contracts:
            if c["buyer_broker__code"] == c["seller_broker__code"]:
                cross[c["buyer_broker__code"]] += c["quantity"]
        for code, item in agg.items():
            item["matched_quantity"] = cross.get(code, 0)
    def _chart(items, key):
        top = items[:10]
        peak = max((abs(i[key]) for i in top), default=0) or 1
        return [{**i, "chart_value": i[key],
                 "chart_bar_percent": round(abs(i[key]) / peak * 100, 1)} for i in top]
    by_buy = sorted(agg.values(), key=lambda x: x["buy_quantity"], reverse=True)
    by_sell = sorted(agg.values(), key=lambda x: x["sell_quantity"], reverse=True)
    broker_tabs = {
        "net_holders": _chart([i for i in ordered if i["net_quantity"] > 0], "net_quantity"),
        "buyers": _chart(by_buy, "buy_quantity"),
        "sellers": _chart(by_sell, "sell_quantity"),
    }
    all_brokers = sorted(agg.values(), key=lambda x: abs(x["net_quantity"]), reverse=True)
    # header: latest close vs previous stored close
    price_change = price_change_percent = previous_close = None
    if len(prices) >= 2 and latest_close is not None:
        previous_close = float(prices[-2].close)
        price_change = round(latest_close - previous_close, 2)
        if previous_close:
            price_change_percent = round(price_change / previous_close * 100, 2)
    stored_total = stored_broker_day_count()
    verdict = _verdict(buyers, sellers, total_volume, price_return, len(dates), stored_total)
    return {
        "company": company, "days_requested": days,
        "days_available": len(dates), "dates": dates,
        "stored_days_total": stored_total,
        "stock_active_days": len({r["date"] for r in rows}),
        "coverage_percent": _pct(len(dates), days),
        "latest_date": dates[-1] if dates else None,
        "total_volume": total_volume, "total_sell_volume": total_sell,
        "net_sum": net_sum, "net_sum_valid": net_sum == 0,
        "total_trades": total_trades,
        "avg_contract_size": round(total_volume / total_trades, 1) if total_trades else None,
        "broker_count": len(agg),
        "net_buyer_count": len(buyers), "net_seller_count": len(sellers),
        "buyers": buyers[:15], "sellers": sellers[:15],
        "top_buyer": buyers[0] if buyers else None,
        "top_seller": sellers[0] if sellers else None,
        "top3_buyer_net": sum(i["net_quantity"] for i in buyers[:3]),
        "top3_seller_net": sum(i["net_quantity"] for i in sellers[:3]),
        "latest_close": latest_close, "price_return": price_return,
        "volume_ratio": volume_ratio, "daily": daily[-30:],
        "daily_total": len(daily),
        "verdict": verdict,
        "contract_analysis": contract_analysis,
        "contract_data_available": bool(contract_analysis),
        "share_structure": share_structure,
        "total_amount": total_amount, "total_sell_amount": total_sell_amount,
        "total_quantity": total_volume, "transactions": total_trades,
        "broker_tabs": broker_tabs, "all_brokers": all_brokers,
        "previous_close": previous_close, "price_change": price_change,
        "price_change_percent": price_change_percent,
        "date_from": dates[0] if dates else None,
        "date_to": dates[-1] if dates else None,
        "custom_range": bool(start_date or end_date),
    }


def top_accumulation_stocks(days=20, limit=15):
    """Rank stocks by concentrated persistent raw client-flow accumulation.

    Aggregated in the database (one row per company+broker) instead of
    loading every summary row into Python: with 2.8M stored rows the old
    version took over a minute.  Result is cached per latest stored date.
    Score is transparent and deliberately capped when only a few summary
    days exist.  It is a watchlist ranking, not a buy signal.
    """
    dates = available_broker_dates(limit=max(days, 1))
    if not dates:
        return {"dates": [], "days_available": 0, "rows": []}
    key = f"broker-ranking:{days}:{limit}:{_summary_fingerprint()}"
    cached = cache.get(key)
    if cached is not None:
        return cached

    agg_rows = (
        BrokerDailySummary.objects.filter(date__gte=dates[0], date__lte=dates[-1])
        .values("company_id", "broker__code", "broker__name")
        .order_by()
        .annotate(
            total_buy=Sum("buy_quantity"),
            total_sell=Sum("sell_quantity"),
            total_net=Sum("net_quantity"),
            positive_days=Count("id", filter=Q(net_quantity__gt=0)),
            negative_days=Count("id", filter=Q(net_quantity__lt=0)),
        )
    )
    by_company = defaultdict(list)
    for row in agg_rows:
        row["buy_quantity"] = row.pop("total_buy") or 0
        row["sell_quantity"] = row.pop("total_sell") or 0
        row["net_quantity"] = row.pop("total_net") or 0
        row["buy_persistence"] = _pct(row["positive_days"] or 0, len(dates))
        row["sell_persistence"] = _pct(row["negative_days"] or 0, len(dates))
        row["broker_code"] = row.pop("broker__code")
        row["broker_name"] = row.pop("broker__name") or ""
        by_company[row["company_id"]].append(row)
    companies = {c.id: c for c in Company.objects.filter(id__in=by_company.keys())}
    first_close, last_close = {}, {}
    for company_id, close in (
        DailyPrice.objects.filter(date__gte=dates[0], date__lte=dates[-1])
        .order_by("company_id", "date")
        .values_list("company_id", "close")
    ):
        first_close.setdefault(company_id, float(close))
        last_close[company_id] = float(close)

    stored_total = stored_broker_day_count()
    ranked = []
    for company_id, items in by_company.items():
        company = companies.get(company_id)
        if not company:
            continue
        total_volume = sum(i["buy_quantity"] or 0 for i in items)
        if total_volume < 1000:
            continue
        ordered = sorted(items, key=lambda x: x["net_quantity"] or 0, reverse=True)
        buyers = [i for i in ordered if (i["net_quantity"] or 0) > 0]
        sellers = [i for i in reversed(ordered) if (i["net_quantity"] or 0) < 0]
        if not buyers:
            continue
        buy_conc = _pct(sum(i["net_quantity"] for i in buyers[:3]), total_volume)
        sell_conc = _pct(abs(sum(i["net_quantity"] for i in sellers[:3])), total_volume)
        persistence = buyers[0]["buy_persistence"]
        price_return = None
        if company_id in first_close and first_close[company_id]:
            price_return = round(
                (last_close[company_id] / first_close[company_id] - 1) * 100, 2
            )
        # Transparent 0-100 watch score; low day-count caps confidence.
        score = min(45, buy_conc * 1.5) + persistence * 0.35
        score += 10 if buy_conc > sell_conc else 0
        score += 10 if (price_return or 0) > 0 else 0
        if len(dates) < 5:
            score = min(score, 45)
        ranked.append({
            "company": company, "score": round(score, 1),
            "total_volume": total_volume,
            "top_buyer": buyers[0], "top_seller": sellers[0] if sellers else None,
            "buy_concentration": buy_conc, "sell_concentration": sell_conc,
            "price_return": price_return,
            "latest_close": last_close.get(company_id),
            "verdict": _verdict(buyers, sellers, total_volume, price_return,
                                len(dates), stored_total),
        })
    ranked.sort(key=lambda x: x["score"], reverse=True)
    result = {"dates": dates, "days_available": len(dates),
              "latest_date": dates[-1], "rows": ranked[:limit]}
    cache.set(key, result, CACHE_TTL)
    return result
