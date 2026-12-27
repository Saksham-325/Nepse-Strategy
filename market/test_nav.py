from django.test import TestCase
from django.urls import reverse
class NavTests(TestCase):
    def test_visible5_and_hamburger_menu(self):
        r=self.client.get(reverse('dashboard')); self.assertEqual(r.status_code,200)
        h=r.content.decode()
        main=h.split('class="nav-main"')[1].split('</div>')[0]
        for label in ['Dashboard','Market','Premium Services','All Stocks','News &amp; Events']:
            self.assertIn(label,main)
        for label in ['Scanner','Charts','Daily Footprint','Broker Zone','IPO Strategy','Breakout','AI Signals','Portfolio WACC']:
            self.assertNotIn(label,main)
        menu=h.split('class="nav-menu"')[1].split('</nav>')[0]
        for label in ['Charts','Daily Footprint','Broker Zone','Fake-Flow','IPO Strategy','Breakout','Future Boom','Predictions','Case Studies','Portfolio WACC']:
            self.assertIn(label,menu)
        for label in ['Scanner','AI Signals']:
            self.assertNotIn(label,menu)
        self.assertIn('id="navToggle"',h); self.assertIn('aria-controls="navMenu"',h)
        self.assertIn('class="active"',main)  # dashboard active in visible bar
        for css in ['.nav-toggle{display:inline-flex','@media(max-width:900px)','@media(max-width:700px)','@media(max-width:480px)','.nav-menu.open{display:flex}','position:sticky']:
            self.assertIn(css,h)
