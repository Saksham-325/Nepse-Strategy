from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .ai_decision import decide, explain_decision
from .fake_flow import analyse_contracts, broker_flow, contract_structure


class FakeFlowTests(SimpleTestCase):
    def setUp(self):
        self.contracts = [
            {"buyer": "71", "seller": "58", "quantity": 5000},
            {"buyer": "71", "seller": "10", "quantity": 100},
            {"buyer": "71", "seller": "11", "quantity": 200},
            {"buyer": "20", "seller": "71", "quantity": 50},
            {"buyer": "41", "seller": "41", "quantity": 100000},
        ]

    def test_bulk_created_net_is_flagged_and_adjusted(self):
        flow = broker_flow(self.contracts, "71")
        self.assertEqual(flow["raw_net"], 5250)
        self.assertEqual(flow["net_le_2000"], 250)
        self.assertEqual(flow["adjusted_genuine_net"], 1500.0)
        self.assertIn("verify", flow["label"].lower())

    def test_contract_structure_cross_and_pairs(self):
        structure = contract_structure(self.contracts)
        self.assertEqual(structure["same_broker_cross_quantity"], 100000)
        self.assertEqual(structure["top_pair"], ("41", "41"))
        self.assertGreater(structure["bulk_over_2000_share"], 90)

    def test_net_sum_zero_for_all_brokers(self):
        self.assertEqual(analyse_contracts(self.contracts)["net_sum"], 0)


class AIDecisionTests(SimpleTestCase):
    def test_invalid_plan_is_avoid(self):
        result = explain_decision({"score": 90, "trade_plan": {"valid": False, "invalid_reasons": ["RR too low"]}})
        self.assertEqual(result["label"], "Avoid")
        self.assertIn("RR too low", result["warnings"])

    def test_valid_strong_plan_is_buy_watch(self):
        item = {
            "symbol": "TEST", "score": 80, "close": 100,
            "reasons": ["Weekly and monthly green"],
            "trade_plan": {"valid": True, "buy_low": 98, "buy_high": 102, "stop_loss": 94, "target_1": 112, "target_2": 120, "rr_1": 2.0},
            "broker": {}, "sleeping": {"stage": "Waking Up", "score": 80},
        }
        result = decide(item)["decision"]
        self.assertEqual(result["label"], "Buy Watch")


class PageTests(TestCase):
    def test_new_pages_render(self):
        for name in ("dashboard", "broker_zone", "events", "case_studies"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200, name)


class DashboardCardPageTests(TestCase):
    def test_dashboard_cards_are_whole_card_links(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        for name in (
            "broker_zone", "fake_flow", "bo_to_bo", "broker_heatmap",
            "scanner", "future_boom", "ipo_strategy", "breakout_scanner",
            "home", "sector_fundamentals", "dividends_mutual_funds",
            "events", "case_studies", "ai_signals", "portfolio",
        ):
            self.assertContains(
                response, f'class="card card-link" href="{reverse(name)}"'
            )

    def test_data_pages_render_on_empty_database(self):
        for name in (
            "fake_flow", "bo_to_bo", "broker_heatmap",
            "sector_fundamentals", "dividends_mutual_funds",
        ):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200, name)

    @patch("market.views.scan_ipo_stocks", return_value=[])
    def test_ipo_page_renders(self, _mock):
        response = self.client.get(reverse("ipo_strategy"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No new IPO found")

    @patch("market.views.scan_stocks", return_value=[])
    def test_breakout_page_renders(self, _mock):
        response = self.client.get(reverse("breakout_scanner"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No breakout found")


class BrokerZoneProfessionalTests(TestCase):
    def setUp(self):
        from datetime import date, timedelta
        from decimal import Decimal
        from .models import (
            Broker, BrokerDailySummary, Company, DailyPrice,
            FloorsheetContract, ShareStructureSnapshot,
        )
        self.company = Company.objects.create(
            symbol="TEST", name="Test Company", sector="Banking"
        )
        self.b58 = Broker.objects.create(code="58", name="Naasa")
        self.b44 = Broker.objects.create(code="44", name="Seller Broker")
        self.b6 = Broker.objects.create(code="6", name="Public Broker")
        start = date(2026, 12, 14)
        for i in range(5):
            d = start + timedelta(days=i)
            DailyPrice.objects.create(
                company=self.company, date=d, open=100 + i, high=105 + i,
                low=99 + i, close=100 + i * 2, volume=10000,
            )
            # 58 clients net +3000/day, 44 clients net -2500, 6 net -500.
            BrokerDailySummary.objects.create(
                company=self.company, broker=self.b58, date=d,
                buy_quantity=4000, sell_quantity=1000, net_quantity=3000,
                buy_amount=Decimal("400000"), sell_amount=Decimal("100000"),
                net_amount=Decimal("300000"), buy_trades=40, sell_trades=10,
            )
            BrokerDailySummary.objects.create(
                company=self.company, broker=self.b44, date=d,
                buy_quantity=1000, sell_quantity=3500, net_quantity=-2500,
                buy_amount=Decimal("100000"), sell_amount=Decimal("350000"),
                net_amount=Decimal("-250000"), buy_trades=10, sell_trades=35,
            )
            BrokerDailySummary.objects.create(
                company=self.company, broker=self.b6, date=d,
                buy_quantity=5000, sell_quantity=5500, net_quantity=-500,
                buy_amount=Decimal("500000"), sell_amount=Decimal("550000"),
                net_amount=Decimal("-50000"), buy_trades=100, sell_trades=110,
            )
        self.start = start

    def test_stock_analysis_calculations_and_no_invented_holding(self):
        from .broker_zone import stock_broker_analysis
        result = stock_broker_analysis(self.company, days=5)
        self.assertEqual(result["total_volume"], 50000)
        self.assertEqual(result["net_sum"], 0)
        self.assertTrue(result["net_sum_valid"])
        self.assertEqual(result["top_buyer"]["broker_code"], "58")
        self.assertEqual(result["top_buyer"]["net_quantity"], 15000)
        self.assertEqual(result["verdict"]["buy_concentration"], 30.0)
        self.assertEqual(result["price_return"], 8.0)
        self.assertIsNone(result["share_structure"])
        self.assertFalse(result["contract_data_available"])

    def test_page_is_stock_first_and_explains_data_needed(self):
        response = self.client.get(reverse("broker_zone"), {"symbol": "TEST", "days": 5})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Broker Accumulation / Distribution")
        self.assertContains(response, "No verified share-structure snapshot is stored")
        self.assertContains(response, "No contract-level floorsheet rows are stored")
        self.assertContains(response, "not a guaranteed buy/sell recommendation")

    def test_contract_and_float_data_unlock_adjusted_sections(self):
        from decimal import Decimal
        from .broker_zone import stock_broker_analysis
        from .models import FloorsheetContract, ShareStructureSnapshot
        FloorsheetContract.objects.create(
            company=self.company, date=self.start, contract_id="c1",
            buyer_broker=self.b58, seller_broker=self.b44, quantity=5000,
            rate=Decimal("100"), amount=Decimal("500000"), source="test",
        )
        FloorsheetContract.objects.create(
            company=self.company, date=self.start, contract_id="c2",
            buyer_broker=self.b58, seller_broker=self.b6, quantity=100,
            rate=Decimal("100"), amount=Decimal("10000"), source="test",
        )
        ShareStructureSnapshot.objects.create(
            company=self.company, as_of=self.start, listed_shares=1000000,
            promoter_shares=700000, public_shares=300000,
            tradable_float_shares=250000, source_name="Verified test source",
            verified=True,
        )
        result = stock_broker_analysis(self.company, days=5)
        self.assertTrue(result["contract_data_available"])
        self.assertEqual(result["contract_analysis"]["structure"]["bulk_over_2000_quantity"], 5000)
        self.assertEqual(result["share_structure"]["float_percent"], 25.0)
        self.assertEqual(result["share_structure"]["window_volume_percent_of_float"], 20.0)
