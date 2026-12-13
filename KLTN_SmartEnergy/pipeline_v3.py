"""Phase 3 telemetry pipeline. Only the trial runner writes to a trial DB."""
import json
import math
import re
import sqlite3
import time
from pathlib import Path

FIELDS = ('v', 'i', 'p', 'e', 'f', 'pf')
ID = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')
SIM_ID = re.compile(r'esp32_sim_[A-Za-z0-9_-]{1,48}\Z')
MAX_AGE = 86400
MAX_FUTURE = 30
MAX_BYTES = 16384


class Invalid(ValueError):
    pass


def topic_info(topic):
    parts = topic.split('/')
    if (len(parts) == 5 and parts[:3] == ['energy', 'diagnostics', 'phase2']
            and SIM_ID.fullmatch(parts[3]) and parts[4] in ('samples', 'presence')):
        return parts[3], 'simulation', parts[4]
    if (len(parts) == 3 and parts[0] == 'energy' and ID.fullmatch(parts[1])
            and parts[2] in ('telemetry', 'status')):
        return parts[1], 'unverified', parts[2]
    raise Invalid('unsupported_topic')


def reject_constant(value):
    raise Invalid('nonfinite_json_number')


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Invalid('duplicate_json_field:' + key)
        result[key] = value
    return result


def parse_payload(payload):
    if len(payload) > MAX_BYTES:
        raise Invalid('payload_too_large')
    try:
        text = payload.decode('utf-8', errors='strict')
        d = json.loads(text, parse_constant=reject_constant,
                       object_pairs_hook=unique_object)
    except Invalid:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise Invalid('invalid_utf8_or_json') from exc
    if not isinstance(d, dict):
        raise Invalid('json_not_object')
    return d


def integer(d, key, lo, hi):
    x = d.get(key)
    if type(x) is not int or not lo <= x <= hi:
        raise Invalid('invalid_' + key)
    return x


def number(d, key, lo, hi=None):
    x = d.get(key)
    if type(x) not in (int, float):
        raise Invalid('invalid_' + key)
    try:
        x = float(x)
    except OverflowError as exc:
        raise Invalid('invalid_' + key) from exc
    if not math.isfinite(x) or x < lo or (hi is not None and x > hi):
        raise Invalid('invalid_' + key)
    return x


def validate(topic, payload, now):
    """Pure validation. A firmware-shaped message is NOT proof of physical origin."""
    dev, source, kind = topic_info(topic)
    if kind not in ('samples', 'telemetry'):
        raise Invalid('not_telemetry')
    d = parse_payload(payload)
    if type(d.get('id')) is not str or d['id'] != dev:
        raise Invalid('device_topic_mismatch')
    boot = integer(d, 'boot', 0, 2**32-1)
    seq = integer(d, 'seq', 0, 2**32-1)
    ts = integer(d, 'ts', 1, 2**32-1)
    if ts > now + MAX_FUTURE:
        raise Invalid('future_timestamp')
    if ts < now - MAX_AGE:
        raise Invalid('stale_timestamp')
    relay = integer(d, 'relay_state', 0, 1)
    if 'is_simulated' in d and type(d['is_simulated']) is not bool:
        raise Invalid('invalid_simulation_marker')
    if source == 'simulation' and d.get('is_simulated') is not True:
        raise Invalid('simulation_marker_required')
    if source == 'unverified' and (d.get('is_simulated') is True or SIM_ID.fullmatch(dev)):
        raise Invalid('simulation_on_firmware_topic')
    if 'err' in d:
        if type(d['err']) is not int or d['err'] != 1:
            raise Invalid('invalid_err')
        return dev, source, boot, seq, ts, relay, None
    missing = [key for key in FIELDS if key not in d]
    if missing:
        raise Invalid('missing_fields:' + ','.join(missing))
    values = (number(d, 'v', 0, 300), number(d, 'i', 0),
              number(d, 'p', 0), number(d, 'e', 0),
              number(d, 'f', 45, 65), number(d, 'pf', 0, 1))
    v, i, p, e, f, pf = values
    apparent = v * i
    if not math.isfinite(apparent) or p > apparent + max(1.0, apparent * 0.02):
        raise Invalid('power_exceeds_apparent_power')
    if source == 'simulation' and abs(p - apparent * pf) > max(1.0, p * 0.02):
        raise Invalid('simulation_power_mismatch')
    return dev, source, boot, seq, ts, relay, values


def prepare_db(path):
    # Reuse current project's schema and migrations only on explicit trial file.
    from common import init_db, get_db, DB_PATH
    path = Path(path).resolve()
    if path == Path(DB_PATH).resolve() or path.name.lower() == 'energy.db':
        raise ValueError('Refusing to open production energy.db')
    path.parent.mkdir(parents=True, exist_ok=True)
    init_db(path)
    c = get_db(path)
    try:
        with c:
            cols = {r[1] for r in c.execute('PRAGMA table_info(clean_samples)')}
            if 'source' not in cols:
                c.execute("ALTER TABLE clean_samples ADD COLUMN source TEXT NOT NULL DEFAULT 'unverified'")
            c.execute('''CREATE TABLE IF NOT EXISTS rx_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                raw_id INTEGER NOT NULL UNIQUE,
                recv_ts REAL NOT NULL, topic TEXT NOT NULL,
                device_id TEXT, source TEXT, boot INTEGER, seq INTEGER,
                outcome TEXT NOT NULL, detail TEXT NOT NULL,
                gap_hint INTEGER NOT NULL DEFAULT 0,
                out_of_order INTEGER NOT NULL DEFAULT 0,
                qos INTEGER NOT NULL, retained INTEGER NOT NULL,
                FOREIGN KEY(raw_id) REFERENCES raw_samples(id))''')
            c.execute('CREATE INDEX IF NOT EXISTS ix_rx_outcome ON rx_log(outcome, recv_ts)')
        return c
    except Exception:
        c.close()
        raise


def process(c, topic, payload, *, now=None, qos=1, retained=False):
    """One atomic transaction: raw + classification + optional clean + stats.

    Only diagnostic simulation routes are allowed to write in Phase 3.
    A gap is a hint about sequence coverage, not a final packet-loss count.
    """
    now = time.time() if now is None else now
    dev = source = None
    boot = seq = None
    gap = out_of_order = 0
    outcome, detail = 'invalid', ''
    # Limit raw retention; preserve bytes exactly for bounded malformed UTF-8.
    raw = payload[:MAX_BYTES]
    try:
        raw = raw.decode('utf-8', errors='strict')
    except UnicodeError:
        raw = sqlite3.Binary(raw)
    with c:
        try:
            dev, source, kind = topic_info(topic)
            if source != 'simulation':
                raise Invalid('firmware_route_disabled_in_phase3')
            if len(payload) > MAX_BYTES:
                raise Invalid('payload_too_large_truncated_in_raw')
            if kind == 'presence':
                try:
                    status = payload.decode('utf-8', errors='strict')
                except UnicodeError as exc:
                    raise Invalid('invalid_presence_utf8') from exc
                if status not in ('online', 'offline'):
                    raise Invalid('invalid_presence')
                outcome, detail = 'presence', status
            else:
                dev, source, boot, seq, ts, relay, values = validate(topic, payload, now)
                if retained:
                    raise Invalid('retained_telemetry')
                if values is None:
                    outcome, detail = 'sensor_error', 'firmware_err_1'
                else:
                    prev = c.execute('''SELECT ts,v,i,p,e,f,pf,relay_state,source
                        FROM clean_samples WHERE device_id=? AND boot=? AND seq=?''',
                        (dev, boot, seq)).fetchone()
                    identity = (ts, *values, relay, source)
                    if prev is not None:
                        if tuple(prev) == identity:
                            outcome, detail = 'duplicate', 'same_key_same_values'
                        else:
                            outcome, detail = 'conflict', 'same_key_different_values'
                    else:
                        highest = c.execute('''SELECT MAX(seq) FROM clean_samples
                            WHERE device_id=? AND boot=?''', (dev, boot)).fetchone()[0]
                        gap = seq if highest is None else max(0, seq-highest-1)
                        out_of_order = int(highest is not None and seq < highest)
                        c.execute('''INSERT INTO clean_samples
                            (device_id,boot,seq,ts,v,i,p,e,f,pf,flag,recv_ts,relay_state,source)
                            VALUES (?,?,?,?,?,?,?,?,?,?,0,?,?,?)''',
                            (dev, boot, seq, ts, *values, now, relay, source))
                        outcome, detail = 'accepted', 'valid_telemetry'
        except Invalid as exc:
            outcome, detail = 'invalid', str(exc)
        raw_id = c.execute('''INSERT INTO raw_samples(device_id,recv_ts,topic,payload)
            VALUES (?,?,?,?)''', (dev, now, topic, raw)).lastrowid
        c.execute('''INSERT INTO rx_log(raw_id,recv_ts,topic,device_id,source,boot,seq,
            outcome,detail,gap_hint,out_of_order,qos,retained)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (raw_id, now, topic, dev, source, boot, seq, outcome, detail,
             gap, out_of_order, qos, int(retained)))
        if dev is not None and source == 'simulation':
            def stat(kind, value=1):
                c.execute('INSERT INTO link_stats(device_id,ts,kind,value) VALUES (?,?,?,?)',
                          (dev, int(now), kind, value))
            if not topic.endswith('/presence'):
                stat('recv')
                if outcome != 'accepted':
                    stat('dup' if outcome == 'duplicate' else outcome)
                if gap:
                    stat('gap_hint', gap)
                if out_of_order:
                    stat('out_of_order')
            else:
                stat('presence_' + detail if outcome == 'presence' else 'invalid_presence')
    return outcome, detail, gap, out_of_order
