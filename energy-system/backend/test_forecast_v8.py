"""Transactional Phase 8 tests; expensive V7 fit/reload is mocked explicitly.

These tests validate integration boundaries, not ML accuracy or hardware. A real
Phase 7 import/live experiment must additionally run its original verifier.
"""
from contextlib import closing
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import aggregate_v5
import common
import forecast_v8 as f
from phase8_common import Config, connect, install_meta


class Phase8ForecastTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cfg = self.make_config("review", "review", "esp32_sim_phase7_fixture", "synthetic_aggregate_fixture")

    def tearDown(self):
        self.tmp.cleanup()

    def make_config(self, name, mode, device, source):
        root = self.base / name
        root.mkdir()
        db = root / "working.sqlite3"
        common.init_db(db)
        with closing(sqlite3.connect(db)) as conn:
            install_meta(conn)
            aggregate_v5.install(conn)
            f.install(conn)
        return Config(root,db,"test-"+name,mode,source,device,"127.0.0.1",1883,"test")

    def fixture(self, folder, cfg=None, origin=None, made_at=1797052632):
        """Structural artifact fixture. It has no trained-model claims."""
        cfg = cfg or self.cfg
        origin = origin or 1791824400
        folder.mkdir()
        (folder/"input_series.csv").write_text("slot_utc,power_w,coverage,source\n",encoding="utf-8")
        for name in f.ARTIFACT_FILES:
            if name not in {"input_series.csv","manifest.json","forecast_review.sqlite3"}:
                (folder/name).write_text("{}",encoding="utf-8")
        manifest = {
            "status":"complete","source":cfg.source,"device_id":cfg.device_id,
            "generated_at":f._iso(made_at),"start":f._iso(origin-f.GRID_SLOTS*f.SLOT),
            "end_exclusive":f._iso(origin),"forecast_start":f._iso(origin),
            "forecast_end_exclusive":f._iso(origin+f.HORIZON*f.SLOT),
            "input_sha256":hashlib.sha256((folder/"input_series.csv").read_bytes()).hexdigest(),
            "versions":{"fixture":"unit-test only"},
        }
        (folder/"manifest.json").write_text(json.dumps(manifest),encoding="utf-8")
        with closing(sqlite3.connect(folder/"forecast_review.sqlite3")) as conn,conn:
            conn.executescript("""CREATE TABLE forecasts(device_id TEXT,made_at INTEGER,slot INTEGER,step INTEGER,p_hat REAL,model TEXT,PRIMARY KEY(device_id,made_at,slot,model));
                CREATE TABLE forecast_metrics(made_at INTEGER,model TEXT,mae REAL,rmse REAL,wape REAL,smape REAL,n INTEGER,PRIMARY KEY(made_at,model));
                CREATE TABLE phase7_run(device_id TEXT,source TEXT,generated_at INTEGER,forecast_start_utc INTEGER,note TEXT);""")
            conn.execute("INSERT INTO phase7_run VALUES(?,?,?,?,?)",(cfg.device_id,cfg.source,made_at,origin,"UNIT TEST"))
            conn.executemany("INSERT INTO forecasts VALUES(?,?,?,?,?,?)",[
                (cfg.device_id,made_at,origin+i*f.SLOT,i+1,100+i/10,model)
                for model in f.MODELS for i in range(f.HORIZON)])
            conn.executemany("INSERT INTO forecast_metrics VALUES(?,?,?,?,?,?,?)",[
                (made_at,model,1.0,2.0,3.0,4.0,574) for model in f.MODELS])
        return folder

    def seed_history(self, cfg, now):
        end=int((now-f.GRACE)//f.SLOT)*f.SLOT
        start=end-f.GRID_SLOTS*f.SLOT
        with closing(connect(cfg)) as conn,conn:
            conn.executemany("INSERT INTO agg_15min VALUES(?,?,?,?,?)",[
                (cfg.device_id,t,100.,900,1.) for t in range(start,end,f.SLOT)])
            conn.executemany("INSERT INTO phase5_slot_quality VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",[
                (cfg.device_id,t,cfg.source,900,900,0,0,0,900,0,1.,"accepted",100.,.025,.025,.025)
                for t in range(start,end,f.SLOT)])
        return start,end

    def counts(self, cfg=None):
        with closing(connect(cfg or self.cfg,readonly=True)) as conn:
            return tuple(conn.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]
                         for table in ("forecasts","forecast_metrics","phase8_forecast_runs"))

    def test_review_import_idempotent_and_source_unchanged(self):
        source=self.fixture(self.base/"source")
        before={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in source.iterdir()}
        with patch.object(f,"_verify") as verifier:
            first=f.import_review(self.cfg,source)
            second=f.import_review(self.cfg,source)
        self.assertEqual(first["state"],"published")
        self.assertEqual(second["state"],"already_published")
        self.assertEqual(self.counts(),(288,3,1))
        self.assertEqual(before,{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in source.iterdir()})
        self.assertEqual(verifier.call_count,1)
        self.assertEqual(len(list((self.cfg.workspace/"forecasts").iterdir())),1)
        with closing(connect(self.cfg,readonly=True)) as conn:
            state=f.latest_status(conn,self.cfg.device_id)
            self.assertEqual(state["latest_run"]["kind"],"review")
            self.assertEqual(state["latest_run"]["source"],"synthetic_aggregate_fixture")
            self.assertEqual(state["latest_run"]["forecast_start_utc"],1791824400)
            self.assertEqual(len(f.latest_metrics(conn,self.cfg.device_id)),3)
            self.assertEqual(f.latest_metrics(conn,"another_device"),[])

    def test_review_import_preserves_model_generated_time(self):
        source=self.fixture(self.base/"source",made_at=1797052632)
        with patch.object(f,"_verify"):
            f.import_review(self.cfg,source)
        with closing(connect(self.cfg,readonly=True)) as conn:
            self.assertEqual(conn.execute("SELECT DISTINCT made_at FROM forecasts").fetchall()[0][0],1797052632)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM clean_samples").fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM agg_15min").fetchone()[0],0)

    def test_fixture_cannot_publish_to_hardware_or_simulation(self):
        for mode,source in (("hardware","unverified"),("simulation","simulation")):
            cfg=replace(self.cfg,mode=mode,source=source)
            with self.assertRaisesRegex(ValueError,"separate --mode review"):
                f.import_review(cfg,self.base/"not_even_present")
        with self.assertRaisesRegex(ValueError,"Live forecasting requires"):
            f.run_live(self.cfg)

    def test_review_device_mismatch_and_failed_verifier_write_nothing(self):
        source=self.fixture(self.base/"source",replace(self.cfg,device_id="esp32_sim_other"))
        with self.assertRaisesRegex(ValueError,"device/source mismatch"):
            f.import_review(self.cfg,source)
        valid=self.fixture(self.base/"valid")
        with patch.object(f,"_verify",side_effect=ValueError("reload failed")):
            with self.assertRaisesRegex(ValueError,"reload failed"):
                f.import_review(self.cfg,valid)
        self.assertEqual(self.counts(),(0,0,0))

    def test_invalid_final_power_or_horizon_rejected(self):
        for kind in ("power","step"):
            source=self.fixture(self.base/kind)
            with closing(sqlite3.connect(source/"forecast_review.sqlite3")) as conn,conn:
                if kind=="power":
                    conn.execute("UPDATE forecasts SET p_hat=-1 WHERE step=1 AND model='naive'")
                else:
                    conn.execute("UPDATE forecasts SET step=0 WHERE step=1 AND model='naive'")
            with patch.object(f,"_verify"):
                with self.assertRaises(ValueError):
                    f.import_review(self.cfg,source)
        self.assertEqual(self.counts(),(0,0,0))

    def test_conflicting_generated_time_never_overwrites(self):
        source=self.fixture(self.base/"source")
        with patch.object(f,"_verify"):
            f.import_review(self.cfg,source)
            other=self.fixture(self.base/"other")
            with closing(sqlite3.connect(other/"forecast_review.sqlite3")) as conn,conn:
                conn.execute("UPDATE forecasts SET p_hat=999 WHERE step=1")
            with self.assertRaisesRegex(ValueError,"made_at collision"):
                f.import_review(self.cfg,other)
        self.assertEqual(self.counts(),(288,3,1))
        with closing(connect(self.cfg,readonly=True)) as conn:
            self.assertEqual(conn.execute("SELECT p_hat FROM forecasts WHERE step=1 LIMIT 1").fetchone()[0],100.)

    def test_atomic_rollback_if_metric_insert_fails(self):
        source=self.fixture(self.base/"source")
        with closing(connect(self.cfg)) as conn,conn:
            conn.execute("""CREATE TRIGGER test_block_metric BEFORE INSERT ON forecast_metrics
                BEGIN SELECT RAISE(ABORT,'injected metric failure'); END""")
        with patch.object(f,"_verify"):
            with self.assertRaisesRegex(sqlite3.IntegrityError,"injected metric failure"):
                f.import_review(self.cfg,source)
        self.assertEqual(self.counts(),(0,0,0))

    def test_live_empty_history_waits_without_importing_models(self):
        cfg=self.make_config("live","simulation","esp32_sim_01","simulation")
        with patch.object(f,"_execute_v7",side_effect=AssertionError("must not train")):
            result=f.run_live(cfg)
        self.assertEqual(result["state"],"waiting_for_data")
        self.assertEqual(self.counts(cfg),(0,0,0))
        self.assertFalse((cfg.workspace/"forecasts").exists())

    def test_live_complete_history_publishes_and_repeat_skips_training(self):
        cfg=self.make_config("live","simulation","esp32_sim_01","simulation")
        now=int(time.time())//f.SLOT*f.SLOT+40
        _,end=self.seed_history(cfg,now)
        def fake_fit(snapshot,cfg,start,end,output):
            self.assertTrue(snapshot.exists())
            self.fixture(output,cfg,origin=end,made_at=end+40)
        with patch.object(f,"_execute_v7",side_effect=fake_fit) as fit,patch.object(f,"_verify"):
            result=f.run_live(cfg,now=now)
            repeated=f.run_live(cfg,now=now)
        self.assertEqual(result["state"],"published")
        self.assertEqual(repeated["state"],"already_published")
        self.assertEqual(fit.call_count,1)
        self.assertEqual(self.counts(cfg),(288,3,1))
        with closing(connect(cfg,readonly=True)) as conn:
            self.assertEqual(f.latest_status(conn,cfg.device_id)["latest_run"]["kind"],"live")

    def test_live_rejects_pending_aggregation_and_stale_recent_history(self):
        cfg=self.make_config("live","simulation","esp32_sim_01","simulation")
        now=int(time.time())//f.SLOT*f.SLOT+40
        start,end=self.seed_history(cfg,now)
        with closing(connect(cfg)) as conn,conn:
            conn.execute("INSERT INTO phase8_dirty_slots VALUES(?,?,1)",(cfg.device_id,start))
        with patch.object(f,"_execute_v7",side_effect=AssertionError("must not fit")):
            self.assertIn("Aggregation is pending",f.run_live(cfg,now=now)["reason"])
            with closing(connect(cfg)) as conn,conn:
                conn.execute("DELETE FROM phase8_dirty_slots")
                conn.execute("DELETE FROM phase5_slot_quality WHERE slot>=?",(end-5*f.SLOT,))
                conn.execute("DELETE FROM agg_15min WHERE slot>=?",(end-5*f.SLOT,))
            self.assertIn("one hour",f.run_live(cfg,now=now)["reason"])
        self.assertEqual(self.counts(cfg),(0,0,0))

    def test_data_changed_during_fit_does_not_publish(self):
        cfg=self.make_config("live","simulation","esp32_sim_01","simulation")
        now=int(time.time())//f.SLOT*f.SLOT+40
        start,end=self.seed_history(cfg,now)
        def fake_fit(snapshot,cfg,start,end,output):
            self.fixture(output,cfg,origin=end,made_at=end+40)
            with closing(connect(cfg)) as conn,conn:
                conn.execute("UPDATE agg_15min SET p_avg=101 WHERE slot=?",(start,))
                conn.execute("UPDATE phase5_slot_quality SET p_avg_observed_w=101 WHERE slot=?",(start,))
        with patch.object(f,"_execute_v7",side_effect=fake_fit),patch.object(f,"_verify"):
            result=f.run_live(cfg,now=now)
        self.assertEqual(result["state"],"waiting_for_data")
        self.assertIn("changed during",result["reason"])
        self.assertEqual(self.counts(cfg),(0,0,0))

    def test_new_closed_boundary_during_fit_is_superseded(self):
        cfg=self.make_config("live","simulation","esp32_sim_01","simulation")
        now=int(time.time())//f.SLOT*f.SLOT+40
        self.seed_history(cfg,now)
        def fake_fit(snapshot,cfg,start,end,output):
            self.fixture(output,cfg,origin=end,made_at=end+40)
        with patch.object(f,"_execute_v7",side_effect=fake_fit),patch.object(f,"_verify"),patch.object(f.time,"monotonic",side_effect=[0,900]):
            result=f.run_live(cfg,now=now)
        self.assertEqual(result["state"],"superseded")
        self.assertEqual(self.counts(cfg),(0,0,0))

    def test_live_sparse_split_waits_and_mixed_source_is_rejected(self):
        cfg=self.make_config("live","simulation","esp32_sim_01","simulation")
        now=int(time.time())//f.SLOT*f.SLOT+40
        start,end=self.seed_history(cfg,now)
        cut=start+(f.GRID_SLOTS*70//100)*f.SLOT
        with closing(connect(cfg)) as conn,conn:
            conn.execute("DELETE FROM agg_15min WHERE slot>=? AND slot<?",(cut,cut+150*f.SLOT))
            conn.execute("DELETE FROM phase5_slot_quality WHERE slot>=? AND slot<?",(cut,cut+150*f.SLOT))
        with patch.object(f,"_execute_v7",side_effect=AssertionError("must not fit")):
            self.assertIn(">=80%",f.run_live(cfg,now=now)["reason"])
            with closing(connect(cfg)) as conn,conn:
                conn.execute("UPDATE phase5_slot_quality SET source='unverified' WHERE slot=?",(start,))
            with self.assertRaisesRegex(ValueError,"source mismatch"):
                f.run_live(cfg,now=now)
        self.assertEqual(self.counts(cfg),(0,0,0))

    def test_modified_published_values_are_not_silently_accepted(self):
        source=self.fixture(self.base/"source")
        with patch.object(f,"_verify"):
            f.import_review(self.cfg,source)
            with closing(connect(self.cfg)) as conn,conn:
                conn.execute("UPDATE forecasts SET p_hat=999 WHERE model='naive' AND step=1")
            with self.assertRaisesRegex(ValueError,"differs from the verified artifact"):
                f.import_review(self.cfg,source)
        self.assertEqual(self.counts(),(288,3,1))


if __name__=="__main__":
    unittest.main(verbosity=2)
