"""Standalone local software. Reuses the validated Phase 3 and Phase 5 cores."""
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path
import json
import math
import random
import sqlite3
import threading
import time
import uuid

import aggregate_v5 as a5
from common import get_db
from pipeline_v3 import prepare_db, process

DEVICE = 'esp32_sim_01'
TOPIC = f'energy/diagnostics/phase2/{DEVICE}/samples'
PRESENCE = f'energy/diagnostics/phase2/{DEVICE}/presence'
START = 1796947200  # 2026-12-11 00:00 UTC; Phase 5 software fixture
DEMO_DEVICE = 'esp32_sim_phase5_demo'


def ro(path):
    path = Path(path).resolve(strict=True)
    c = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA query_only=ON')
    return c


def exists(c, name):
    return c.execute('SELECT 1 FROM sqlite_master WHERE name=?', (name,)).fetchone() is not None


def finite(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def sanitize(row):
    return {k: (finite(v) if isinstance(v, (int, float)) else v) for k, v in dict(row).items()}


def sample(boot, seq, energy, elapsed, rng, ts):
    # Same household-load profile and units as the Phase 2 simulator.
    dt = datetime.fromtimestamp(ts, timezone(timedelta(hours=7)))
    hour = dt.hour + dt.minute/60 + dt.second/3600
    p = round(max(20, 120 + 400*math.exp(-(hour-7.5)**2/2)
                  + 500*math.exp(-(hour-12)**2/3)
                  + 1050*math.exp(-(hour-19.5)**2/4.5) + rng.gauss(0,15)), 1)
    v = round(rng.uniform(218,226),1); pf = round(rng.uniform(.92,.99),2)
    energy += p*elapsed/3600000
    return dict(id=DEVICE,boot=boot,seq=seq,ts=int(ts),v=v,i=round(p/(v*pf),3),p=p,
                e=round(energy,8),f=round(rng.uniform(49.9,50.1),1),pf=pf,
                relay_state=1,is_simulated=True), energy


def make_demo(path):
    """Create the original Phase 5 deterministic fixture, once, in a NEW file."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(path)
    with closing(prepare_db(path)) as c:
        rows = []
        def add(slot, sec, p, boot=1, flag=0):
            ts = START + slot*900+sec
            i = p/(220*.95) if isinstance(p,(int,float)) and p>=0 and math.isfinite(p) else 0
            rows.append((DEMO_DEVICE,boot,len(rows),ts,220,i,p,0,50,.95,flag,ts+.1,1,'simulation'))
        for slot,count,p in [(0,900,1000),(1,720,1000),(2,719,1000),(4,900,200),(5,900,200),(6,718,500),(7,900,0),(8,1,1000)]:
            for sec in range(count): add(slot,sec,p)
        add(4,0,200,boot=2); add(5,0,350,boot=2)
        add(6,718,500,flag=1); add(6,719,None); add(6,720,-5); add(6,721,float('inf'))
        with c:
            c.executemany('INSERT INTO clean_samples(device_id,boot,seq,ts,v,i,p,e,f,pf,flag,recv_ts,relay_state,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
        a5.install(c)
        result=a5.aggregate(c, now=START+8*900+35)
        assert (result['accepted_slots'],result['insufficient_slots'],result['empty_slots']) == (5,2,1)
    return result


def summarize(path, *, mode, device=None, source=None, minutes=180):
    with closing(ro(path)) as c:
        c.execute('BEGIN')  # consistent read snapshot for all panels
        cols={r[1] for r in c.execute('PRAGMA table_info(clean_samples)')}
        required={'device_id','ts','boot','seq','v','i','p','e','f','pf','flag'}
        if not required<=cols: raise ValueError('SQLite does not match the KLTN clean_samples schema')
        src="COALESCE(NULLIF(source,''),'unverified')" if 'source' in cols else "'unverified'"
        devices=[dict(r) for r in c.execute(f'SELECT device_id AS device,{src} AS source,COUNT(*) AS count FROM clean_samples WHERE device_id IS NOT NULL GROUP BY device_id,{src} ORDER BY device_id,2')]
        result=dict(devices=devices,device=None,source=None,latest=None,quality=[],series=[],forecasts=[],outcomes=[],counts={},range=[],quality_note='')
        if not devices: return result
        chosen=next((d for d in devices if d['device']==device and d['source']==source),devices[0])
        device,source=chosen['device'],chosen['source']
        params=(device,source)
        base=f'device_id=? AND {src}=? AND typeof(ts)=\'integer\''
        latest_ts=c.execute(f'SELECT MAX(ts) FROM clean_samples WHERE {base}',params).fetchone()[0]
        end=(START+7200 if mode=='demo' else (int(time.time())+1 if mode in ('local','mqtt') else latest_ts+1)) if latest_ts is not None else int(time.time())+1
        start=end-min(max(int(minutes),1),1440)*60
        # Historic viewer includes the full last slot where quality data exists.
        if mode=='view' and latest_ts is not None: end=max(end, (latest_ts//900+1)*900)
        start=end-min(max(int(minutes),1),1440)*60
        valid=base+" AND flag=0 AND typeof(p) IN ('integer','real') AND p>=0 AND p<=1.7976931348623157e308"
        latest=c.execute(f'SELECT * FROM clean_samples WHERE {valid} AND ts<? ORDER BY ts DESC,boot DESC,seq DESC LIMIT 1',(*params,end)).fetchone()
        result.update(device=device,source=source,latest=sanitize(latest) if latest else None,range=[start,end])
        result['counts']={'clean_total':chosen['count'],'valid_in_range':c.execute(f'SELECT COUNT(*) FROM clean_samples WHERE {valid} AND ts>=? AND ts<?',(*params,start,end)).fetchone()[0]}
        series=list(c.execute(f'SELECT ts,MIN(p) FROM clean_samples WHERE {valid} AND ts>=? AND ts<? GROUP BY ts HAVING MIN(p)=MAX(p) ORDER BY ts',(*params,start,end)))
        # Max 1800 points. For long ranges retain evenly spaced original observations,
        # not interpolated or synthetic values. Gaps are never connected in the UI.
        stride=max(1,math.ceil(len(series)/1800))
        result['series']=[list(r) for r in series[::stride]]
        result['series_stride']=stride
        if exists(c,'telemetry_15min_v5'):
            result['quality']=[sanitize(r) for r in c.execute('SELECT * FROM telemetry_15min_v5 WHERE device_id=? AND source=? AND slot>=? AND slot<? ORDER BY slot',(*params,start,end))]
            result['quality_note']='Phase 5: coverage theo giây; khoảng thiếu/rỗng không được tính là 0 W.'
        else:
            result['quality_note']='Database cũ chưa có telemetry_15min_v5; không suy đoán chất lượng từ các khoảng đã lọc.'
        mixed=sum(d['device']==device for d in devices)>1
        if exists(c,'forecasts') and not mixed:
            result['forecasts']=[sanitize(r) for r in c.execute('''SELECT f.model,f.made_at,f.slot,f.step,f.p_hat FROM forecasts f WHERE f.device_id=? AND f.made_at=(SELECT MAX(made_at) FROM forecasts WHERE device_id=f.device_id AND model=f.model) ORDER BY model,step LIMIT 1000''',(device,))]
        if exists(c,'rx_log'):
            result['outcomes']=[dict(r) for r in c.execute('SELECT outcome,COUNT(*) AS count FROM rx_log WHERE device_id=? AND source=? GROUP BY outcome ORDER BY outcome',params)]
        return result


class Studio:
    def __init__(self, path, mode='local'):
        self.path=Path(path).resolve(); self.mode=mode
        self.lock=threading.RLock(); self.stop_event=threading.Event()
        self.worker=None; self.mqtt_client=None; self.status='idle'; self.error=''
        if mode in ('local','mqtt'):
            with closing(prepare_db(self.path)) as c: a5.install(c)
        else:
            with closing(ro(self.path)) as c:
                if not exists(c,'clean_samples'): raise ValueError('Missing clean_samples')
            self.status='read-only'

    def state(self, **kwargs):
        result=summarize(self.path, mode=self.mode, **kwargs)
        result.update(mode=self.mode,status=self.status,error=self.error,db=str(self.path),sqlite=sqlite3.sqlite_version,server_time=int(time.time()))
        return result

    def aggregate(self, now=None):
        if self.mode not in ('local','mqtt'): raise ValueError('Read-only mode')
        now=int(time.time()) if now is None else int(now)
        with self.lock, closing(get_db(self.path)) as c:
            a5.install(c)
            first,last=c.execute('SELECT MIN(ts),MAX(ts) FROM clean_samples').fetchone()
            if first is None: return {'processed_slots':0,'changed_rows':0}
            closed=max(0,(now-30)//900*900)
            start=max(first//900*900, closed-97*900)
            end=min(last//900*900+900,closed)
            if end<=start: return {'processed_slots':0,'changed_rows':0}
            return a5.aggregate(c,now=now,start=start,end=end,max_slots=10000)

    def start(self):
        if self.mode!='local': raise ValueError('Local generator only in local mode')
        with self.lock:
            if self.worker and self.worker.is_alive(): return
            self.stop_event.clear(); self.status='running'; self.error=''
            self.worker=threading.Thread(target=self._generate,daemon=True); self.worker.start()

    def _generate(self):
        rng=random.Random(); boot=uuid.uuid4().int%2**32; seq=0; energy=0; last=None; last_agg=None
        try:
            with closing(get_db(self.path)) as c:
                with self.lock: process(c,PRESENCE,b'online',qos=0)
                try:
                    while not self.stop_event.is_set():
                        now=time.time(); mono=time.monotonic(); elapsed=0 if last is None else mono-last; last=mono
                        payload,energy=sample(boot,seq,energy,elapsed,rng,now)
                        with self.lock:
                            outcome=process(c,TOPIC,json.dumps(payload,allow_nan=False).encode(),now=now,qos=0)[0]
                            if outcome!='accepted': raise RuntimeError('Generated sample rejected: '+outcome)
                        seq+=1
                        closed=int(now-30)//900
                        if closed!=last_agg:
                            self.aggregate(now); last_agg=closed
                        self.stop_event.wait(max(0,1-(time.monotonic()-mono)))
                finally:
                    with self.lock: process(c,PRESENCE,b'offline',qos=0)
            self.status='stopped'
        except Exception as exc:
            self.status='error'; self.error=str(exc)

    def stop(self):
        if self.mode!='local': raise ValueError('Local generator only')
        self.stop_event.set()
        if self.worker: self.worker.join(timeout=10)
        if self.worker and self.worker.is_alive(): raise RuntimeError('Generator is still stopping')
        if self.status!='error': self.status='stopped'

    def connect_mqtt(self, host, port, username, password):
        if self.mode!='mqtt': raise ValueError('Not MQTT mode')
        import paho.mqtt.client as mqtt
        client=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id='studio_'+uuid.uuid4().hex[:16],protocol=mqtt.MQTTv311,clean_session=True,manual_ack=True)
        if username: client.username_pw_set(username,password)
        client.reconnect_delay_set(1,30); self.status='connecting'
        topics=[('energy/diagnostics/phase2/+/samples',1),('energy/diagnostics/phase2/+/presence',1)]
        def on_connect(c,u,f,rc,p):
            if rc.is_failure: self.status='error'; self.error='CONNACK: '+str(rc); c.disconnect(); return
            self.status='subscribing'; code,_=c.subscribe(topics)
            if code!=mqtt.MQTT_ERR_SUCCESS: self.status='error'; self.error='Subscribe failed'; c.disconnect()
        def on_subscribe(c,u,mid,codes,p):
            if len(codes)!=len(topics) or any(x.is_failure for x in codes): self.status='error'; self.error='SUBACK rejected'; c.disconnect()
            else: self.status='mqtt-ready'; self.error=''
        def on_disconnect(c,u,f,rc,p):
            if self.status!='error': self.status='mqtt-disconnected'
        def on_message(c,u,msg):
            try:
                with self.lock, closing(get_db(self.path)) as db: process(db,msg.topic,msg.payload,qos=msg.qos,retained=msg.retain)
                if msg.qos and c.ack(msg.mid,msg.qos)!=mqtt.MQTT_ERR_SUCCESS: raise RuntimeError('ACK failed after commit')
            except Exception as exc: self.error=str(exc); self.status='error'; c.disconnect()
        client.on_connect=on_connect; client.on_subscribe=on_subscribe; client.on_disconnect=on_disconnect; client.on_message=on_message
        client.connect_async(host,port,keepalive=30); client.loop_start(); self.mqtt_client=client
        def cycle():
            while not self.stop_event.wait(30):
                try: self.aggregate()
                except Exception as exc: self.error='Aggregation: '+str(exc)
        self.worker=threading.Thread(target=cycle,daemon=True); self.worker.start()

    def backup(self):
        if self.mode not in ('local','mqtt'): raise ValueError('Read-only mode; use original backup tools')
        folder=self.path.parent/'backups'; folder.mkdir(exist_ok=True)
        dest=folder/(self.path.stem+'_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:8]+'.sqlite3')
        with self.lock, closing(ro(self.path)) as c, closing(sqlite3.connect(dest)) as target:
            c.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise RuntimeError('Backup failed integrity check')
        return str(dest)

    def close(self):
        self.stop_event.set()
        if self.mqtt_client: self.mqtt_client.disconnect(); self.mqtt_client.loop_stop()
        if self.worker: self.worker.join(timeout=10)
