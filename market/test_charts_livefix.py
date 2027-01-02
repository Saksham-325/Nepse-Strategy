from django.test import SimpleTestCase
from .pro_charts_views import _norm

class LiveFixTests(SimpleTestCase):
    def test_encoded_index_symbol(self):
        self.assertEqual(_norm("INDEX%3Anepse"), "INDEX:nepse")
        self.assertEqual(_norm("INDEX:nepse"), "INDEX:nepse")
        self.assertEqual(_norm("NABIL"), "NABIL")
