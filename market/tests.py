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
