from django.test import SimpleTestCase
from market.footprint_sync import summarise_rows

def rows(prices_qtys):
    return [(str(i+1), i+1, q, p) for i,(p,q) in enumerate(prices_qtys)]

class DeltaTests(SimpleTestCase):
    def test_red_candle_negative_delta(self):
        # Falling price, heavy repeats at same (round) price.
        s = summarise_rows(rows([(1300,100),(1300,500),(1299,400),
                                 (1299,900),(1298,300),(1298,800)]))
        self.assertLess(s["delta"], 0)
    def test_zero_tick_carries_sell(self):
        s = summarise_rows(rows([(100,10),(99,10),(99,1000)]))
        self.assertLess(s["delta"], -900)
    def test_zero_tick_carries_buy(self):
        s = summarise_rows(rows([(100,10),(101,10),(101,1000)]))
        self.assertGreater(s["delta"], 900)
    def test_first_trade_neutral_not_buy(self):
        s = summarise_rows(rows([(100,1000)]))
        self.assertEqual(s["delta"], 0)
    def test_date_seq_contract_order(self):
        # Shuffled, ids share first digit group (date): full key orders.
        r = [("2026-12-28-0003",3,100,98),("2026-12-28-0001",1,100,100),
             ("2026-12-28-0002",2,100,99)]
        self.assertLess(summarise_rows(r)["delta"], 0)
    def test_green_candle_positive(self):
        s = summarise_rows(rows([(100,100),(101,400),(101,900),(102,300)]))
        self.assertGreater(s["delta"], 0)
