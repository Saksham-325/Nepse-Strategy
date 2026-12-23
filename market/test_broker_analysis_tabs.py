from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from .broker_zone import stock_broker_analysis
from .models import Broker, BrokerDailySummary, Company, DailyPrice, FloorsheetContract


class BrokerAnalysisTabsTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(symbol="NABIL", name="Nabil Bank")
        self.b28 = Broker.objects.create(code="28", name="Shree Krishna Securities")
        self.b4 = Broker.objects.create(code="4", name="Opal Securities")
        self.b58 = Broker.objects.create(code="58", name="Naasa Securities")
        for d, close in [(date(2026, 12, 22), "552.10"), (date(2026, 12, 23), "555.00")]:
            DailyPrice.objects.create(
                company=self.company, date=d, open=close, high=close, low=close,
                close=Decimal(close), volume=38719,
            )
        # Dec 23 fixture matching verified totals: qty 38,719, ~Rs 2.14 crore,
        # 274 transactions, broker 28 buy 10,000 sell 3,280 net +6,720.
        rows = [
            # broker, buy, sell, buy_trades
            (self.b28, 10000, 3280, 70),
            (self.b4, 5000, 9000, 60),
            (self.b58, 23719, 26439, 144),
        ]
        for broker, buy, sell, trades in rows:
            BrokerDailySummary.objects.create(
                company=self.company, broker=broker, date=date(2026, 12, 23),
                buy_quantity=buy, sell_quantity=sell, net_quantity=buy - sell,
                buy_amount=Decimal(buy) * Decimal("552.70"),
                sell_amount=Decimal(sell) * Decimal("552.70"),
                net_amount=Decimal(buy - sell) * Decimal("552.70"),
                buy_trades=trades, sell_trades=trades,
            )

    def test_totals_and_broker28_exact(self):
        a = stock_broker_analysis(self.company, days=1)
        self.assertEqual(a["total_quantity"], 38719)
        self.assertEqual(a["transactions"], 274)
        self.assertAlmostEqual(a["total_amount"], 21400000, delta=100000)
        self.assertTrue(a["net_sum_valid"])
        top = a["broker_tabs"]["net_holders"][0]
        self.assertEqual(top["broker_code"], "28")
        self.assertEqual((top["buy_quantity"], top["sell_quantity"], top["net_quantity"]),
                         (10000, 3280, 6720))
        self.assertAlmostEqual(top["net_percent_of_total"], 17.36, places=2)
        self.assertEqual(a["broker_tabs"]["buyers"][0]["broker_code"], "58")
        self.assertEqual(a["broker_tabs"]["sellers"][0]["broker_code"], "58")
        self.assertEqual(a["latest_close"], 555.0)
        self.assertAlmostEqual(a["price_change"], 2.9, places=2)
        # matched unavailable without contract rows — never estimated
        self.assertIsNone(top["matched_quantity"])

    def test_matched_only_from_contracts(self):
        FloorsheetContract.objects.create(
            company=self.company, date=date(2026, 12, 23), contract_id="x1",
            buyer_broker=self.b28, seller_broker=self.b28, quantity=1280,
            rate=Decimal("553"), amount=Decimal("707840"),
        )
        a = stock_broker_analysis(self.company, days=1)
        top = a["broker_tabs"]["net_holders"][0]
        self.assertEqual(top["matched_quantity"], 1280)

    def test_date_range_and_page_tabs_search(self):
        a = stock_broker_analysis(
            self.company, days=30,
            start_date=date(2026, 12, 23), end_date=date(2026, 12, 23),
        )
        self.assertTrue(a["custom_range"])
        self.assertEqual(a["days_available"], 1)
        self.assertEqual(a["total_quantity"], 38719)
        r = self.client.get(reverse("broker_zone"),
                            {"symbol": "NABIL", "days": 1, "broker_q": "28"})
        self.assertEqual(r.status_code, 200)
        for text in ("AI Agent Verdict", "Broker Analysis", "Top Net Holders",
                     "Top Buyers", "Top Sellers", "Total amount",
                     "38,719", "Broker 28", "not broker holding",
                     "Unavailable — needs contract data"):
            self.assertContains(r, text)
