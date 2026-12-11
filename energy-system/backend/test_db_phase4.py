"""Local fixture tests; only temporary SQLite files are written."""
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from unittest.mock import patch

import db_phase4 as p4
from common import init_db
from pipeline_v3 import prepare_db, process


class Phase4Test(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.patch = patch.object(p4, 'BASE', self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def run_quietly(self, fn, *args):
        with redirect_stdout(StringIO()):
            return fn(*args)

    def test_legacy_copy_and_contract(self):
        source = self.root/'legacy.sqlite3'
        init_db(source)
        with closing(sqlite3.connect(source)) as c:
            with c:
                c.execute('''INSERT INTO clean_samples
                (device_id,boot,seq,ts,v,i,p,e,f,pf,flag,recv_ts,relay_state)
                VALUES ('legacy',1,0,1797000000,220,1,209,0,50,0.95,0,1797000000,1)''')
        self.run_quietly(p4.prepare,source,'legacy')
        working = self.root/'phase4'/'legacy'/'working.sqlite3'
        with closing(p4.ro(source)) as a, closing(p4.ro(working)) as b:
            self.assertNotIn('rx_log', p4.objects(a,'table'))
            self.assertIn('rx_log',p4.objects(b,'table'))
            self.assertNotIn('source',p4.columns(b,'clean_samples'))
            self.assertEqual(b.execute('SELECT source FROM phase4_telemetry_source').fetchone()[0],'unverified')
            self.assertEqual(p4.contracts(a),p4.contracts(b))
        self.run_quietly(p4.audit,working)
        with self.assertRaises(FileExistsError):
            self.run_quietly(p4.prepare,source,'legacy')

    def test_simulation_provenance_and_log(self):
        source=self.root/'simulation.sqlite3'
        now=int(time.time())
        data={'id':'esp32_sim_01','boot':1,'seq':0,'ts':now,'v':220,'i':1,'p':209,'e':0,'f':50,'pf':0.95,'relay_state':1,'is_simulated':True}
        with closing(prepare_db(source)) as c:
            process(c,'energy/diagnostics/phase2/esp32_sim_01/samples',json.dumps(data).encode(),now=now)
        self.run_quietly(p4.prepare,source,'simulation')
        working=self.root/'phase4'/'simulation'/'working.sqlite3'
        with closing(p4.ro(working)) as c:
            self.assertEqual(c.execute('SELECT source FROM phase4_telemetry_source').fetchone()[0],'simulation')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM rx_log').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM clean_samples').fetchone()[0],1)
        self.run_quietly(p4.audit,working)

    def test_backup_refuses_overwrite(self):
        source=self.root/'legacy.sqlite3'
        init_db(source)
        dest=self.root/'existing.sqlite3'
        dest.write_bytes(b'keep this')
        with self.assertRaises(FileExistsError):
            p4.backup(source,dest)
        self.assertEqual(dest.read_bytes(),b'keep this')

    def test_wal_and_rollback(self):
        self.run_quietly(p4.wal_probe,self.root)


if __name__=='__main__':
    unittest.main(verbosity=2)
