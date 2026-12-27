from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Company, DailyPrice


class UnusualVolumeTests(TestCase):
    def setUp(self):
        cache.clear()
        start = date(2026, 1, 1)
        # HOTCO: last-day volume 10x normal. CALMCO: normal volume.
        # MFCO: mutual fund with hot volume — must be excluded.
        specs = {
            "HOTCO": ("Hot Company Ltd", "Banking", 100000),
            "CALMCO": ("Calm Company Ltd", "Banking", 10000),
            "MFCO": ("Some Mutual Fund", "Mutual Fund", 100000),
        }
        for symbol, (name, sector, last_volume) in specs.items():
            company = Company.objects.create(
                symbol=symbol, name=name, sector=sector)
            rows = []
            for i in range(70):
                volume = last_volume if i == 69 else 10000
                rows.append(DailyPrice(
                    company=company, date=start + timedelta(days=i),
                    open=Decimal("99"), high=Decimal("102"),
                    low=Decimal("98"), close=Decimal("100"),
                    volume=volume,
                    turnover=Decimal(str(100 * volume))))
            DailyPrice.objects.bulk_create(rows)

    def test_unusual_volume_clean_professional(self):
        response = self.client.get(
            reverse("phase1_page", args=["unusual-volume"]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "HOTCO")
        self.assertContains(response, "Current Price")
        self.assertContains(response, "Avg Volume (20D)")
        self.assertContains(response, "Volume Ratio")
        self.assertContains(response, "distribution or bulk")
        self.assertContains(response, "Data as of")
        for removed in ("AI Decision", "Key Level", "Verdict",
                        "Why / Risk", "<th>RSI</th>",
                        "MFCO", "CALMCO"):
            self.assertNotContains(response, removed)

    def test_unusual_volume_search(self):
        response = self.client.get(
            reverse("phase1_page", args=["unusual-volume"]),
            {"q": "HOT"})
        self.assertContains(response, "HOTCO")
