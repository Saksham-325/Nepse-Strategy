from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from django.core.management.base import BaseCommand
from nepsepy import NepseClient

from market.models import Broker, BrokerDailySummary, Company


class Command(BaseCommand):
    help = "Import latest floorsheet and save broker daily summary"

    def handle(self, *args, **options):
        client = NepseClient()
        companies = {
            company.symbol: company for company in Company.objects.all()
        }

        page = 1
        page_size = 500
        total_pages = None
        total_trades_seen = 0
        skipped = 0
        business_date = None

        # key = (symbol, broker_code)
        summary = defaultdict(
            lambda: {
                "buy_quantity": 0,
                "sell_quantity": 0,
                "buy_amount": Decimal("0"),
                "sell_amount": Decimal("0"),
                "buy_trades": 0,
                "sell_trades": 0,
            }
        )
        broker_names = {}

        while total_pages is None or page <= total_pages:
            data = client.floorsheets(page=page, size=page_size)
            floorsheet_page = data["floorsheets"]
            rows = floorsheet_page["content"]
            total_pages = floorsheet_page["totalPages"]

            for row in rows:
                total_trades_seen += 1
                symbol = (row.get("stockSymbol") or "").strip().upper()

                if symbol not in companies:
                    skipped += 1
                    continue

                try:
                    row_date = datetime.strptime(
                        row["businessDate"].strip(), "%Y-%m-%d"
                    ).date()
                except (KeyError, ValueError, AttributeError):
                    skipped += 1
                    continue

                business_date = row_date
                quantity = int(row.get("contractQuantity") or 0)
                amount = Decimal(str(row.get("contractAmount") or 0))

                buyer_code = str(row.get("buyerMemberId") or "").strip()
                seller_code = str(row.get("sellerMemberId") or "").strip()

                if buyer_code:
                    broker_names[buyer_code] = (
                        row.get("buyerBrokerName") or ""
                    )
                    item = summary[(symbol, buyer_code)]
                    item["buy_quantity"] += quantity
                    item["buy_amount"] += amount
                    item["buy_trades"] += 1

                if seller_code:
                    broker_names[seller_code] = (
                        row.get("sellerBrokerName") or ""
                    )
                    item = summary[(symbol, seller_code)]
                    item["sell_quantity"] += quantity
                    item["sell_amount"] += amount
                    item["sell_trades"] += 1

            if page == 1 or page % 10 == 0 or page == total_pages:
                self.stdout.write(
                    f"Page {page}/{total_pages} done, "
                    f"trades seen: {total_trades_seen}"
                )

            page += 1

        if business_date is None:
            self.stdout.write(self.style.ERROR("No floorsheet data found."))
            return

        brokers = {}
        for code, name in broker_names.items():
            broker, _ = Broker.objects.update_or_create(
                code=code,
                defaults={"name": name},
            )
            brokers[code] = broker

        summaries = []
        for (symbol, broker_code), item in summary.items():
            summaries.append(
                BrokerDailySummary(
                    company=companies[symbol],
                    broker=brokers[broker_code],
                    date=business_date,
                    buy_quantity=item["buy_quantity"],
                    sell_quantity=item["sell_quantity"],
                    net_quantity=(
                        item["buy_quantity"] - item["sell_quantity"]
                    ),
                    buy_amount=item["buy_amount"],
                    sell_amount=item["sell_amount"],
                    net_amount=item["buy_amount"] - item["sell_amount"],
                    buy_trades=item["buy_trades"],
                    sell_trades=item["sell_trades"],
                )
            )

        BrokerDailySummary.objects.bulk_create(
            summaries,
            batch_size=1000,
            update_conflicts=True,
            unique_fields=["company", "broker", "date"],
            update_fields=[
                "buy_quantity",
                "sell_quantity",
                "net_quantity",
                "buy_amount",
                "sell_amount",
                "net_amount",
                "buy_trades",
                "sell_trades",
            ],
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Floorsheet done. Date: {business_date}, "
                f"Trades seen: {total_trades_seen}, "
                f"Broker summaries saved: {len(summaries)}, "
                f"Brokers: {len(brokers)}, Skipped: {skipped}"
            )
        )