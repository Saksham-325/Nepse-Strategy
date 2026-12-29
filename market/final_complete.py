"""NEPSE/sector charts, New Stocks and footprint sentiment context.

Index/sector candles are the OFFICIAL exchange index OHLC stored by
import_index_history (e.g. NEPSE 2,576.29), never a derived series.
The footprint is stock-chart style (SELLING | BUYING level rows,
POC): tick-rule buying/selling from constituent floorsheet
contracts, bucketed as estimated index levels inside the
official candle low-high.
"""
import json
from collections import defaultdict
from datetime import date, timedelta

from django.db.models import Count, Max, Min, Sum
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse

from .charts import (aggregate_footprint, big_candle_markers,
                     chronological_trades, support_resistance)
from .models import Company, DailyPrice, FloorsheetContract, IndexDailyPrice
from .scanner import is_ordinary_share

# NEPSE publishes 13 sector sub-indices beside the main NEPSE index.
SECTORS = [
    ("banking", "Banking", ("banking", "commercial bank")),
    ("development-bank", "Development Bank", ("development bank",)),
    ("finance", "Finance", ("finance",)),
    ("hotels-and-tourism", "Hotels and Tourism", ("hotel", "tourism")),
    ("hydropower", "Hydropower", ("hydro", "hydropower", "power")),
    ("investment", "Investment", ("investment",)),
    ("life-insurance", "Life Insurance", ("life insurance",)),
    ("manufacturing-and-processing", "Manufacturing and Processing",
     ("manufacturing", "processing")),
    ("microfinance", "Microfinance", ("microfinance", "laghubitta")),
    ("mutual-fund", "Mutual Fund", ("mutual",)),
    ("non-life-insurance", "Non-Life Insurance", ("non life", "non-life")),
    ("others", "Others", ("others", "other")),
    ("trading", "Trading", ("trading",)),
]
SECTOR_BY_SLUG = {slug: name for slug, name, _ in SECTORS}

# Search aliases so Charts search works like Chukul/NepseAlpha:
# "NEPSE" -> index chart, "Banking"/"Hydro" -> sector chart.
INDEX_SEARCH = [("nepse", "NEPSE Index",
                 ("nepse", "nepse index", "index"))]
for _slug, _name, _keys in SECTORS:
    INDEX_SEARCH.append((_slug, f"{_name} Sector",
                         (_slug.replace("-", " "), _name.lower()) + _keys))
_ALIASES = {"hydro": "hydropower", "bank": "banking",
            "banks": "banking", "insurance": "life-insurance",
            "hotel": "hotels-and-tourism", "tourism": "hotels-and-tourism",
            "micro": "microfinance", "laghubitta": "microfinance"}


def resolve_index_search(query):
    """Exact/alias match for NEPSE or a sector name, else None."""
    text = (query or "").strip().lower()
    if not text:
        return None
    if text in _ALIASES:
        return _ALIASES[text]
    for slug, _label, keys in INDEX_SEARCH:
        if text in keys:
            return slug
    return None


def index_search_entries(query):
    """Index/sector cards matching a Charts search query."""
    text = (query or "").strip().lower()
    if not text:
        return [(slug, label) for slug, label, _ in INDEX_SEARCH]
    return [(slug, label) for slug, label, keys in INDEX_SEARCH
            if text in label.lower()
            or any(text in key or key in text for key in keys)]


# Verified first-trade dates (checked by Alex on the real chart).
# First STORED candle alone is not listing proof: short-history old
# stocks (e.g. BNL, first stored candle 2026-12-18) must not appear
# as new. Unverified stocks whose stored history starts inside the
# last 30 days go to "pending verification", never the main list.
VERIFIED_FIRST_TRADE = {"BENH": date(2026, 10, 15)}
KNOWN_OLD_STOCKS = {"BNL"}  # old listing, only short stored history
PENDING_VERIFY_DAYS = 30

_SECTOR_NAME_KEYS = [
    ("non-life-insurance", ("non life", "non-life", "general insurance")),
    ("life-insurance", ("life insurance",)),
    ("hydropower", ("hydropower", "hydro", "power", "energy",
                    "jalvidhyut", "khola")),
    ("microfinance", ("laghubitta", "microfinance", "bittiya")),
    ("development-bank", ("development bank", "bikas bank")),
    ("banking", ("bank",)),
    ("finance", ("finance", "financial", "capital", "investment")),
    ("hotels-and-tourism", ("hotel", "tourism", "resort")),
    ("manufacturing-and-processing",
     ("cement", "distillery", "sugar", "pharma", "manufacturing",
      "industries", "oil", "foods")),
    ("trading", ("trading",)),
]


def sector_name_for(company):
    """Sector label always shown: stored sector, else name mapping."""
    slug = canonical_sector(company.sector)
    if slug and slug != "others":
        return SECTOR_BY_SLUG[slug]
    name = (company.name or "").lower()
    for slug, keys in _SECTOR_NAME_KEYS:
        if any(key in name for key in keys):
            return SECTOR_BY_SLUG[slug]
    if slug == "others":
        return "Others"
    return "Others"


def canonical_sector(raw):
    text = (raw or "").strip().lower()
    if not text:
        return None
    # Non-life must win over the generic life-insurance match.
    if "non" in text and "life" in text:
        return "non-life-insurance"
    for slug, _name, keys in SECTORS:
        if any(key in text for key in keys):
            return slug
    return "others"


def companies_for(slug):
    companies = list(Company.objects.filter(is_active=True))
    if slug == "nepse":
        return companies
    return [c for c in companies if canonical_sector(c.sector) == slug]


def official_index_candles(slug, days=500):
    """Official exchange index candles, oldest first.

    Empty when import_index_history has not run yet: the page then
    says so instead of showing a derived base-1000 series.
    """
    rows = list(IndexDailyPrice.objects.filter(slug=slug)
                .order_by("-date")[:days])[::-1]
    candles, prev_close = [], None
    for row in rows:
        change = (float(row.per_change) if row.per_change is not None
                  else round((float(row.close) / prev_close - 1) * 100, 2)
                  if prev_close else 0.0)
        candles.append({
            "date": row.date.isoformat(), "open": float(row.open),
            "high": float(row.high), "low": float(row.low),
            "close": float(row.close), "volume": int(row.volume or 0),
            "turnover": float(row.turnover or 0), "change_pct": change,
            "advances": 0, "declines": 0, "constituents": 0,
        })
        prev_close = float(row.close)
    return candles

def footprint_table(companies, days=10):
    """10-day Market Overview style table from constituent contracts."""
    ids = [c.id for c in companies]
    if not ids:
        return []
    dates = list(FloorsheetContract.objects.filter(company_id__in=ids)
                 .order_by("-date").values_list("date", flat=True)
                 .distinct()[:days])
    if not dates:
        return []
    grouped = defaultdict(list)
    rows = FloorsheetContract.objects.filter(
        company_id__in=ids, date__in=dates, rate__isnull=False
    ).values_list("date", "company_id", "contract_id", "id", "rate",
                  "quantity")
    for day, cid, contract_id, row_id, rate, qty in rows:
        grouped[(day, cid)].append((contract_id, row_id, rate, qty))
    opens = {(p.company_id, p.date): p.open for p in DailyPrice.objects.filter(
        company_id__in=ids, date__in=dates)}
    totals = {day: [0, 0] for day in dates}
    for (day, cid), trades in grouped.items():
        levels = aggregate_footprint(
            chronological_trades(trades), day_open=opens.get((cid, day)))
        totals[day][0] += sum(l["buying_qty"] for l in levels)
        totals[day][1] += sum(l["selling_qty"] for l in levels)
    # Cumulative delta (CVD), oldest -> newest over 10 days.
    cvd_by_day, running = {}, 0
    for day in sorted(dates):
        running += totals[day][0] - totals[day][1]
        cvd_by_day[day] = running
    table = []
    for day in dates:  # newest first, like the chart Market Overview
        buy, sell = totals[day]
        total = buy + sell
        table.append({
            "date": day.isoformat(), "buy_qty": buy, "sell_qty": sell,
            "total_qty": total,
            "buy_pct": round(buy / total * 100, 2) if total else 0,
            "sell_pct": round(sell / total * 100, 2) if total else 0,
            "delta": buy - sell,
            "delta_pct": round((buy - sell) / total * 100, 2) if total else 0,
            "cvd": cvd_by_day[day],
            "imbalance": round(buy / sell, 2) if sell else None,
        })
    return table


def sentiment_from_table(table):
    if not table:
        return {"label": "No Data", "score": 0, "cum_delta_pct": None,
                "positive_days": 0, "days": 0}
    total = sum(r["buy_qty"] + r["sell_qty"] for r in table)
    cum = (sum(r["delta"] for r in table) / total * 100) if total else 0
    positive = sum(1 for r in table if r["delta"] > 0)
    latest = table[0]["delta_pct"]
    score = max(-100, min(100, round(cum * 2 + latest + (positive / len(table) - 0.5) * 40)))
    label = "Bullish" if score >= 20 else "Bearish" if score <= -20 else "Neutral"
    return {"label": label, "score": score, "cum_delta_pct": round(cum, 2),
            "positive_days": positive, "days": len(table)}


def _weighted_sentiment(rows):
    total = sum(r.get("total_qty") or 0 for r in rows)
    if not rows or not total:
        return {"label": "No Data", "score": 0, "cum_delta_pct": None,
                "stocks": len(rows)}
    cum = sum((r.get("cum_delta_pct") or 0) * (r.get("total_qty") or 0)
              for r in rows) / total
    breadth = sum(1 for r in rows if (r.get("cum_delta_pct") or 0) > 0) / len(rows)
    score = max(-100, min(100, round(cum * 2 + (breadth - 0.5) * 40)))
    label = "Bullish" if score >= 20 else "Bearish" if score <= -20 else "Neutral"
    return {"label": label, "score": score, "cum_delta_pct": round(cum, 2),
            "breadth_pct": round(breadth * 100, 1), "stocks": len(rows)}


def enrich_footprint_rows(rows):
    """Market/sector sentiment first, then stock footprint context.

    Main weight stays on the 10-day footprint/Market Overview table.
    Fibonacci is only a light retracement-zone help. A stock already
    moved far from its base is not rejected by a fixed rule: it is
    gated only when extension combines with weak confirmation.
    Returns (rows, market_context) for the snapshot payload.
    """
    sector_by_symbol = {c.symbol: canonical_sector(c.sector)
                        for c in Company.objects.filter(is_active=True)}
    market = _weighted_sentiment(rows)
    by_sector = defaultdict(list)
    for row in rows:
        slug = sector_by_symbol.get(row["symbol"])
        row["sector_slug"] = slug
        row["sector"] = SECTOR_BY_SLUG.get(slug, "")
        if slug:
            by_sector[slug].append(row)
    sectors = {slug: _weighted_sentiment(group)
               for slug, group in by_sector.items()}

    # Batched recent candles for base-extension + Fibonacci swing.
    symbols = [r["symbol"] for r in rows]
    history = defaultdict(list)
    latest_day = DailyPrice.objects.aggregate(d=Max("date"))["d"]
    prices = (DailyPrice.objects.filter(
        company__symbol__in=symbols,
        date__gte=(latest_day - timedelta(days=220)) if latest_day else None)
              .order_by("company__symbol", "-date")
              .values_list("company__symbol", "date", "high", "low", "close"))
    for symbol, _day, high, low, close in prices:
        if len(history[symbol]) < 120:
            history[symbol].append((float(high), float(low), float(close)))

    for row in rows:
        sector_sent = sectors.get(row.get("sector_slug"),
                                  {"label": "No Data", "score": 0})
        row["market_sentiment"] = market["label"]
        row["sector_sentiment"] = sector_sent["label"]
        adjustment = 0
        if market["label"] == "Bullish":
            adjustment += 4
        elif market["label"] == "Bearish":
            adjustment -= 6
        if sector_sent["label"] == "Bullish":
            adjustment += 5
        elif sector_sent["label"] == "Bearish":
            adjustment -= 6
        if adjustment:
            row["score"] = max(0, min(100, (row.get("score") or 0) + adjustment))
            row["reasons"].append(
                f"Sentiment context: NEPSE {market['label']}, "
                f"{row['sector'] or 'sector'} {sector_sent['label']} "
                f"({adjustment:+d} score; footprint table stays main)")

        candles = history.get(row["symbol"]) or []  # newest first
        close = row.get("close")
        if candles and close:
            window = candles[:60]
            swing_high = max(c[0] for c in window)
            swing_low = min(c[1] for c in window)
            moved = (close - swing_low) / swing_low * 100 if swing_low else 0
            row["moved_from_base_pct"] = round(moved, 1)
            span = swing_high - swing_low
            if span > 0:
                row["fib_382"] = round(swing_high - span * 0.382, 2)
                row["fib_500"] = round(swing_high - span * 0.5, 2)
                row["fib_618"] = round(swing_high - span * 0.618, 2)
            near_high = swing_high and close >= swing_high * 0.97
            weak_confirm = ((row.get("volume_ratio") or 0) < 1.2
                            or (row.get("delta_pct") or 0) < 5)
            if moved >= 50 and near_high and weak_confirm:
                gate = (f"Already moved {moved:.0f}% from 60-day base and "
                        "near high without strong confirmation — "
                        "retracement risk, wait pullback/retest")
                row.setdefault("gates", []).append(gate)
                if row["decision"] in ("Paper Buy Candidate", "Buy Setup",
                                       "Strong Buy Setup"):
                    row["decision"] = "Watch"
                    row["near_candidate"] = True
                    row["entry"] = row["stop"] = row["target"] = None
                    row["entry_zone"] = None
                row["reasons"].append(f"Gate: {gate}")
            elif moved >= 35:
                row["reasons"].append(
                    f"Extended {moved:.0f}% from 60-day base — entry only "
                    "on pullback/retest, do not chase")
                if row.get("fib_382") and row.get("entry_zone"):
                    row["entry_zone"] = [row["fib_500"], row["fib_382"]]
                    row["reasons"].append(
                        "Fibonacci light help: retracement entry zone "
                        f"{row['fib_500']}–{row['fib_382']} if price pulls back")
        # Selection quality: 10-day footprint table is main, market/
        # sector context already applied above is small. Weak picks
        # are demoted and sink below stronger names in Top list.
        from .footprint_daily import quality_score, short_why
        row["quality_score"] = quality_score(row)
        row["score"] = max(0, min(100, round(
            (row.get("score") or 0) * 0.35 + row["quality_score"] * 0.65)))
        if row["quality_score"] < 55 and row["decision"] in (
                "Paper Buy Candidate", "Buy Setup", "Strong Buy Setup"):
            row["decision"] = "Watch"
            row["near_candidate"] = False
            row["entry"] = row["stop"] = row["target"] = None
            row["entry_zone"] = None
        # Accurate plan kept for quality candidates (structure/ATR/RR).
        plan = row.get("plan") or {}
        if (row["quality_score"] >= 60 and plan.get("rr", 0) >= 1.8
                and plan.get("risk_pct", 99) <= 6
                and row["decision"] in ("Paper Buy Candidate", "Buy Setup",
                                        "Strong Buy Setup", "Watch")):
            row["entry"], row["entry_zone"] = plan["entry"], plan["entry_zone"]
            row["stop"], row["target"] = plan["stop"], plan["target"]
        row["reasons"] = short_why(row)
        # Five clear sections for the page/filter.
        if row["decision"] == "Paper Buy Candidate":
            row["section"] = ("Strong Buy" if row.get("candidate_tier") == "Strong"
                              else "Buy")
        elif row["decision"] == "Strong Buy Setup":
            row["section"] = "Strong Buy"
        elif row["decision"] == "Buy Setup":
            row["section"] = "Buy"
        else:
            row["section"] = row["decision"]
    rows.sort(key=lambda r: -(r.get("score") or 0))
    context = {"nepse": market,
               "sectors": {SECTOR_BY_SLUG.get(k, k): v
                           for k, v in sectors.items()}}
    return rows, context


def _index_title(slug):
    return "NEPSE Index" if slug == "nepse" else f"{SECTOR_BY_SLUG[slug]} Sector"


def _check_slug(slug):
    if slug != "nepse" and slug not in SECTOR_BY_SLUG:
        raise Http404("Unknown index/sector")


def _resample_index(candles, timeframe):
    """Daily official candles -> weekly/monthly, same shape as stock API."""
    if timeframe == "daily":
        return candles
    grouped = {}
    for candle in candles:
        day = date.fromisoformat(candle["date"])
        key = (day.fromordinal(day.toordinal() - day.weekday())
               if timeframe == "weekly" else day.replace(day=1))
        group = grouped.get(key)
        if group is None:
            grouped[key] = {"date": key.isoformat(), "open": candle["open"],
                            "high": candle["high"], "low": candle["low"],
                            "close": candle["close"],
                            "volume": candle["volume"]}
        else:
            group["high"] = max(group["high"], candle["high"])
            group["low"] = min(group["low"], candle["low"])
            group["close"] = candle["close"]
            group["volume"] += candle["volume"]
    return [grouped[key] for key in sorted(grouped)]


def index_candles_api(request, slug):
    """Candles JSON for NEPSE/sector, same shape as the stock API."""
    _check_slug(slug)
    timeframe = request.GET.get("timeframe", "daily").lower()
    if timeframe not in ("daily", "weekly", "monthly"):
        timeframe = "daily"
    try:
        limit = int(request.GET.get("limit", 500))
    except ValueError:
        limit = 500
    limit = max(10, min(limit, 500))
    candles = _resample_index(
        official_index_candles(slug, days=500), timeframe)
    return JsonResponse({
        "symbol": _index_title(slug), "timeframe": timeframe,
        "candles": [{"time": c["date"], "open": c["open"], "high": c["high"],
                     "low": c["low"], "close": c["close"],
                     "volume": c["volume"]} for c in candles[-limit:]],
    })


# Constituent price-change buckets (extra context under the
# stock-style level table): constituent trades grouped by how
# each constituent stock itself closed that day.
PRICE_CHANGE_BUCKETS = [
    ("Down more than 5%", None, -5.0),
    ("Down 2% to 5%", -5.0, -2.0),
    ("Down 0% to 2%", -2.0, 0.0),
    ("Up 0% to 2%", 0.0, 2.0),
    ("Up 2% to 5%", 2.0, 5.0),
    ("Up more than 5%", 5.0, None),
]


def price_change_bucket(change_pct):
    """Bucket label for a constituent stock's close change %."""
    if change_pct is None:
        return "Change unknown"
    for label, low, high in PRICE_CHANGE_BUCKETS:
        if (low is None or change_pct >= low) and \
                (high is None or change_pct < high):
            return label
    return "Change unknown"


def sentiment_summary(total_buying, total_selling):
    """Buy/sell totals -> percentages, delta and dominant side."""
    total = total_buying + total_selling
    delta = total_buying - total_selling
    return {
        "total_buying": total_buying,
        "total_selling": total_selling,
        "total_qty": total,
        "buy_pct": round(total_buying / total * 100, 2) if total else 0,
        "sell_pct": round(total_selling / total * 100, 2) if total else 0,
        "delta": delta,
        "delta_pct": round(delta / total * 100, 2) if total else 0,
        "dominant": ("Buyers" if delta > 0 else
                     "Sellers" if delta < 0 else "Balanced"),
        # Imbalance ratio: >1 buyers aggressive.
        "imbalance": round(total_buying / total_selling, 2)
        if total_selling else None,
    }


def max_volume_zone(buckets):
    """Constituent price-change group carrying the most quantity."""
    if not buckets:
        return None
    top = max(buckets, key=lambda b: b["total_qty"])
    total = sum(b["total_qty"] for b in buckets)
    return {"label": top["label"], "total_qty": top["total_qty"],
            "share_pct": round(top["total_qty"] / total * 100, 2)
            if total else 0, "delta_pct": top["delta_pct"],
            "dominant": top["dominant"]}


def value_area_groups(buckets, pct=70):
    """Constituent groups covering pct% of quantity."""
    total = sum(b["total_qty"] for b in buckets)
    if not total:
        return []
    chosen, covered = [], 0
    for bucket in sorted(buckets, key=lambda b: -b["total_qty"]):
        chosen.append(bucket["label"])
        covered += bucket["total_qty"]
        if covered >= total * pct / 100:
            break
    return chosen


def delta_divergence(change_pct, delta_pct):
    """Price vs delta divergence, as in footprint delta-divergence."""
    if change_pct is None or not delta_pct:
        return ""
    if change_pct > 0 and delta_pct < 0:
        return "Bearish divergence: index up, delta negative"
    if change_pct < 0 and delta_pct > 0:
        return "Bullish divergence: index down, delta positive"
    return ""


INDEX_FOOTPRINT_BINS = 20


def index_level_for_trade(rate, stock_low, stock_high, candle,
                          bins=INDEX_FOOTPRINT_BINS):
    """Estimated index level for one constituent trade.

    Same presentation as a stock footprint (SELLING | BUYING rows
    by level), but an index itself does not trade, so the level
    is estimated: where the trade sat inside its own stock's day
    range (low=0, high=1) is placed at the same proportion of
    the official index candle range, in `bins` buckets. The
    returned bucket centre is always within [candle low, high]
    -- a stock moving +/-10% can never throw the level outside
    the candle (the old 2,294-2,909 bug).
    """
    low = float(candle["low"]); high = float(candle["high"])
    if high < low:
        low, high = high, low
    span = high - low
    if span <= 0:
        return round(low, 2)
    if not stock_low or not stock_high or float(stock_high) <= float(stock_low):
        position = 0.5
    else:
        position = (float(rate) - float(stock_low)) / (
            float(stock_high) - float(stock_low))
        position = min(1.0, max(0.0, position))
    bins = max(1, int(bins))
    bucket = min(bins - 1, int(position * bins))
    level = low + (bucket + 0.5) * (span / bins)
    return round(min(high, max(low, level)), 2)


def empty_index_levels(candle, bins=INDEX_FOOTPRINT_BINS):
    """All level rows for the candle, highest first (stock style).

    Every bucket row is present (zero rows blank in the panel)
    so the candle replica beside the rows spans the full
    high-to-low range exactly like a stock footprint.
    """
    if not candle:
        return []
    low = float(candle["low"]); high = float(candle["high"])
    if high < low:
        low, high = high, low
    span = high - low
    rows = []
    for bucket in range(bins - 1, -1, -1):
        rate = round(low + (bucket + 0.5) * (span / bins), 2) if span else round(low, 2)
        rows.append({"rate": rate, "selling_qty": 0, "buying_qty": 0,
                     "total_qty": 0, "trades": 0, "is_poc": False,
                     "selling_intensity": 0, "buying_intensity": 0})
    return rows


def finalize_index_levels(rows):
    """Totals, POC flag and cell intensities, like a stock footprint."""
    for row in rows:
        row["total_qty"] = row["selling_qty"] + row["buying_qty"]
    poc_qty = max((r["total_qty"] for r in rows), default=0)
    max_side = max((max(r["selling_qty"], r["buying_qty"]) for r in rows),
                   default=0) or 1
    for row in rows:
        row["is_poc"] = bool(poc_qty) and row["total_qty"] == poc_qty
        row["selling_intensity"] = round(row["selling_qty"] / max_side, 3)
        row["buying_intensity"] = round(row["buying_qty"] / max_side, 3)
    return rows



def index_footprint(companies, day, candle, label):
    """Index/sector footprint for one day, stock-chart style.

    Same shape as a stock footprint: candle replica, SELLING |
    BUYING rows by level and a POC (max-quantity row), plus
    totals/delta/breadth. An index itself does not trade, so
    levels are estimated index levels: each constituent trade
    is bucketed proportionally inside the official candle
    low-high (see index_level_for_trade) and labelled as such.
    Every stored contract is counted exactly once, so level
    totals reconcile with contract quantity. Applies to NEPSE
    and every sector (Banking included) via companies_for().
    """
    ids = [c.id for c in companies]
    candle_dict = None
    if candle:
        candle_dict = {
            "open": candle["open"], "high": candle["high"],
            "low": candle["low"], "close": candle["close"],
            "volume": candle.get("volume", 0),
            "change_pct": candle.get("change_pct"),
            "green": candle["close"] >= candle["open"],
        }
    base = {"kind": "index_footprint", "symbol": label,
            "estimated_levels": True,
            "date": day.isoformat(), "candle": candle_dict,
            "levels": empty_index_levels(candle), "buckets": [],
            "constituents_total": len(companies),
            "constituents_traded": 0, "advances": 0, "declines": 0,
            "unchanged": 0, "trades": 0, "contract_qty": 0}
    base.update(sentiment_summary(0, 0))
    # Each constituent's close change % that day (official
    # per_change when stored, else vs previous stored close).
    recent = {}
    for cid, d, close, per_change in DailyPrice.objects.filter(
            company_id__in=ids, date__lte=day,
            date__gte=day - timedelta(days=10)).order_by(
            "company_id", "-date").values_list(
            "company_id", "date", "close", "per_change"):
        recent.setdefault(cid, []).append((d, close, per_change))
    change_by_company, open_by_company = {}, {}
    low_by_company, high_by_company = {}, {}
    for cid, series in recent.items():
        if not series or series[0][0] != day:
            continue
        _d, close, per_change = series[0]
        if per_change is not None:
            change_by_company[cid] = float(per_change)
        elif len(series) > 1 and series[1][1]:
            change_by_company[cid] = round(
                (float(close) / float(series[1][1]) - 1) * 100, 2)
    for p in DailyPrice.objects.filter(company_id__in=ids, date=day):
        if p.open:
            open_by_company[p.company_id] = float(p.open)
        if p.low:
            low_by_company[p.company_id] = float(p.low)
        if p.high:
            high_by_company[p.company_id] = float(p.high)
    grouped = defaultdict(list)
    rows = FloorsheetContract.objects.filter(
        company_id__in=ids, date=day, rate__isnull=False
    ).values_list("company_id", "contract_id", "id", "rate", "quantity")
    for cid, contract_id, row_id, rate, qty in rows:
        grouped[cid].append((contract_id, row_id, rate, qty))
    if not grouped:
        base["message"] = ("No constituent floorsheet contract data "
                           "stored for this day yet.")
        return base
    bucket_rows = {}
    for label_b, _lo, _hi in PRICE_CHANGE_BUCKETS + \
            [("Change unknown", None, None)]:
        bucket_rows[label_b] = {"label": label_b, "stocks": 0,
                                "buying_qty": 0, "selling_qty": 0,
                                "trades": 0}
    total_buying = total_selling = trades = contract_qty = 0
    level_rows = empty_index_levels(candle)
    level_by_rate = {row["rate"]: row for row in level_rows}
    symbol_by_id = {c.id: c.symbol for c in companies}
    stock_rows = {}
    for cid, trade_rows in grouped.items():
        ordered = chronological_trades(trade_rows)
        change = change_by_company.get(cid)
        bucket = bucket_rows[price_change_bucket(change)]
        bucket["stocks"] += 1
        if change is None:
            pass
        elif change > 0:
            base["advances"] += 1
        elif change < 0:
            base["declines"] += 1
        else:
            base["unchanged"] += 1
        stock = stock_rows[cid] = {
            "symbol": symbol_by_id.get(cid, str(cid)),
            "change_pct": change, "buying_qty": 0,
            "selling_qty": 0, "trades": 0}
        stock_open = open_by_company.get(cid, float(ordered[0][0]))
        traded_rates = [float(r) for r, _q in ordered]
        stock_low = low_by_company.get(cid, min(traded_rates))
        stock_high = high_by_company.get(cid, max(traded_rates))
        prev_rate, side = None, "buying"
        for rate, qty in ordered:
            rate, qty = float(rate), int(qty)
            if prev_rate is None:
                side = "buying" if rate >= stock_open else "selling"
            elif rate > prev_rate:
                side = "buying"
            elif rate < prev_rate:
                side = "selling"
            prev_rate = rate
            if candle and level_rows:
                level_rate = index_level_for_trade(
                    rate, stock_low, stock_high, candle)
                level = level_by_rate.get(level_rate)
                if level is None:  # rounding edge: nearest row
                    level = min(level_rows,
                                key=lambda r: abs(r["rate"] - level_rate))
                level[side + "_qty"] += qty
                level["trades"] += 1
            bucket[side + "_qty"] += qty
            bucket["trades"] += 1
            stock[side + "_qty"] += qty
            stock["trades"] += 1
            trades += 1
            contract_qty += qty
            if side == "buying":
                total_buying += qty
            else:
                total_selling += qty
    buckets = []
    for bucket in bucket_rows.values():
        if not bucket["stocks"]:
            continue
        summary = sentiment_summary(bucket["buying_qty"],
                                    bucket["selling_qty"])
        buckets.append({**bucket, **summary})
    top_stocks = []
    for stock in stock_rows.values():
        summary = sentiment_summary(stock["buying_qty"],
                                    stock["selling_qty"])
        top_stocks.append({**stock, **summary})
    top_stocks.sort(key=lambda r: -r["total_qty"])
    base.update(sentiment_summary(total_buying, total_selling))
    finalize_index_levels(level_rows)
    poc = next((r for r in level_rows if r["is_poc"]), None)
    base.update({"levels": level_rows,
                 "poc_rate": poc["rate"] if poc else None,
                 "levels_qty": sum(r["total_qty"] for r in level_rows),
                 "buckets": buckets, "trades": trades,
                 "max_volume_zone": max_volume_zone(buckets),
                 "value_area_groups": value_area_groups(buckets),
                 "top_stocks": top_stocks[:10],
                 "divergence": delta_divergence(
                     candle.get("change_pct") if candle else None,
                     base["delta_pct"]),
                 "contract_qty": contract_qty,
                 "constituents_traded": len(grouped), "message": ""})
    return base


def index_footprint_api(request, slug):
    """GET /api/index-footprint/<slug>/?date=YYYY-MM-DD.

    Returns the stock-style footprint (SELLING | BUYING level
    rows + POC) with estimated index levels bucketed inside
    the official candle low-high, plus totals/delta/breadth.
    """
    _check_slug(slug)
    companies = companies_for(slug)
    ids = [c.id for c in companies]
    raw = request.GET.get("date", "").strip()
    if raw:
        try:
            day = date.fromisoformat(raw)
        except ValueError:
            return JsonResponse(
                {"kind": "index_footprint", "levels": empty_index_levels(candle), "buckets": [],
                 "message": "Invalid date. Use YYYY-MM-DD."},
                status=400)
    else:
        day = (FloorsheetContract.objects.filter(company_id__in=ids)
               .order_by("-date").values_list("date", flat=True).first())
        if not day:
            return JsonResponse({
                "kind": "index_footprint",
                "symbol": _index_title(slug), "date": "",
                "levels": empty_index_levels(candle), "buckets": [], "candle": None,
                "message": "No constituent floorsheet contract data "
                           "stored yet."})
    candle = None
    try:
        candle = {key: float(request.GET[key])
                  for key in ("open", "high", "low", "close")}
        candle["volume"] = int(float(request.GET.get("volume", 0)))
        if (min(candle["open"], candle["high"],
                candle["low"], candle["close"]) <= 0
                or candle["high"] < candle["low"]):
            candle = None
    except (KeyError, TypeError, ValueError):
        candle = None
    if candle is None:
        for item in official_index_candles(slug, days=500):
            if item["date"] == day.isoformat():
                candle = item
                break
    result = index_footprint(companies, day, candle, _index_title(slug))
    table = footprint_table(companies)
    result["cvd_10d"] = sum(r["delta"] for r in table
                            if r["date"] <= day.isoformat())
    result["cvd_days"] = sum(1 for r in table
                             if r["date"] <= day.isoformat())
    return JsonResponse(result)


def market_charts(request, slug="nepse"):
    """NEPSE/sector chart: EXACTLY the stock chart page.

    Renders market/chart_detail.html (same UI as a stock: timeframe
    buttons, volume bars, support/resistance lines with labels,
    big-candle B/S markers, full screen) fed with OFFICIAL index
    candles. Clicking a candle opens the same footprint panel as
    a stock (candle replica, SELLING | BUYING rows, POC) upper-
    right; levels are estimated index levels from constituent
    trades, bucketed inside the official candle low-high.
    """
    _check_slug(slug)
    companies = companies_for(slug)
    candles = official_index_candles(slug, days=500)
    table = footprint_table(companies)
    change_by_date = {c["date"]: c["change_pct"] for c in candles}
    for row in table:
        row["change_pct"] = change_by_date.get(row["date"])
        row["divergence"] = delta_divergence(
            row["change_pct"], row["delta_pct"])
    sentiment = sentiment_from_table(table)
    title = _index_title(slug)
    links = [("nepse", "NEPSE Index")] + [(s, n) for s, n, _ in SECTORS]
    # S/R + markers reuse the stock chart maths on official candles.
    dated = [dict(c, date=date.fromisoformat(c["date"])) for c in candles]
    supports, resistances = support_resistance(dated)
    latest = candles[-1] if candles else None
    if latest:
        # Breadth from constituents on the official candle's day.
        day = date.fromisoformat(latest["date"])
        ids = [c.id for c in companies]
        closes = {}
        for cid, d, close in DailyPrice.objects.filter(
                company_id__in=ids, date__lte=day,
                date__gte=day - timedelta(days=10)).order_by(
                "company_id", "-date").values_list(
                "company_id", "date", "close"):
            closes.setdefault(cid, []).append((d, float(close)))
        adv = dec = 0
        for series in closes.values():
            if len(series) > 1 and series[0][0] == day:
                if series[0][1] > series[1][1]:
                    adv += 1
                elif series[0][1] < series[1][1]:
                    dec += 1
        latest["advances"], latest["declines"] = adv, dec
    # Below-chart section: latest contract day footprint table,
    # same format as a stock chart (level rows, POC highlighted).
    footprint = None
    if table and latest:
        latest_fp_day = date.fromisoformat(table[0]["date"])
        candle = next((c for c in candles
                       if c["date"] == table[0]["date"]), latest)
        fp = index_footprint(companies, latest_fp_day, candle, title)
        if fp["total_qty"]:
            max_qty = max((l["total_qty"] for l in fp["levels"]),
                          default=0) or 1
            footprint = {"date": latest_fp_day, "sentiment": fp,
                         "levels": [
                             {**level, "quantity": level["total_qty"],
                              "width_pct": round(
                                  level["total_qty"] / max_qty * 100, 1)}
                             for level in fp["levels"]]}
    display_symbol = "NEPSE" if slug == "nepse" else SECTOR_BY_SLUG[slug]
    return render(request, "market/chart_detail.html", {
        "company": {"symbol": display_symbol,
                    "name": f"{title} · official index" if candles else
                    f"{title} · run import_index_history"},
        "is_index": True, "title": title, "slug": slug, "links": links,
        "constituents": len(companies), "sentiment": sentiment,
        "table": table,
        "candle_count": len(candles), "short_history": False,
        "latest": ({"close": latest["close"], "date": latest["date"],
                    "volume": latest["volume"],
                    "change_pct": latest["change_pct"],
                    "advances": latest["advances"],
                    "declines": latest["declines"]} if latest else None),
        "supports": supports, "resistances": resistances,
        "markers_json": json.dumps(big_candle_markers(dated)),
        "zones_json": json.dumps(
            [{"price": z["price"], "kind": "support"} for z in supports]
            + [{"price": z["price"], "kind": "resistance"}
               for z in resistances]),
        "footprint": footprint, "adjustments": [],
        "embedded_candles_json": json.dumps([
            {"time": c["date"], "open": c["open"], "high": c["high"],
             "low": c["low"], "close": c["close"], "volume": c["volume"]}
            for c in candles]),
        "footprint_url": reverse("index_footprint_api",
                                 kwargs={"slug": slug}),
    })



def new_stocks(request):
    """New Stocks: listed under 1.5 years, verified, click = chart.

    A stock is listed only when its first trade is verified or its
    stored history is complete enough to trust (first candle older
    than the pending window and candle coverage of market days
    since then at least 60%). Incomplete stored history is labelled,
    never shown as exact age/candles. No volume column.
    """
    latest = DailyPrice.objects.aggregate(d=Max("date"))["d"]
    rows, pending = [], []
    if latest:
        cutoff = latest - timedelta(days=548)
        stats = (DailyPrice.objects.values("company_id")
                 .annotate(first=Min("date"), last=Max("date"),
                           candles=Count("id"))
                 .filter(first__gte=cutoff))
        companies = {c.id: c for c in Company.objects.filter(is_active=True)}
        market_days = list(DailyPrice.objects.order_by("date")
                           .values_list("date", flat=True).distinct())
        # Latest two closes per company for close + change %.
        recent = {}
        for cid, day, close, per_change in (
                DailyPrice.objects.filter(date__gte=latest - timedelta(days=20))
                .order_by("company_id", "-date")
                .values_list("company_id", "date", "close", "per_change")):
            recent.setdefault(cid, []).append((day, close, per_change))
        for stat in stats:
            company = companies.get(stat["company_id"])
            if not company or not is_ordinary_share(company):
                continue
            if "mutual" in (company.sector or "").lower():
                continue
            if company.symbol in KNOWN_OLD_STOCKS:
                continue
            verified = VERIFIED_FIRST_TRADE.get(company.symbol)
            first = verified or stat["first"]
            if first < cutoff:
                continue
            expected = sum(1 for d in market_days if d >= first)
            coverage = (stat["candles"] / expected) if expected else 0
            incomplete = coverage < 0.6
            prices = recent.get(company.id) or []
            close = float(prices[0][1]) if prices else None
            change = None
            if prices and prices[0][2] is not None:
                change = float(prices[0][2])
            elif len(prices) > 1 and prices[1][1]:
                change = round((float(prices[0][1])
                                / float(prices[1][1]) - 1) * 100, 2)
            row = {
                "symbol": company.symbol, "name": company.name,
                "sector": sector_name_for(company),
                "first_candle": first, "candles": stat["candles"],
                "age_days": (latest - first).days,
                "close": close, "per_change": change,
                "incomplete": incomplete,
                "verified": bool(verified),
            }
            age = (latest - stat["first"]).days
            if not verified and age <= PENDING_VERIFY_DAYS:
                # Stored history too short to prove it is really new
                # (old stock with missing history looks identical).
                pending.append(row)
            elif incomplete and not verified:
                pending.append(row)
            else:
                rows.append(row)
        rows.sort(key=lambda r: r["first_candle"], reverse=True)
        pending.sort(key=lambda r: r["first_candle"], reverse=True)
    return render(request, "market/new_stocks.html",
                  {"rows": rows, "pending": pending, "latest": latest})
