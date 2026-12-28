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
        # Net buy/sell % label: not market volume, side-specific sublabel
        self.assertIn("Net buy/sell %", html)
        self.assertIn("of top broker qty, not market volume", html)
        self.assertIn("net sell %", html)
        self.assertNotIn("Accum %", html)
        self.assertIn("NOT 97% of total market", html)


class BrokerAccumAuditTests(TestCase):
    def test_net_recomputed_not_stored(self):
        make_stock("ACCUM", 4000)
        # Corrupt every stored net; buy - sell must still win.
        BrokerDailySummary.objects.all().update(net_quantity=-9999)
        rows = {r["symbol"]: r for r in compute_window(20)["rows"]}
        self.assertEqual(rows["ACCUM"]["top_buyer"]["net"], 80000)
        self.assertEqual(rows["ACCUM"]["top_buyer"]["persistence"], 100.0)

    def test_official_volume_denominator_and_coverage_flag(self):
        make_stock("DISTR", -4000, price_step="1")
        rows = {r["symbol"]: r for r in compute_window(20)["rows"]}
        row = rows["DISTR"]
        self.assertEqual(row["total_volume"], 300000)      # official
        self.assertEqual(row["broker_volume"], 220000)     # summaries
        self.assertAlmostEqual(row["volume_coverage"], 73.3, delta=0.1)
        self.assertTrue(row["volume_incomplete"])
        # sell concentration uses official denominator: 80000/300000
        self.assertAlmostEqual(row["sell_concentration"], 26.7, delta=0.1)

    def test_price_context_magnitude_and_missing(self):
        from .broker_accum import _price_context
        self.assertEqual(_price_context("accumulation", 0)[0], 10)
        self.assertIn("Absorption", _price_context("accumulation", 0)[1])
        self.assertEqual(_price_context("accumulation", 5)[0], 8.5)
        self.assertIn("Markup", _price_context("accumulation", 5)[1])
        self.assertLess(_price_context("accumulation", -5)[0], 10)
        self.assertIn("Weakness", _price_context("accumulation", -5)[1])
        self.assertEqual(_price_context("accumulation", None)[0], 0)
        self.assertEqual(_price_context("distribution", 3)[0], 10)
        self.assertIn("into strength",
                      _price_context("distribution", 3)[1])
        self.assertGreater(_price_context("distribution", -5)[0], 7)
        self.assertEqual(_price_context("distribution", None)[0], 0)
        # magnitude matters: bigger markup earns fewer T points
        self.assertGreater(_price_context("accumulation", 3)[0],
                           _price_context("accumulation", 9)[0])

    def test_ranking_by_selected_side(self):
        from .broker_accum import SNAPSHOT_KEY
        from .broker_zone import _summary_fingerprint
        from .models import PrecomputedSnapshot

        def row(symbol, accum, distrib):
            parts = {"c": 45, "p": 35, "d": 10, "t": 10,
                     "t_label": "Absorption", "capped": False,
                     "total": accum}
            return {"symbol": symbol, "name": symbol, "sector": "",
                    "label": "Strong accumulation", "tone": "positive",
                    "action": "Watch", "reasons": [], "score": distrib,
                    "score_side": "distribution",
                    "score_label": "Distribution score",
                    "score_parts": parts, "accum_parts": parts,
                    "distrib_parts": parts, "accum_score": accum,
                    "distrib_score": distrib, "buy_concentration": 30,
                    "sell_concentration": 10, "total_volume": 100000,
                    "price_return": 0, "latest_close": 100,
                    "volume_ratio": 1, "broker_count": 5,
                    "top_buyer": None, "top_seller": None,
                    "volume_coverage": 100, "volume_incomplete": False,
                    "same_broker_both_sides": [],
                    "buy_group_persistence": {"net_days": 20,
                                              "market_days": 20,
                                              "percent": 100},
                    "sell_group_persistence": {"net_days": 0,
                                               "market_days": 20,
                                               "percent": 0}}
        payload = {"windows": {str(d): {
            "days": d, "days_available": 20, "latest_date": "2026-12-23",
            "rows": [row("LOWACC", 80, 99), row("HIGHACC", 90, 10)],
            "counts": {"accumulation": 2, "distribution": 0,
                       "caution": 0, "total": 2}}
            for d in (1, 5, 10, 20, 30)}}
        PrecomputedSnapshot.objects.create(
            key=SNAPSHOT_KEY, fingerprint=_summary_fingerprint(),
            payload=payload)
        html = self.client.get(
            reverse("broker_zone"),
            {"ad_days": 20, "ad_filter": "accumulation"}).content.decode()
        self.assertLess(html.index("HIGHACC"), html.index("LOWACC"))
        self.assertIn("Accumulation score", html)
        self.assertIn("Distribution score", html)

    def test_rnli_like_two_sided_labelled_both_brokers(self):
        company = Company.objects.create(symbol="RNLI", name="RNLI Co",
                                         sector="Life Insurance")
        start = date(2026, 11, 26)

        def broker(code):
            return Broker.objects.create(code=code, name=f"{code} Firm")

        def add(br, day, buy, sell):
            BrokerDailySummary.objects.create(
                company=company, broker=br, date=start + timedelta(days=day),
                buy_quantity=buy, sell_quantity=sell,
                net_quantity=buy - sell,
                buy_amount=Decimal(buy * 440),
                sell_amount=Decimal(sell * 440),
                net_amount=Decimal((buy - sell) * 440),
                buy_trades=10, sell_trades=10)

        top_buyer, top_seller = broker("20"), broker("50")
        b2, b3, s2, s3, both = (broker("B2"), broker("B3"), broker("S2"),
                                broker("S3"), broker("X9"))
        small = [broker(f"SM{i}") for i in range(10)]
        filler = [broker(f"F{i}") for i in range(10)]
        for day in range(20):
            close = Decimal("445") - Decimal("0.1") * day
            DailyPrice.objects.create(
                company=company, date=start + timedelta(days=day),
                open=close, high=close + 2, low=close - 2, close=close,
                volume=19923)
            if day < 13:
                add(top_buyer, day, 5150, 4)
            if day < 19:
                add(top_seller, day, 100, 6147)
            add(b2, day, 2100, 97)
            add(b3, day, 1400, 44)
            add(s2, day, 100, 2155)
            add(s3, day, 100, 1174)
            add(both, day, 2500, 2500)  # same broker large both sides
            for br in small:
                add(br, day, 500, 283)
            for br in filler:
                add(br, day, 528, 528)

        rows = {r["symbol"]: r for r in compute_window(20)["rows"]}
        row = rows["RNLI"]
        self.assertEqual(row["tone"], "warning")
        self.assertAlmostEqual(row["buy_concentration"], 33.6, delta=0.3)
        self.assertAlmostEqual(row["sell_concentration"], 44.5, delta=0.3)
        # Score is the distribution side's, and is labelled as such.
        self.assertEqual(row["score_side"], "distribution")
        self.assertEqual(row["score_label"], "Distribution score")
        self.assertEqual(row["score"], row["distrib_score"])
        self.assertGreater(row["distrib_score"], row["accum_score"])
        self.assertEqual(row["score_parts"]["c"], 45)
        self.assertEqual(row["score_parts"]["d"], 10)
        self.assertEqual(row["score_parts"]["t"], 7)  # flat price
        # Both brokers shown with net/persistence detail.
        self.assertEqual(row["top_buyer"]["code"], "20")
        self.assertEqual(row["top_seller"]["code"], "50")
        self.assertEqual(
            (row["top_buyer"]["net_days"], row["top_buyer"]["traded_days"],
             row["top_buyer"]["market_days"]), (13, 13, 20))
        self.assertEqual(
            (row["top_seller"]["net_days"], row["top_seller"]["traded_days"],
             row["top_seller"]["market_days"]), (19, 19, 20))
        self.assertEqual(row["buy_group_persistence"]["net_days"], 20)
        self.assertEqual(row["sell_group_persistence"]["net_days"], 20)
        self.assertIn("X9", [b["code"]
                             for b in row["same_broker_both_sides"]])

        html = self.client.get(reverse("broker_zone"),
                               {"ad_days": 20}).content.decode()
        self.assertIn("Distribution score", html)
        self.assertIn("Accumulation score", html)
        self.assertIn("Top buyer:", html)
        self.assertIn("Top seller:", html)
        self.assertIn("C 45", html)
        self.assertIn("net /", html)
        self.assertIn("Same broker both sides: X9", html)


class BrokerZoneFix4Tests(TestCase):
    def test_one_day_never_strong_and_uses_per_change(self):
        make_stock("ONEDAY", 4000, days=1)
        DailyPrice.objects.filter(company__symbol="ONEDAY").update(
            per_change=Decimal("-4.00"))
        rows = {r["symbol"]: r for r in compute_window(1)["rows"]}
        self.assertIn("ONEDAY", rows)
        self.assertNotIn("Strong", rows["ONEDAY"]["label"])
        self.assertEqual(rows["ONEDAY"]["price_return"], -4.0)

    def test_adjusted_return_ignores_bonus_drop(self):
        make_stock("BONUS", 4000, days=5)
        prices = list(DailyPrice.objects.filter(
            company__symbol="BONUS").order_by("date"))
        for i, p in enumerate(prices):
            p.per_change = Decimal("0")
            if i == 4:  # bonus day: raw close halves, official change 0
                p.close = Decimal("50")
            p.save()
        rows = {r["symbol"]: r for r in compute_window(5)["rows"]}
        self.assertEqual(rows["BONUS"]["price_return"], 0.0)

    def test_top_search_section_simplified(self):
        make_stock("ACCUM", 4000)
        html = self.client.get(reverse("broker_zone")).content.decode()
        self.assertNotIn("Search a stock. Get the broker verdict.", html)
        self.assertNotIn("Start with one stock", html)
        self.assertIn("Search stock symbol", html)
        self.assertIn("30D", html)

    def test_window_selectors_labelled_and_synced(self):
        make_stock("ACCUM", 4000)
        # Default: Stock Agent 30D, ranking follows it (was 1D/20D mismatch).
        html = self.client.get(reverse("broker_zone")).content.decode()
        self.assertIn("Stock Agent window", html)
        self.assertIn("Ranking window", html)
        self.assertIn("For the searched stock only (1–300D)", html)
        self.assertIn("all-stocks Accumulation / Distribution ranking only (1–30D)", html)
        self.assertIn("Broker Accumulation / Distribution — 30D", html)
        # Shared window syncs both selectors.
        html = self.client.get(reverse("broker_zone"),
                               {"days": 10}).content.decode()
        self.assertIn("Broker Accumulation / Distribution — 10D", html)
        # Agent-only window (100D) keeps ranking at a valid 1-30D window.
        html = self.client.get(reverse("broker_zone"),
                               {"days": 100}).content.decode()
        self.assertIn("Broker Accumulation / Distribution — 20D", html)
        # Explicit ranking window still respected.
        html = self.client.get(reverse("broker_zone"),
                               {"days": 30, "ad_days": 5}).content.decode()
        self.assertIn("Broker Accumulation / Distribution — 5D", html)


class BrokerCountMatchTests(TestCase):
    def test_counts_match_stored_rows_beyond_old_cap(self):
        # 130 two-sided (high score) + 6 accumulation (lower score):
        # old rows[:120] cap hid accumulation rows while card said 6.
        d = date(2026, 12, 23)
        buyer = Broker.objects.create(code="CB", name="Count Buyer")
        seller = Broker.objects.create(code="CS", name="Count Seller")
        fillers = [Broker.objects.create(code=f"CF{i}", name=f"Filler {i}")
                   for i in range(10)]
        def stock(symbol, buy_net, sell_net):
            c = Company.objects.create(symbol=symbol, name=f"{symbol} Co",
                                       sector="Hydro")
            DailyPrice.objects.create(company=c, date=d, open=100, high=102,
                                      low=98, close=100, volume=10000,
                                      per_change=Decimal("0"))
            entries = [(buyer, buy_net), (seller, sell_net)] + [
                (f, (-buy_net - sell_net) // 10) for f in fillers]
            for broker, net in entries:
                buy_q = 5000 + max(net, 0)
                sell_q = buy_q - net
                BrokerDailySummary.objects.create(
                    company=c, broker=broker, date=d, buy_quantity=buy_q,
                    sell_quantity=sell_q, net_quantity=net,
                    buy_amount=Decimal(buy_q * 100),
                    sell_amount=Decimal(sell_q * 100),
                    net_amount=Decimal(net * 100), buy_trades=10,
                    sell_trades=10)
        for i in range(130):
            stock(f"CAUT{i:03d}", 3000, -3000)   # two-sided 30%/30%
        for i in range(6):
            stock(f"ACCM{i}", 2600, -1000)       # accumulation 26% vs 10%
        result = compute_window(1)
        self.assertEqual(result["counts"]["total"], len(result["rows"]))
        self.assertEqual(result["counts"]["accumulation"], 6)
        visible = [r for r in result["rows"] if r["tone"] == "positive"]
        self.assertEqual(len(visible), result["counts"]["accumulation"])
        # Page filter shows all 6 accumulation stocks, with showing text.
        resp = self.client.get(reverse("broker_zone"),
                               {"ad_days": 1, "ad_filter": "accumulation"})
        self.assertEqual(resp.status_code, 200)
        for i in range(6):
            self.assertContains(resp, f"ACCM{i}")
        self.assertContains(resp, "of 6 stocks in this filter")
