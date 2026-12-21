"""Signal, risk gate and execution, each tested on its own."""

import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from paperlab.data import Bar
from paperlab.execution import (FILLED, MISSED_LATE, REJECTED_CASH, REJECTED_SHARES,
                                fill_price, try_fill)
from paperlab.risk import Config, State, check
from paperlab.signal import propose, visible_bars

T0 = datetime(2026, 3, 2, 14, 30, tzinfo=timezone.utc)


def bar(close, open_=None, day=0, delay_min=5):
    ot = T0 + timedelta(days=day)
    ct = ot + timedelta(hours=6, minutes=30)
    o = D(str(open_ if open_ is not None else close))
    c = D(str(close))
    return Bar("TST", ot, ct, ct + timedelta(minutes=delay_min), o,
               max(o, c) + 1, min(o, c) - 1, c)


class SignalTest(unittest.TestCase):
    def test_first_bar_gives_no_signal(self):
        self.assertIsNone(propose([bar(10)]))

    def test_up_close_holds_one(self):
        self.assertEqual(propose([bar(10), bar(11, day=1)]).target_shares, 1)

    def test_equal_close_stays_in_cash(self):
        self.assertEqual(propose([bar(10), bar(10, day=1)]).target_shares, 0)

    def test_down_close_stays_in_cash(self):
        self.assertEqual(propose([bar(10), bar(9, day=1)]).target_shares, 0)

    def test_visible_bars_hides_data_not_yet_available(self):
        late = bar(11, day=1, delay_min=60 * 24 * 3)
        b2 = bar(12, day=2)
        self.assertEqual(visible_bars([bar(10), late, b2], b2.available_time),
                         [bar(10), b2])


class RiskGateTest(unittest.TestCase):
    cfg = Config()

    def test_entry_approved(self):
        v = check(1, State(D("1000"), 0), bar(100), self.cfg)
        self.assertTrue(v.approved)
        self.assertEqual(v.order_qty, 1)

    def test_already_at_target(self):
        v = check(1, State(D("900"), 1), bar(100), self.cfg)
        self.assertEqual((v.approved, v.order_qty), (True, 0))

    def test_exit_allowed_even_with_stale_data_and_no_cash(self):
        stale = bar(100, delay_min=600)
        v = check(0, State(D("0"), 1), stale, self.cfg)
        self.assertEqual((v.approved, v.order_qty), (True, -1))

    def test_veto_above_max_position(self):
        v = check(2, State(D("1000"), 0), bar(100), self.cfg)
        self.assertFalse(v.approved)
        self.assertIn("max position", v.reason)

    def test_veto_stale_data(self):
        v = check(1, State(D("1000"), 0), bar(100, delay_min=61), self.cfg)
        self.assertFalse(v.approved)
        self.assertIn("stale", v.reason)

    def test_veto_insufficient_cash_includes_fee_and_slippage(self):
        # 100 * 1.001 + 1 fee = 101.10 > 101.09
        v = check(1, State(D("101.09"), 0), bar(100), Config(max_exposure_fraction=D("1")))
        self.assertFalse(v.approved)
        self.assertIn("insufficient cash", v.reason)
        v = check(1, State(D("101.10"), 0), bar(100), Config(max_exposure_fraction=D("1")))
        self.assertTrue(v.approved)

    def test_veto_exposure_cap(self):
        v = check(1, State(D("150"), 0), bar(100), self.cfg)
        self.assertFalse(v.approved)
        self.assertIn("exposure", v.reason)

    def test_veto_invalid_state(self):
        v = check(1, State(D("-1"), 0), bar(100), self.cfg)
        self.assertFalse(v.approved)
        self.assertIn("invalid state", v.reason)

    def test_same_inputs_same_verdict(self):
        args = (1, State(D("150"), 0), bar(100), self.cfg)
        self.assertEqual({check(*args) for _ in range(20)}, {check(*args)})


class ConfigTest(unittest.TestCase):
    def test_digest_is_stable_and_sensitive(self):
        self.assertEqual(Config().digest(), Config().digest())
        self.assertNotEqual(Config().digest(), Config(fee_per_trade=D("2")).digest())

    def test_round_trip(self):
        c = Config(fee_per_trade=D("0.5"))
        self.assertEqual(Config.from_dict(c.to_dict()), c)

    def test_rejects_bad_values(self):
        for bad in ({"fee_per_trade": "-1"}, {"slippage_bps": "-5"},
                    {"max_exposure_fraction": "1.5"}, {"max_exposure_fraction": "0"},
                    {"starting_cash": "0"}, {"max_position_shares": -1},
                    {"no_such_key": 1}):
            with self.assertRaises(ValueError, msg=str(bad)):
                Config.from_dict(bad)

    def test_rejects_float_money(self):
        with self.assertRaises(TypeError):
            Config.from_dict({"fee_per_trade": 0.1})


class ExecutionTest(unittest.TestCase):
    cfg = Config()

    def test_buy_pays_slippage_and_fee(self):
        nxt = bar(101, open_=100, day=1)
        r = try_fill(1, T0, nxt, State(D("1000"), 0), self.cfg)
        self.assertEqual(r.status, FILLED)
        self.assertEqual(r.price, D("100.1000"))
        self.assertEqual(r.cash_after, D("898.9000"))
        self.assertEqual(r.shares_after, 1)

    def test_sell_receives_less(self):
        nxt = bar(101, open_=100, day=1)
        r = try_fill(-1, T0, nxt, State(D("0"), 1), self.cfg)
        self.assertEqual(r.price, D("99.9000"))
        self.assertEqual(r.cash_after, D("98.9000"))
        self.assertEqual(r.shares_after, 0)

    def test_price_rounding_is_half_up_to_4dp(self):
        self.assertEqual(fill_price(D("101.65"), 1, self.cfg), D("101.7517"))

    def test_late_decision_is_missed_not_backdated(self):
        nxt = bar(101, day=1)
        late_decision = nxt.open_time + timedelta(seconds=1)
        r = try_fill(1, late_decision, nxt, State(D("1000"), 0), self.cfg)
        self.assertEqual(r.status, MISSED_LATE)
        self.assertIsNone(r.price)

    def test_gap_up_without_cash_is_rejected(self):
        nxt = bar(150, open_=150, day=1)
        r = try_fill(1, T0, nxt, State(D("120"), 0), self.cfg)
        self.assertEqual(r.status, REJECTED_CASH)

    def test_cannot_sell_shares_not_held(self):
        r = try_fill(-1, T0, bar(100, day=1), State(D("0"), 0), self.cfg)
        self.assertEqual(r.status, REJECTED_SHARES)


if __name__ == "__main__":
    unittest.main()
