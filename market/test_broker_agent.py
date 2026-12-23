from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from .broker_agent import broker_agent_analysis
from .broker_zone import WINDOWS
from .models import Broker, BrokerDailySummary, Company, DailyPrice


class BrokerAgentTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(symbol="AGENT", name="Agent Test")
        self.buyer = Broker.objects.create(code="58", name="Buyer Firm")
        self.sellers = [
            Broker.objects.create(code=str(100 + i), name=f"Seller {i}")
            for i in range(10)
        ]
        start = date(2026, 9, 1)
        for i in range(80):
            d = start + timedelta(days=i)
            close = Decimal("100") + Decimal(i) / Decimal("2")
            DailyPrice.objects.create(
                company=self.company, date=d, open=close, high=close + 2,
                low=close - 2, close=close, volume=15000,
            )
            BrokerDailySummary.objects.create(
                company=self.company, broker=self.buyer, date=d,
                buy_quantity=5000, sell_quantity=1000, net_quantity=4000,
                buy_amount=Decimal("500000"), sell_amount=Decimal("100000"),
                net_amount=Decimal("400000"), buy_trades=50, sell_trades=10,
            )
            for seller in self.sellers:
                BrokerDailySummary.objects.create(
                    company=self.company, broker=seller, date=d,
                    buy_quantity=1000, sell_quantity=1400, net_quantity=-400,
                    buy_amount=Decimal("100000"), sell_amount=Decimal("140000"),
                    net_amount=Decimal("-40000"), buy_trades=10, sell_trades=14,
                )

    def test_all_windows_capped_and_accumulating(self):
        result = broker_agent_analysis(self.company, selected_days=300)
        self.assertEqual([w["requested_days"] for w in result["windows"]], list(WINDOWS))
        self.assertEqual(result["stored_days"], 80)
        self.assertEqual(result["selected"]["actual_days"], 80)
        self.assertTrue(result["selected"]["capped"])
        self.assertEqual(result["final_label"], "Accumulating")
        self.assertIn(result["action"], ("Buy Watch", "Wait"))
        self.assertTrue(all(w["net_sum_valid"] for w in result["windows"]))
        w30 = next(w for w in result["windows"] if w["requested_days"] == 30)
        self.assertEqual(w30["top3_buy_net"], 120000)
        self.assertEqual(w30["top3_sell_net"], -36000)
        self.assertEqual(w30["dominance_net"], 84000)
        self.assertGreater(w30["buy_concentration"], w30["sell_concentration"])

    def test_page_shows_agent_decision_first_and_windows(self):
        response = self.client.get(
            reverse("broker_zone"), {"symbol": "AGENT", "days": 300}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "AI Agent Verdict")
        self.assertContains(response, "AGENT is Accumulating")
        self.assertContains(response, "Action today:")
        self.assertContains(response, "Multi-window broker analysis")
        self.assertContains(response, "300D")
        self.assertContains(response, "capped")
        self.assertContains(response, "Ask AI Agent")

    def test_distribution_is_avoid(self):
        company = Company.objects.create(symbol="DIST", name="Distribution Test")
        seller = Broker.objects.create(code="44", name="Main Seller")
        buyers = [
            Broker.objects.create(code=str(200 + i), name=f"Buyer {i}")
            for i in range(10)
        ]
        start = date(2026, 9, 1)
        for i in range(80):
            d = start + timedelta(days=i)
            close = Decimal("140") - Decimal(i) / Decimal("2")
            DailyPrice.objects.create(
                company=company, date=d, open=close, high=close + 2,
                low=close - 2, close=close, volume=15000,
            )
            BrokerDailySummary.objects.create(
                company=company, broker=seller, date=d,
                buy_quantity=1000, sell_quantity=5000, net_quantity=-4000,
                buy_amount=Decimal("100000"), sell_amount=Decimal("500000"),
                net_amount=Decimal("-400000"), buy_trades=10, sell_trades=50,
            )
            for buyer in buyers:
                BrokerDailySummary.objects.create(
                    company=company, broker=buyer, date=d,
                    buy_quantity=1400, sell_quantity=1000, net_quantity=400,
                    buy_amount=Decimal("140000"), sell_amount=Decimal("100000"),
                    net_amount=Decimal("40000"), buy_trades=14, sell_trades=10,
                )
        result = broker_agent_analysis(company, selected_days=30)
        self.assertEqual(result["final_label"], "Distributing")
        self.assertEqual(result["action"], "Avoid")
        self.assertIn("Reduce", result["holder_action"])


class BrokerAgentUxTests(TestCase):
    """Regression tests from Alex's 2026-12-23 screenshots."""

    def setUp(self):
        self.company = Company.objects.create(symbol="UXCO", name="UX Test")
        buyer = Broker.objects.create(code="28", name="Shree Krishna Securities Ltd.")
        sellers = [Broker.objects.create(code=str(300 + i), name=f"Seller {i}")
                   for i in range(5)]
        start = date(2026, 1, 1)
        for i in range(60):
            d = start + timedelta(days=i)
            close = Decimal("550")
            DailyPrice.objects.create(company=self.company, date=d, open=close,
                                      high=close + 2, low=close - 2, close=close,
                                      volume=27667)
            BrokerDailySummary.objects.create(
                company=self.company, broker=buyer, date=d,
                buy_quantity=12273, sell_quantity=115, net_quantity=12158,
                buy_amount=Decimal("6770000"), sell_amount=Decimal("63000"),
                net_amount=Decimal("6707000"), buy_trades=100, sell_trades=2)
            for seller in sellers:
                BrokerDailySummary.objects.create(
                    company=self.company, broker=seller, date=d,
                    buy_quantity=500, sell_quantity=2932, net_quantity=-2432,
                    buy_amount=Decimal("275000"), sell_amount=Decimal("1612000"),
                    net_amount=Decimal("-1337000"), buy_trades=5, sell_trades=30)
            # keep net sum zero: 12158 - 5*2432 = 12158-12160 = -2, adjust one
        # fix the -2 imbalance on the last day for exact validation
        last = BrokerDailySummary.objects.filter(
            company=self.company, broker=sellers[0]).order_by("-date").first()
        last.net_quantity += 2
        last.sell_quantity -= 2
        last.save()

    def test_default_window_is_30d(self):
        response = self.client.get(reverse("broker_zone"), {"symbol": "UXCO"})
        self.assertEqual(response.context["days"], 30)
        self.assertContains(response, 'bz-pill active" href="?days=30')

    def test_1d_wording_shows_selected_vs_total_stored(self):
        response = self.client.get(
            reverse("broker_zone"), {"symbol": "UXCO", "days": 1})
        self.assertContains(response, "selected 1-day window")
        self.assertContains(response, "Total stored broker history is 60")
        self.assertNotContains(response, "Only 1 summary day(s) are stored")
        self.assertContains(response, "total stored history 60 trading days")

    def test_sticky_plain_summary_and_comma_formatting(self):
        response = self.client.get(
            reverse("broker_zone"), {"symbol": "UXCO", "days": 1})
        self.assertContains(response, "bz-sticky")
        self.assertContains(response, "Sajilo bhasama:")
        self.assertContains(response, "+12,158")
        self.assertContains(response, "Avg buy price")
        self.assertContains(response, "Avg sell price")
