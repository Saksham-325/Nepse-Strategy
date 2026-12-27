"""Daily Footprint fast-load: snapshot precompute, no per-load scans."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from . import footprint_daily
from .models import Broker, Company, DailyPrice, FloorsheetContract, PrecomputedSnapshot


class FootprintSnapshotTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(symbol="HDL", name="Himalayan Distillery")
        self.buyer = Broker.objects.create(code="1", name="Buyer")
        self.seller = Broker.objects.create(code="2", name="Seller")
        self.day = date(2026, 12, 23)
        DailyPrice.objects.create(
            company=self.company, date=self.day, open=Decimal("1000"),
            high=Decimal("1030"), low=Decimal("995"),
            close=Decimal("1025"), volume=30000)
        for i in range(40):
            FloorsheetContract.objects.create(
                company=self.company, date=self.day, contract_id=f"C{i}",
                buyer_broker=self.buyer, seller_broker=self.seller,
                quantity=200, rate=Decimal("1000") + Decimal(i))

    def test_second_page_load_uses_snapshot_no_heavy_analysis(self):
        url = reverse("daily_candle_footprint")
        first = self.client.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertContains(first, "HDL")
        self.assertTrue(PrecomputedSnapshot.objects.filter(
            key=footprint_daily.SNAPSHOT_KEY).exists())
        with patch.object(footprint_daily, "analyze_multi_day") as heavy, \
                patch.object(footprint_daily, "accuracy_summary") as acc:
            second = self.client.get(url)
        self.assertEqual(second.status_code, 200)
        self.assertContains(second, "HDL")
        heavy.assert_not_called()
        acc.assert_not_called()

    def test_new_contract_data_invalidates_snapshot(self):
        footprint_daily.refresh_snapshot()
        FloorsheetContract.objects.create(
            company=self.company, date=self.day, contract_id="NEW",
            buyer_broker=self.buyer, seller_broker=self.seller,
            quantity=5000, rate=Decimal("1040"))
        with patch.object(
                footprint_daily, "analyze_multi_day",
                wraps=footprint_daily.analyze_multi_day) as heavy:
            payload = footprint_daily.get_snapshot()
        heavy.assert_called_once()
        self.assertEqual(payload["day"], "2026-12-23")
        # Fresh again: next read is snapshot-only.
        with patch.object(footprint_daily, "analyze_multi_day") as heavy2:
            footprint_daily.get_snapshot()
        heavy2.assert_not_called()

    def test_precompute_command_refreshes_snapshot(self):
        call_command("precompute_footprint")
        row = PrecomputedSnapshot.objects.get(key=footprint_daily.SNAPSHOT_KEY)
        self.assertEqual(row.payload["days_available"], 1)
        self.assertEqual(row.payload["rows"][0]["symbol"], "HDL")
        self.assertIn("accuracy", row.payload)

    def test_daily_update_includes_precompute_step(self):
        from market.management.commands.daily_update import STEPS
        self.assertIn("precompute_footprint", [s[0] for s in STEPS])


class OrdinarySharesOnlyTests(TestCase):
    def test_mutual_debenture_promoter_bond_excluded(self):
        buyer = Broker.objects.create(code="1", name="Buyer")
        seller = Broker.objects.create(code="2", name="Seller")
        day = date(2026, 12, 23)
        specs = [
            ("HDL", "Himalayan Distillery Limited", "Manufacturing"),
            ("NMBMF", "NMB Mutual Fund", "Mutual Fund"),
            ("XYZMF", "XYZ Scheme", "Mutual Fund"),
            ("ABCDB", "ABC Debenture 2085", "Debenture"),
            ("ABCPO", "ABC Promoter Share", "Banking"),
            ("XYZBD", "XYZ Bond 2086", "Bond"),
        ]
        for symbol, name, sector in specs:
            company = Company.objects.create(symbol=symbol, name=name, sector=sector)
            DailyPrice.objects.create(
                company=company, date=day, open=Decimal("100"),
                high=Decimal("105"), low=Decimal("95"),
                close=Decimal("103"), volume=10000)
            for i in range(30):
                FloorsheetContract.objects.create(
                    company=company, date=day, contract_id=f"{symbol}{i}",
                    buyer_broker=buyer, seller_broker=seller,
                    quantity=200, rate=Decimal("100") + Decimal(i) / 10)
        payload = footprint_daily.refresh_snapshot()
        symbols = [r["symbol"] for r in payload["rows"]]
        self.assertEqual(symbols, ["HDL"])
        response = self.client.get(reverse("daily_candle_footprint"))
        self.assertContains(response, "HDL")
        for symbol in ("NMBMF", "XYZMF", "ABCDB", "ABCPO", "XYZBD"):
            self.assertNotContains(response, symbol)
