"""The audit must catch tampering; the CLI must use the documented exit codes."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from audit import audit
from paperlab.data import load_bars
from paperlab.engine import run
from paperlab.journal import connect
from paperlab.risk import Config
from tests.helpers import FIXTURE, ROOT, make_rows, write_csv


class AuditTamperTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.clean = os.path.join(cls.tmp.name, "clean.sqlite")
        conn = connect(cls.clean)
        run(conn, load_bars(FIXTURE, "DEMO"), "DEMO", Config(), "synthetic", "bundled-fixture")
        conn.close()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def tampered(self, sql, params=()):
        path = os.path.join(self.tmp.name, "t.sqlite")
        shutil.copy(self.clean, path)
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(sql, params)
        conn.commit()
        conn.close()
        lines = []
        return audit(path, out=lines.append), "\n".join(lines)

    def test_clean_journal_passes(self):
        self.assertEqual(audit(self.clean, out=lambda _: None), 0)

    def test_cases(self):
        cases = {
            "fill price": "UPDATE fills SET price = '100.0000' WHERE seq = 3",
            "fill fee": "UPDATE fills SET fee = '0.00' WHERE seq = 3",
            "fill cash": "UPDATE fills SET cash_after = '900.0000' WHERE seq = 3",
            "state cash": "UPDATE state SET cash = '999.0000'",
            "state shares": "UPDATE state SET shares = 0",
            "bar edited": "UPDATE bars SET close = '99.00' WHERE seq = 2",
            "fill deleted": "DELETE FROM fills WHERE seq = 5",
            "fill same bar": "UPDATE fills SET seq = 2 WHERE seq = 3",
            "status flipped": "UPDATE decisions SET status = 'vetoed' WHERE seq = 2",
            "balance before": "UPDATE decisions SET cash_before = '1.0000' WHERE seq = 5",
            "decision time": "UPDATE decisions SET decision_time = '2026-01-06T21:00:00Z' WHERE seq = 2",
            "config": "UPDATE meta SET value = replace(value, '1.00', '0.50') WHERE key = 'config_json'",
        }
        for name, sql in cases.items():
            with self.subTest(name):
                code, text = self.tampered(sql)
                self.assertEqual(code, 1, text)
                self.assertIn("FAIL", text)

    def test_unreadable(self):
        self.assertEqual(audit(os.path.join(self.tmp.name, "missing.sqlite"),
                               out=lambda _: None), 2)
        junk = os.path.join(self.tmp.name, "junk.sqlite")
        with open(junk, "w") as f:
            f.write("not a database")
        self.assertEqual(audit(junk, out=lambda _: None), 2)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "demo.sqlite")

    def tearDown(self):
        self.tmp.cleanup()

    def py(self, *args):
        return subprocess.run([sys.executable] + list(args), cwd=ROOT,
                              capture_output=True, text=True)

    def paper(self, *extra, csv="synthetic.csv", db=None):
        return self.py("paper.py", "--csv", csv, "--db", db or self.db, "--symbol", "DEMO",
                       "--data-kind", "synthetic", "--source", "bundled-fixture", *extra)

    def test_documented_commands(self):
        r = self.paper()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("equity at last close: 993.9889", r.stdout)
        r = self.py("audit.py", self.db)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("RESULT: PASS", r.stdout)
        r = self.py("report.py", self.db, "--trace", "2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1 x 101.7016", r.stdout)

    def test_stop_then_resume(self):
        r = self.paper("--stop-after", "4")
        self.assertIn("run the same command again to resume", r.stdout)
        r = self.paper()
        self.assertIn("processed this run:   6", r.stdout)

    def test_bad_input_exit_2(self):
        bad = os.path.join(self.tmp.name, "bad.csv")
        rows = make_rows(["10", "11"], symbol="DEMO")
        rows[1]["close"] = ""
        write_csv(bad, rows)
        r = self.paper(csv=bad)
        self.assertEqual(r.returncode, 2)
        self.assertIn("INPUT ERROR", r.stderr)
        self.assertFalse(os.path.exists(self.db), "no journal is created for bad input")

    def test_mismatched_db_exit_3(self):
        self.paper()
        cfg = os.path.join(self.tmp.name, "cfg.json")
        with open(cfg, "w") as f:
            json.dump({"fee_per_trade": "2.00"}, f)
        r = self.paper("--config", cfg)
        self.assertEqual(r.returncode, 3)
        self.assertIn("RUN ERROR", r.stderr)

    def test_bad_config_exit_4(self):
        cfg = os.path.join(self.tmp.name, "cfg.json")
        with open(cfg, "w") as f:
            json.dump({"max_exposure_fraction": "3"}, f)
        r = self.paper("--config", cfg)
        self.assertEqual(r.returncode, 4)

    def test_audit_usage(self):
        self.assertEqual(self.py("audit.py").returncode, 2)


if __name__ == "__main__":
    unittest.main()
