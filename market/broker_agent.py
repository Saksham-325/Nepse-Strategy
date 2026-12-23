"""Broker Accumulation/Distribution AI Agent decision layer.

The agent is deterministic and evidence-based: Django calculates every number
from stored broker summaries, daily prices, support/resistance and the existing
trade-plan engine.  It never invents holding, float or smart-money identity.
Broker flow means all clients trading through a broker firm.
"""

from django.core.cache import cache

from .broker_zone import (
    CACHE_TTL,
    WINDOWS,
    _add_row_to_agg,
    _aggregate_brokers,
    _finalize_brokers,
    _pct,
    available_broker_dates,
)
from .indicators import ema, higher_timeframe_trends, rsi, supertrend
from .levels import support_resistance
from .models import BrokerDailySummary, DailyPrice
from .strategy_signals import strategy_analysis
from .tradeplan import make_trade_plan

WINDOW_WEIGHTS = {
    1: 0.5, 2: 0.75, 5: 1.5, 7: 1.5, 10: 2.0, 20: 2.5,
    30: 2.5, 50: 2.0, 100: 1.5, 200: 1.0, 300: 1.0,
}


def _clamp(value, low, high):
    return max(low, min(high, value))


def _window_metrics(requested_days, dates, rows, price_by_date, agg=None):
    """Calculate one broker-flow window from already-fetched rows.

    ``agg`` may be a pre-built raw aggregate (cumulative path); it is
    copied before finalizing so the caller's running totals stay raw.
    """
    if agg is None:
        agg, total_volume = _aggregate_brokers(rows, dates)
    else:
        copied = {
            code: {**item, "daily_net": dict(item["daily_net"])}
            for code, item in agg.items()
        }
        agg, total_volume = _finalize_brokers(copied, dates)
    ordered = sorted(agg.values(), key=lambda x: x["net_quantity"], reverse=True)
    buyers = [i for i in ordered if i["net_quantity"] > 0]
    sellers = [i for i in reversed(ordered) if i["net_quantity"] < 0]
    top3_buy_net = sum(i["net_quantity"] for i in buyers[:3])
    top3_sell_net = sum(i["net_quantity"] for i in sellers[:3])  # negative
    buy_conc = _pct(top3_buy_net, total_volume)
    sell_conc = _pct(abs(top3_sell_net), total_volume)
    top_buyer = buyers[0] if buyers else None
    top_seller = sellers[0] if sellers else None
    buy_persistence = top_buyer["buy_persistence"] if top_buyer else 0.0
    sell_persistence = top_seller["sell_persistence"] if top_seller else 0.0
    breadth = len(buyers) - len(sellers)
    breadth_ratio = breadth / len(agg) if agg else 0.0

    window_prices = [price_by_date[d] for d in dates if d in price_by_date]
    price_return = None
    if len(window_prices) > 1 and window_prices[0]["close"]:
        price_return = round(
            (window_prices[-1]["close"] / window_prices[0]["close"] - 1) * 100, 2
        )
    elif len(window_prices) == 1 and dates:
        prior_dates = [d for d in price_by_date if d < dates[0]]
        if prior_dates:
            prior_close = price_by_date[max(prior_dates)]["close"]
            if prior_close:
                price_return = round(
                    (window_prices[-1]["close"] / prior_close - 1) * 100, 2
                )
    price_volume = sum(p["volume"] for p in window_prices)

    # Transparent directional score, -100 (distribution) to +100
    # (accumulation).  Concentration dominates; persistence, breadth and
    # price confirmation only support it.  Total net across all brokers is
    # always zero, so dominance is top-3 buy concentration minus top-3 sell
    # concentration, never a fabricated market-wide "net buying".
    concentration_score = _clamp((buy_conc - sell_conc) * 1.6, -45, 45)
    persistence_score = _clamp((buy_persistence - sell_persistence) * 0.25, -20, 20)
    breadth_score = _clamp(breadth_ratio * 10, -10, 10)
    price_score = 0.0
    if price_return is not None:
        dominance = buy_conc - sell_conc
        if dominance > 0 and price_return > 0:
            price_score = min(10, price_return)
        elif dominance < 0 and price_return < 0:
            price_score = -min(10, abs(price_return))
        elif dominance > 0 and price_return < 0:
            price_score = -min(5, abs(price_return) / 2)
        elif dominance < 0 and price_return > 0:
            price_score = min(5, price_return / 2)
    score = round(_clamp(
        concentration_score + persistence_score + breadth_score + price_score,
        -100, 100,
    ), 1)

    if not total_volume:
        label, tone = "No data", "neutral"
    elif score >= 18:
        label, tone = "Accumulating", "positive"
    elif score <= -18:
        label, tone = "Distributing", "negative"
    else:
        label, tone = "Mixed", "warning"

    if price_return is None:
        price_effect = "Price effect unavailable"
    elif label == "Accumulating" and price_return > 0:
        price_effect = "Buying is lifting price"
    elif label == "Accumulating":
        price_effect = "Buying has not lifted price yet"
    elif label == "Distributing" and price_return < 0:
        price_effect = "Selling is pushing price down"
    elif label == "Distributing":
        price_effect = "Demand is absorbing supply for now"
    elif price_return > 0:
        price_effect = "Price rising on mixed flow"
    elif price_return < 0:
        price_effect = "Price falling on mixed flow"
    else:
        price_effect = "Price flat on mixed flow"

    return {
        "requested_days": requested_days,
        "actual_days": len(dates),
        "coverage_percent": _pct(len(dates), requested_days),
        "capped": len(dates) < requested_days,
        "start_date": dates[0] if dates else None,
        "end_date": dates[-1] if dates else None,
        "stock_active_days": len({r["date"] for r in rows}),
        "label": label,
        "tone": tone,
        "score": score,
        "total_volume": total_volume,
        "avg_daily_volume": round(total_volume / len(dates)) if dates else 0,
        "price_volume": price_volume,
        "top_buyer": top_buyer,
        "top_seller": top_seller,
        "top3_buy_net": top3_buy_net,
        "top3_sell_net": top3_sell_net,
        "dominance_net": top3_buy_net + top3_sell_net,
        "buy_concentration": buy_conc,
        "sell_concentration": sell_conc,
        "concentration_gap": round(buy_conc - sell_conc, 2),
        "buy_persistence": buy_persistence,
        "sell_persistence": sell_persistence,
        "net_buyer_count": len(buyers),
        "net_seller_count": len(sellers),
        "broker_count": len(agg),
        "breadth": breadth,
        "price_return": price_return,
        "price_effect": price_effect,
        "net_sum": sum(i["net_quantity"] for i in agg.values()),
        "net_sum_valid": sum(i["net_quantity"] for i in agg.values()) == 0,
        "weight": WINDOW_WEIGHTS.get(requested_days, 1.0),
    }


def _candles(company):
    rows = list(
        company.prices.order_by("-date")
        .values("date", "open", "high", "low", "close", "volume")[:900]
    )[::-1]
    return [{
        "date": r["date"],
        "open": float(r["open"]), "high": float(r["high"]),
        "low": float(r["low"]), "close": float(r["close"]),
        "volume": r["volume"],
    } for r in rows]


def _technical_context(candles):
    if not candles:
        return {"close": None, "trade_plan": None, "levels": None,
                "strategy": None, "daily_trend": None, "weekly_trend": None,
                "monthly_trend": None, "rsi": None}
    closes = [c["close"] for c in candles]
    st = supertrend(candles, period=10, factor=2.0)
    latest_st = next((x for x in reversed(st) if x), None)
    weekly = higher_timeframe_trends(candles, "weekly")
    monthly = higher_timeframe_trends(candles, "monthly")
    rsi_values = rsi(closes, 14)
    strategy = strategy_analysis(candles)
    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    ema200 = ema(closes, 200)
    levels = support_resistance(
        candles,
        ema_values={
            "EMA20": ema20[-1] if ema20 else None,
            "EMA50": ema50[-1] if ema50 else None,
            "EMA200": ema200[-1] if ema200 else None,
        },
        supertrend_value=latest_st["value"] if latest_st else None,
    )
    consolidation = (strategy or {}).get("consolidation") or {}
    if consolidation.get("confirmed_breakout") or consolidation.get("three_touch_breakout"):
        strategy_type = "breakout"
    elif consolidation.get("support_buy_watch") or consolidation.get("retest_watch"):
        strategy_type = "pullback"
    else:
        strategy_type = "fresh_flip"
    plan = make_trade_plan(candles, levels, strategy_type=strategy_type) if levels else None
    return {
        "close": closes[-1],
        "latest_date": candles[-1]["date"],
        "daily_trend": latest_st["trend"] if latest_st else None,
        "supertrend_value": latest_st["value"] if latest_st else None,
        "weekly_trend": weekly[-1] if weekly else None,
        "monthly_trend": monthly[-1] if monthly else None,
        "rsi": rsi_values[-1] if rsi_values else None,
        "levels": levels,
        "strategy": strategy,
        "strategy_type": strategy_type,
        "trade_plan": plan,
    }


def broker_agent_analysis(company, selected_days=30):
    """Multi-window broker agent verdict for one company (cached).

    Cache key includes the latest broker-summary date and latest candle
    date, so a daily update automatically recomputes.  Without caching
    this re-aggregated up to 300 days on every page load.
    """
    if selected_days not in WINDOWS:
        selected_days = 30
    from django.db.models import Max, Sum

    fp = BrokerDailySummary.objects.filter(company=company).aggregate(
        max_id=Max("id"), buy=Sum("buy_quantity"), net=Sum("net_quantity")
    )
    candle_fp = company.prices.aggregate(max_id=Max("id"), latest=Max("date"))
    key = (
        f"broker-agent:{company.pk}:{selected_days}:"
        f"{fp['max_id'] or 0}:{fp['buy'] or 0}:{fp['net'] or 0}:"
        f"{candle_fp['max_id'] or 0}:"
        f"{candle_fp['latest'].isoformat() if candle_fp['latest'] else 'none'}"
    )
    result = cache.get(key)
    if result is None:
        result = _broker_agent_analysis_uncached(company, selected_days)
        cache.set(key, result, CACHE_TTL)
    return result


def _broker_agent_analysis_uncached(company, selected_days=30):
    all_dates = available_broker_dates(limit=300)
    stored_days = len(all_dates)
    rows = list(
        BrokerDailySummary.objects.filter(
            company=company,
            date__gte=all_dates[0], date__lte=all_dates[-1],
        )
        .values("broker__code", "broker__name", "date", "buy_quantity",
                "sell_quantity", "net_quantity", "buy_amount", "sell_amount",
                "net_amount", "buy_trades", "sell_trades")
    ) if all_dates else []
    rows_by_date = {}
    for row in rows:
        rows_by_date.setdefault(row["date"], []).append(row)

    candles = _candles(company)
    price_by_date = {c["date"]: c for c in candles}
    # Cumulative aggregation from the newest day backwards: each stored row
    # is added once and snapshotted at every window boundary, instead of
    # re-aggregating all rows separately for each of the 11 windows.
    windows_by_days = {}
    cumulative_agg = {}
    cumulative_rows = []
    for count, day in enumerate(reversed(all_dates), start=1):
        for row in rows_by_date.get(day, []):
            _add_row_to_agg(cumulative_agg, row)
            cumulative_rows.append(row)
        if count in WINDOWS or count == len(all_dates):
            windows_by_days[count] = _window_metrics(
                count, all_dates[-count:], cumulative_rows, price_by_date,
                agg=cumulative_agg,
            )
    windows = []
    for requested in WINDOWS:
        if requested in windows_by_days:
            windows.append(windows_by_days[requested])
        elif all_dates:
            # Requested window longer than stored history: capped to all days.
            capped = dict(windows_by_days[len(all_dates)])
            capped["requested_days"] = requested
            capped["coverage_percent"] = _pct(len(all_dates), requested)
            capped["capped"] = True
            capped["weight"] = WINDOW_WEIGHTS.get(requested, 1.0)
            windows.append(capped)
        else:
            windows.append(_window_metrics(requested, [], [], price_by_date))

    # Avoid double-counting capped windows with identical actual coverage
    # (for example 300D capped to the same 223 days as a shorter request).
    scored_windows = []
    seen_actual = set()
    for window in windows:
        if window["actual_days"] and window["actual_days"] not in seen_actual:
            scored_windows.append(window)
            seen_actual.add(window["actual_days"])
    total_weight = sum(w["weight"] for w in scored_windows)
    final_score = round(
        sum(w["score"] * w["weight"] for w in scored_windows) / total_weight, 1
    ) if total_weight else 0.0
    if not rows or not stored_days:
        final_label, final_tone = "No broker-flow data", "neutral"
    elif final_score >= 18:
        final_label, final_tone = "Accumulating", "positive"
    elif final_score <= -18:
        final_label, final_tone = "Distributing", "negative"
    else:
        final_label, final_tone = "Mixed", "warning"

    selected = next(w for w in windows if w["requested_days"] == selected_days)
    recent = [w for w in windows if w["requested_days"] in (5, 7, 10, 20, 30)]
    medium = [w for w in windows if w["requested_days"] in (50, 100)]
    long_windows = [w for w in windows if w["requested_days"] in (200, 300)]
    agreement = 0.0
    if scored_windows and final_score:
        same = sum(w["weight"] for w in scored_windows
                   if (w["score"] > 0) == (final_score > 0) and abs(w["score"]) >= 8)
        agreement = round(same / total_weight * 100, 1) if total_weight else 0.0

    tech = _technical_context(candles)
    plan = tech.get("trade_plan")
    close = tech.get("close")
    daily_trend = tech.get("daily_trend")
    weekly_trend = tech.get("weekly_trend")
    monthly_trend = tech.get("monthly_trend")
    trend_green = sum(1 for t in (daily_trend, weekly_trend, monthly_trend) if t == 1)
    trend_red = sum(1 for t in (daily_trend, weekly_trend, monthly_trend) if t == -1)
    strategy = tech.get("strategy") or {}
    volume_signal = strategy.get("volume") or {}
    consolidation = strategy.get("consolidation") or {}

    reasons, risks = [], []
    for name, group in (("Recent", recent), ("Medium-term", medium), ("Long-term", long_windows)):
        labels = [w["label"] for w in group if w["actual_days"]]
        if labels:
            reasons.append(
                f"{name} windows: " + ", ".join(
                    f"{w['requested_days']}D {w['label']} ({w['score']:+.1f})"
                    for w in group if w["actual_days"]
                ) + "."
            )
    if selected["top_buyer"]:
        b = selected["top_buyer"]
        reasons.append(
            f"Selected {selected_days}D: clients of broker {b['broker_code']} net bought "
            f"{b['net_quantity']:,} shares; top-3 buy concentration is "
            f"{selected['buy_concentration']:.2f}% of volume vs "
            f"{selected['sell_concentration']:.2f}% sell concentration."
        )
    if selected["top_seller"]:
        s = selected["top_seller"]
        risks.append(
            f"Selected {selected_days}D: clients of broker {s['broker_code']} net sold "
            f"{abs(s['net_quantity']):,} shares with {s['sell_persistence']:.0f}% sell persistence."
        )
    reasons.append(
        f"Trend check: daily/weekly/monthly SuperTrend green count {trend_green}/3, red count {trend_red}/3"
        + (f"; RSI {tech['rsi']:.1f}." if tech.get("rsi") is not None else ".")
    )
    if consolidation.get("confirmed_breakout"):
        reasons.append("Price/volume strategy confirms a consolidation breakout.")
    elif consolidation.get("support_buy_watch"):
        reasons.append("Price is near tested support with a support-buy watch.")
    elif consolidation.get("retest_watch"):
        reasons.append("Breakout retest is being watched; hold above retest zone matters.")
    if volume_signal.get("is_climax"):
        risks.append("Volume climax warning: one extreme volume/range day needs next-close verification.")
    if volume_signal.get("obv_accumulation_watch"):
        reasons.append("OBV accumulation watch supports quiet buying.")
    if stored_days < 30:
        risks.append(f"Total stored broker history is only {stored_days} trading day(s), so confidence is limited until the 1-year backfill is run.")
    if selected["capped"]:
        risks.append(
            f"{selected_days}D window is capped at {selected['actual_days']} stored trading days."
        )
    if not selected["net_sum_valid"]:
        risks.append("Stored broker summaries do not net to zero for the selected window; treat figures cautiously.")
    risks.append(
        "Broker flow is all clients through a firm, not a holding and not proof of smart-money identity."
    )

    plan_valid = bool(plan and plan.get("valid"))
    in_buy_range = bool(
        plan and close is not None
        and plan["buy_low"] * 0.98 <= close <= plan["buy_high"] * 1.01
    )
    chasing = bool(plan and close is not None and close > plan["buy_high"] * 1.03)
    if plan and not plan_valid:
        risks.extend(plan.get("invalid_reasons") or [])
    if chasing:
        risks.append(
            f"Price Rs. {close:.2f} is above the no-chase buy high Rs. {plan['buy_high']:.2f}."
        )

    if final_label == "Accumulating" and plan_valid and trend_green >= 2 and in_buy_range and not volume_signal.get("is_climax"):
        action = "Buy Watch"
        action_today = (
            "Buy Watch only inside the entry range with the stop-loss placed first. "
            "Do not chase above the buy high."
        )
        holder_action = "Hold"
    elif final_label == "Distributing" and (trend_red >= 2 or final_score <= -35):
        action = "Avoid"
        action_today = "Do not enter. Distribution is stronger than demand; wait for selling pressure to fade and price to reclaim support."
        holder_action = "Reduce / Exit Watch"
    elif final_label == "Distributing":
        action = "Avoid"
        action_today = "Do not enter yet. Watch whether demand absorbs supply and the 5D/10D windows turn Mixed or Accumulating."
        holder_action = "Reduce"
    elif final_label == "Accumulating":
        action = "Wait"
        action_today = (
            "Accumulation is present, but entry conditions are not complete. "
            "Wait for the trigger/entry range and trend confirmation; do not chase."
        )
        holder_action = "Hold"
    elif final_label == "Mixed":
        action = "Wait"
        action_today = "No clear broker edge. Wait for recent and medium windows to agree, or for a support-buy/breakout trigger."
        holder_action = "Hold / Watch"
    else:
        action = "Wait"
        action_today = "Broker data is missing. Do not decide from broker flow until summaries are imported."
        holder_action = "Watch"

    if stored_days >= 100 and agreement >= 65 and abs(final_score) >= 30:
        confidence = "High"
    elif stored_days >= 30 and agreement >= 50 and abs(final_score) >= 18:
        confidence = "Medium"
    else:
        confidence = "Low"
    if not selected["net_sum_valid"] and confidence == "High":
        confidence = "Medium"

    if plan:
        trigger = (
            f"Enter only if price holds Rs. {plan['buy_low']:.2f}–{plan['buy_high']:.2f} "
            f"and broker windows stay {final_label}; stop Rs. {plan['stop_loss']:.2f}, "
            f"T1 Rs. {plan['target_1']:.2f}, T2 Rs. {plan['target_2']:.2f}."
        )
        invalidation = (
            f"Daily close below Rs. {plan['stop_loss']:.2f}, or 5D/10D broker flow flips to "
            "Distributing, invalidates this idea."
        )
    else:
        trigger = "No calculable entry trigger yet: need at least 60 daily candles and support/resistance levels."
        invalidation = "No trade plan is valid until price levels and broker flow agree."

    next_step = {
        "Buy Watch": "Next step: set alert at the buy range, decide quantity by risk first, and paper-track entry/stop/target.",
        "Wait": "Next step: put the stock on watch, check after close, and act only when trigger + broker agreement appear.",
        "Avoid": "Next step: remove from buy list for now; revisit only after distribution fades and price structure improves.",
    }.get(action, "Next step: watch after close and re-check the agent verdict.")

    plain_summary = {
        "Accumulating": "Sajilo bhasama: thula buyer haru bistarai share jamma gardai chhan (accumulation). Entry trigger mile matra kinnus, chase nagarnus.",
        "Distributing": "Sajilo bhasama: thula seller haru share bechdai chhan (distribution). Ahile nakinnus, selling pressure ghatna parkhanus.",
        "Mixed": "Sajilo bhasama: buyer ra seller duwai baliya chhan, clear direction chhaina. Parkhanus, trigger aayepachi matra decision linus.",
    }.get(final_label, "Sajilo bhasama: data pugeko chhaina, broker flow bata decision nalinu hos.")
    return {
        "plain_summary": plain_summary,
        "windows": windows,
        "selected": selected,
        "selected_days": selected_days,
        "stored_days": stored_days,
        "final_label": final_label,
        "final_tone": final_tone,
        "final_score": final_score,
        "action": action,
        "action_today": action_today,
        "holder_action": holder_action,
        "confidence": confidence,
        "agreement_percent": agreement,
        "reasons": reasons[:6],
        "risks": risks[:6],
        "trigger": trigger,
        "invalidation": invalidation,
        "next_step": next_step,
        "technical": tech,
        "trade_plan": plan,
        "plan_valid": plan_valid,
        "in_buy_range": in_buy_range,
        "chasing": chasing,
        "method": (
            "Score -100 to +100: top-3 buy vs sell concentration gap (max 45), "
            "top-buyer vs top-seller persistence (max 20), broker breadth (max 10), "
            "and price confirmation (max 10). Final score weights recent/medium "
            "windows more and does not double-count capped duplicate windows."
        ),
    }
