from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from .charts import big_candle_markers, chart_signal, delta_estimate, support_resistance
from .models import Company, DailyPrice


class ChartsSectionTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            symbol="HDL", name="Himalayan Distillery Limited",
            sector="Manufacturing And Processing",
        )
        start = date(2026, 1, 1)
        for i in range(80):
            close = Decimal("1000") + Decimal(i % 10)
            DailyPrice.objects.create(
                company=self.company, date=start + timedelta(days=i),
                open=close - 5, high=close + 10, low=close - 10,
                close=close, volume=10000,
            )

    def test_charts_home_loads_and_lists_stock(self):
        response = self.client.get(reverse("charts_home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Charts")
        self.assertContains(response, "HDL")

    def test_charts_home_search(self):
        response = self.client.get(reverse("charts_home"), {"q": "Himalayan"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "HDL")

    def test_chart_detail_loads_with_signal_and_footprint_shell(self):
        response = self.client.get(reverse("chart_detail", args=["HDL"]))
        self.assertEqual(response.status_code, 200)
        # Alex removed the Signal section and the Market Overview
        # table below the chart; footprint lives ON the chart.
        self.assertNotContains(response, "<h2>Signal</h2>")
        self.assertNotContains(response, "Market Overview")
        self.assertContains(response, "Order Flow (Floorsheet)")
        self.assertContains(response, "will appear here after the")

    def test_chart_detail_unknown_symbol_404(self):
        response = self.client.get(reverse("chart_detail", args=["NOPE"]))
        self.assertEqual(response.status_code, 404)

    def test_nav_has_charts_link(self):
        response = self.client.get(reverse("charts_home"))
        self.assertContains(response, reverse("charts_home"))


class ChartAnalysisUnitTests(TestCase):
    def test_delta_estimate_close_at_high_is_all_buyers(self):
        candle = {"open": 100, "high": 110, "low": 90, "close": 110, "volume": 1}
        self.assertEqual(delta_estimate(candle), 100.0)

    def test_signal_no_data_is_graceful(self):
        result = chart_signal([], [], [])
        self.assertEqual(result["signal"], "No Data")

    def test_support_resistance_short_history(self):
        self.assertEqual(support_resistance([]), ([], []))

    def test_downtrend_still_has_support(self):
        # KHPL-like: steady fall, recent lows are not confirmed pivots.
        candles = []
        price = 1000.0
        for i in range(80):
            price -= 5
            candles.append({"open": price + 4, "high": price + 6,
                            "low": price - 2, "close": price, "volume": 100})
        supports, resistances = support_resistance(candles)
        self.assertTrue(supports)
        self.assertLess(supports[0]["price"], candles[-1]["close"])
        self.assertTrue(resistances)

    def test_chart_template_draws_support_line_in_range(self):
        from django.template.loader import get_template
        src = get_template("market/chart_detail.html").template.source
        self.assertIn("autoscaleInfoProvider", src)
        self.assertIn("lineWidth: 3", src)
        self.assertIn('"Support "', src)


class BigCandleMarkerTests(TestCase):
    def test_markers_only_recent_and_capped(self):
        start = date(2025, 1, 1)
        candles = []
        for i in range(300):
            candles.append({
                "date": start + timedelta(days=i), "open": 100.0,
                "high": 104.0, "low": 99.0, "close": 103.0,
                "volume": 10000 + i * 1000,
            })
        markers = big_candle_markers(candles)
        self.assertLessEqual(len(markers), 12)
        self.assertTrue(all(m["index"] >= 300 - 90 for m in markers))


class FootprintClickTests(TestCase):
    def setUp(self):
        from .models import Broker, FloorsheetContract
        self.company = Company.objects.create(
            symbol="HDL", name="Himalayan Distillery Limited",
            sector="Manufacturing And Processing")
        self.day = date(2026, 12, 23)
        DailyPrice.objects.create(
            company=self.company, date=self.day, open=Decimal("1305"),
            high=Decimal("1305"), low=Decimal("1300"),
            close=Decimal("1303"), volume=22716)
        buyer = Broker.objects.create(code="1", name="Buyer Broker")
        seller = Broker.objects.create(code="2", name="Seller Broker")
        # Tick rule: 1300 (< open 1305) selling, 1300 carry selling,
        # 1303 buying, 1301 selling, 1303 buying.
        for rate, qty in [(1300, 100), (1300, 50), (1303, 200),
                          (1301, 80), (1303, 300)]:
            FloorsheetContract.objects.create(
                company=self.company, date=self.day, buyer_broker=buyer,
                seller_broker=seller, quantity=qty, rate=Decimal(rate))

    def test_aggregate_footprint_tick_rule(self):
        from .charts import aggregate_footprint
        rows = aggregate_footprint(
            [(1300, 100), (1300, 50), (1303, 200), (1301, 80), (1303, 300)],
            day_open=1305)
        by_rate = {r["rate"]: r for r in rows}
        self.assertEqual([r["rate"] for r in rows], [1303.0, 1301.0, 1300.0])
        self.assertEqual(by_rate[1300.0]["selling_qty"], 150)
        self.assertEqual(by_rate[1303.0]["buying_qty"], 500)
        self.assertEqual(by_rate[1301.0]["selling_qty"], 80)

    def test_footprint_api_with_data(self):
        url = reverse("footprint_api", args=["HDL"])
        response = self.client.get(url, {"date": "2026-12-23"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["total_buying"], 500)
        self.assertEqual(data["total_selling"], 230)
        self.assertEqual(data["delta"], 270)
        self.assertEqual(len(data["levels"]), 3)
        self.assertEqual(data["candle"]["open"], 1305.0)
        self.assertEqual(data["candle"]["high"], 1305.0)
        self.assertEqual(data["candle"]["low"], 1300.0)
        self.assertEqual(data["candle"]["close"], 1303.0)
        self.assertFalse(data["candle"]["green"])

    def test_footprint_api_empty_day_honest(self):
        url = reverse("footprint_api", args=["HDL"])
        response = self.client.get(url, {"date": "2026-12-22"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["levels"], [])
        self.assertIn("No floorsheet data", data["message"])

    def test_footprint_api_no_date_uses_latest_contract_date(self):
        # Latest candle (Dec 24) has NO contracts; auto-load must
        # fall back to Dec 23, the latest date WITH contract data,
        # instead of showing an empty panel.
        DailyPrice.objects.create(
            company=self.company, date=date(2026, 12, 24),
            open=Decimal("1303"), high=Decimal("1310"),
            low=Decimal("1295"), close=Decimal("1308"), volume=15000)
        url = reverse("footprint_api", args=["HDL"])
        data = self.client.get(url).json()
        self.assertEqual(data["date"], "2026-12-23")
        self.assertEqual(len(data["levels"]), 3)
        self.assertEqual(data["total_buying"], 500)

    def test_chart_page_contains_footprint_panel(self):
        response = self.client.get(reverse("chart_detail", args=["HDL"]))
        self.assertContains(response, "footprint-panel")
        self.assertContains(response, "Click any candle")
        self.assertContains(response, "candleSvg")
        self.assertContains(response, "SELLING")
        # Panel stays small and clear of the chart price axis.
        self.assertContains(response, "right:76px")
        self.assertContains(response, "width:300px")
        self.assertContains(response, "max-height:364px")
        self.assertContains(response, "fp-toggle")


class CandlesApiLightTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            symbol="SMTH", name="Smooth Test", sector="Others")
        start = date(2024, 1, 1)
        DailyPrice.objects.bulk_create([
            DailyPrice(company=self.company, date=start + timedelta(days=i),
                       open=100, high=110, low=90, close=105, volume=1000)
            for i in range(800)
        ])

    def test_light_mode_caps_candles_and_skips_indicators(self):
        response = self.client.get(
            reverse("candles_api", args=["SMTH"]),
            {"timeframe": "daily", "limit": 500, "light": "1"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["candles"]), 500)
        self.assertNotIn("indicators", data)
        self.assertNotIn("strategy", data)

    def test_light_mode_hard_cap_500(self):
        response = self.client.get(
            reverse("candles_api", args=["SMTH"]),
            {"timeframe": "daily", "limit": 5000, "light": "1"})
        self.assertEqual(len(response.json()["candles"]), 500)

    def test_chart_page_uses_normal_crosshair_and_light_api(self):
        response = self.client.get(reverse("chart_detail", args=["SMTH"]))
        self.assertContains(response, "CrosshairMode.Normal")
        self.assertContains(response, "light=1")

    def test_chart_date_axis_shows_day_and_month(self):
        response = self.client.get(reverse("chart_detail", args=["SMTH"]))
        # Bottom axis formatter: day + month, e.g. "23 Dec".
        self.assertContains(response, "tickMarkFormatter")
        self.assertContains(response, "MONTHS[p.month - 1]")
        self.assertContains(response, "timeVisible: false")
        self.assertContains(response, "secondsVisible: false")
        # Crosshair label: full date, e.g. "23 Dec 2026".
        self.assertContains(response, "crosshairDateFormatter")
        self.assertContains(response, 'dateFormat: "dd MMM yyyy"')
        # Readable axis text on the dark theme.
        self.assertContains(response, "fontSize: 12")
        # Candles API sends "YYYY-MM-DD" strings: formatter must parse
        # them (string * 1000 gave "undefined NaN" on the axis) and
        # fall back to "" instead of ever rendering NaN/undefined.
        self.assertContains(response, 'typeof time === "string"')
        self.assertContains(response, "if (!p) return")
        # Full Screen button + resize handling.
        self.assertContains(response, "Full Screen")
        self.assertContains(response, "requestFullscreen")
        self.assertContains(response, "fullscreenchange")
        # Date labels must not clip at the bottom edge: wrapper keeps
        # 28px padding under the chart, chart height includes axis
        # room, fullscreen subtracts the same 28px.
        self.assertContains(response, "padding-bottom:36px")
        self.assertContains(response, "overflow:visible")
        self.assertContains(response, "height:580px")
        self.assertContains(response, "window.innerHeight - 64")
        self.assertContains(response, "autoSize: true")
        self.assertContains(response, "minimumHeight: 44")


class FootprintOverviewPanelTests(TestCase):
    def setUp(self):
        from .models import Broker, FloorsheetContract
        self.company = Company.objects.create(
            symbol="HDL", name="Himalayan Distillery Limited",
            sector="Manufacturing And Processing")
        buyer = Broker.objects.create(code="1", name="Buyer Broker")
        seller = Broker.objects.create(code="2", name="Seller Broker")
        # 12 contract days; overview must show only the latest 10.
        for offset in range(12):
            day = date(2026, 12, 1) + timedelta(days=offset)
            DailyPrice.objects.create(
                company=self.company, date=day, open=Decimal("100"),
                high=Decimal("110"), low=Decimal("95"),
                close=Decimal("105"), volume=1000)
            for rate, qty in [(98, 100), (105, 300), (102, 50)]:
                FloorsheetContract.objects.create(
                    company=self.company, date=day, buyer_broker=buyer,
                    seller_broker=seller, quantity=qty, rate=Decimal(rate))

    def test_overview_last_10_candles_newest_first(self):
        from .charts import footprint_overview
        rows = footprint_overview(self.company, days=10)
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["date"], date(2026, 12, 12))
        self.assertEqual(rows[-1]["date"], date(2026, 12, 3))
        # Tick rule vs open 100: 98 selling 100, 105 buying 300,
        # 102 selling 50.
        self.assertEqual(rows[0]["buy_qty"], 300)
        self.assertEqual(rows[0]["sell_qty"], 150)
        self.assertEqual(rows[0]["delta"], 150)
        self.assertEqual(rows[0]["poc"], 105.0)
        self.assertEqual(rows[0]["close"], 105.0)

    def test_chart_page_shows_overview_panel_visible(self):
        # Overview table below chart removed at Alex's request; the
        # on-chart footprint panel must be present instead.
        response = self.client.get(reverse("chart_detail", args=["HDL"]))
        self.assertNotContains(response, "Market Overview")
        self.assertNotContains(response, "overview-row")
        self.assertContains(response, "footprint-panel")
        self.assertContains(response, "Order Flow (Floorsheet)")

    def test_overview_empty_without_contracts(self):
        from .charts import footprint_overview
        other = Company.objects.create(symbol="NABIL", name="Nabil Bank")
        self.assertEqual(footprint_overview(other), [])
        response = self.client.get(reverse("chart_detail", args=["NABIL"]))
        self.assertContains(response, "footprint-panel")
        self.assertContains(response, "will appear here after the")
