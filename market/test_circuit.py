from django.test import TestCase
from django.urls import reverse


class CircuitComingSoonTests(TestCase):
    def test_circuit_counts_coming_soon(self):
        response = self.client.get(
            reverse("phase1_page", args=["circuit-counts"]))
        self.assertEqual(response.status_code, 200)
        for text in ("Circuit Counts", "Service Coming Soon",
                     "Live Circuit Tracker", "Upper Circuit Stocks",
                     "Lower Circuit Stocks", "Near-Circuit Watch",
                     "How it will work", "Premium Services"):
            self.assertContains(response, text)
        # No fake data / no AI decision box on a coming-soon page.
        for text in ("AI Decision", "Circuit-Prone Stock",
                     "near-circuits in"):
            self.assertNotContains(response, text)
