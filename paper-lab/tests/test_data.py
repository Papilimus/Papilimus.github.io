import os
import tempfile
import unittest

from paperlab.data import InputError, load_bars
from tests.helpers import COLUMNS, FIXTURE, make_rows, write_csv


class LoadBarsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "in.csv")

    def tearDown(self):
        self.tmp.cleanup()

    def load(self, rows, columns=COLUMNS, symbol="TST"):
        write_csv(self.path, rows, columns)
        return load_bars(self.path, symbol)

    def assertRejected(self, rows, fragment, columns=COLUMNS):
        with self.assertRaises(InputError) as cm:
            self.load(rows, columns)
        self.assertIn(fragment, str(cm.exception))

    def test_bundled_fixture_is_valid(self):
        bars = load_bars(FIXTURE, "DEMO")
        self.assertEqual(len(bars), 10)

    def test_valid_rows_load(self):
        self.assertEqual(len(self.load(make_rows(["10", "11"]))), 2)

    def test_missing_column(self):
        self.assertRejected(make_rows(["10"]), "missing column", COLUMNS[:-1])

    def test_missing_value_is_not_filled_in(self):
        rows = make_rows(["10", "11"])
        rows[1]["close"] = ""
        self.assertRejected(rows, "missing value for close")

    def test_duplicate_bar(self):
        rows = make_rows(["10", "11"])
        self.assertRejected([rows[0], rows[1], dict(rows[1])], "duplicate")

    def test_out_of_order(self):
        rows = make_rows(["10", "11", "12"])
        self.assertRejected([rows[0], rows[2], rows[1]], "out of order")

    def test_overlapping_bars(self):
        rows = make_rows(["10", "11"])
        rows[1]["open_time"] = "2026-02-02T20:00:00Z"   # before bar 1 closes
        rows[1]["close_time"] = "2026-02-03T21:00:00Z"
        self.assertRejected(rows, "out of order or overlaps")

    def test_available_before_close_is_a_future_leak(self):
        rows = make_rows(["10"])
        rows[0]["available_time"] = "2026-02-02T20:00:00Z"
        self.assertRejected(rows, "future leak")

    def test_open_after_close(self):
        rows = make_rows(["10"])
        rows[0]["close_time"] = rows[0]["open_time"]
        self.assertRejected(rows, "open_time must be before close_time")

    def test_timestamp_must_be_utc(self):
        rows = make_rows(["10"])
        rows[0]["open_time"] = "2026-02-02T14:30:00+02:00"
        self.assertRejected(rows, "must be UTC")

    def test_timestamp_without_zone(self):
        rows = make_rows(["10"])
        rows[0]["open_time"] = "2026-02-02T14:30:00"
        self.assertRejected(rows, "must be UTC")

    def test_garbage_timestamp(self):
        rows = make_rows(["10"])
        rows[0]["close_time"] = "yesterday"
        self.assertRejected(rows, "bad timestamp")

    def test_bad_number(self):
        rows = make_rows(["10"])
        rows[0]["open"] = "ten"
        self.assertRejected(rows, "not a number")

    def test_nan_and_infinity(self):
        for bad in ("nan", "inf", "-Infinity"):
            rows = make_rows(["10"])
            rows[0]["high"] = bad
            with self.assertRaises(InputError):
                self.load(rows)

    def test_non_positive_price(self):
        rows = make_rows(["10"])
        rows[0]["low"] = "0"
        self.assertRejected(rows, "positive")

    def test_ohlc_out_of_range(self):
        rows = make_rows(["10"])
        rows[0]["close"] = "99"   # above high
        self.assertRejected(rows, "OHLC")

    def test_wrong_symbol(self):
        rows = make_rows(["10"], symbol="OTHER")
        self.assertRejected(rows, "does not match --symbol")

    def test_empty_file(self):
        self.assertRejected([], "no bars")

    def test_missing_file(self):
        with self.assertRaises(InputError):
            load_bars(os.path.join(self.tmp.name, "nope.csv"), "TST")


if __name__ == "__main__":
    unittest.main()
