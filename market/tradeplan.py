import math


ROUND_TRIP_COST_PERCENT = 1.1


def _round_tick(price):
    return round(price * 10) / 10


def make_trade_plan(
    candles,
    levels,
    sleeping=None,
    strategy_type="fresh_flip",
    capital=100000,
    risk_percent=1.0,
):
    if not candles or not levels:
        return None

    close = candles[-1]["close"]
    atr = levels["atr"]
    if close <= 0 or atr <= 0:
        return None

    support = levels.get("major_support") or levels.get("support_1")
    resistance = (
        levels.get("major_resistance") or levels.get("resistance_1")
    )
    resistance_2 = levels.get("resistance_2")

    # Buy range by strategy type. Above buy_high = FOMO chasing.
    if strategy_type in ("breakout", "sleeping_breakout") and resistance:
        buy_low = resistance["high"]
        buy_high = buy_low + min(0.5 * atr, close * 0.02)
    elif strategy_type == "pullback" and support:
        buy_low = support["low"]
        buy_high = support["high"] + 0.25 * atr
    else:  # fresh_flip, ipo, waking_up
        buy_low = close - 0.5 * atr
        buy_high = close + min(0.5 * atr, close * 0.015)

    buy_low = _round_tick(buy_low)
    buy_high = _round_tick(buy_high)
    entry_ref = (buy_low + buy_high) / 2

    # Stop-loss: below support zone, with ATR sanity caps.
    if support:
        structural_stop = support["low"] - 0.25 * atr
    else:
        structural_stop = entry_ref - 1.5 * atr

    stop = structural_stop
    if entry_ref - stop > 2.5 * atr:
        stop = entry_ref - 2.5 * atr
    if entry_ref - stop < 0.8 * atr:
        stop = entry_ref - 0.8 * atr
    stop = _round_tick(stop)

    risk_per_share = entry_ref - stop
    if risk_per_share <= 0:
        return None
    risk_percent_of_price = risk_per_share / entry_ref * 100

    # Targets: nearest honest resistance first, then measured move.
    base_height = None
    measured_move = None
    if sleeping:
        base_height = sleeping["base_high"] - sleeping["base_low"]
        measured_move = sleeping["base_high"] + base_height

    t1_candidates = [entry_ref + 1.5 * risk_per_share]
    if resistance and resistance["low"] > entry_ref:
        t1_candidates.append(resistance["low"])
    if sleeping and base_height:
        t1_candidates.append(sleeping["base_high"] + 0.5 * base_height)
    target_1 = _round_tick(
        min(price for price in t1_candidates if price > entry_ref)
    )

    t2_candidates = [entry_ref + 3 * risk_per_share]
    if resistance_2 and resistance_2["low"] > target_1:
        t2_candidates.append(resistance_2["low"])
    if measured_move and measured_move > target_1:
        t2_candidates.append(measured_move)
    target_2 = _round_tick(
        min(price for price in t2_candidates if price > target_1)
    )

    gross_profit_1 = (target_1 - entry_ref) / entry_ref * 100
    gross_profit_2 = (target_2 - entry_ref) / entry_ref * 100
    net_profit_1 = gross_profit_1 - ROUND_TRIP_COST_PERCENT
    net_profit_2 = gross_profit_2 - ROUND_TRIP_COST_PERCENT
    net_loss = -(risk_percent_of_price + ROUND_TRIP_COST_PERCENT)
    rr_1 = (target_1 - entry_ref) / risk_per_share
    rr_2 = (target_2 - entry_ref) / risk_per_share

    # Position size by risk, rounded down to board lot 10.
    risk_amount = capital * risk_percent / 100
    units_by_risk = math.floor(risk_amount / risk_per_share)
    units_by_capital = math.floor(capital / entry_ref)
    units = min(units_by_risk, units_by_capital)
    units = (units // 10) * 10

    # Rough days-to-target estimate from ATR movement.
    # This is an estimate range, never a promise.
    daily_progress = max(0.3 * atr, 1)
    estimated_days_low = max(
        1, math.ceil((target_1 - entry_ref) / (0.7 * atr))
    )
    estimated_days_high = max(
        estimated_days_low,
        math.ceil((target_1 - entry_ref) / daily_progress),
    )

    invalid_reasons = []
    if risk_percent_of_price > 8:
        invalid_reasons.append(
            f"Risk too wide ({risk_percent_of_price:.1f}%)"
        )
    if risk_percent_of_price < 1.5:
        invalid_reasons.append(
            f"Risk too tight ({risk_percent_of_price:.1f}%)"
        )
    if rr_1 < 1.2:
        invalid_reasons.append(f"Risk-reward too low ({rr_1:.2f})")
    if net_profit_1 < 3:
        invalid_reasons.append(
            f"Net T1 profit too small ({net_profit_1:.1f}%)"
        )
    if units < 10:
        invalid_reasons.append("Capital/risk too small for 10 kitta")

    return {
        "strategy_type": strategy_type,
        "close": close,
        "atr": atr,
        "buy_low": buy_low,
        "buy_high": buy_high,
        "entry_ref": round(entry_ref, 2),
        "stop_loss": stop,
        "target_1": target_1,
        "target_2": target_2,
        "risk_per_share": round(risk_per_share, 2),
        "risk_percent": risk_percent_of_price,
        "gross_profit_1_percent": gross_profit_1,
        "gross_profit_2_percent": gross_profit_2,
        "net_profit_1_percent": net_profit_1,
        "net_profit_2_percent": net_profit_2,
        "net_loss_percent": net_loss,
        "rr_1": rr_1,
        "rr_2": rr_2,
        "units": units,
        "investment": round(units * entry_ref, 2),
        "risk_amount": round(units * risk_per_share, 2),
        "estimated_days_low": estimated_days_low,
        "estimated_days_high": estimated_days_high,
        "support": support,
        "resistance": resistance,
        "valid": not invalid_reasons,
        "invalid_reasons": invalid_reasons,
        "fomo_rule": (
            f"Do not chase above Rs. {buy_high:.2f}. "
            "Wait for pullback/retest."
        ),
        "exit_rule": (
            "Sell 50% at T1, move stop to entry, "
            "sell rest at T2 or SuperTrend red flip."
        ),
    }