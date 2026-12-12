"""SQL/dashboard regression tests. Uses existing project common, V3 and V5 modules.
All inputs are temporary software fixtures, not MQTT or hardware experiments.
"""
from contextlib import closing, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import aggregate_v5 as a5
from demo_phase5 import make_input, AS_OF
from pipeline_v3 import prepare_db, process
import phase6_grafana as g6

DEV='esp32_sim_01'
TOPIC=f'energy/diagnostics/phase2/{DEV}/samples'

class Phase6Test(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)

    def digest(self,path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def check(self,profile,path,expected=None):
        before=self.digest(path)
        with redirect_stdout(io.StringIO()) as output:
            g6.check_db(profile,path,expected)
        self.assertIn('RESULT: PHASE6 SQL CHECK PASSED',output.getvalue())
        self.assertEqual(before,self.digest(path))
        return output.getvalue()

    def fixture(self,path,start,n):
        with closing(prepare_db(path)) as c:
            for seq in range(n):
                ts=start+seq
                d={'id':DEV,'boot':1,'seq':seq,'ts':ts,'v':220,'i':1,'p':209,'e':seq*209/3600000,'f':50,'pf':.95,'relay_state':1,'is_simulated':True}
                self.assertEqual(process(c,TOPIC,json.dumps(d).encode(),now=ts+.1)[0],'accepted')

    def test_demo_actual_phase5_fixture(self):
        p=self.root/'demo.sqlite3'
        self.assertEqual(make_input(p),5764)
        with closing(sqlite3.connect(p)) as c:
            a5.install(c);a5.aggregate(c,now=AS_OF)
        self.assertIn('SQL QUERIES: 18 OK',self.check('demo',p))

    def test_normal900_recreated_timing(self):
        # Recreate only the known timing split, not the user's measured values.
        p=self.root/'normal900.sqlite3'; start=g6.epoch(g6.PROFILES['normal900'][2])+344
        self.fixture(p,start,900)
        with closing(sqlite3.connect(p)) as c:
            a5.install(c);a5.aggregate(c,now=start+3600)
        self.assertIn('COVERED SECONDS: [556, 344]',self.check('normal900',p))

    def test_live_pipeline_fixture(self):
        p=self.root/'live.sqlite3';self.fixture(p,1700000000,120)
        self.assertIn('SQL QUERIES: 12 OK',self.check('live',p,120))

    def test_wrong_source_and_path_refused(self):
        p=self.root/'test.sqlite3';self.fixture(p,1700000000,1)
        with closing(sqlite3.connect(p)) as c:
            with c:c.execute("UPDATE clean_samples SET source='unverified'")
        with redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError,'Source/device mismatch'):g6.check_db('live',p,1)
        production=self.root/'energy.db';production.touch()
        with self.assertRaisesRegex(ValueError,'not production'):g6.read_only(production)

    def test_dashboard_models(self):
        for profile in g6.PROFILES:
            d=g6.dashboard(profile)
            ids=[p['id'] for p in d['panels']];self.assertEqual(len(ids),len(set(ids)))
            self.assertEqual(d['timezone'],'Asia/Ho_Chi_Minh')
            self.assertIn('SIMULATION',d['title'])
            for p in d['panels']:
                for q in p.get('targets',[]):
                    self.assertEqual(q['datasource']['uid'],'${DS_PHASE6_SQLITE}')
                    self.assertEqual(q['rawQueryText'],q['queryText'])
                    if p['type']=='timeseries':
                        self.assertEqual(q['timeColumns'],['time'])
                        self.assertEqual(q['queryType'],'time series')
                        self.assertNotIn('* 1000 AS time',q['queryText'])
                        self.assertFalse(p['fieldConfig']['defaults']['custom']['spanNulls'])
            f=Path(g6.__file__).parent/f'phase6_{profile}.json'
            self.assertEqual(json.loads(f.read_text(encoding='utf-8')),d)

if __name__=='__main__':unittest.main(verbosity=2)
