"""Workflow regression tests: real project schema, isolated temporary copies."""
import argparse
from contextlib import closing, redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
import sqlite3
import tempfile
import unittest

from common import init_db
import phase5


T = (1700000000 // 900) * 900


class Phase5WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.sqlite3"
        self.workspace = self.root / "review"
        init_db(self.source)
        with closing(sqlite3.connect(self.source)) as c:
            with c:
                c.executemany("""INSERT INTO clean_samples
                    (device_id,boot,seq,ts,v,i,p,e,f,pf,flag,recv_ts,relay_state)
                    VALUES ('legacy',1,?,?,220,1,100,0,50,.95,0,?,1)""",
                    [(s, T+s, T+s+.1) for s in range(900)])

    def quiet(self, fn, *args, **kwargs):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return fn(*args, **kwargs)

    def test_prepare_run_report_preserves_source_and_input(self):
        with closing(phase5.p4.ro(self.source)) as c:
            before = phase5.p4.fingerprint(c, "clean_samples", phase5.p4.columns(c, "clean_samples"))
        self.quiet(phase5.prepare, self.source, self.workspace)
        result = self.quiet(phase5.run, self.workspace, now=T+930)
        self.assertEqual(result["accepted_slots"], 1)
        self.quiet(phase5.verify, self.workspace)
        self.quiet(phase5.report, self.workspace)
        repeat = self.quiet(phase5.run, self.workspace, now=T+930)
        self.assertEqual(repeat["changed_rows"], 0)
        with closing(phase5.p4.ro(self.source)) as c:
            self.assertEqual(before, phase5.p4.fingerprint(c, "clean_samples", phase5.p4.columns(c, "clean_samples")))
            self.assertNotIn("phase5_slot_quality", phase5.p4.objects(c, "table"))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM agg_15min").fetchone()[0], 0)

    def test_existing_workspace_and_unmanaged_database_are_refused(self):
        self.quiet(phase5.prepare, self.source, self.workspace)
        with self.assertRaises(FileExistsError):
            self.quiet(phase5.prepare, self.source, self.workspace)
        with self.assertRaises(FileNotFoundError):
            self.quiet(phase5.run, self.root, now=T+930)
        self.assertEqual(self.quiet(phase5.main, ["run", "--workspace", str(self.root)]), 1)

    def test_changed_trial_input_is_detected(self):
        working = self.quiet(phase5.prepare, self.source, self.workspace)
        with closing(sqlite3.connect(working)) as c:
            with c:
                c.execute("UPDATE clean_samples SET p=999 WHERE seq=0")
        with self.assertRaisesRegex(RuntimeError, "Copied input changed"):
            self.quiet(phase5.run, self.workspace, now=T+930)
        with closing(phase5.p4.ro(working)) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM agg_15min").fetchone()[0], 0)

    def test_epoch_parser_requires_timezone_and_whole_seconds(self):
        self.assertEqual(phase5.parse_epoch("2026-12-11T07:00:00+07:00"),
                         phase5.parse_epoch("2026-12-11T00:00:00Z"))
        self.assertEqual(phase5.parse_epoch(str(T)), T)
        for text in ("2026-12-11T07:00:00", "2026-12-11T00:00:00.5Z", "-1", "invalid"):
            with self.assertRaises(argparse.ArgumentTypeError):
                phase5.parse_epoch(text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
