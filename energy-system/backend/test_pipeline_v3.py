"""Offline tests: use the repository's common.py and schema.sql, temp DB only."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from pipeline_v3 import Invalid, prepare_db, process, validate

DEV = 'esp32_sim_01'
TOPIC = f'energy/diagnostics/phase2/{DEV}/samples'
PRESENCE = f'energy/diagnostics/phase2/{DEV}/presence'


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'test.sqlite3'
        self.c = prepare_db(self.path)
        self.now = int(time.time())
        self.sample = dict(id=DEV, boot=123, seq=0, ts=self.now,
                           v=220, i=1, p=209, e=0.01, f=50, pf=0.95,
                           relay_state=1, is_simulated=True)

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def send(self, d=None, *, topic=TOPIC, **kw):
        if d is None:
            d = self.sample
        b = d if isinstance(d, bytes) else json.dumps(d).encode()
        return process(self.c, topic, b, now=self.now, **kw)

    def count(self, table):
        return self.c.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]

    def test_valid_and_duplicates_persist(self):
        self.assertEqual(self.send()[0], 'accepted')
        self.c.close()
        self.c = prepare_db(self.path)
        self.assertEqual(self.send()[0], 'duplicate')
        self.assertEqual(self.send(dict(self.sample, p=210))[0], 'conflict')
        self.assertEqual(self.count('clean_samples'), 1)
        self.assertEqual(self.count('raw_samples'), 3)
        self.assertEqual(self.count('rx_log'), 3)
        self.assertEqual(self.c.execute('SELECT source FROM clean_samples').fetchone()[0], 'simulation')

    def test_invalid_and_sensor_error(self):
        bad = [b'{', b'\xff', b'[]', b'{"x":1,"x":2}',
               dict(self.sample, pf=1.5), dict(self.sample, p='209'),
               dict(self.sample, p=230), dict(self.sample, p=180),
               dict(self.sample, p=True), dict(self.sample, p=float('nan')),
               dict(self.sample, p=float('inf')), dict(self.sample, p=1e308, i=-1),
               dict(self.sample, e=-1), dict(self.sample, relay_state=True),
               dict(self.sample, ts=self.now+31), dict(self.sample, ts=0),
               dict(self.sample, ts=self.now-86401), dict(self.sample, id='esp32-01'),
               dict(self.sample, is_simulated=False), dict(self.sample, seq=-1),
               {k:v for k,v in self.sample.items() if k!='p'}]
        for d in bad:
            with self.subTest(d=d):
                self.assertEqual(self.send(d)[0], 'invalid')
        sensor = {k:v for k,v in self.sample.items() if k not in ('v','i','p','e','f','pf')}
        sensor['err'] = 1
        self.assertEqual(self.send(sensor)[0], 'sensor_error')
        self.assertEqual(self.count('clean_samples'), 0)
        self.assertEqual(self.count('raw_samples'), len(bad)+1)
        self.assertEqual(self.count('rx_log'), len(bad)+1)

    def test_gap_late_and_reboot(self):
        self.assertEqual(self.send()[2:], (0,0))
        self.assertEqual(self.send(dict(self.sample, seq=2))[2:], (1,0))
        self.assertEqual(self.send(dict(self.sample, seq=1))[2:], (0,1))
        self.assertEqual(self.send(dict(self.sample, boot=456))[0], 'accepted')
        self.assertEqual(self.count('clean_samples'), 4)

    def test_route_and_presence(self):
        self.assertEqual(self.send(b'online', topic=PRESENCE, retained=True)[0], 'presence')
        self.assertEqual(self.send(b'bad', topic=PRESENCE)[0], 'invalid')
        self.assertEqual(self.send(retained=True)[0], 'invalid')
        fw = dict(self.sample, id='esp32-01')
        del fw['is_simulated']
        topic = 'energy/esp32-01/telemetry'
        self.assertEqual(validate(topic, json.dumps(fw).encode(), self.now)[1], 'unverified')
        err = {k:v for k,v in fw.items() if k not in ('v','i','p','e','f','pf')}
        err['err'] = 1
        self.assertIsNone(validate(topic, json.dumps(err).encode(), self.now)[-1])
        with self.assertRaises(Invalid):
            validate(topic, json.dumps(dict(fw, is_simulated=True)).encode(), self.now)
        self.assertEqual(self.send(fw, topic=topic)[0], 'invalid')
        self.assertEqual(self.count('clean_samples'), 0)

    def test_rollback(self):
        # Artificial database write failure after clean insert.
        self.c.execute("CREATE TRIGGER fail_log BEFORE INSERT ON rx_log BEGIN SELECT RAISE(ABORT, 'test fault'); END")
        self.c.commit()
        import sqlite3
        with self.assertRaises(sqlite3.DatabaseError):
            self.send()
        self.assertEqual(self.count('raw_samples'), 0)
        self.assertEqual(self.count('clean_samples'), 0)
        self.assertEqual(self.count('rx_log'), 0)
        self.assertEqual(self.count('link_stats'), 0)
        self.c.execute('DROP TRIGGER fail_log')
        self.c.commit()
        self.assertEqual(self.send()[0], 'accepted')

    def test_existing_grafana_view(self):
        self.send()
        row = self.c.execute('SELECT device_id,power,is_valid FROM telemetry_raw').fetchone()
        self.assertEqual(tuple(row), (DEV, 209, 1))

    def test_production_guard(self):
        with self.assertRaises(ValueError):
            prepare_db(Path(self.tmp.name) / 'energy.db')


if __name__ == '__main__':
    unittest.main(verbosity=2)
