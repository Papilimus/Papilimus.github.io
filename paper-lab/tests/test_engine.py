"""End-to-end replay behaviour: determinism, resume, crash safety, the pass gate."""

import csv
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal as D

from audit import audit
from paperlab.data import InputError, load_bars
from paperlab.engine import RunError, run
from paperlab.journal import connect
from paperlab.risk import Config
from tests.helpers import FIXTURE, ROOT, dump, make_rows, write_csv


def read_rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class EngineTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def p(self, name):
        return os.path.join(self.tmp.name, name)

    def replay(self, db, bars, symbol="TST", cfg=None, kind="synthetic", source="test",
               **kw):
        conn = connect(db)
        try:
            return run(conn, bars, symbol, cfg or Config(), kind, source, **kw)
        finally:
            conn.close()

    def bars(self, rows, name="in.csv", symbol="TST"):
        return load_bars(write_csv(self.p(name), rows), symbol)

    def assertAuditPasses(self, db):
        lines = []
        self.assertEqual(audit(db, out=lines.append), 0, "\n".join(lines))


class BundledRunTest(EngineTestBase):
    def test_known_result_on_bundled_fixture(self):
        db = self.p("demo.sqlite")
        s = self.replay(db, load_bars(FIXTURE, "DEMO"), symbol="DEMO", source="bundled-fixture")
        self.assertEqual(s.last_seq, 10)
        self.assertEqual(s.statuses, {"filled": 5, "no_order": 4, "no_signal": 1})
        self.assertEqual(s.cash, D("888.9889"))
        self.assertEqual(s.shares, 1)
        self.assertEqual(s.equity, D("993.9889"))
        self.assertAuditPasses(db)

    def test_two_fresh_runs_are_identical(self):
        bars = load_bars(FIXTURE, "DEMO")
        self.replay(self.p("a.sqlite"), bars, symbol="DEMO")
        self.replay(self.p("b.sqlite"), bars, symbol="DEMO")
        self.assertEqual(dump(self.p("a.sqlite")), dump(self.p("b.sqlite")))


class PassGateTest(EngineTestBase):
    """The three conditions from the plan's pass gate."""

    def setUp(self):
        super().setUp()
        self.all_bars = load_bars(FIXTURE, "DEMO")
        self.full = self.p("full.sqlite")
        self.replay(self.full, self.all_bars, symbol="DEMO")

    # Gate 1: rerunning never duplicates fills; a stop resumes from the same point.
    def test_rerun_changes_nothing(self):
        before = dump(self.full)
        s = self.replay(self.full, self.all_bars, symbol="DEMO")
        self.assertEqual(s.bars_processed_now, 0)
        self.assertEqual(dump(self.full), before)

    def test_stop_and_resume_equals_full_run(self):
        db = self.p("resume.sqlite")
        self.replay(db, self.all_bars, symbol="DEMO", stop_after=3)
        self.replay(db, self.all_bars, symbol="DEMO", stop_after=0)
        self.replay(db, self.all_bars, symbol="DEMO", stop_after=4)
        self.replay(db, self.all_bars, symbol="DEMO")
        self.assertEqual(dump(db), dump(self.full))
        self.assertAuditPasses(db)

    def test_one_bar_at_a_time_equals_full_run(self):
        db = self.p("step.sqlite")
        for _ in range(12):
            self.replay(db, self.all_bars, symbol="DEMO", stop_after=1)
        self.assertEqual(dump(db), dump(self.full))

    def test_growing_input_equals_full_run(self):
        db = self.p("grow.sqlite")
        for n in range(1, 11):
            self.replay(db, self.all_bars[:n], symbol="DEMO")
        self.assertEqual(dump(db), dump(self.full))

    def test_exception_mid_bar_rolls_back_whole_bar(self):
        db = self.p("crash.sqlite")

        def boom(seq):
            if seq == 5:
                raise RuntimeError("simulated crash")

        with self.assertRaises(RuntimeError):
            self.replay(db, self.all_bars, symbol="DEMO", _after_bar_hook=boom)
        snap = dump(db)
        self.assertEqual(len(snap["bars"]), 4)
        self.assertEqual(len(snap["decisions"]), 4)
        self.assertEqual(snap["state"][0][3], 4)
        self.assertAuditPasses(db)
        self.replay(db, self.all_bars, symbol="DEMO")
        self.assertEqual(dump(db), dump(self.full))

    def test_process_killed_mid_bar_resumes_cleanly(self):
        db = self.p("killed.sqlite")
        code = (
            "import os, sys\n"
            "sys.path.insert(0, %r)\n"
            "from paperlab.data import load_bars\n"
            "from paperlab.engine import run\n"
            "from paperlab.journal import connect\n"
            "from paperlab.risk import Config\n"
            "def die(seq):\n"
            "    if seq == 7: os._exit(9)\n"
            "run(connect(%r), load_bars(%r, 'DEMO'), 'DEMO', Config(), 'synthetic', 'test',"
            " _after_bar_hook=die)\n" % (ROOT, db, FIXTURE))
        r = subprocess.run([sys.executable, "-c", code])
        self.assertEqual(r.returncode, 9)
        self.assertEqual(dump(db)["state"][0][3], 6)
        self.assertAuditPasses(db)
        self.replay(db, self.all_bars, symbol="DEMO")
        self.assertEqual(dump(db), dump(self.full))

    # Gate 2: a future bar cannot change a past decision; bad input is never valid.
    def test_changing_a_future_bar_keeps_past_decisions(self):
        db = self.p("future.sqlite")
        self.replay(db, self.all_bars, symbol="DEMO", stop_after=5)
        past = dump(db)["decisions"]
        rows = read_rows(FIXTURE)
        rows[7]["close"] = "101.80"            # bar 8 goes down further
        rows[7]["low"] = "101.70"
        rows[8]["open"] = "120.00"              # bar 9 gaps up
        rows[8]["high"] = "120.00"
        changed = load_bars(write_csv(self.p("changed.csv"), rows), "DEMO")
        self.replay(db, changed, symbol="DEMO")
        self.assertEqual(dump(db)["decisions"][:5], past)
        self.assertAuditPasses(db)

    def test_changing_a_past_bar_is_refused(self):
        db = self.p("past.sqlite")
        self.replay(db, self.all_bars, symbol="DEMO", stop_after=5)
        before = dump(db)
        rows = read_rows(FIXTURE)
        rows[2]["close"] = "101.99"
        changed = load_bars(write_csv(self.p("changed.csv"), rows), "DEMO")
        with self.assertRaises(InputError) as cm:
            self.replay(db, changed, symbol="DEMO")
        self.assertIn("changed after it was processed", str(cm.exception))
        self.assertEqual(dump(db), before)

    def test_removing_processed_bars_is_refused(self):
        with self.assertRaises(InputError):
            self.replay(self.full, self.all_bars[:8], symbol="DEMO")

    def test_late_data_is_not_filled_retroactively(self):
        # Bar 2 rises, but its data arrives after bar 3 has already opened.
        rows = make_rows(["10", "11", "12", "12"], delays=[5, 60 * 20, 5, 5])
        db = self.p("late.sqlite")
        self.replay(db, self.bars(rows), cfg=Config(max_data_delay_seconds=86400))
        conn = sqlite3.connect(db)
        status = conn.execute("SELECT status FROM decisions WHERE seq = 2").fetchone()[0]
        nfills_bar3 = conn.execute("SELECT COUNT(*) FROM fills WHERE seq = 3").fetchone()[0]
        conn.close()
        self.assertEqual(status, "missed_late_data")
        self.assertEqual(nfills_bar3, 0)
        self.assertAuditPasses(db)

    def test_previous_bar_not_yet_available_gives_no_signal(self):
        # Bar 2's data only arrives after bar 3's decision, so bar 3 cannot compare to it.
        rows = make_rows(["10", "11", "12", "13"], delays=[5, 60 * 24 * 3, 5, 5])
        db = self.p("unseen.sqlite")
        self.replay(db, self.bars(rows), cfg=Config(max_data_delay_seconds=10 ** 6))
        conn = sqlite3.connect(db)
        status, reason = conn.execute(
            "SELECT status, proposal_reason FROM decisions WHERE seq = 3").fetchone()
        conn.close()
        self.assertEqual(status, "no_signal")
        self.assertIn("not available", reason)
        self.assertAuditPasses(db)

    # Gate 3: a risk breach is blocked and recorded; one trade can be traced by hand.
    def test_risk_veto_is_blocked_and_recorded(self):
        rows = make_rows(["10", "11", "12"], delays=[5, 120, 5])   # bar 2 is 2h late
        db = self.p("veto.sqlite")
        self.replay(db, self.bars(rows))
        conn = sqlite3.connect(db)
        status, reason, qty = conn.execute(
            "SELECT status, risk_reason, order_qty FROM decisions WHERE seq = 2").fetchone()
        nfills = conn.execute("SELECT COUNT(*) FROM fills").fetchone()[0]
        conn.close()
        self.assertEqual(status, "vetoed")
        self.assertIn("stale", reason)
        self.assertEqual(qty, 0)
        self.assertEqual(nfills, 0)  # bar 3's order is still pending: no bar 4 yet
        self.assertAuditPasses(db)

    def test_one_trade_traced_by_hand(self):
        conn = sqlite3.connect(self.full)
        conn.row_factory = sqlite3.Row
        d = conn.execute("SELECT * FROM decisions WHERE seq = 2").fetchone()
        f = conn.execute("SELECT * FROM fills WHERE decision_id = ?", (d["decision_id"],)).fetchone()
        conn.close()
        # Bar 2 closes at 101.50 > 100.00, so the rule asks for 1 share.
        self.assertEqual(d["target_shares"], 1)
        self.assertEqual(d["risk_reason"], "entry approved")
        # Fill at bar 3's open 101.60 plus 10 bps = 101.7016; fee 1.00.
        self.assertEqual(f["seq"], 3)
        self.assertEqual(D(f["price"]), D("101.7016"))
        # 1000 - 101.7016 - 1.00 = 897.2984
        self.assertEqual(D(f["cash_after"]), D("897.2984"))
        self.assertEqual(f["shares_after"], 1)


class EdgeCaseTest(EngineTestBase):
    def test_pending_order_on_last_bar_fills_when_data_arrives(self):
        rows = make_rows(["10", "11", "12"])
        db = self.p("pending.sqlite")
        s = self.replay(db, self.bars(rows[:2]))
        self.assertEqual(s.statuses.get("pending"), 1)
        self.assertEqual(s.shares, 0)
        self.assertAuditPasses(db)
        s = self.replay(db, self.bars(rows, name="more.csv"))
        self.assertEqual(s.shares, 1)
        self.assertAuditPasses(db)

    def test_gap_up_at_fill_is_rejected_not_forced(self):
        cfg = Config(starting_cash=D("12.50"), max_exposure_fraction=D("1"))
        rows = make_rows(["10", "11", "15"], opens=["10", "10", "14"])
        db = self.p("gap.sqlite")
        s = self.replay(db, self.bars(rows), cfg=cfg)
        self.assertEqual(s.statuses.get("rejected_insufficient_cash"), 1)
        self.assertEqual((s.cash, s.shares), (D("12.5000"), 0))
        self.assertAuditPasses(db)

    def test_not_enough_cash_is_vetoed(self):
        cfg = Config(starting_cash=D("5"))
        db = self.p("poor.sqlite")
        s = self.replay(db, self.bars(make_rows(["10", "11", "12"])), cfg=cfg)
        self.assertEqual(s.statuses.get("vetoed"), 2)
        self.assertEqual(s.shares, 0)
        self.assertAuditPasses(db)

    def test_exit_happens_even_when_entry_would_be_vetoed(self):
        # Buy, then a stale down bar: the exit must still go through.
        rows = make_rows(["10", "11", "12", "9", "9"], delays=[5, 5, 5, 300, 5])
        db = self.p("exit.sqlite")
        s = self.replay(db, self.bars(rows))
        self.assertEqual(s.shares, 0)
        self.assertAuditPasses(db)

    def test_database_bound_to_its_run_settings(self):
        bars = load_bars(FIXTURE, "DEMO")
        db = self.p("bound.sqlite")
        self.replay(db, bars, symbol="DEMO", stop_after=2)
        for kw in ({"cfg": Config(fee_per_trade=D("2"))}, {"kind": "historical"},
                   {"source": "other"}):
            with self.assertRaises(RunError):
                self.replay(db, bars, symbol="DEMO", **kw)
        with self.assertRaises(RunError):
            self.replay(db, self.bars(make_rows(["10"])), symbol="TST")

    def test_double_fill_impossible_at_database_level(self):
        db = self.p("unique.sqlite")
        self.replay(db, load_bars(FIXTURE, "DEMO"), symbol="DEMO")
        conn = sqlite3.connect(db)
        row = conn.execute("SELECT * FROM fills LIMIT 1").fetchone()
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO fills VALUES (?,?,?,?,?,?,?,?,?)",
                         ("other-id",) + tuple(row[1:]))
        conn.close()

    def test_bad_arguments(self):
        bars = load_bars(FIXTURE, "DEMO")
        with self.assertRaises(RunError):
            self.replay(self.p("x.sqlite"), bars, symbol="DEMO", kind="live")
        with self.assertRaises(RunError):
            self.replay(self.p("y.sqlite"), bars, symbol="DEMO", source="  ")
        with self.assertRaises(RunError):
            self.replay(self.p("z.sqlite"), bars, symbol="DEMO", stop_after=-1)


if __name__ == "__main__":
    unittest.main()
