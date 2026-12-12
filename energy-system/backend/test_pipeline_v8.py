"""Regression tests for Phase 8 transactions, routes and MQTT acknowledgements."""
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import types
import unittest
from unittest.mock import patch

from common import get_db, init_db
from phase8_common import Config, install_meta
import pipeline_v8 as pipeline

BASE = 1797052800
SIM = 'esp32_sim_01'
REAL = 'esp32-01'
SIM_TOPIC = f'energy/diagnostics/phase2/{SIM}/samples'
REAL_TOPIC = f'energy/{REAL}/telemetry'


def sample(*, device=SIM, boot=17, seq=0, ts=BASE, **changes):
    value = dict(id=device, boot=boot, seq=seq, ts=ts, v=220.0, i=1.0,
                 p=198.0, e=0.1, f=50.0, pf=0.9, relay_state=1)
    if device == SIM:
        value['is_simulated'] = True
    value.update(changes)
    return json.dumps(value, allow_nan=False).encode()


class Pipeline8Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / 'working.sqlite3'
        init_db(self.path)
        self.conn = get_db(self.path)
        install_meta(self.conn)
        pipeline.install(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def process(self, payload=None, *, topic=SIM_TOPIC, device=SIM,
                mode='simulation', now=BASE, **kwargs):
        return pipeline.process(self.conn, topic, sample() if payload is None else payload,
            device_id=device, mode=mode, now=now, **kwargs)

    def count(self, table):
        return self.conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]

    def test_exact_routes_and_provenance(self):
        self.assertEqual(self.process()[0], 'accepted')
        self.assertEqual(self.process(sample(device=REAL), topic=REAL_TOPIC)[1], 'topic_outside_workspace')
        self.assertEqual(self.process(sample(), topic=SIM_TOPIC, device=REAL, mode='hardware')[1], 'topic_outside_workspace')
        self.assertEqual(self.process(sample(device=REAL), topic=REAL_TOPIC,
                                     device=REAL, mode='hardware', qos=0)[0], 'accepted')
        rows = self.conn.execute('SELECT device_id,source FROM clean_samples ORDER BY device_id').fetchall()
        self.assertEqual([tuple(r) for r in rows], [(REAL, 'unverified'), (SIM, 'simulation')])
        self.assertEqual(self.conn.execute('SELECT qos FROM rx_log ORDER BY id DESC LIMIT 1').fetchone()[0], 0)
        self.assertEqual(len(pipeline.topics(REAL, 'hardware')), 3)
        with self.assertRaises(ValueError):
            pipeline.topics(REAL, 'simulation')
        with self.assertRaises(ValueError):
            pipeline.topics(SIM, 'hardware')
        with self.assertRaises(ValueError):
            pipeline.topics(SIM, 'review')

    def test_duplicate_conflict_and_dirty_versions(self):
        self.assertEqual(self.process()[0], 'accepted')
        self.assertEqual(self.process()[0], 'duplicate')
        self.assertEqual(self.process(sample(p=190.0, pf=190/220))[0], 'conflict')
        self.assertEqual(self.count('clean_samples'), 1)
        self.assertEqual(self.count('raw_samples'), 3)
        self.assertEqual(self.count('rx_log'), 3)
        self.assertEqual(self.conn.execute('SELECT version FROM phase8_dirty_slots').fetchone()[0], 1)
        self.assertEqual(self.process(sample(seq=1, ts=BASE+1), now=BASE+1)[0], 'accepted')
        self.assertEqual(self.conn.execute('SELECT version FROM phase8_dirty_slots').fetchone()[0], 2)
        self.conn.close()
        self.conn = get_db(self.path)
        self.assertEqual(self.process()[0], 'duplicate')
        self.assertEqual(self.count('clean_samples'), 2)

    def test_invalid_json_types_markers_and_retained(self):
        faults = [
            b'\xff', b'{"id":', b'[]', b'{"id":"a","id":"b"}',
            b'{"id":"esp32_sim_01","p":NaN}',
            sample(pf=1.2), sample(seq=True), sample(ts=BASE-86401),
            sample(ts=BASE+31), sample(id='another'), sample(is_simulated=False),
        ]
        for payload in faults:
            with self.subTest(payload=payload):
                self.assertEqual(self.process(payload)[0], 'invalid')
        self.assertEqual(self.process(retained=True)[1], 'retained_telemetry')
        self.assertEqual(self.count('clean_samples'), 0)
        self.assertEqual(self.count('raw_samples'), len(faults)+1)
        self.assertEqual(self.count('phase8_dirty_slots'), 0)
        self.assertEqual(bytes(self.conn.execute('SELECT payload FROM raw_samples WHERE id=1').fetchone()[0]), b'\xff')

    def test_hardware_rejects_simulation_and_sensor_error(self):
        result = self.process(sample(device=REAL, is_simulated=True), topic=REAL_TOPIC,
                              device=REAL, mode='hardware')
        self.assertEqual(result[1], 'simulation_on_firmware_topic')
        error = json.dumps(dict(id=REAL,boot=7,seq=0,ts=BASE,relay_state=0,err=1)).encode()
        self.assertEqual(self.process(error, topic=REAL_TOPIC, device=REAL, mode='hardware')[0], 'sensor_error')
        self.assertEqual(self.count('clean_samples'), 0)
        self.assertEqual(self.count('phase8_dirty_slots'), 0)
        self.assertEqual(self.count('rx_log'), 2)

    def test_oversized_raw_is_bounded(self):
        payload = b'x' * (pipeline.MAX_BYTES + 1)
        self.assertEqual(self.process(payload)[1], 'payload_too_large_truncated_in_raw')
        self.assertEqual(self.conn.execute('SELECT length(payload) FROM raw_samples').fetchone()[0], pipeline.MAX_BYTES)

    def test_gap_late_and_boot_do_not_rewind_latest(self):
        self.assertEqual(self.process(sample(seq=0))[2:], (0, 0))
        self.assertEqual(self.process(sample(seq=2, ts=BASE+2), now=BASE+2)[2:], (1, 0))
        self.assertEqual(self.process(sample(seq=1, ts=BASE+1), now=BASE+5)[2:], (0, 1))
        state = self.conn.execute('SELECT last_valid_at,last_boot,last_seq FROM phase8_device_state').fetchone()
        self.assertEqual(tuple(state), (BASE+5, 17, 2))
        self.assertEqual(self.process(sample(boot=18, seq=0, ts=BASE+6), now=BASE+6)[0], 'accepted')
        self.assertEqual(self.count('clean_samples'), 4)
        state = self.conn.execute('SELECT last_boot,last_seq FROM phase8_device_state').fetchone()
        self.assertEqual(tuple(state), (18, 0))

    def test_presence_snapshot_and_reconnect(self):
        topic = f'energy/diagnostics/phase2/{SIM}/presence'
        self.assertEqual(self.process(b'offline', topic=topic, retained=True)[0], 'presence')
        self.assertEqual(self.process(b'online', topic=topic, now=BASE+1)[0], 'presence')
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM link_stats WHERE kind='reconnect_s'").fetchone()[0], 0)
        self.process(b'offline', topic=topic, now=BASE+2)
        self.process(b'online', topic=topic, now=BASE+7)
        self.assertEqual(self.conn.execute("SELECT value FROM link_stats WHERE kind='reconnect_s'").fetchone()[0], 5)
        self.process(b'offline', topic=topic, now=BASE+1)
        state = self.conn.execute('SELECT presence,last_presence_at,last_valid_at FROM phase8_device_state').fetchone()
        self.assertEqual(tuple(state), ('online', BASE+7, None))
        self.assertEqual(self.process(b'ONLINE', topic=topic, now=BASE+8)[0], 'invalid')
        self.assertEqual(self.count('clean_samples'), 0)

    def test_atomic_rollback_includes_dirty_alert_and_raw(self):
        self.conn.execute("CREATE TRIGGER fail_rx BEFORE INSERT ON rx_log BEGIN SELECT RAISE(ABORT,'injected'); END")
        self.conn.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.process(sample(v=230.0,i=10.0,p=2100.0,pf=2100/2300))
        for table in ('clean_samples','raw_samples','rx_log','events',
                      'phase8_dirty_slots','phase8_device_state','link_stats'):
            self.assertEqual(self.count(table), 0, table)
        self.assertFalse(self.conn.in_transaction)

    def test_active_caller_transaction_is_not_committed(self):
        self.conn.execute("INSERT INTO device_config(device_id) VALUES('caller')")
        with self.assertRaises(ValueError):
            self.process()
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertEqual(self.count('device_config'), 0)

    def test_alert_cooldown_survives_reopen(self):
        values = dict(v=230.0,i=10.0,p=2100.0,pf=2100/2300)
        self.process(sample(**values))
        self.conn.close()
        self.conn = get_db(self.path)
        self.process(sample(seq=1,ts=BASE+30,**values), now=BASE+30)
        self.process(sample(seq=2,ts=BASE+61,**values), now=BASE+61)
        events = self.conn.execute('SELECT kind FROM events').fetchall()
        self.assertEqual([r[0] for r in events], ['over_power','over_power'])

    def command(self, command_id='c1', device=REAL, sent=BASE):
        self.conn.execute('''INSERT INTO events(device_id,kind,value,detected_at,
            cmd_id,cmd_sent_at,commanded_state,verified_contact_state)
            VALUES(?,'relay_cmd',1,?,?,?,'ON','PENDING')''',
            (device,sent,command_id,sent))
        self.conn.commit()

    def feedback(self, command_id='c1', now=BASE+1, retained=False, **fields):
        payload = dict(cmd_id=command_id,cmd_on=True,feedback=True,ts=BASE+1)
        payload.update(fields)
        return self.process(json.dumps(payload).encode(), topic=f'energy/{REAL}/relay/state',
            device=REAL,mode='hardware',now=now,retained=retained,qos=0)

    def test_relay_retained_unknown_and_stale_cannot_verify(self):
        self.assertEqual(self.feedback()[1], 'unknown_command')
        self.command()
        self.assertEqual(self.feedback(retained=True)[1], 'retained_snapshot_not_confirmation')
        self.assertEqual(self.feedback(now=BASE+31)[1], 'ack_outside_command_window')
        self.assertEqual(self.feedback(cmd_on=False)[1], 'relay_command_mismatch')
        row = self.conn.execute('SELECT cmd_acked_at,verified FROM events').fetchone()
        self.assertEqual(tuple(row), (None,None))
        self.assertEqual(self.feedback()[1], 'matched')
        self.assertEqual(self.feedback()[1], 'command_already_resolved')
        row = self.conn.execute('SELECT verified,verified_contact_state FROM events').fetchone()
        self.assertEqual(tuple(row), (1,'ON'))
        self.assertEqual(self.count('clean_samples'), 0)

    def test_relay_device_and_mismatch(self):
        self.command(device='another')
        self.assertEqual(self.feedback()[1], 'unknown_command')
        self.command(command_id='c2')
        self.assertEqual(self.feedback(command_id='c2',feedback=False)[1], 'contact_mismatch')
        self.assertEqual(self.feedback(command_id='c2',feedback=False)[1], 'command_already_resolved')
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events WHERE kind='contact_mismatch'").fetchone()[0], 1)
        self.assertEqual(self.feedback(command_id='c2',feedback=1)[1], 'invalid_relay_boolean')

    def test_install_is_additive_and_idempotent(self):
        self.process()
        before = tuple(self.conn.execute('SELECT * FROM clean_samples').fetchone())
        pipeline.install(self.conn)
        pipeline.install(self.conn)
        self.assertEqual(tuple(self.conn.execute('SELECT * FROM clean_samples').fetchone()), before)
        self.assertEqual([r[1] for r in self.conn.execute('PRAGMA table_info(agg_15min)')],
                         ['device_id','slot','p_avg','n_samples','completeness'])
        self.assertEqual(self.conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        self.assertEqual(self.conn.execute('PRAGMA foreign_key_check').fetchall(), [])


@unittest.skipUnless(importlib.util.find_spec('paho') is not None, 'paho-mqtt unavailable')
class ReceiverCallbackTest(unittest.TestCase):
    setUp = Pipeline8Test.setUp
    tearDown = Pipeline8Test.tearDown
    count = Pipeline8Test.count

    # These two tests exercise Paho callbacks without claiming a live broker test.
    def fake_receiver(self, *, database_fault=False):
        import ingest_v8
        import paho.mqtt.client as mqtt
        cfg = Config(self.root,self.path,'test-run','simulation','simulation',SIM,
                     '127.0.0.1',1883,'backend')
        if database_fault:
            self.conn.execute("CREATE TRIGGER fail_rx BEFORE INSERT ON rx_log BEGIN SELECT RAISE(ABORT,'injected'); END")
            self.conn.commit()
        testcase = self
        success = types.SimpleNamespace(is_failure=False,value=1)
        class FakeClient:
            def __init__(self,*args,**kwargs):
                testcase.assertTrue(kwargs['manual_ack'])
                self.acks=[]
            def username_pw_set(self,*args): pass
            def reconnect_delay_set(self,**kwargs): pass
            def connect_async(self,*args,**kwargs): pass
            def subscribe(self,subscriptions):
                self.on_subscribe(self,None,1,[success]*len(subscriptions),None)
                return mqtt.MQTT_ERR_SUCCESS,1
            def loop_start(self):
                self.on_connect(self,None,None,success,None)
                message=types.SimpleNamespace(topic=SIM_TOPIC,payload=sample(ts=int(__import__('time').time())),qos=1,retain=False,mid=2)
                self.on_message(self,None,message)
                return mqtt.MQTT_ERR_SUCCESS
            def ack(self,mid,qos):
                with closing(sqlite3.connect(testcase.path)) as reader:
                    testcase.assertEqual(reader.execute('SELECT COUNT(*) FROM clean_samples').fetchone()[0],1)
                    testcase.assertEqual(reader.execute('SELECT COUNT(*) FROM rx_log').fetchone()[0],1)
                self.acks.append((mid,qos))
                return mqtt.MQTT_ERR_SUCCESS
            def disconnect(self): return mqtt.MQTT_ERR_SUCCESS
            def loop_stop(self): pass
        client=FakeClient(mqtt.CallbackAPIVersion.VERSION2,manual_ack=True)
        with patch.object(mqtt,'Client',return_value=client):
            result=ingest_v8.run(cfg,password='test-only',duration=0.02,startup_timeout=1)
        return result,client.acks

    def test_ack_occurs_after_visible_commit(self):
        result,acks=self.fake_receiver()
        self.assertEqual(result,0)
        self.assertEqual(acks,[(2,1)])

    def test_database_failure_is_not_acknowledged(self):
        result,acks=self.fake_receiver(database_fault=True)
        self.assertEqual(result,1)
        self.assertEqual(acks,[])
        self.assertEqual(self.count('clean_samples'),0)
        self.assertEqual(self.count('rx_log'),0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
