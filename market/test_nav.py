from django.test import TestCase
from django.urls import reverse

class NavTests(TestCase):
    def test_nav_links_hamburger_active(self):
        r=self.client.get(reverse('dashboard'))
        self.assertEqual(r.status_code,200)
        for label in ['Dashboard','Market','Premium Services','Scanner','Charts','Daily Footprint','Broker Zone','Fake-Flow','IPO Strategy','Breakout','Future Boom','AI Signals','News &amp; Events','Case Studies','Predictions','Portfolio WACC','All Stocks']:
            self.assertContains(r,label)
        self.assertContains(r,'id="navToggle"')
        self.assertContains(r,'aria-expanded="false"')
        self.assertContains(r,'nav-group-label')
        self.assertContains(r,'class="active"')  # dashboard active
        self.assertContains(r,'@media(max-width:1150px)')
