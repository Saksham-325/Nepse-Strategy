"""Official NEPSE index / sector sub-index OHLC import.

Source: NEPSE website index-history endpoint via nepsepy
``indices_list()`` -> /api/nots/index and
``index_history(index_id, page, size)`` ->
/api/nots/index/history/{id}. Values are the exchange-published
index points (e.g. NEPSE 2,576.29 on 2026-12-28), never a derived
equal-weight/base-1000 series.
"""
import time
from datetime import date, timedelta

from django.db.models import Count, Max

from .models import IndexDailyPrice

# slug -> (display name, name/code fragments that identify it in the
# official index directory). Specific names first so e.g. non-life
# never matches life, development bank never matches banking.
INDEX_DEFS = [
    ("non-life-insurance", "Non-Life Insurance", ("non life", "non-life")),
    ("life-insurance", "Life Insurance", ("life insurance",)),
    ("development-bank", "Development Bank", ("development bank",)),
    ("hotels-and-tourism", "Hotels and Tourism", ("hotels and tourism", "hotel")),
    ("manufacturing-and-processing", "Manufacturing and Processing",
     ("manufacturing",)),
    ("microfinance", "Microfinance", ("microfinance",)),
    ("mutual-fund", "Mutual Fund", ("mutual fund",)),
    ("hydropower", "Hydropower", ("hydropower", "hydro")),
    ("investment", "Investment", ("investment",)),
    ("banking", "Banking", ("banking",)),
    ("finance", "Finance", ("finance",)),
    ("trading", "Trading", ("trading",)),
    ("others", "Others", ("others",)),
    ("nepse", "NEPSE Index", ("nepse index", "nepse")),
]
SLUGS = [slug for slug, _name, _keys in INDEX_DEFS]


def _norm(text):
    return " ".join(str(text or "").lower().replace("_", " ")
                    .replace("-", " ").split())


def match_indices(directory):
    """Official directory rows -> {slug: (exchange_index_id, name)}.

    Sensitive/float variants are excluded; NEPSE matches only the
    main index row, never a sub-index containing the word nepse.
    """
    matched = {}
    for row in directory or []:
        if not isinstance(row, dict):
            continue
        name = _norm(row.get("indexName") or row.get("index") or row.get("name"))
        code = _norm(row.get("indexCode") or row.get("code"))
        if not name or "sensitive" in name or "float" in name:
            continue
        for slug, _label, keys in INDEX_DEFS:
            if slug in matched:
                continue
            if slug == "nepse":
                hit = name in ("nepse index", "nepse") or code == "nepse"
            else:
                hit = any(_norm(k) in name for k in keys)
            if hit:
                matched[slug] = (row.get("id"), row.get("indexName") or name)
                break
    return matched


def _num(value):
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def parse_history_record(slug, exchange_index_id, record):
    """One official history row -> IndexDailyPrice kwargs or None."""
    if not isinstance(record, dict):
        return None
    raw_day = record.get("businessDate") or record.get("date")
    try:
        day = date.fromisoformat(str(raw_day)[:10])
    except (TypeError, ValueError):
        return None
    open_ = _num(record.get("openIndex", record.get("open")))
    high = _num(record.get("highIndex", record.get("high")))
    low = _num(record.get("lowIndex", record.get("low")))
    close = _num(record.get("closingIndex",
                            record.get("closeIndex", record.get("close"))))
    if None in (open_, high, low, close) or min(open_, high, low, close) <= 0:
        return None
    if high < max(open_, close) or low > min(open_, close) or high < low:
        return None  # invalid OHLC: never store a wrong candle
    volume = _num(record.get("turnoverVolume", record.get("volume"))) or 0
    return {
        "slug": slug, "exchange_index_id": exchange_index_id, "date": day,
        "open": round(open_, 2), "high": round(high, 2),
        "low": round(low, 2), "close": round(close, 2),
        "volume": int(volume),
        "turnover": _num(record.get("turnoverValue", record.get("turnover"))),
        "transactions": int(_num(record.get("totalTransaction",
                                            record.get("transactions"))) or 0),
        "change": _num(record.get("absChange", record.get("change"))),
        "per_change": _num(record.get("perChange", record.get("per_change"))),
    }


def _records(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("content", "records", "data", "result"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


def _expected_latest_day():
    """Most recent day whose official index candle should exist.

    Weekday after market close (15:00 Nepal) -> today, otherwise the
    previous weekday. Holidays simply mean nothing new is fetched;
    the skip check below only skips when stored data is at least
    this fresh, so a normal after-close daily_update never skips.
    """
    try:
        from django.utils import timezone
        now = timezone.localtime()
        day, hour = now.date(), now.hour
    except Exception:
        from datetime import datetime
        now = datetime.now()
        day, hour = now.date(), now.hour
    if day.weekday() < 5 and hour >= 15:
        return day
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _make_client(timeout=60):
    """nepsepy client with a longer HTTP timeout when possible."""
    from nepsepy import NepseClient
    try:
        client = NepseClient(timeout=timeout)
    except TypeError:
        client = NepseClient()
    # Bootstrap happens lazily on the first request, so raising the
    # underlying httpx timeout now also covers the prove request
    # that timed out on rerun.
    http = getattr(client, "_http", None)
    if http is not None:
        try:
            import httpx
            http.timeout = httpx.Timeout(timeout, connect=15.0)
        except Exception:
            pass
    return client


def import_index_history(client=None, pages=10, size=100, slugs=None,
                         progress=None, attempts=4, timeout=60,
                         force=False, sleep=time.sleep):
    """Import official OHLC for NEPSE + sector indices. Idempotent.

    Resilient by design: every network call retries with backoff
    (fresh client each retry when we created it), one index failing
    never stops the rest, rows fetched before a failure are saved,
    and indices already stored up to the latest expected trading
    day are skipped unless force=True. NEPSE imports first.
    """
    own_client = client is None
    state = {"client": client or _make_client(timeout)}

    def call(label, fn):
        last = None
        for attempt in range(1, attempts + 1):
            try:
                return fn(state["client"])
            except Exception as exc:  # timeouts, bootstrap, HTTP errors
                last = exc
                if attempt >= attempts:
                    break
                wait = (3, 8, 20, 45)[min(attempt - 1, 3)]
                if progress:
                    progress(f"{label}: {type(exc).__name__}, retry "
                             f"{attempt + 1}/{attempts} in {wait}s")
                sleep(wait)
                if own_client:
                    try:
                        state["client"] = _make_client(timeout)
                    except Exception:
                        pass
        raise last

    wanted = [s for s in SLUGS if not slugs or s in slugs]
    # NEPSE first: it is the main index and must never be the one
    # left unimported when a later sector request times out.
    wanted.sort(key=lambda s: s != "nepse")

    stored = {row["slug"]: row for row in
              IndexDailyPrice.objects.filter(slug__in=wanted)
              .values("slug").annotate(latest=Max("date"),
                                       count=Count("id"))}
    expected = _expected_latest_day()
    summary = {}

    # Skip already-current indices before any network call, so a
    # rerun after a partial import goes straight to what is missing.
    todo = []
    for slug in wanted:
        row = stored.get(slug)
        if (not force and row and row["latest"]
                and row["latest"] >= expected and row["count"] >= 100):
            latest_close = (IndexDailyPrice.objects
                            .filter(slug=slug, date=row["latest"])
                            .values_list("close", flat=True).first())
            summary[slug] = {"saved": 0, "skipped": True,
                             "latest": row["latest"].isoformat(),
                             "latest_close": (float(latest_close)
                                              if latest_close else None)}
            if progress:
                progress(f"{slug}: already imported, latest "
                         f"{summary[slug]['latest']} close "
                         f"{summary[slug]['latest_close']} (skipped)")
        else:
            todo.append(slug)

    if not todo:
        return summary

    try:
        matched = match_indices(call("index list",
                                     lambda c: c.indices_list()))
    except Exception as exc:
        for slug in todo:
            summary[slug] = {"saved": 0,
                             "error": f"index list failed: {exc}"}
            if progress:
                progress(f"{slug}: FAILED (index list: "
                         f"{type(exc).__name__})")
        return summary

    for slug in todo:
        if slug not in matched:
            summary[slug] = {"saved": 0, "error": "not in official index list"}
            if progress:
                progress(f"{slug}: FAILED (not in official index list)")
            continue
        index_id, _name = matched[slug]
        rows, invalid, error = {}, 0, None
        try:
            for page in range(1, pages + 1):
                records = _records(call(
                    f"{slug} page {page}",
                    lambda c, p=page: c.index_history(
                        index_id, page=p, size=size)))
                if not records:
                    break
                for record in records:
                    parsed = parse_history_record(slug, index_id, record)
                    if parsed:
                        rows[parsed["date"]] = IndexDailyPrice(**parsed)
                    else:
                        invalid += 1
                if len(records) < size:
                    break
        except Exception as exc:  # keep going with the next index
            error = f"{type(exc).__name__}: {exc}"
        objs = list(rows.values())
        if objs:  # save whatever was fetched, even on partial failure
            IndexDailyPrice.objects.bulk_create(
                objs, update_conflicts=True,
                unique_fields=["slug", "date"],
                update_fields=["exchange_index_id", "open", "high", "low",
                               "close", "volume", "turnover", "transactions",
                               "change", "per_change"])
        latest = max(rows) if rows else None
        summary[slug] = {"saved": len(objs), "invalid": invalid,
                         "latest": latest.isoformat() if latest else None,
                         "latest_close": (float(rows[latest].close)
                                          if latest else None)}
        if error:
            summary[slug]["error"] = error
        if progress:
            if error:
                progress(f"{slug}: FAILED after saving {len(objs)} "
                         f"candles ({error})")
            else:
                progress(f"{slug}: {len(objs)} official candles, "
                         f"latest {summary[slug]['latest']} "
                         f"close {summary[slug]['latest_close']}")
        sleep(1)  # gentle pace: rapid-fire requests invite timeouts
    return summary
