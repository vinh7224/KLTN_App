"""Phase 8 workspace/scheduler/backup tests; all inputs are software fixtures."""
from contextlib import closing, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from phase8 import init_workspace, backup_workspace, create_user
from phase8_common import connection, load, process_lock
from pipeline_v8 import process
from scheduler_v8 import tick
import aggregate_v5
from grafana_v8 import generate, check_queries


class Phase8WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.now = int(time.time())//900*900 + 35
        self.slot = (self.now//900-2)*900

    def tearDown(self):
        self.tmp.cleanup()

    def init(self, name="live", **kwargs):
        with redirect_stdout(io.StringIO()):
            return init_workspace(self.root/name, **kwargs)

    def sample(self, cfg, seq, ts=None, boot=1):
        data = {"id": cfg.device_id, "boot": boot, "seq": seq,
                "ts": self.slot+seq if ts is None else ts, "relay_state": 0,
                "v": 220, "i": 1, "p": 198, "e": seq*198/3600000,
                "f": 50, "pf": 0.9, "is_simulated": True}
        return json.dumps(data).encode()

    def put(self, cfg, seq, ts=None, boot=1):
        with connection(cfg) as c:
            return process(c, f"energy/diagnostics/phase2/{cfg.device_id}/samples",
                           self.sample(cfg, seq, ts, boot), device_id=cfg.device_id,
                           mode=cfg.mode, now=self.now)

    def test_initialize_identity_no_overwrite_and_exact_aggregate_contract(self):
        cfg = self.init()
        self.assertEqual(load(cfg.workspace), cfg)
        with self.assertRaises(FileExistsError):
            self.init()
        with connection(cfg, readonly=True) as c:
            self.assertEqual([r[1] for r in c.execute("PRAGMA table_info(agg_15min)")],
                             ["device_id", "slot", "p_avg", "n_samples", "completeness"])
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        original = (cfg.workspace/"phase8.json").read_text()
        modified = json.loads(original)
        modified["device_id"] = "esp32_sim_wrong"
        (cfg.workspace/"phase8.json").write_text(json.dumps(modified))
        with self.assertRaisesRegex(ValueError, "identity"):
            load(cfg.workspace)

    def test_legacy_copy_preserves_all_original_values(self):
        from common import init_db
        from db_phase4 import ro, fingerprint, objects, columns
        source = self.root/"source.sqlite3"
        init_db(source)
        with closing(sqlite3.connect(source)) as c, c:
            c.execute("INSERT INTO clean_samples(device_id,boot,seq,ts,v,i,p,e,f,pf,flag,recv_ts,relay_state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      ("esp32-01",7,8,self.slot,220,1,198,3,50,.9,0,self.now,0))
            c.execute("INSERT INTO users VALUES('legacy','stored_hash','viewer')")
        before = source.read_bytes()
        cfg = self.init(mode="hardware", source_db=source)
        self.assertEqual(source.read_bytes(), before)
        with closing(ro(source)) as a, connection(cfg, readonly=True) as b:
            for table in objects(a,"table"):
                cols = columns(a, table)
                self.assertEqual(fingerprint(a,table,cols),fingerprint(b,table,cols))
            self.assertEqual(b.execute("SELECT source FROM clean_samples").fetchone()[0],"unverified")
        self.assertTrue((cfg.workspace/"snapshot.sqlite3").is_file())

    def test_copy_refuses_relabeling_existing_simulation(self):
        cfg = self.init()
        self.put(cfg,0)
        with self.assertRaisesRegex(ValueError,"already has workspace identity"):
            self.init("copy",source_db=cfg.db_path)

    def test_connection_closes_and_readonly_write_fails(self):
        cfg = self.init()
        with connection(cfg, readonly=True) as c:
            with self.assertRaises(sqlite3.OperationalError):
                c.execute("DELETE FROM clean_samples")
        with self.assertRaises(sqlite3.ProgrammingError):
            c.execute("SELECT 1")

    def test_empty_profile_waits_without_fake_quality(self):
        cfg = self.init()
        self.assertEqual(tick(cfg,now=self.now)["state"],"waiting_for_telemetry")
        with connection(cfg, readonly=True) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM phase5_slot_quality").fetchone()[0],0)

    def test_late_sample_promotes_slot_and_restart_is_idempotent(self):
        cfg = self.init()
        for seq in range(719): self.put(cfg,seq)
        a = tick(cfg,now=self.now)
        self.assertEqual((a["insufficient_slots"],a["empty_slots"]),(1,1))
        self.put(cfg,719)
        b = tick(load(cfg.workspace),now=self.now+1)
        self.assertEqual(b["accepted_slots"],1)
        self.assertEqual(tick(cfg,now=self.now+2)["processed_slots"],0)
        with connection(cfg,readonly=True) as c:
            row=c.execute("SELECT p_avg,n_samples,completeness FROM agg_15min").fetchone()
            self.assertEqual(tuple(row),(198.0,720,0.8))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM clean_samples").fetchone()[0],720)

    def test_new_dirty_version_after_aggregate_commit_survives(self):
        cfg = self.init()
        for seq in range(719): self.put(cfg,seq)
        original = aggregate_v5.aggregate
        injected = False
        def aggregate_then_receive(*args,**kwargs):
            nonlocal injected
            result = original(*args,**kwargs)
            if not injected:
                injected=True
                self.put(cfg,719)
            return result
        with patch.object(aggregate_v5,"aggregate",side_effect=aggregate_then_receive):
            tick(cfg,now=self.now)
        with connection(cfg,readonly=True) as c:
            self.assertIsNotNone(c.execute("SELECT 1 FROM phase8_dirty_slots WHERE slot=?",(self.slot,)).fetchone())
        self.assertEqual(tick(cfg,now=self.now+1)["accepted_slots"],1)

    def test_open_slots_wait_for_grace_and_offline_slots_are_recorded(self):
        cfg=self.init()
        self.put(cfg,0,ts=self.slot)
        self.assertEqual(tick(cfg,now=self.slot+929)["processed_slots"],0)
        self.assertEqual(tick(cfg,now=self.slot+930)["processed_slots"],1)
        self.assertEqual(tick(cfg,now=self.slot+2730)["empty_slots"],2)

    def test_batch_limit_and_file_lock(self):
        cfg=self.init()
        self.put(cfg,0)
        self.assertEqual(tick(cfg,now=self.now,batch_slots=1)["state"],"backlog")
        self.assertEqual(tick(cfg,now=self.now,batch_slots=1)["state"],"caught_up")
        with process_lock(cfg,"ingest"):
            with self.assertRaises(RuntimeError):
                with process_lock(cfg,"ingest"): pass
        with process_lock(cfg,"ingest"): pass

    def test_online_backup_contains_committed_wal_rows(self):
        cfg=self.init()
        with connection(cfg) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            with writer:
                writer.execute("INSERT INTO users VALUES('backup_user','hash','viewer')")
            with redirect_stdout(io.StringIO()): path=backup_workspace(cfg)
            with closing(sqlite3.connect(path)) as copy:
                self.assertEqual(copy.execute("SELECT username FROM users").fetchone()[0],"backup_user")
                self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0],"ok")

    def test_grafana_queries_resolve_to_actual_schema(self):
        for mode in ("simulation","hardware","review"):
            cfg=self.init(mode,mode=mode)
            generate(cfg)
            with redirect_stdout(io.StringIO()):
                self.assertGreaterEqual(check_queries(cfg),13)

    def test_grafana_bounds_display_points_and_keeps_source(self):
        cfg = self.init()
        with connection(cfg) as c, c:
            c.executemany("INSERT INTO clean_samples(device_id,boot,seq,ts,p,flag,source) VALUES(?,?,?,?,?,0,?)",
                [(cfg.device_id,99,n,self.slot+n,200.0,"simulation") for n in range(6000)])
            c.execute("INSERT INTO clean_samples(device_id,boot,seq,ts,p,flag,source) VALUES(?,?,?,?,?,0,?)",
                      (cfg.device_id,100,0,self.slot+5000,99999.0,"unverified"))
        dashboard=json.loads(generate(cfg).read_text())
        panel=next(p for p in dashboard["panels"] if p["id"]==3)
        sql=panel["targets"][0]["rawQueryText"].replace("$__from",str(self.slot*1000)).replace("$__to",str((self.slot+6000)*1000))
        with connection(cfg,readonly=True) as c:
            rows=c.execute(sql).fetchall()
        self.assertGreater(len(rows),0)
        self.assertLessEqual(len(rows),1800)
        self.assertTrue(all(row[1]==200.0 for row in rows))

    def test_new_api_account_does_not_overwrite(self):
        cfg=self.init()
        with redirect_stdout(io.StringIO()): create_user(cfg,"viewer_test","disposable-password")
        with self.assertRaises(sqlite3.IntegrityError):
            create_user(cfg,"viewer_test","another-password")


if __name__ == "__main__":
    unittest.main(verbosity=2)
