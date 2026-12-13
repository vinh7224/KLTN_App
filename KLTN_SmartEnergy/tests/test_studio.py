import hashlib
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.error import HTTPError
from studio import Studio, make_demo, summarize, sample, START, DEVICE, TOPIC
from app import make_server
from common import get_db
from pipeline_v3 import process
import random


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
    def test_demo_known_values(self):
        p=self.root/'demo.sqlite3'; make_demo(p)
        s=summarize(p,mode='demo',minutes=120)
        self.assertEqual(s['counts']['clean_total'],5764)
        self.assertEqual([r['covered_seconds'] for r in s['quality']],[900,720,719,0,900,899,718,900])
        self.assertEqual([q['p_avg_observed_w'] if q['status']=='accepted' else None for q in s['quality']],[1000,1000,None,None,200,200,None,0])
        self.assertEqual(s['forecasts'],[])
        self.assertAlmostEqual(s['quality'][1]['energy_observed_nominal_kwh'],.2)
        self.assertAlmostEqual(s['quality'][1]['energy_estimated_kwh'],.25)
        self.assertEqual(s['latest']['p'],0)
        with self.assertRaises(FileExistsError): make_demo(p)
    def test_local_generator(self):
        s=Studio(self.root/'studio.sqlite3'); self.addCleanup(s.close); s.start()
        deadline=time.monotonic()+6
        while time.monotonic()<deadline:
            if s.state()['counts'].get('clean_total',0)>=3: break
            time.sleep(.1)
        s.stop(); d=s.state(); self.assertEqual(d['status'],'stopped')
        self.assertGreaterEqual(d['counts']['clean_total'],3)
        self.assertEqual(d['source'],'simulation'); self.assertEqual(d['forecasts'],[])
        self.assertTrue(any(x['outcome']=='accepted' for x in d['outcomes']))
        self.assertEqual(d['latest']['relay_state'],1)
    def test_backup_and_readonly(self):
        s=Studio(self.root/'studio.sqlite3'); self.addCleanup(s.close)
        with closing(get_db(s.path)) as c:
            p,_=sample(1,0,0,0,random.Random(42),int(time.time())); process(c,TOPIC,json.dumps(p).encode())
        b=Path(s.backup()); self.assertTrue(b.exists()); self.assertNotEqual(b,s.path)
        h=hashlib.sha256(b.read_bytes()).hexdigest(); v=Studio(b,'view'); self.addCleanup(v.close)
        self.assertEqual(v.state()['counts']['clean_total'],1)
        for f in [v.start,v.stop,v.aggregate,v.backup]:
            with self.assertRaises(ValueError): f()
        self.assertEqual(hashlib.sha256(b.read_bytes()).hexdigest(),h)
    def test_legacy_source_unverified(self):
        p=self.root/'legacy.sqlite3'
        with closing(get_db(p)) as c:
            from common import SCHEMA_PATH
            c.executescript(SCHEMA_PATH.read_text(encoding='utf-8'))
            with c: c.execute('INSERT INTO clean_samples(device_id,boot,seq,ts,v,i,p,e,f,pf,flag,recv_ts) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',('esp32-01',1,1,START,220,1,209,1,50,.95,0,START))
        s=summarize(p,mode='view'); self.assertEqual(s['source'],'unverified'); self.assertEqual(s['quality'],[])
        self.assertEqual(s['latest']['p'],209)
    def test_aggregation_of_pipeline_samples(self):
        s=Studio(self.root/'studio.sqlite3'); self.addCleanup(s.close)
        start=START
        with closing(get_db(s.path)) as c:
            for seq in range(720):
                p=dict(id=DEVICE,boot=1,seq=seq,ts=start+seq,v=220,i=1,p=209,e=0,f=50,pf=.95,relay_state=1,is_simulated=True)
                self.assertEqual(process(c,TOPIC,json.dumps(p).encode(),now=start+seq)[0],'accepted')
        self.assertEqual(s.aggregate(start+935)['accepted_slots'],1)
        self.assertEqual(s.aggregate(start+935)['changed_rows'],0)
        with closing(sqlite3.connect(s.path)) as c: self.assertEqual(c.execute('SELECT n_samples FROM agg_15min').fetchone()[0],720)
    def test_http_and_local_session(self):
        s=Studio(self.root/'studio.sqlite3'); self.addCleanup(s.close)
        server=make_server(s,0); t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        url=f'http://127.0.0.1:{server.server_port}'
        def get(path):
            with urlopen(url+path,timeout=5) as r: return json.load(r)
        self.assertEqual(get('/api/health')['status'],'ok'); self.assertEqual(get('/api/state')['devices'],[])
        token=get('/api/session')['token']
        with self.assertRaises(HTTPError) as e: urlopen(Request(url+'/api/start',method='POST'))
        self.assertEqual(e.exception.code,403)
        with self.assertRaises(HTTPError) as e: urlopen(Request(url+'/api/backup',method='POST',headers={'X-Studio-Token':token,'Origin':'https://example.com'}))
        self.assertEqual(e.exception.code,403)
        with urlopen(Request(url+'/api/backup',method='POST',headers={'X-Studio-Token':token}),timeout=5) as r: self.assertTrue(json.load(r)['ok'])
        with urlopen(url+'/',timeout=5) as r: self.assertIn(b'SmartEnergy Studio',r.read())
    def test_production_write_refused(self):
        with self.assertRaises(ValueError): Studio(self.root/'energy.db')
        self.assertFalse((self.root/'energy.db').exists())

if __name__=='__main__': unittest.main(verbosity=2)
