"""Import the latest NEPSE floorsheet into broker daily summaries.

Robustness rules (learned from a real failure: the NEPSE API returned
404 at page 26 of 85 and the whole daily update crashed, saving
nothing):

* Transient errors (429, 5xx, network) are retried with backoff.
* A 404 that persists after retries is treated as end-of-data: paging
  stops gracefully instead of crashing.
* Whatever was fetched is saved as a *partial* import, clearly
  labelled PARTIAL, so re-running later can complete the day.
* A partial import never overwrites fuller data already stored for
  that date (compared by total traded quantity), so re-runs are safe
  and idempotent.
* Duplicate contracts (same contract id seen again, e.g. overlapping
  pages while the sort order shifts) are counted once.
* Buy/sell totals are validated and reported.
"""

import time
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum
from nepsepy import NepseClient

from market.models import Broker, BrokerDailySummary, Company, FloorsheetContract

RETRYABLE_STATUSES = {404, 408, 425, 429, 500, 502, 503, 504}


class CommandResult(str):
    """Status message that also carries the result dict as ``.data``.

    Django writes a command handler's return value to stdout, so it
    must be a string; callers like daily_update still need the
    structured result to detect partial imports.
    """

    def __new__(cls, message, data):
        obj = super().__new__(cls, message)
        obj.data = data
        return obj


def _status_code(exc):
    """Best-effort HTTP status from an exception, or None."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status is None:
        status = getattr(exc, "status_code", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _is_retryable(exc):
    status = _status_code(exc)
    if status is not None:
        return status in RETRYABLE_STATUSES
    # No HTTP status: network/timeout style errors are worth retrying.
    return True


class Command(BaseCommand):
    help = "Import latest floorsheet and save broker daily summary"

    def add_arguments(self, parser):
        parser.add_argument(
            "--save-contracts", action="store_true",
            help="Also store contract-level rows for genuine/fake-flow analysis. "
                 "This can be large; enable deliberately and archive old rows.",
        )
        parser.add_argument("--page-size", type=int, default=500)
        parser.add_argument(
            "--retries", type=int, default=3,
            help="Extra attempts per page on transient errors (default 3).",
        )
        parser.add_argument(
            "--retry-delay", type=float, default=2.0,
            help="Base seconds between retries, doubling each time.",
        )
        parser.add_argument(
            "--max-pages", type=int, default=0,
            help="Safety cap on pages fetched (0 = no cap).",
        )

    # -- fetching ------------------------------------------------------

    def _fetch_page(self, client, page, page_size, retries, retry_delay):
        """Return (payload, error). error is None on success.

        On failure returns (None, (status, exception)) after retries.
        """
        attempt = 0
        while True:
            try:
                return client.floorsheets(page=page, size=page_size), None
            except Exception as exc:  # API/network errors must not crash us
                status = _status_code(exc)
                if attempt >= retries or not _is_retryable(exc):
                    return None, (status, exc)
                attempt += 1
                delay = min(retry_delay * (2 ** (attempt - 1)), 30)
                self.stdout.write(self.style.WARNING(
                    f"Page {page}: error"
                    f"{f' HTTP {status}' if status else ''} ({exc}); "
                    f"retry {attempt}/{retries} in {delay:g}s..."
                ))
                if delay > 0:
                    time.sleep(delay)

    # -- main ----------------------------------------------------------

    def handle(self, *args, **options):
        page_size = max(1, options.get("page_size") or 500)
        retries = max(0, options.get("retries", 3))
        retry_delay = max(0.0, options.get("retry_delay", 2.0))
        max_pages = options.get("max_pages") or 0

        client = NepseClient()
        companies = {c.symbol: c for c in Company.objects.all()}

        # key = (date, symbol, broker_code)
        summary = defaultdict(lambda: {
            "buy_quantity": 0, "sell_quantity": 0,
            "buy_amount": Decimal("0"), "sell_amount": Decimal("0"),
            "buy_trades": 0, "sell_trades": 0,
        })
        broker_names = {}
        contract_rows = []
        seen_contracts = set()

        page = 1
        pages_fetched = 0
        total_pages = None
        total_elements = None
        trades_seen = 0
        duplicates = 0
        skipped = 0
        complete = False
        stop_reason = None

        while True:
            if total_pages is not None and page > total_pages:
                complete = True
                break
            if max_pages and page > max_pages:
                stop_reason = f"stopped at --max-pages {max_pages}"
                break

            data, error = self._fetch_page(
                client, page, page_size, retries, retry_delay
            )
            if error is not None:
                status, exc = error
                if status == 404:
                    stop_reason = (
                        f"API returned 404 at page {page} after retries; "
                        "treating as end of available pages"
                    )
                else:
                    stop_reason = (
                        f"page {page} failed"
                        f"{f' with HTTP {status}' if status else ''}: {exc}"
                    )
                break

            floorsheet_page = (data or {}).get("floorsheets") or {}
            rows = floorsheet_page.get("content") or []
            if floorsheet_page.get("totalPages") is not None:
                try:
                    total_pages = int(floorsheet_page["totalPages"])
                except (TypeError, ValueError):
                    pass
            if floorsheet_page.get("totalElements") is not None:
                try:
                    total_elements = int(floorsheet_page["totalElements"])
                except (TypeError, ValueError):
                    pass

            if not rows:
                if total_pages is not None and page < total_pages:
                    stop_reason = (
                        f"empty page {page} before expected "
                        f"{total_pages} pages"
                    )
                else:
                    complete = True
                break

            pages_fetched += 1
            for row in rows:
                symbol = (row.get("stockSymbol") or "").strip().upper()
                if symbol not in companies:
                    skipped += 1
                    continue
                try:
                    row_date = datetime.strptime(
                        str(row["businessDate"]).strip(), "%Y-%m-%d"
                    ).date()
                    quantity = int(row.get("contractQuantity") or 0)
                    amount = Decimal(str(row.get("contractAmount") or 0))
                except (KeyError, ValueError, AttributeError, InvalidOperation):
                    skipped += 1
                    continue

                contract_id = str(
                    row.get("contractId") or row.get("id") or ""
                ).strip()
                if contract_id:
                    key = (row_date, contract_id)
                    if key in seen_contracts:
                        duplicates += 1
                        continue
                    seen_contracts.add(key)

                trades_seen += 1
                buyer_code = str(row.get("buyerMemberId") or "").strip()
                seller_code = str(row.get("sellerMemberId") or "").strip()

                if buyer_code:
                    if row.get("buyerBrokerName"):
                        broker_names[buyer_code] = row["buyerBrokerName"]
                    else:
                        broker_names.setdefault(buyer_code, "")
                    item = summary[(row_date, symbol, buyer_code)]
                    item["buy_quantity"] += quantity
                    item["buy_amount"] += amount
                    item["buy_trades"] += 1
                if seller_code:
                    if row.get("sellerBrokerName"):
                        broker_names[seller_code] = row["sellerBrokerName"]
                    else:
                        broker_names.setdefault(seller_code, "")
                    item = summary[(row_date, symbol, seller_code)]
                    item["sell_quantity"] += quantity
                    item["sell_amount"] += amount
                    item["sell_trades"] += 1

                if options.get("save_contracts") and buyer_code and seller_code:
                    try:
                        rate = Decimal(str(row.get("contractRate") or 0)) or None
                    except InvalidOperation:
                        rate = None
                    contract_rows.append({
                        "symbol": symbol, "date": row_date,
                        "contract_id": contract_id,
                        "buyer_code": buyer_code, "seller_code": seller_code,
                        "quantity": quantity, "rate": rate,
                        "amount": amount or None,
                    })

            expected = total_pages if total_pages is not None else "?"
            if page == 1 or page % 10 == 0 or page == total_pages:
                self.stdout.write(
                    f"Page {page}/{expected} done, trades seen: {trades_seen}"
                )

            if total_pages is not None and page >= total_pages:
                complete = True
                break
            if total_pages is None and len(rows) < page_size:
                complete = True
                break
            page += 1

        if total_elements is not None and trades_seen + duplicates < total_elements:
            # The API promised more trades than we actually received.
            complete = False
            if stop_reason is None:
                stop_reason = (
                    f"received {trades_seen + duplicates} of "
                    f"{total_elements} expected trades"
                )

        result = {
            "complete": complete,
            "pages_fetched": pages_fetched,
            "total_pages": total_pages,
            "trades_seen": trades_seen,
            "total_elements": total_elements,
            "duplicates_skipped": duplicates,
            "skipped": skipped,
            "stop_reason": stop_reason,
            "dates": [],
            "summaries_saved": 0,
            "dates_kept_existing": [],
        }

        if not summary:
            message = (
                "Floorsheet import: no usable data fetched"
                + (f" ({stop_reason})" if stop_reason else "")
                + ". Nothing saved; re-run later."
            )
            self.stdout.write(self.style.WARNING(message))
            return CommandResult(message, result)

        brokers = {}
        for code, name in broker_names.items():
            broker, created = Broker.objects.get_or_create(
                code=code, defaults={"name": name or ""}
            )
            if name and broker.name != name:
                broker.name = name
                broker.save(update_fields=["name"])
            brokers[code] = broker

        dates = sorted({key[0] for key in summary})
        result["dates"] = [str(d) for d in dates]

        for business_date in dates:
            items = {
                (symbol, code): item
                for (d, symbol, code), item in summary.items()
                if d == business_date
            }
            new_total_qty = sum(i["buy_quantity"] for i in items.values())
            sell_total_qty = sum(i["sell_quantity"] for i in items.values())
            buy_total_amt = sum(i["buy_amount"] for i in items.values())
            sell_total_amt = sum(i["sell_amount"] for i in items.values())

            existing_total = BrokerDailySummary.objects.filter(
                date=business_date
            ).aggregate(total=Sum("buy_quantity"))["total"] or 0

            if existing_total > new_total_qty:
                # Never downgrade fuller stored data with a partial fetch.
                result["dates_kept_existing"].append(str(business_date))
                self.stdout.write(self.style.WARNING(
                    f"{business_date}: fetched quantity {new_total_qty:,} is "
                    f"less than already stored {existing_total:,}; keeping "
                    "existing fuller data, not overwriting."
                ))
                continue

            summaries = [
                BrokerDailySummary(
                    company=companies[symbol],
                    broker=brokers[code],
                    date=business_date,
                    buy_quantity=item["buy_quantity"],
                    sell_quantity=item["sell_quantity"],
                    net_quantity=item["buy_quantity"] - item["sell_quantity"],
                    buy_amount=item["buy_amount"],
                    sell_amount=item["sell_amount"],
                    net_amount=item["buy_amount"] - item["sell_amount"],
                    buy_trades=item["buy_trades"],
                    sell_trades=item["sell_trades"],
                )
                for (symbol, code), item in items.items()
                if code in brokers
            ]
            with transaction.atomic():
                BrokerDailySummary.objects.bulk_create(
                    summaries, batch_size=1000, update_conflicts=True,
                    unique_fields=["company", "broker", "date"],
                    update_fields=[
                        "buy_quantity", "sell_quantity", "net_quantity",
                        "buy_amount", "sell_amount", "net_amount",
                        "buy_trades", "sell_trades",
                    ],
                )
                # Remove stale rows for this date that are not in the
                # (fuller or equal) fetch we just saved.
                saved_pairs = {
                    (companies[s].id, brokers[c].id)
                    for s, c in items if c in brokers
                }
                stale_ids = [
                    row.id
                    for row in BrokerDailySummary.objects.filter(
                        date=business_date
                    ).only("id", "company_id", "broker_id")
                    if (row.company_id, row.broker_id) not in saved_pairs
                ]
                if stale_ids:
                    BrokerDailySummary.objects.filter(
                        id__in=stale_ids
                    ).delete()
            result["summaries_saved"] += len(summaries)

            if new_total_qty != sell_total_qty or buy_total_amt != sell_total_amt:
                self.stdout.write(self.style.WARNING(
                    f"{business_date}: validation mismatch — buy qty "
                    f"{new_total_qty:,} vs sell qty {sell_total_qty:,}, "
                    f"buy amount {buy_total_amt:,} vs sell amount "
                    f"{sell_total_amt:,}. Some rows may lack broker codes."
                ))
            else:
                self.stdout.write(
                    f"{business_date}: validation OK — buy qty = sell qty "
                    f"= {new_total_qty:,}, amount {buy_total_amt:,}."
                )

        if options.get("save_contracts") and contract_rows:
            FloorsheetContract.objects.bulk_create(
                [
                    FloorsheetContract(
                        company=companies[r["symbol"]], date=r["date"],
                        contract_id=r["contract_id"],
                        buyer_broker=brokers[r["buyer_code"]],
                        seller_broker=brokers[r["seller_code"]],
                        quantity=r["quantity"], rate=r["rate"],
                        amount=r["amount"], source="nepsepy floorsheet",
                    )
                    for r in contract_rows
                    if r["buyer_code"] in brokers
                    and r["seller_code"] in brokers
                ],
                batch_size=1000, ignore_conflicts=True,
            )
            self.stdout.write(f"Contracts saved/seen: {len(contract_rows)}")

        status = "COMPLETE" if complete else "PARTIAL"
        message = (
            f"Floorsheet {status}. Dates: {', '.join(result['dates'])}, "
            f"pages fetched: {pages_fetched}"
            f"{f'/{total_pages}' if total_pages else ''}, "
            f"trades seen: {trades_seen}"
            f"{f'/{total_elements}' if total_elements else ''}, "
            f"broker summaries saved: {result['summaries_saved']}, "
            f"brokers: {len(brokers)}, skipped: {skipped}, "
            f"duplicates skipped: {duplicates}"
        )
        if stop_reason:
            message += f". Stop reason: {stop_reason}"
        if not complete:
            message += (
                ". This is partial data — re-run "
                "`python manage.py import_floorsheet` later to complete "
                "the day; re-running is safe and will not duplicate or "
                "downgrade fuller stored data."
            )
            self.stdout.write(self.style.WARNING(message))
        else:
            self.stdout.write(self.style.SUCCESS(message))
        return CommandResult(message, result)
