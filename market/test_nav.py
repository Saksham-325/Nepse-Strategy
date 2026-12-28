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
        for label in ['Charts','Daily Footprint','Broker Zone','IPO Strategy','Breakout','Future Boom','Predictions','Case Studies','Portfolio WACC']:
            self.assertIn(label,menu)
        for label in ['Scanner','AI Signals','Fake-Flow']:
            self.assertNotIn(label,menu)
        self.assertNotIn('Fake-Flow',h)
        self.assertIn('id="navToggle"',h); self.assertIn('aria-controls="navMenu"',h)
        self.assertIn('class="active"',main)  # dashboard active in visible bar
        for css in ['.nav-toggle{display:inline-flex','@media(max-width:900px)','@media(max-width:700px)','@media(max-width:480px)','.nav-menu.open{display:flex}','position:sticky']:
            self.assertIn(css,h)
    def test_premium_services_nav_goes_to_cards_not_near_low(self):
        r=self.client.get(reverse('dashboard')); h=r.content.decode()
        self.assertIn('href="/#premium-services"',h)
        self.assertIn('id="premium-services"',h)
        # premium nav links must not point at near-1y-low page
        import re
        for m in re.finditer(r'href="([^"]+)"[^>]*>Premium Services</a>',h):
            self.assertEqual(m.group(1),'/#premium-services')
    def test_fake_flow_removed_redirects_home(self):
        r=self.client.get(reverse('fake_flow'))
        self.assertEqual(r.status_code,302); self.assertEqual(r.url,reverse('dashboard'))
