"""Daily Candle Footprint: decision analysis from floorsheet contracts.

For one trading day, every stock with stored contract-level floorsheet
rows is analysed from its footprint (tick-rule buying/selling per price
level) plus its daily candle. Pure scoring functions stay unit-testable;
DB access is batched (one contract query, one price query, one recent
volume query) so the page never runs per-stock heavy scans.

Accuracy honesty: no win-rate is claimed until enough contract history
exists to backtest. See backtest_footprint() and the
backtest_daily_footprint management command.
"""

from datetime import timedelta

from django.db.models import Max

from .charts import aggregate_footprint, classify_trades
from .indicators import supertrend
from .models import Company, DailyPrice, FloorsheetContract, PrecomputedSnapshot
from .scanner import is_ordinary_share

MIN_TRADES = 20
MIN_QTY = 500
BACKTEST_MIN_DAYS = 10
BACKTEST_MIN_SIGNALS = 20

ACCURACY_NOTE = (
    "Accuracy: not enough history yet — backtest pending, "
    "do not trade on this alone."
)
DISCLAIMER = (
    "After-close analysis only. Buying/selling is classified by the tick "
    "rule from floorsheet contracts, not exchange tick data. No profit "
    "is guaranteed. Backtest and paper trade before real money."
)


def _absorption(levels, candle):
    """Volume concentrated at one end of the range, close at the other."""
    if not candle or candle["high"] <= candle["low"]:
        return None, 0.0, 0.0
    rng = candle["high"] - candle["low"]
    low_zone = candle["low"] + rng / 3
    high_zone = candle["high"] - rng / 3
    total = sum(l["total_qty"] for l in levels) or 1
    low_share = sum(l["total_qty"] for l in levels if l["rate"] <= low_zone) / total
    high_share = sum(l["total_qty"] for l in levels if l["rate"] >= high_zone) / total
    # Audit fix: volume location alone is not absorption. Require
    # tick-rule delta evidence inside the zone (buyers actually
    # aggressive at lows / sellers aggressive at highs).
    low_delta = sum(l["buying_qty"] - l["selling_qty"]
                    for l in levels if l["rate"] <= low_zone)
    high_delta = sum(l["buying_qty"] - l["selling_qty"]
                     for l in levels if l["rate"] >= high_zone)
    close_pos = (candle["close"] - candle["low"]) / rng
    if low_share >= 0.35 and close_pos >= 0.55 and low_delta > 0:
        return "Buying absorption at lows", low_share, high_share
    if high_share >= 0.35 and close_pos <= 0.45 and high_delta < 0:
        return "Selling absorption at highs", low_share, high_share
    return None, low_share, high_share


FIB_RATIOS = (0.236, 0.382, 0.5, 0.618, 0.786)


def fibonacci_retracement(candles, close=None, lookback=180):
    """Fibonacci retracement from the major swing (Alex 2026-12-29).

    Swing high/low from the last `lookback` sessions. If the high came
    before the low, price fell and is retracing up: levels are
    low + ratio * range (SNORL: high 995.95, low 635.21 -> 0.236 =
    720.35 support, 0.382 = 773.02, 0.5 = 815.58 target). If the low
    came first, price rose and may pull back: levels are
    high - ratio * range. Light help only: small score adjustment,
    never a gate by itself. Returns None when the swing range is too
    small (<10%) for levels to mean anything.
    """
    rows = [c for c in (candles or []) if c.get("high") and c.get("low")]
    rows = rows[-lookback:]
    if len(rows) < 20:
        return None
    high_idx = max(range(len(rows)), key=lambda i: rows[i]["high"])
    low_idx = min(range(len(rows)), key=lambda i: rows[i]["low"])
    swing_high = float(rows[high_idx]["high"])
    swing_low = float(rows[low_idx]["low"])
    rng = swing_high - swing_low
    if swing_low <= 0 or rng / swing_low < 0.10:
        return None
    if close is None:
        close = float(rows[-1].get("close") or 0) or None
    downtrend = high_idx < low_idx
    levels = {}
    for ratio in FIB_RATIOS:
        price = swing_low + ratio * rng if downtrend else swing_high - ratio * rng
        levels[f"{ratio:.3f}"] = round(price, 2)
    ordered = sorted(levels.items(), key=lambda kv: kv[1])
    support = support_ratio = resistance = resistance_ratio = None
    next_target = None
    if close:
        below = [(r, v) for r, v in ordered if v < close]
        above = [(r, v) for r, v in ordered if v >= close]
        if below:
            support_ratio, support = below[-1]
        if above:
            resistance_ratio, resistance = above[0]
            if len(above) > 1:
                next_target = above[1][1]
    # Small, capped score adjustment (light help, not a decision gate).
    adjustment = 0
    zone = None
    if close and support and 0 <= (close - support) / support <= 0.03:
        adjustment += 6 if support_ratio in ("0.382", "0.500", "0.618") else 4
        zone = f"bouncing from {support_ratio} support"
    if close and resistance and 0 <= (resistance - close) / close <= 0.02:
        adjustment -= 6
        zone = f"just below {resistance_ratio} resistance"
    if close and downtrend and close > levels["0.618"]:
        adjustment += 3
        zone = zone or "recovered above 0.618"
    adjustment = max(-6, min(6, adjustment))
    if zone is None and close:
        if support and resistance:
            zone = f"between {support_ratio} support and {resistance_ratio} resistance"
        elif resistance:
            zone = f"below {resistance_ratio} resistance"
        elif support:
            zone = f"above {support_ratio} support"
    return {
        "swing_high": round(swing_high, 2),
        "swing_low": round(swing_low, 2),
        "direction": "downtrend_retracement" if downtrend else "uptrend_retracement",
        "levels": levels,
        "support": support, "support_ratio": support_ratio,
        "resistance": resistance, "resistance_ratio": resistance_ratio,
        "retrace_target": resistance,
        "next_target": next_target,
        "zone": zone,
        "score_adjustment": adjustment,
    }



def pressure_label(delta_pct):
    """Honest pressure wording (Alex 2026-12-30: SHINE latest delta
    -3.8% was labelled 'Strong selling pressure' -- wrong).
    |delta| <10 mild, 10-30 moderate, >30 strong."""
    a = abs(delta_pct)
    strength = "Strong" if a > 30 else "Moderate" if a >= 10 else "Mild"
    side = "buying" if delta_pct > 0 else "selling" if delta_pct < 0 else "balanced"
    return f"{strength} {side} pressure" if side != "balanced" else "Balanced flow"


def detect_block(contracts):
    """Bulk/block cluster from one day's contracts.

    contracts: chronological dicts {rate, qty, buyer, seller, side}
    (side = tick-rule 'buying'/'selling'). A block = same price +
    same buyer broker + same seller broker cluster (UMHL 2026-12-29:
    30,000 kitta at 497, broker 62 -> 100, of 35,158 day volume =
    85%). Relative share of day volume only -- no fixed kitta
    threshold (2,000 is normal for a big bank, a block for a small
    hydro). Round quantities and tight contract sequence are
    supporting signs, reported but not required.
    Returns None or dict with share_pct, qty, rate, buyer, seller,
    block_delta (signed), round_qty, contracts count.
    """
    total = sum(c["qty"] for c in contracts)
    if not total:
        return None
    clusters = {}
    for c in contracts:
        key = (float(c["rate"]), c.get("buyer"), c.get("seller"))
        cl = clusters.setdefault(key, {"qty": 0, "delta": 0, "n": 0,
                                       "round_qty": True})
        cl["qty"] += c["qty"]; cl["n"] += 1
        cl["delta"] += c["qty"] if c.get("side") == "buying" else -c["qty"]
        if c["qty"] % 500 != 0:
            cl["round_qty"] = False
    (rate, buyer, seller), cl = max(clusters.items(), key=lambda kv: kv[1]["qty"])
    share = cl["qty"] / total * 100
    if share < 25:  # below this it is ordinary flow, not a block
        return None
    return {"share_pct": round(share, 1), "qty": cl["qty"], "rate": rate,
            "buyer": buyer, "seller": seller, "block_delta": cl["delta"],
            "contracts": cl["n"], "round_qty": cl["round_qty"],
            "day_qty": total}


def block_adjusted_delta_pct(delta, total_qty, block):
    """Delta % with block contribution capped at 40% of day volume.

    Excess block quantity (above 40% share) is removed from both
    delta and total, so one broker-to-broker transfer cannot create
    a fake +85% buying day. Returns (adjusted_pct, capped_bool).
    """
    if not block or not total_qty or block["share_pct"] <= 40:
        return (round(delta / total_qty * 100, 2) if total_qty else 0.0), False
    # Cap block at 40% of the ADJUSTED total:
    # block_adj = 0.40/0.60 * non-block qty.
    non_block = total_qty - block["qty"]
    block_adj = (0.40 / 0.60) * non_block
    keep = block_adj / block["qty"] if block["qty"] else 0
    adj_delta = delta - block["block_delta"] * (1 - keep)
    adj_total = non_block + block_adj
    return (round(adj_delta / adj_total * 100, 2) if adj_total > 0 else 0.0), True


def block_keep_factor(total_qty, block):
    """Fraction of block qty kept after 40% cap (1.0 = no cap)."""
    if not block or not total_qty or block["share_pct"] <= 40:
        return 1.0
    non_block = total_qty - block["qty"]
    block_adj = (0.40 / 0.60) * non_block
    return block_adj / block["qty"] if block["qty"] else 0.0

def analyze_stock(levels, candle, volume_ratio=None, coverage_pct=None, resistance=None,
                  supertrend_trend=None, supertrend_value=None,
                  supertrend_flip_days_ago=None, fibonacci=None, block=None,
                  candle_exact=True):
    """Score one stock's footprint + candle. Returns decision dict."""
    total_buying = sum(l["buying_qty"] for l in levels)
    total_selling = sum(l["selling_qty"] for l in levels)
    total_qty = total_buying + total_selling
    trades = sum(l["trades"] for l in levels)
    delta = total_buying - total_selling
    delta_pct_exact = delta / total_qty * 100 if total_qty else 0.0
    delta_pct = round(delta_pct_exact, 2)
    buy_pct = round(total_buying / total_qty * 100, 2) if total_qty else 50.0
    sell_pct = round(total_selling / total_qty * 100, 2) if total_qty else 50.0
    poc_level = max(levels, key=lambda l: l["total_qty"]) if levels else None
    poc = poc_level["rate"] if poc_level else None
    # VWAP + where the volume really traded (operator/painting check).
    vwap = (sum(l["rate"] * l["total_qty"] for l in levels) / total_qty
            if total_qty else None)
    level_qty = {}
    for l in levels:
        level_qty[l["rate"]] = level_qty.get(l["rate"], 0) + l["total_qty"]
    # Block-adjusted totals/levels (audit fix): these, not raw totals,
    # feed multi-day cumulative delta, buying-days and POC aggregation,
    # so a broker-to-broker block cannot inflate them.
    _keep = block_keep_factor(total_qty, block)
    _excess = block["qty"] * (1 - _keep) if block else 0
    adj_total_qty = total_qty - _excess
    adj_delta_qty = delta - (block["block_delta"] * (1 - _keep) if block else 0)
    adj_buying = (adj_total_qty + adj_delta_qty) / 2
    adj_selling = adj_total_qty - adj_buying
    level_qty_adj = dict(level_qty)
    if block and _excess:
        level_qty_adj[block["rate"]] = max(
            0, level_qty_adj.get(block["rate"], 0) - _excess)
    if level_qty_adj:
        poc = max(level_qty_adj, key=level_qty_adj.get)

    score = 50.0
    reasons = []

    # Block-adjusted delta: a >40%-of-volume broker-to-broker block
    # must not dominate the score (UMHL 30,000/35,158 at 497).
    adj_delta_pct, block_capped = block_adjusted_delta_pct(
        delta, total_qty, block)
    # Delta pressure: main signal, +-25, on block-adjusted delta.
    score += max(-25, min(25, adj_delta_pct * 0.8))
    reasons.append(
        f"{pressure_label(adj_delta_pct)}: Latest-day delta "
        f"{delta_pct:+.2f}% of volume"
        + (f" (block-adjusted {adj_delta_pct:+.2f}%)" if block_capped else ""))
    if block:
        reasons.append(
            f"Block cluster: {block['qty']:,} kitta "
            f"({block['share_pct']:.1f}% of day volume) at "
            f"{block['rate']:,.1f}, broker {block['seller']} -> "
            f"{block['buyer']} in {block['contracts']} contract(s)"
            + (", round quantities" if block.get("round_qty") else "")
            + (" — contribution capped at 40% in delta score"
               if block_capped else ""))

    close = candle["close"] if candle else None
    if candle and candle["open"]:
        body_pct = (candle["close"] - candle["open"]) / candle["open"] * 100
        score += max(-10, min(10, body_pct * 3))
        if body_pct >= 1:
            reasons.append(f"Green candle body +{body_pct:.1f}%")
        elif body_pct <= -1:
            reasons.append(f"Red candle body {body_pct:.1f}%")
        rng = candle["high"] - candle["low"]
        if rng > 0:
            close_pos = (candle["close"] - candle["low"]) / rng
            if close_pos >= 0.75:
                score += 5
                reasons.append("Closed near day high")
            elif close_pos <= 0.25:
                score -= 5
                reasons.append("Closed near day low")

    # DELTA-PRICE DIVERGENCE (Alex 2026-12-30, STC Dec 18: buying
    # 671, selling 52, delta +619, yet red candle close at low
    # 5,735 -- buyers trapped, tiny selling moved price because no
    # bids below). Positive delta that cannot lift price is failed
    # buying; negative delta with green close near high is selling
    # absorption (bullish).
    divergence = None
    contradiction = False
    if candle and candle["high"] > candle["low"]:
        _rng = candle["high"] - candle["low"]
        _cpos = (candle["close"] - candle["low"]) / _rng
        _red = candle["close"] < candle["open"]
        _green = candle["close"] > candle["open"]
        if adj_delta_pct >= 10 and _red and _cpos <= 0.25:
            divergence = "trapped_buyers"
            score -= 12
            reasons.append(
                f"Delta-price divergence: Latest-day delta "
                f"{adj_delta_pct:+.1f}% but red candle closed near low "
                "— trapped buyers / failed buying, capped at Watch")
        elif adj_delta_pct <= -10 and _green and _cpos >= 0.75:
            divergence = "selling_absorption"
            score += 8
            reasons.append(
                f"Delta-price divergence: Latest-day delta "
                f"{adj_delta_pct:+.1f}% but green candle closed near "
                "high — selling absorbed by buyers (+8 score)")
        # LATEST-DAY CONTRADICTION GATE (SHINE 2026-12-30: Strong Buy
        # while latest delta -3.8% and close near low). Multi-day
        # buying cannot make a Strong Buy on a day sellers just won.
        if delta_pct < 0 and _cpos <= 0.25:
            contradiction = True
            reasons.append(
                f"Latest-day contradiction: Latest-day delta "
                f"{delta_pct:+.2f}% and close near day low — "
                "Strong Buy not allowed today, capped at Buy/Watch")

    if poc and close:
        vs_poc = (close - poc) / poc * 100
        score += max(-10, min(10, vs_poc * 4))
        if vs_poc >= 0.5:
            reasons.append(f"Close {vs_poc:.1f}% above POC {poc:,.1f} (value accepted higher)")
        elif vs_poc <= -0.5:
            reasons.append(f"Close {abs(vs_poc):.1f}% below POC {poc:,.1f} (value accepted lower)")

    absorption, low_share, high_share = _absorption(levels, candle)
    if absorption == "Buying absorption at lows":
        score += 5  # reduced: tick-rule evidence is approximate
        reasons.append(
            f"Value-area rejection (buying absorption evidence): "
            f"{low_share * 100:.0f}% volume at lows with positive "
            "zone delta, close recovered")
    elif absorption == "Selling absorption at highs":
        score -= 5
        reasons.append(
            f"Value-area rejection (selling absorption evidence): "
            f"{high_share * 100:.0f}% volume at highs with negative "
            "zone delta, close rejected")

    if volume_ratio:
        if volume_ratio >= 1.5 and delta_pct > 0:
            score += 5
            reasons.append(f"Volume {volume_ratio:.1f}x recent average confirms buying")
        elif volume_ratio >= 1.5 and delta_pct < 0:
            score -= 5
            reasons.append(f"Volume {volume_ratio:.1f}x recent average confirms selling")
        elif volume_ratio < 0.5:
            reasons.append(f"Low volume {volume_ratio:.1f}x recent average — weak signal")

    # Fresh SuperTrend green flip bonus (Alex 2026-12-29): a recent
    # red->green flip (still green) is stronger than old green.
    # Decaying bonus by sessions since flip; never applies when red.
    flip_bonus = 0
    if supertrend_trend == 1 and supertrend_flip_days_ago is not None:
        if supertrend_flip_days_ago <= 1:
            flip_bonus = 8
        elif supertrend_flip_days_ago <= 3:
            flip_bonus = 5
        elif supertrend_flip_days_ago <= 5:
            flip_bonus = 3
    if flip_bonus:
        score += flip_bonus
        reasons.append(
            f"Fresh SuperTrend green flip {supertrend_flip_days_ago} "
            f"session(s) ago (+{flip_bonus} score)")
    # Fibonacci light help (Alex 2026-12-29): bounce from a fib
    # support helps a little; sitting just below fib resistance
    # (retrace risk, e.g. SNORL 761 under 0.382 = 773, support
    # 0.236 = 720, next target 0.5 = 815) hurts a little. Capped
    # +-6, never a hard gate.
    if fibonacci:
        adj = fibonacci.get("score_adjustment") or 0
        score += adj
        fib_text = (
            f"Fibonacci swing {fibonacci['swing_low']:,.2f}-"
            f"{fibonacci['swing_high']:,.2f}: {fibonacci.get('zone') or 'levels'}")
        if fibonacci.get("support"):
            fib_text += (f"; retrace support {fibonacci['support']:,.2f} "
                         f"({fibonacci['support_ratio']})")
        if fibonacci.get("resistance"):
            fib_text += (f"; resistance/target {fibonacci['resistance']:,.2f} "
                         f"({fibonacci['resistance_ratio']})")
        if fibonacci.get("next_target"):
            fib_text += f"; if that breaks, next {fibonacci['next_target']:,.2f}"
        if adj:
            fib_text += f" ({adj:+d} score)"
        reasons.append(fib_text)
    score = max(0, min(100, round(score)))
    liquid = trades >= MIN_TRADES and total_qty >= MIN_QTY
    coverage_ok = coverage_pct is None or 95 <= coverage_pct <= 105
    if not coverage_ok:
        reasons.append(f"Contract coverage {coverage_pct:.2f}% of official volume — incomplete data, decision capped at Watch")
    if not liquid:
        reasons.append(f"Low liquidity ({trades} trades) — decision capped at Watch")
    if not candle_exact:
        reasons.append("Stale/missing exact-day candle — price may be "
                       "old, decision capped at Watch, no entry/stop/target")

    # DISTRIBUTION GATE (lesson 2026-12-29: PRVU/HBL/LSL Strong Buy,
    # next day -2.89%/-1.16%/-3.18%): buying delta on a volume spike
    # AT resistance with price rejection is distribution (selling into
    # strength), not accumulation. Never Strong/Buy in that case.
    distribution_risk = False
    if candle and volume_ratio and volume_ratio >= 2.5:
        rng = candle["high"] - candle["low"]
        close_pos = (candle["close"] - candle["low"]) / rng if rng > 0 else 1.0
        upper_wick = (candle["high"] - max(candle["open"], candle["close"])) / rng if rng > 0 else 0.0
        near_resistance = bool(resistance and candle["high"] >= resistance * 0.98)
        rejection = close_pos <= 0.60 or upper_wick >= 0.40 or absorption == "Selling absorption at highs"
        if near_resistance and rejection:
            distribution_risk = True
            reasons.append(
                f"Distribution risk: volume {volume_ratio:.1f}x spike at "
                f"resistance {resistance:,.1f} with price rejection — "
                "buying delta here can be selling into strength, capped at Watch")
    # OPERATOR / LOW-LIQUIDITY GATE (Alex 2026-12-30: ANLB close
    # 4,998 painted at 2:59 PM on 1,684 kitta/65 trades, VWAP 4,540;
    # BJHL close 485 on 1,494 kitta/55 trades, main volume 475-476).
    # Thin trading + close far above where volume actually traded
    # (VWAP/POC) + most volume far below close = closing paint /
    # player move, not genuine accumulation. Cap at Watch. Genuine
    # liquid stocks (SNORL 22,892 kitta, 183 trades, close near VWAP)
    # are not touched.
    operator_risk = False
    close_pre = candle["close"] if candle else None
    if close_pre and vwap and poc and total_qty:
        close_vs_vwap = (close_pre - vwap) / vwap * 100
        close_vs_poc_pre = (close_pre - poc) / poc * 100
        below_share = (sum(q for r, q in level_qty.items()
                           if r <= close_pre * 0.985) / total_qty)
        thin = ((trades < 100 and total_qty < 5000)
                or (volume_ratio is not None and volume_ratio < 0.6
                    and total_qty < 10000))
        painting = (close_vs_vwap >= 1.2 and close_vs_poc_pre >= 1.5
                    and below_share >= 0.60)
        extreme_paint = close_vs_vwap >= 5 and trades < 150 and total_qty < 10000
        if (thin and painting) or extreme_paint:
            operator_risk = True
            reasons.append(
                f"Operator/low-liquidity risk: only {total_qty:,} kitta "
                f"in {trades} trades, close {close_vs_vwap:.1f}% above "
                f"VWAP {vwap:,.1f} and {close_vs_poc_pre:.1f}% above "
                f"POC {poc:,.1f}, {below_share * 100:.0f}% of volume "
                "traded far below close — closing paint/player move "
                "possible, capped at Watch, do not chase")
    if score >= 75:
        decision = "Strong Buy Setup"
    elif score >= 62:
        decision = "Buy Setup"
    elif score >= 45:
        decision = "Watch"
    elif score >= 32:
        decision = "Avoid"
    else:
        decision = "Strong Avoid"
    if (not liquid or not coverage_ok or distribution_risk or operator_risk
            or not candle_exact) and decision in ("Strong Buy Setup", "Buy Setup"):
        decision = "Watch"
    if divergence == "trapped_buyers" and decision in ("Strong Buy Setup", "Buy Setup"):
        decision = "Watch"
    # Block transfer >70% of day volume: not genuine public buying.
    block_transfer = bool(block and block["share_pct"] > 70 and block.get("round_qty"))
    if block_transfer and decision in ("Strong Buy Setup", "Buy Setup"):
        decision = "Watch"
        reasons.append(
            f"Block Transfer: {block['share_pct']:.1f}% of day volume "
            "was one broker-to-broker cluster — capped at Watch "
            "(multi-day genuine buying can lift to Buy, never Strong "
            "Buy on block day)")
    if contradiction and decision == "Strong Buy Setup":
        decision = "Buy Setup"
    # SUPERTREND GATE (Alex 2026-12-29): Strong Buy Setup requires
    # SuperTrend 10:2 green/positive. Footprint buying against a red
    # trend is not a Strong Buy -- demoted to Buy Setup (plan kept,
    # trend risk stated). Unknown trend (too few candles) also cannot
    # confirm Strong Buy.
    if supertrend_trend == 1:
        reasons.append(
            "SuperTrend 10:2 green"
            + (f" (line {supertrend_value:,.2f})" if supertrend_value else "")
            + " — trend confirms")
    elif supertrend_trend == -1:
        reasons.append(
            "SuperTrend 10:2 red"
            + (f" (line {supertrend_value:,.2f})" if supertrend_value else "")
            + " — trend against buying, Strong Buy not allowed")
    else:
        reasons.append("SuperTrend 10:2 unavailable (too few candles) — "
                       "Strong Buy not confirmed")
    if decision == "Strong Buy Setup" and supertrend_trend != 1:
        decision = "Buy Setup"

    entry = stop = target = None
    entry_zone = None
    if decision in ("Strong Buy Setup", "Buy Setup") and close:
        # Entry reference is the POC/support zone, never blindly today's
        # close: buy near value (POC) when POC is below close.
        entry = round(min(close, poc), 2) if poc else round(close, 2)
        entry_zone = [entry, round(close, 2)]
        anchor = min(poc, candle["low"]) if poc and candle else (poc or close)
        stop = round(min(anchor, entry) * 0.98, 2)
        target = round(max(candle["high"] * 1.05, entry * 1.08), 2) if candle \
            else round(entry * 1.08, 2)

    return {
        "score": score, "decision": decision, "reasons": reasons,
        "total_buying": total_buying, "total_selling": total_selling,
        "total_qty": total_qty, "trades": trades,
        "delta": delta, "delta_pct": delta_pct, "buy_pct": buy_pct,
        "sell_pct": sell_pct,
        "poc": poc, "close": close,
        "close_vs_poc_pct": round((close - poc) / poc * 100, 2)
        if poc and close else None,
        "absorption": absorption, "distribution_risk": distribution_risk,
        "divergence": divergence, "latest_contradiction": contradiction,
        "block": block, "block_transfer": block_transfer,
        "adj_delta_pct": adj_delta_pct,
        "operator_risk": operator_risk,
        "vwap": round(vwap, 2) if vwap else None,
        "close_vs_vwap_pct": round((close - vwap) / vwap * 100, 2)
        if vwap and close else None,
        "poc_qty": level_qty_adj.get(poc) if poc else None,
        "adj_total_buying": adj_buying, "adj_total_selling": adj_selling,
        "adj_total_qty": adj_total_qty, "adj_delta": adj_delta_qty,
        "stale_candle": not candle_exact,
        "_level_qty": level_qty_adj, "_level_qty_raw": level_qty,
        "supertrend_trend": supertrend_trend,
        "supertrend_value": round(supertrend_value, 2) if supertrend_value else None,
        "supertrend_flip_days_ago": supertrend_flip_days_ago,
        "supertrend_fresh_flip": bool(flip_bonus),
        "resistance": round(resistance, 2) if resistance else None,
        "fibonacci": fibonacci,
        "fib_support": fibonacci.get("support") if fibonacci else None,
        "fib_resistance": fibonacci.get("resistance") if fibonacci else None,
        "fib_next_target": fibonacci.get("next_target") if fibonacci else None,
        "fib_zone": fibonacci.get("zone") if fibonacci else None,
        "volume_ratio": round(volume_ratio, 2) if volume_ratio else None,
        "entry": entry, "entry_zone": entry_zone, "stop": stop, "target": target,
        "coverage_pct": round(coverage_pct, 2) if coverage_pct is not None else None,
        "candle_low": candle["low"] if candle else None,
        "candle_high": candle["high"] if candle else None,
    }


def latest_contract_date():
    return FloorsheetContract.objects.aggregate(d=Max("date"))["d"]


def contract_dates(limit=None):
    dates = list(
        FloorsheetContract.objects.order_by("-date")
        .values_list("date", flat=True).distinct()
    )
    return dates[:limit] if limit else dates


def _ordinary_companies():
    """Ordinary shares only: no mutual funds, debentures, promoter
    shares or bonds (same exclusion as scanner/near pages)."""
    return {
        c.id: c for c in Company.objects.all()
        if is_ordinary_share(c) and "mutual" not in (c.sector or "").lower()
    }


def analyze_day(day):
    """Decision rows for every ordinary stock with contract data on `day`."""
    companies = _ordinary_companies()
    trades_by_company = {}
    rows = (
        FloorsheetContract.objects.filter(
            date=day, rate__isnull=False, company_id__in=companies)
        .values_list("company_id", "rate", "quantity", "contract_id", "id",
                     "buyer_broker_id", "seller_broker_id")
    )
    raw = {}
    for company_id, rate, quantity, contract_id, row_id, bb, sb in rows.iterator(chunk_size=5000):
        raw.setdefault(company_id, []).append(
            (contract_id, row_id, rate, quantity, bb, sb))
    for company_id, items in raw.items():
        # Floorsheet API returns contractId DESC, so DB id order is
        # reverse-chronological. Tick rule MUST run oldest-first:
        # sort by numeric contract_id ascending when available.
        def _key(item):
            # Real floorsheet contractId is numeric and ascending =
            # chronological. Extract the numeric part so prefixed ids
            # (e.g. synthetic "C12") also order chronologically instead
            # of falling into the reverse-id branch, which inverted
            # tick-rule delta on rising-price test data (-95% selling
            # on genuine buying). Blank ids keep reverse-id: API
            # import stores newest first.
            cid = str(item[0] or "").strip()
            digits = "".join(ch for ch in cid if ch.isdigit())
            return (0, int(digits), item[1]) if digits else (1, 0, -item[1])
        items.sort(key=_key)
        trades_by_company[company_id] = [(r, q) for _, _, r, q, _, _ in items]
        raw[company_id] = items
    if not trades_by_company:
        return []

    prices = {
        p.company_id: p
        for p in DailyPrice.objects.filter(date=day, company_id__in=trades_by_company)
    }
    # Fallback: some symbols traded (contracts exist) but have no candle
    # stored exactly on the contract day (import gap / new listing).
    # Use their latest candle on/before that day so Close, Close vs POC,
    # Volume vs Avg and Entry/Stop/Target are not blank dashes. The
    # candle date is reported in the row/reasons, never hidden.
    missing_ids = [cid for cid in trades_by_company if cid not in prices]
    if missing_ids:
        fallback_rows = (
            DailyPrice.objects.filter(
                company_id__in=missing_ids,
                date__lte=day, date__gte=day - timedelta(days=60))
            .order_by("company_id", "-date")
        )
        for p in fallback_rows.iterator(chunk_size=5000):
            prices.setdefault(p.company_id, p)
    # Recent volume average: one batched query, last 20 sessions before day.
    recent_volumes = {}
    vol_rows = (
        DailyPrice.objects.filter(
            company_id__in=trades_by_company,
            date__lt=day, date__gte=day - timedelta(days=45))
        .order_by("company_id", "date")
        .values_list("company_id", "volume", "high")
    )
    recent_highs = {}
    for company_id, volume, high in vol_rows.iterator(chunk_size=5000):
        recent_volumes.setdefault(company_id, []).append(volume or 0)
        if high:
            recent_highs.setdefault(company_id, []).append(float(high))

    # SuperTrend 10:2 per company as of `day`: one batched candle
    # query (~1 year for ATR warm-up), same indicator as the chart.
    st_by_company = {}
    hist = {}
    hist_rows = (
        DailyPrice.objects.filter(
            company_id__in=trades_by_company,
            date__lte=day, date__gte=day - timedelta(days=365))
        .order_by("company_id", "date")
        .values_list("company_id", "high", "low", "close")
    )
    for company_id, high, low, close in hist_rows.iterator(chunk_size=5000):
        hist.setdefault(company_id, []).append(
            {"high": float(high), "low": float(low), "close": float(close)})
    for company_id, candles in hist.items():
        values = supertrend(candles, period=10, factor=2.0)
        last = values[-1] if values else None
        if last:
            flip_days_ago = None
            if last["trend"] == 1:
                for idx in range(len(values) - 1, 0, -1):
                    cur, prev = values[idx], values[idx - 1]
                    if cur and prev and cur["trend"] == 1 and prev["trend"] == -1:
                        flip_days_ago = len(values) - 1 - idx
                        break
            st_by_company[company_id] = (last["trend"], last["value"],
                                         flip_days_ago)

    fib_by_company = {
        cid: fibonacci_retracement(candles)
        for cid, candles in hist.items()
    }

    results = []
    for company_id, trades in trades_by_company.items():
        company = companies.get(company_id)
        if not company:
            continue
        price = prices.get(company_id)
        candle = None
        if price:
            candle = {"open": float(price.open), "high": float(price.high),
                      "low": float(price.low), "close": float(price.close),
                      "volume": int(price.volume or 0)}
        levels = aggregate_footprint(
            trades, day_open=price.open if price else None)
        volume_ratio = None
        past = recent_volumes.get(company_id, [])[-20:]
        if past and sum(past) > 0:
            # Exact-day candle volume when stored; otherwise today's
            # contract quantity (real traded qty) vs the average.
            today_volume = candle["volume"] if price and price.date == day \
                else sum(qty for _, qty in trades)
            if today_volume:
                volume_ratio = today_volume / (sum(past) / len(past))
        coverage = None
        if price and price.date == day and candle and candle["volume"]:
            coverage = sum(q for _, q in trades) / candle["volume"] * 100
        resistance = max(recent_highs.get(company_id, [])[-60:]) if recent_highs.get(company_id) else None
        st_trend, st_value, st_flip = st_by_company.get(company_id, (None, None, None))
        _classified = classify_trades(
            trades, day_open=price.open if price else None)
        _contracts = [
            {"rate": float(rate), "qty": int(qty), "buyer": bb,
             "seller": sb, "side": side}
            for (_, _, rate, qty, bb, sb), (_, _, side)
            in zip(raw[company_id], _classified)]
        row = analyze_stock(levels, candle, volume_ratio, coverage_pct=coverage,
                            block=detect_block(_contracts),
                            resistance=resistance,
                            supertrend_trend=st_trend,
                            supertrend_value=st_value,
                            supertrend_flip_days_ago=st_flip,
                            fibonacci=fib_by_company.get(company_id),
                            candle_exact=bool(price and price.date == day))
        if price and price.date != day:
            row["reasons"].append(
                f"No candle stored on {day.isoformat()} — stale candle "
                f"{price.date.isoformat()} shown for reference only, "
                "capped at Watch, no entry/stop/target")
        elif not price:
            row["reasons"].append(
                "No stored candle price on or before the contract day — "
                "close/entry unavailable")
        row.update({"symbol": company.symbol, "name": company.name,
                    "sector": company.sector,
                    "price_date": price.date.isoformat() if price else None})
        results.append(row)
    results.sort(key=lambda r: -r["score"])
    return results


TRADE_COST_PCT = 0.6  # approx round-trip broker/DP/SEBON charges
DEMAT_SESSIONS = 3    # bought shares reach demat after ~3 sessions


def simulate_trade(entry, stop, target, future_ohlc, max_sessions=10):
    """Simulate one signal trade on future OHLC [(date,o,h,l,c),...].

    Entry fills at next session open. Stop/target checked per session;
    if both hit same session, stop is assumed first (conservative).
    Exits before demat settlement (first DEMAT_SESSIONS sessions) are
    NOT realizable, so stop/target only count from session
    DEMAT_SESSIONS+1 onward; earlier target touches are reported.
    Returns dict or None when entry cannot fill (open beyond target).
    """
    if not future_ohlc or not entry or not stop or not target:
        return None
    fill = future_ohlc[0][1]  # next session open
    if fill >= target or fill <= stop:
        return None
    early_target = False
    for i, (d, o, h, l, c) in enumerate(future_ohlc[:max_sessions]):
        if i < DEMAT_SESSIONS:
            if h >= target:
                early_target = True
            continue
        if l <= stop:
            return {"exit": stop, "outcome": "stop", "sessions": i + 1,
                    "return_pct": (stop - fill) / fill * 100 - TRADE_COST_PCT,
                    "early_target_touch": early_target}
        if h >= target:
            return {"exit": target, "outcome": "target", "sessions": i + 1,
                    "return_pct": (target - fill) / fill * 100 - TRADE_COST_PCT,
                    "early_target_touch": early_target}
    last = future_ohlc[min(max_sessions, len(future_ohlc)) - 1][4]
    return {"exit": last, "outcome": "timeout",
            "sessions": min(max_sessions, len(future_ohlc)),
            "return_pct": (last - fill) / fill * 100 - TRADE_COST_PCT,
            "early_target_touch": early_target}


def backtest_footprint(max_days=30):
    """Exact-rule backtest with trade simulation (audit fix).

    Signals use the live combined 15-day rule. Each Buy signal is
    simulated: entry next session open, stop/target from the signal,
    costs deducted, demat delay honoured. Next-day/5-day close
    returns kept for reference. Sample counts are reported for every
    statistic; callers must gate on usable samples, not signals.
    """
    dates = contract_dates(limit=max_days + 1)
    signal_days = dates[1:]
    signals, reversal_signals = [], []
    cache = {day: analyze_day(day) for day in dates}
    for day in signal_days:
        hist_days = sorted(d for d in dates if d <= day)[-15:]
        per_symbol = {}
        for d in hist_days:
            for row in cache[d]:
                per_symbol.setdefault(row["symbol"], []).append(row)
        latest_symbols = {r["symbol"] for r in cache[day]}
        for symbol, rows_hist in per_symbol.items():
            if symbol not in latest_symbols or len(rows_hist) < 3:
                continue
            combined = combine_multi_day(rows_hist)
            if combined["decision"] in ("Buy Setup", "Strong Buy Setup") and combined.get("close"):
                signals.append((day, combined))
            if combined.get("reversal_candidate") and combined.get("close"):
                reversal_signals.append((day, combined))
    empty = {"contract_days": len(dates), "signals": len(signals),
             "next_day_samples": 0, "five_day_samples": 0,
             "next_day_win_rate": None, "five_day_win_rate": None,
             "avg_next_day_pct": None, "avg_five_day_pct": None,
             "trade_samples": 0, "trade_win_rate": None,
             "avg_trade_pct": None, "target_hits": 0, "stop_hits": 0,
             "timeouts": 0, "no_fill": 0,
             "reversal_signals": len(reversal_signals),
             "reversal_next_day_samples": 0,
             "reversal_next_day_win_rate": None,
             "reversal_avg_next_day_pct": None}
    if not signals and not reversal_signals:
        return empty
    symbols = {row["symbol"] for _, row in signals + reversal_signals}
    future = {}
    price_rows = (
        DailyPrice.objects.filter(company__symbol__in=symbols,
                                  date__gt=min(d for d, _ in signals + reversal_signals))
        .order_by("company__symbol", "date")
        .values_list("company__symbol", "date", "open", "high", "low", "close")
    )
    for symbol, date, o, h, l, c in price_rows.iterator(chunk_size=5000):
        future.setdefault(symbol, []).append(
            (date, float(o), float(h), float(l), float(c)))

    def stats(returns):
        if not returns:
            return None, None
        wins = sum(1 for r in returns if r > 0)
        return round(wins / len(returns) * 100, 1), round(
            sum(returns) / len(returns), 2)

    next_returns, five_returns, trades, no_fill = [], [], [], 0
    for day, row in signals:
        ahead = [x for x in future.get(row["symbol"], []) if x[0] > day]
        if ahead:
            next_returns.append((ahead[0][4] - row["close"]) / row["close"] * 100)
        if len(ahead) >= 5:
            five_returns.append((ahead[4][4] - row["close"]) / row["close"] * 100)
        sim = simulate_trade(row.get("entry"), row.get("stop"),
                             row.get("target"), ahead)
        if sim:
            trades.append(sim)
        elif ahead:
            no_fill += 1
    rev_returns = []
    for day, row in reversal_signals:
        ahead = [x for x in future.get(row["symbol"], []) if x[0] > day]
        if ahead:
            rev_returns.append((ahead[0][4] - row["close"]) / row["close"] * 100)
    next_win, next_avg = stats(next_returns)
    five_win, five_avg = stats(five_returns)
    trade_win, trade_avg = stats([t["return_pct"] for t in trades])
    rev_win, rev_avg = stats(rev_returns)
    return {
        "contract_days": len(dates), "signals": len(signals),
        "next_day_samples": len(next_returns),
        "five_day_samples": len(five_returns),
        "next_day_win_rate": next_win, "five_day_win_rate": five_win,
        "avg_next_day_pct": next_avg, "avg_five_day_pct": five_avg,
        "trade_samples": len(trades), "trade_win_rate": trade_win,
        "avg_trade_pct": trade_avg,
        "target_hits": sum(1 for t in trades if t["outcome"] == "target"),
        "stop_hits": sum(1 for t in trades if t["outcome"] == "stop"),
        "timeouts": sum(1 for t in trades if t["outcome"] == "timeout"),
        "no_fill": no_fill,
        "reversal_signals": len(reversal_signals),
        "reversal_next_day_samples": len(rev_returns),
        "reversal_next_day_win_rate": rev_win,
        "reversal_avg_next_day_pct": rev_avg,
    }


def accuracy_summary():
    """Honest accuracy text; gates on usable samples, never None%."""
    days = FloorsheetContract.objects.values("date").distinct().count()
    if days < BACKTEST_MIN_DAYS:
        return {"contract_days": days, "note": ACCURACY_NOTE, "backtest": None}
    result = backtest_footprint()
    usable = min(result.get("next_day_samples", 0),
                 result.get("trade_samples", 0))
    if usable < BACKTEST_MIN_SIGNALS:
        return {"contract_days": days, "note": ACCURACY_NOTE, "backtest": result}
    note = (
        f"Backtest on {result['trade_samples']} simulated Buy trades "
        f"(entry next open, stop/target, ~{TRADE_COST_PCT}% costs, "
        f"{DEMAT_SESSIONS}-session demat delay): win rate "
        f"{result['trade_win_rate']}% (avg {result['avg_trade_pct']}%), "
        f"target hits {result['target_hits']}, stop hits "
        f"{result['stop_hits']}. Next-day close win rate "
        f"{result['next_day_win_rate']}% on "
        f"{result['next_day_samples']} samples. Past results do not "
        "guarantee future returns."
    )
    if result.get("reversal_next_day_samples", 0) >= 10:
        note += (f" Reversal Watch: {result['reversal_signals']} signals, "
                 f"next-day win rate {result['reversal_next_day_win_rate']}% "
                 f"(avg {result['reversal_avg_next_day_pct']}%).")
    else:
        note += " Reversal Watch backtest pending (too few samples)."
    return {"contract_days": days, "note": note, "backtest": result}


def detect_selling_exhaustion(day_rows, cum_delta_pct, delta_trend,
                              poc_migration_pct, buy_abs_days):
    """Selling-exhaustion reversal candidate (lesson 2026-12-29:
    GHL/JFL Strong Avoid, next day +5.52%/+4.67% top gainers).

    Oversold + volume climax + absorption at lows / delta divergence
    can mean sellers are exhausted. This NEVER creates a Buy: it only
    lifts Avoid/Strong Avoid to Watch ("Reversal Watch") until price
    confirms (close above trigger). Unbacktested until enough samples.
    Returns (score 0-100, reasons list).
    """
    if len(day_rows) < 3:
        return 0, []
    latest = day_rows[-1]
    closes = [r["close"] for r in day_rows if r.get("close")]
    run_down = ((closes[-1] - closes[0]) / closes[0] * 100
                if len(closes) >= 2 and closes[0] else 0.0)
    vol = latest.get("volume_ratio") or 0
    oversold = cum_delta_pct <= -15 or run_down <= -6
    climax = vol >= 1.5
    if not (oversold and climax):
        return 0, []
    score, reasons = 0, []
    if cum_delta_pct <= -25:
        score += 25; reasons.append(f"Oversold: {len(day_rows)}-day cumulative delta {cum_delta_pct:.1f}%")
    elif cum_delta_pct <= -15:
        score += 18; reasons.append(f"Oversold: {len(day_rows)}-day cumulative delta {cum_delta_pct:.1f}%")
    elif cum_delta_pct <= -8:
        score += 10
    if run_down <= -10:
        score += 15; reasons.append(f"Price already down {abs(run_down):.1f}% in window")
    elif run_down <= -6:
        score += 10; reasons.append(f"Price already down {abs(run_down):.1f}% in window")
    if poc_migration_pct is not None and poc_migration_pct <= -3:
        score += 10; reasons.append(f"POC down {abs(poc_migration_pct):.1f}% — value washed out")
    if vol >= 3:
        score += 20; reasons.append(f"Volume climax {vol:.1f}x average — possible selling exhaustion")
    elif vol >= 2:
        score += 15; reasons.append(f"Volume climax {vol:.1f}x average — possible selling exhaustion")
    elif vol >= 1.5:
        score += 8; reasons.append(f"Volume {vol:.1f}x average on oversold stock")
    if latest.get("absorption") == "Buying absorption at lows":
        score += 15; reasons.append("Buying absorption at lows on climax day")
    elif buy_abs_days >= 1:
        score += 8; reasons.append(f"Buying absorption seen on {buy_abs_days} day(s)")
    # Delta divergence: latest selling much weaker than older days,
    # or close recovered off the low despite negative delta.
    if delta_trend >= 15:
        score += 15; reasons.append(f"Delta divergence: selling pressure easing ({delta_trend:+.1f} pts vs older days)")
    elif delta_trend >= 8:
        score += 8; reasons.append(f"Delta divergence: selling pressure easing ({delta_trend:+.1f} pts)")
    low, high, close = latest.get("candle_low"), latest.get("candle_high"), latest.get("close")
    if low and high and close and high > low and (close - low) / (high - low) >= 0.55:
        score += 10; reasons.append("Close recovered to upper half of range despite selling")
    return min(100, score), reasons


MULTI_DAY_WINDOW = 15
MAIN_DAYS = 10
MAIN_WEIGHT = 0.95
PRIOR_WEIGHT = 0.05


def _decision_for(score, liquid=True):
    if score >= 75:
        decision = "Strong Buy Setup"
    elif score >= 62:
        decision = "Buy Setup"
    elif score >= 45:
        decision = "Watch"
    elif score >= 32:
        decision = "Avoid"
    else:
        decision = "Strong Avoid"
    if not liquid and decision in ("Strong Buy Setup", "Buy Setup"):
        decision = "Watch"
    return decision


def _window_stats(rows):
    """Multi-day footprint stats for a slice of per-day rows."""
    total_buying = sum(r.get("adj_total_buying", r["total_buying"]) for r in rows)
    total_selling = sum(r.get("adj_total_selling", r["total_selling"]) for r in rows)
    total_qty = total_buying + total_selling
    cum_delta = total_buying - total_selling
    cum_pct = round(cum_delta / total_qty * 100, 2) if total_qty else 0.0
    positive = sum(1 for r in rows if r.get("adj_delta", r["delta"]) > 0)
    buy_abs = sum(1 for r in rows if r.get("absorption") == "Buying absorption at lows")
    sell_abs = sum(1 for r in rows if r.get("absorption") == "Selling absorption at highs")
    pocs = [r["poc"] for r in rows if r.get("poc")]
    poc_mig = (round((pocs[-1] - pocs[0]) / pocs[0] * 100, 2)
               if len(pocs) >= 2 and pocs[0] else None)
    half = max(1, len(rows) // 2)
    older, recent = rows[:-half], rows[-half:]
    def _avg(rs):
        qty = sum(r.get("adj_total_qty", r["total_qty"]) for r in rs)
        return (sum(r.get("adj_delta", r["delta"]) for r in rs) / qty * 100) if qty else 0.0
    delta_trend = round(_avg(recent) - _avg(older), 1) if older else 0.0
    # Trend score: cumulative delta is the main multi-day signal.
    trend = 50.0
    trend += max(-25, min(25, cum_pct * 0.8))
    trend += max(-10, min(10, delta_trend * 0.5))
    if poc_mig is not None:
        # Bounded: POC falling penalty capped at -4 (ULBSL lesson
        # 2026-12-30: cumulative +62.4% and prior +74% must not rank
        # below a contradicting stock only for POC -12%). Rising
        # POC still helps up to +8.
        trend += max(-4, min(8, poc_mig * 2))
    trend += min(4, buy_abs * 2) - min(4, sell_abs * 2)  # reduced weight
    if len(rows) >= 3:
        trend += (positive / len(rows) - 0.5) * 16
    trend = max(0, min(100, trend))
    # Recency-weighted average of per-day scores, latest day capped:
    # weights grow 12%/day, so in a 10-day window the latest day is
    # ~15% of this component (~6% of total score), never dominant.
    weights = [1.12 ** i for i in range(len(rows))]
    day_avg = (sum(r["score"] * w for r, w in zip(rows, weights))
               / sum(weights)) if rows else 50.0
    latest_weight_pct = round(weights[-1] / sum(weights) * 100, 1) if weights else 0
    score = 0.60 * trend + 0.40 * day_avg
    return {"cum_delta": cum_delta, "cum_delta_pct": cum_pct,
            "positive_days": positive, "buy_abs": buy_abs,
            "sell_abs": sell_abs, "poc_migration_pct": poc_mig,
            "delta_trend": delta_trend, "trend_score": trend,
            "day_avg_score": day_avg, "score": score,
            "latest_weight_pct": latest_weight_pct,
            "total_qty": total_qty}


def combine_multi_day(day_rows):
    """Combine up to 15 per-day rows (oldest first) into one decision.

    Alex 2026-12-30: NOT one-day analysis. Latest 10 days = 95%
    (main analysis), prior 5 days = 5% confirmation only. With only
    13 days stored, 10 main + 3 prior are used and labelled 13/15 —
    never pretend 15. Latest single day is capped (~6% of score).
    """
    day_rows = day_rows[-MULTI_DAY_WINDOW:]
    latest = dict(day_rows[-1])
    days_used = len(day_rows)
    main_rows = day_rows[-MAIN_DAYS:]
    prior_rows = day_rows[:-MAIN_DAYS] if days_used > MAIN_DAYS else []
    main = _window_stats(main_rows)
    prior = _window_stats(prior_rows) if prior_rows else None
    if prior:
        combined = round(MAIN_WEIGHT * main["score"]
                         + PRIOR_WEIGHT * prior["score"])
    else:
        combined = round(main["score"])
    cum_delta_pct = main["cum_delta_pct"]
    positive_days = main["positive_days"]
    delta_trend = main["delta_trend"]
    poc_migration_pct = main["poc_migration_pct"]
    buy_abs_days, sell_abs_days = main["buy_abs"], main["sell_abs"]

    # Multi-day POC: exact max-volume price level aggregated over all
    # days used (from per-day level quantities); fallback to daily
    # POC quantities for synthetic/legacy rows.
    agg_levels = {}
    for r in day_rows:
        if r.get("_level_qty"):
            for rate, qty in r["_level_qty"].items():
                agg_levels[float(rate)] = agg_levels.get(float(rate), 0) + qty
        elif r.get("poc"):
            agg_levels[r["poc"]] = agg_levels.get(r["poc"], 0) + (r.get("poc_qty") or r["total_qty"])
    multi_poc = max(agg_levels, key=agg_levels.get) if agg_levels else None
    latest_poc = day_rows[-1].get("poc")

    reasons = list(latest["reasons"])
    if days_used == 1:
        reasons.append("Only 1/15 footprint days available — "
                       "multi-day trend not active yet")
    else:
        reasons.append(
            f"Main {len(main_rows)}-day cumulative delta "
            f"(volume-weighted) {cum_delta_pct:+.1f}% "
            f"({positive_days}/{len(main_rows)} "
            f"days buying-dominant); latest day capped at "
            f"~{round(main['latest_weight_pct'] * 0.4 * (MAIN_WEIGHT if prior else 1), 1)}% "
            "of score — not one-day analysis")
        if delta_trend >= 5:
            reasons.append("Buying pressure increasing over recent days")
        elif delta_trend <= -5:
            reasons.append("Buying pressure decreasing / selling increasing")
        if poc_migration_pct is not None and abs(poc_migration_pct) >= 1:
            direction = "rising" if poc_migration_pct > 0 else "falling"
            reasons.append(
                f"POC {direction} {abs(poc_migration_pct):.1f}% over "
                f"main {len(main_rows)} days (value migrating {direction})"
                + (" — penalty bounded, cumulative delta dominates"
                   if direction == "falling" else ""))
        if buy_abs_days >= 2:
            reasons.append(f"Repeated buying absorption on {buy_abs_days} days")
        if sell_abs_days >= 2:
            reasons.append(f"Repeated selling absorption on {sell_abs_days} days")
        if prior:
            agree = (prior["cum_delta_pct"] > 0) == (cum_delta_pct > 0) \
                and prior["cum_delta_pct"] != 0
            reasons.append(
                f"Prior {len(prior_rows)}-day cumulative delta "
                f"{prior['cum_delta_pct']:+.1f}% (5% confirmation "
                f"weight) — "
                + ("agrees with main 10 days, small bonus"
                   if agree else
                   "disagrees with main 10 days, small penalty"))
        elif days_used > 1:
            reasons.append(
                f"{days_used}/15 footprint days available — prior-day "
                "confirmation not active yet")
    if multi_poc and latest_poc:
        reasons.append(
            f"Latest-day POC {latest_poc:,.1f}; {days_used}-day POC "
            f"{multi_poc:,.1f} (max-volume price level)")

    liquid = not any("Low liquidity" in r for r in latest["reasons"])
    decision = _decision_for(combined, liquid)
    latest.pop("_level_qty", None); latest.pop("_level_qty_raw", None)
    latest.update({
        "score": combined, "decision": decision, "reasons": reasons,
        "latest_day_score": day_rows[-1]["score"],
        "trend_score": round(main["trend_score"]),
        "days_used": days_used, "window": MULTI_DAY_WINDOW,
        "main_days": len(main_rows), "prior_days": len(prior_rows),
        "cum_delta": main["cum_delta"], "cum_delta_pct": cum_delta_pct,
        "prior_cum_delta_pct": prior["cum_delta_pct"] if prior else None,
        "positive_days": positive_days,
        "delta_trend": delta_trend,
        "poc_migration_pct": poc_migration_pct,
        "buy_absorption_days": buy_abs_days,
        "sell_absorption_days": sell_abs_days,
        "latest_poc": latest_poc, "multi_poc": multi_poc,
        "poc_15d": multi_poc,
        "close_vs_multi_poc_pct": round(
            (latest["close"] - multi_poc) / multi_poc * 100, 2)
        if multi_poc and latest.get("close") else None,
    })
    if decision not in ("Strong Buy Setup", "Buy Setup"):
        latest["entry"] = latest["stop"] = latest["target"] = None
        latest["entry_zone"] = None
    elif latest.get("entry") is None and latest.get("close"):
        close = latest["close"]
        poc_ref = multi_poc or latest.get("poc")
        entry = round(min(close, poc_ref), 2) if poc_ref else round(close, 2)
        latest["entry"] = entry
        latest["entry_zone"] = [entry, round(close, 2)]
        anchor = min(poc_ref, latest["candle_low"]) if poc_ref and latest.get("candle_low") else (poc_ref or close)
        latest["stop"] = round(min(anchor, entry) * 0.98, 2)
        latest["target"] = round(max((latest.get("candle_high") or close) * 1.05, entry * 1.08), 2)
    # Gates that must survive combination.
    closes = [r["close"] for r in main_rows if r.get("close")]
    run_up = (closes[-1] - closes[0]) / closes[0] * 100 if len(closes) >= 2 and closes[0] else 0.0
    latest_vol = day_rows[-1].get("volume_ratio") or 0
    def _cap_watch():
        latest["decision"] = "Watch"
        latest["entry"] = latest["stop"] = latest["target"] = None
        latest["entry_zone"] = None
    if run_up >= 8 and latest_vol >= 2.5 and latest["decision"] in ("Strong Buy Setup", "Buy Setup"):
        _cap_watch(); latest["distribution_risk"] = True
        latest["reasons"].append(
            f"Distribution risk: price already up {run_up:.1f}% in main "
            f"{len(main_rows)} days with {latest_vol:.1f}x volume spike "
            "— extended, capped at Watch")
    if day_rows[-1].get("distribution_risk") and latest["decision"] in ("Strong Buy Setup", "Buy Setup"):
        _cap_watch()
    if day_rows[-1].get("operator_risk") and latest["decision"] in ("Strong Buy Setup", "Buy Setup"):
        _cap_watch()  # reason already in latest-day reasons
    if day_rows[-1].get("divergence") == "trapped_buyers" \
            and latest["decision"] in ("Strong Buy Setup", "Buy Setup"):
        _cap_watch()  # STC-type trapped buyers, reason in latest reasons
    if day_rows[-1].get("latest_contradiction") \
            and latest["decision"] == "Strong Buy Setup":
        latest["decision"] = "Buy Setup"  # SHINE-type, reason stated
    _block = day_rows[-1].get("block")
    if _block and _block.get("share_pct", 0) > 70 and _block.get("round_qty") \
            and latest["decision"] in ("Strong Buy Setup", "Buy Setup"):
        # UMHL-type block day: Watch, unless prior/main genuine
        # buying is strong (cum >=20%, >=6 buying days, prior agrees)
        # -- then at most Buy, never Strong Buy on the block day.
        _genuine = (cum_delta_pct >= 20 and positive_days >= 6
                    and (not prior or prior["cum_delta_pct"] > 0))
        if _genuine:
            latest["decision"] = "Buy Setup"
            latest["reasons"].append(
                "Block Transfer day, but main/prior genuine buying is "
                "strong — capped at Buy, not Strong Buy")
        else:
            _cap_watch()
    if any("incomplete data" in r or "Low liquidity" in r for r in latest["reasons"]) \
            and latest["decision"] in ("Strong Buy Setup", "Buy Setup"):
        _cap_watch()
    if day_rows[-1].get("stale_candle") \
            and latest["decision"] in ("Strong Buy Setup", "Buy Setup"):
        _cap_watch()  # stale price must never create a Buy plan
    if latest["decision"] == "Strong Buy Setup" \
            and latest.get("supertrend_trend") != 1:
        latest["decision"] = "Buy Setup"
        if not any("SuperTrend 10:2" in r for r in latest["reasons"]):
            latest["reasons"].append(
                "SuperTrend 10:2 not green — demoted from Strong Buy Setup")
    # Selling-exhaustion reversal on main window: Watch only, never Buy.
    rev_score, rev_reasons = detect_selling_exhaustion(
        main_rows, cum_delta_pct, delta_trend, poc_migration_pct, buy_abs_days)
    latest["reversal_score"] = rev_score
    latest["reversal_candidate"] = bool(
        rev_score >= 55 and latest["decision"] in ("Avoid", "Strong Avoid"))
    if latest["reversal_candidate"]:
        _cap_watch()
        trigger = latest.get("candle_high")
        invalid = latest.get("candle_low")
        latest["reversal_trigger"] = round(trigger, 2) if trigger else None
        latest["reversal_invalidation"] = round(invalid, 2) if invalid else None
        latest["reasons"].append(
            f"Reversal Watch (score {rev_score}): selling exhaustion "
            "candidate — NOT a buy yet. Confirm only if price closes "
            f"above trigger {trigger:,.2f}; invalid below {invalid:,.2f}. "
            "Paper-trade first, backtest pending."
            if trigger and invalid else
            f"Reversal Watch (score {rev_score}): selling exhaustion "
            "candidate — NOT a buy yet, wait for price confirmation.")
        latest["reasons"].extend(rev_reasons)
    return latest


def analyze_multi_day(window=MULTI_DAY_WINDOW):
    """Decision rows combining up to `window` latest contract days.

    Returns (rows, days_available, window). Stocks need data on the
    latest day; older days strengthen/weaken the decision.
    """
    dates = contract_dates(limit=window)  # newest first
    if not dates:
        return [], 0, window
    per_symbol = {}
    latest_day_symbols = set()
    for day in reversed(dates):  # oldest first
        for row in analyze_day(day):
            per_symbol.setdefault(row["symbol"], []).append(row)
            if day == dates[0]:
                latest_day_symbols.add(row["symbol"])
    rows = [combine_multi_day(day_rows)
            for symbol, day_rows in per_symbol.items()
            if symbol in latest_day_symbols]
    rows.sort(key=lambda r: -r["score"])
    return rows, len(dates), window


SNAPSHOT_KEY = "daily-footprint-v10"


def _snapshot_fingerprint():
    """Cheap staleness check: latest contract date + newest row id.

    One aggregate query over indexed columns. Any new contract import
    (daily_update or backfill, any day) changes max id, so the stored
    snapshot is refreshed exactly once after new data arrives.
    """
    agg = FloorsheetContract.objects.aggregate(d=Max("date"), i=Max("id"))
    return f"{agg['d']}:{agg['i']}"


def compute_snapshot_payload():
    """Heavy path: 15-day (10 main 95% + prior 5 confirmation 5%) analysis + accuracy backtest. Run once."""
    day = latest_contract_date()
    rows, days_available, window = analyze_multi_day() if day else ([], 0, MULTI_DAY_WINDOW)
    return {
        "day": day.isoformat() if day else None,
        "rows": rows,
        "days_available": days_available,
        "window": window,
        "accuracy": accuracy_summary(),
    }


def refresh_snapshot(progress=None):
    """Compute and store the Daily Footprint snapshot. Returns payload."""
    if progress:
        progress("Computing Daily Footprint snapshot...")
    payload = compute_snapshot_payload()
    if progress:
        progress(f"Computed {len(payload.get('rows', []))} stocks; saving snapshot...")
    PrecomputedSnapshot.objects.update_or_create(
        key=SNAPSHOT_KEY,
        defaults={"fingerprint": _snapshot_fingerprint(), "payload": payload},
    )
    return payload


def get_snapshot():
    """Fast path for the page: read the stored snapshot row only.

    The heavy analysis (scanning ~10 days of contracts plus the
    accuracy backtest) runs once after new contract data arrives --
    in daily_update / backfill_footprint / precompute_footprint, or
    on the first page load if no fresh snapshot exists yet. Normal
    page loads are a single indexed row read.
    """
    fingerprint = _snapshot_fingerprint()
    row = PrecomputedSnapshot.objects.filter(key=SNAPSHOT_KEY).first()
    if row and row.fingerprint == fingerprint:
        return row.payload
    return refresh_snapshot()
