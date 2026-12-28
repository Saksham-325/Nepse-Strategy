from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from .broker_accum import compute_window, load_broker_accum
from .models import Broker, BrokerDailySummary, Company, DailyPrice


def make_stock(symbol, buyer_net, seller_count=10, days=20, price_step="0"):
    company = Company.objects.create(symbol=symbol, name=f"{symbol} Company",
                                     sector="Hydro")
    buyer = Broker.objects.create(code=f"B{symbol}", name="Buyer Firm")
    sellers = [Broker.objects.create(code=f"S{symbol}{i}", name=f"Seller {i}")
               for i in range(seller_count)]
    start = date(2026, 11, 1)
    per_seller = -buyer_net // seller_count
    for i in range(days):
        d = start + timedelta(days=i)
        close = Decimal("100") + Decimal(price_step) * i
        DailyPrice.objects.create(company=company, date=d, open=close,
                                  high=close + 2, low=close - 2, close=close,
                                  volume=15000)
        buy_q = 5000 if buyer_net > 0 else 1000
        sell_q = buy_q - buyer_net
        BrokerDailySummary.objects.create(
            company=company, broker=buyer, date=d,
            buy_quantity=buy_q, sell_quantity=sell_q, net_quantity=buyer_net,
            buy_amount=Decimal(buy_q * 100), sell_amount=Decimal(sell_q * 100),
            net_amount=Decimal(buyer_net * 100), buy_trades=50, sell_trades=10)
        for seller in sellers:
            s_buy = 1000
            BrokerDailySummary.objects.create(
                company=company, broker=seller, date=d,
                buy_quantity=s_buy, sell_quantity=s_buy - per_seller,
                net_quantity=per_seller,
                buy_amount=Decimal(s_buy * 100),
                sell_amount=Decimal((s_buy - per_seller) * 100),
                net_amount=Decimal(per_seller * 100),
                buy_trades=10, sell_trades=14)
    return company


class BrokerAccumTests(TestCase):
    def setUp(self):
        make_stock("ACCUM", 4000)                    # concentrated buying
        make_stock("DISTR", -4000, price_step="1")   # selling into rise

    def test_accumulation_and_distribution_classified(self):
        result = compute_window(20)
        rows = {r["symbol"]: r for r in result["rows"]}
        self.assertIn("ACCUM", rows)
        self.assertEqual(rows["ACCUM"]["tone"], "positive")
        self.assertIn("accumulation", rows["ACCUM"]["label"].lower())
        self.assertEqual(rows["ACCUM"]["top_buyer"]["persistence"], 100.0)
        self.assertGreater(rows["ACCUM"]["top_buyer"]["accum_percent"], 50)
        self.assertIn("DISTR", rows)
        self.assertEqual(rows["DISTR"]["tone"], "negative")
        self.assertTrue(any("distribution" in x.lower()
                            for x in rows["DISTR"]["reasons"]))
        self.assertEqual(result["counts"]["accumulation"], 1)
        self.assertEqual(result["counts"]["distribution"], 1)

    def test_snapshot_and_page_cards_filter_search(self):
        payload = load_broker_accum()
        self.assertEqual(set(payload["windows"]), {"1", "5", "10", "20", "30"})
        response = self.client.get(reverse("broker_zone"),
                                   {"ad_days": 20, "ad_filter": "accumulation"})
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("Broker Accumulation / Distribution", html)
        self.assertIn("ACCUM", html)
        self.assertIn("Two-sided — verify", html)
        self.assertIn("Data as of", html)
        self.assertIn("not a holding", html)
        # distribution filter hides accumulation stock from ranking table
        response = self.client.get(reverse("broker_zone"),
                                   {"ad_days": 20, "ad_filter": "distribution",
                                    "ad_q": "DISTR"})
        html = response.content.decode()
        self.assertIn("DISTR", html)
