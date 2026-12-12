"""Phase 8 receive pipeline, sharing Phase 3's immutable payload contract.

Hardware-shaped telemetry remains ``unverified`` until independently commissioned.
This module consumes telemetry, presence and relay feedback; it never sends commands.
"""
from __future__ import annotations

import math
import sqlite3
import time

from pipeline_v3 import (
    ID, SIM_ID, MAX_AGE, MAX_BYTES, MAX_FUTURE, Invalid,
    integer, parse_payload, validate,
)

SLOT_SECONDS = 900
RELAY_ACK_MAX_AGE = 30


def topics(device_id: str, mode: str) -> list[tuple[str, int]]:
    """Return exact subscriptions for one configured device and one provenance."""
    if not isinstance(device_id, str) or not ID.fullmatch(device_id):
        raise ValueError('Invalid device_id')
    if mode == 'simulation':
        if not SIM_ID.fullmatch(device_id):
            raise ValueError('Simulation device must start with esp32_sim_')
        root = f'energy/diagnostics/phase2/{device_id}'
        return [(root + '/samples', 1), (root + '/presence', 1)]
    if mode == 'hardware':
        if SIM_ID.fullmatch(device_id):
            raise ValueError('Hardware profile cannot use a simulation device ID')
        root = f'energy/{device_id}'
        return [(root + '/telemetry', 1), (root + '/status', 1),
                (root + '/relay/state', 1)]
    raise ValueError('Ingest is available only for simulation/hardware workspaces')


def install(conn: sqlite3.Connection) -> None:
    """Add receive metadata to an explicitly opened workspace database.

    The caller creates the legacy schema and phase8_common.install_meta first.
    Existing data and the five-column agg_15min contract are preserved.
    """
    if conn.in_transaction:
        raise ValueError('Commit or rollback the caller transaction before installation')
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('BEGIN IMMEDIATE')
    try:
        existing = {r[1] for r in conn.execute('PRAGMA table_info(clean_samples)')}
        if not {'device_id', 'boot', 'seq', 'ts', 'p', 'flag', 'recv_ts'} <= existing:
            raise ValueError('Missing legacy clean_samples schema')
        if 'relay_state' not in existing:
            conn.execute('ALTER TABLE clean_samples ADD COLUMN relay_state INTEGER')
        if 'source' not in existing:
            conn.execute("ALTER TABLE clean_samples ADD COLUMN source TEXT NOT NULL DEFAULT 'unverified'")
        event_cols = {r[1] for r in conn.execute('PRAGMA table_info(events)')}
        for column in ('commanded_state', 'verified_contact_state'):
            if column not in event_cols:
                conn.execute(f'ALTER TABLE events ADD COLUMN {column} TEXT')
        conn.execute('''CREATE TABLE IF NOT EXISTS rx_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            raw_id INTEGER NOT NULL UNIQUE,
            recv_ts REAL NOT NULL, topic TEXT NOT NULL,
            device_id TEXT, source TEXT, boot INTEGER, seq INTEGER,
            outcome TEXT NOT NULL, detail TEXT NOT NULL,
            gap_hint INTEGER NOT NULL DEFAULT 0,
            out_of_order INTEGER NOT NULL DEFAULT 0,
            qos INTEGER NOT NULL, retained INTEGER NOT NULL,
            FOREIGN KEY(raw_id) REFERENCES raw_samples(id))''')
        conn.execute('CREATE INDEX IF NOT EXISTS ix_rx_outcome ON rx_log(outcome,recv_ts)')
        conn.execute('CREATE INDEX IF NOT EXISTS ix_p8_rx_device_time ON rx_log(device_id,recv_ts)')
        conn.execute('''CREATE INDEX IF NOT EXISTS ix_p8_clean_latest
            ON clean_samples(device_id,ts DESC) WHERE flag=0''')
        for name in ('phase8_dirty_slots', 'phase8_device_state'):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is None:
                raise ValueError('Install Phase 8 metadata before the receive pipeline')
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _stat(conn, device, now, kind, value=1):
    conn.execute('INSERT INTO link_stats(device_id,ts,kind,value) VALUES(?,?,?,?)',
                 (device, int(now), kind, value))


def _threshold_alerts(conn, device, now, voltage, current, power):
    row = conn.execute('''SELECT v_min,v_max,i_max,p_max FROM device_config
        WHERE device_id=?''', (device,)).fetchone()
    thresholds = tuple(row) if row else (200.0, 245.0, 10.0, 2000.0)
    thresholds = tuple(map(float, thresholds))
    v_min, v_max, i_max, p_max = thresholds
    if not all(math.isfinite(v) for v in thresholds):
        raise ValueError('Device thresholds must be finite')
    alerts = []
    if power > p_max:
        alerts.append(('over_power', power, p_max))
    if current > i_max:
        alerts.append(('over_current', current, i_max))
    if voltage < v_min:
        alerts.append(('voltage', voltage, v_min))
    elif voltage > v_max:
        alerts.append(('voltage', voltage, v_max))
    for kind, value, limit in alerts:
        recent = conn.execute('''SELECT 1 FROM events WHERE device_id=? AND kind=?
            AND detected_at>? LIMIT 1''', (device, kind, int(now) - 60)).fetchone()
        if recent is None:
            conn.execute('''INSERT INTO events
                (device_id,kind,value,threshold,detected_at,verified,note)
                VALUES(?,?,?,?,?,1,?)''',
                (device, kind, value, limit, int(now),
                 'Phase 8 threshold alert; no relay actuation'))


def _presence(conn, device, payload, now, retained):
    try:
        status = payload.decode('utf-8', errors='strict')
    except UnicodeError as exc:
        raise Invalid('invalid_presence_utf8') from exc
    if status not in ('online', 'offline'):
        raise Invalid('invalid_presence')
    old = conn.execute('''SELECT presence,last_presence_at,presence_retained
        FROM phase8_device_state WHERE device_id=?''', (device,)).fetchone()
    # Retained presence has no sensor timestamp: retain its explicit snapshot flag.
    # It must never advance last_valid_at or establish a measured reconnect duration.
    if not retained:
        if status == 'offline' and (not old or old[0] != 'offline' or old[2]):
            _stat(conn, device, now, 'disconnect')
        if (status == 'online' and old and old[0] == 'offline' and not old[2]
                and old[1] is not None and now >= old[1]):
            _stat(conn, device, now, 'reconnect_s', now - old[1])
    conn.execute('''INSERT INTO phase8_device_state
        (device_id,presence,last_presence_at,presence_retained,last_message_at)
        VALUES(?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET
        presence=CASE WHEN excluded.last_presence_at>=COALESCE(last_presence_at,0)
                      THEN excluded.presence ELSE presence END,
        presence_retained=CASE WHEN excluded.last_presence_at>=COALESCE(last_presence_at,0)
                      THEN excluded.presence_retained ELSE presence_retained END,
        last_presence_at=MAX(COALESCE(last_presence_at,0),excluded.last_presence_at),
        last_message_at=MAX(COALESCE(last_message_at,0),excluded.last_message_at)''',
        (device, status, now, int(retained), now))
    return 'presence', status


def _relay_feedback(conn, device, payload, now, retained):
    data = parse_payload(payload)
    cmd_id = data.get('cmd_id')
    if not isinstance(cmd_id, str) or not 1 <= len(cmd_id) <= 128:
        raise Invalid('invalid_cmd_id')
    if type(data.get('cmd_on')) is not bool or type(data.get('feedback')) is not bool:
        raise Invalid('invalid_relay_boolean')
    if data.get('is_simulated') is True:
        raise Invalid('simulation_on_firmware_topic')
    stamp = integer(data, 'ts', 1, 2**32 - 1)
    if stamp > now + MAX_FUTURE:
        raise Invalid('future_timestamp')
    if stamp < now - MAX_AGE:
        raise Invalid('stale_timestamp')
    if retained:
        return 'relay_state', 'retained_snapshot_not_confirmation'
    rows = conn.execute('''SELECT id,value,cmd_sent_at,commanded_state,
        cmd_acked_at,verified FROM events
        WHERE device_id=? AND kind='relay_cmd' AND cmd_id=?''',
        (device, cmd_id)).fetchall()
    if not rows:
        return 'relay_state', 'unknown_command'
    if len(rows) != 1:
        return 'relay_state', 'ambiguous_command'
    row = rows[0]
    if row[4] is not None or row[5] is not None:
        return 'relay_state', 'command_already_resolved'
    sent_at = row[2]
    if (not isinstance(sent_at, (int, float)) or not math.isfinite(sent_at)
            or stamp < sent_at or now < sent_at or now - sent_at > RELAY_ACK_MAX_AGE):
        return 'relay_state', 'ack_outside_command_window'
    commanded = row[3] or ('ON' if row[1] == 1.0 else 'OFF')
    if commanded not in ('ON', 'OFF') or data['cmd_on'] != (commanded == 'ON'):
        raise Invalid('relay_command_mismatch')
    actual = 'ON' if data['feedback'] else 'OFF'
    matched = int(data['feedback'] == data['cmd_on'])
    conn.execute('''UPDATE events SET cmd_acked_at=?, verified=?,
        commanded_state=?,verified_contact_state=? WHERE id=?
        AND cmd_acked_at IS NULL AND verified IS NULL''',
        (int(now), matched, commanded, actual, row[0]))
    if not matched:
        conn.execute('''INSERT INTO events(device_id,kind,value,detected_at,cmd_id,
            verified,commanded_state,verified_contact_state,note)
            VALUES(?,'contact_mismatch',0,?,?,0,?,?,?)''',
            (device, int(now), cmd_id, commanded, actual,
             'Phase 8 received independent contact feedback differing from command'))
    return 'relay_state', 'matched' if matched else 'contact_mismatch'


def process(conn: sqlite3.Connection, topic: str, payload: bytes, *,
            device_id: str, mode: str, now=None, qos=1, retained=False):
    """Commit raw/classification/telemetry/alerts/dirty marker as one transaction.

    Missing sequence counts are hints, not an end-to-end packet loss measurement.
    Device last_valid_at stores accepted receive time; boot/seq follow newest
    event timestamp, so accepting late data does not rewind the latest sample.
    """
    if conn.in_transaction:
        raise ValueError('Active caller transaction: refusing implicit commit')
    allowed = dict(topics(device_id, mode))
    source_name = 'simulation' if mode == 'simulation' else 'unverified'
    now = time.time() if now is None else now
    if type(now) not in (int, float) or not math.isfinite(now) or now <= 0:
        raise ValueError('Invalid receive timestamp')
    if type(qos) is not int or qos not in (0, 1, 2) or type(retained) is not bool:
        raise ValueError('Invalid MQTT delivery metadata')
    if not isinstance(topic, str) or not isinstance(payload, bytes):
        raise TypeError('Topic must be str and payload must be bytes')
    dev = source = None
    boot = seq = None
    gap = late = 0
    outcome, detail = 'invalid', ''
    raw = payload[:MAX_BYTES]
    try:
        raw = raw.decode('utf-8', errors='strict')
    except UnicodeError:
        raw = sqlite3.Binary(raw)
    conn.execute('BEGIN IMMEDIATE')
    try:
        try:
            if topic not in allowed:
                raise Invalid('topic_outside_workspace')
            dev, source = device_id, source_name
            if len(payload) > MAX_BYTES:
                raise Invalid('payload_too_large_truncated_in_raw')
            if topic.endswith(('/presence', '/status')):
                outcome, detail = _presence(conn, dev, payload, now, retained)
            elif topic.endswith('/relay/state'):
                outcome, detail = _relay_feedback(conn, dev, payload, now, retained)
            else:
                dev, source, boot, seq, stamp, relay, values = validate(topic, payload, now)
                if retained:
                    raise Invalid('retained_telemetry')
                if values is None:
                    outcome, detail = 'sensor_error', 'firmware_err_1'
                else:
                    prior = conn.execute('''SELECT ts,v,i,p,e,f,pf,relay_state,source
                        FROM clean_samples WHERE device_id=? AND boot=? AND seq=?''',
                        (dev, boot, seq)).fetchone()
                    identity = (stamp, *values, relay, source)
                    if prior is not None:
                        outcome, detail = (('duplicate', 'same_key_same_values')
                                           if tuple(prior) == identity
                                           else ('conflict', 'same_key_different_values'))
                    else:
                        greatest = conn.execute('''SELECT MAX(seq) FROM clean_samples
                            WHERE device_id=? AND boot=?''', (dev, boot)).fetchone()[0]
                        gap = seq if greatest is None else max(0, seq - greatest - 1)
                        late = int(greatest is not None and seq < greatest)
                        conn.execute('''INSERT INTO clean_samples
                            (device_id,boot,seq,ts,v,i,p,e,f,pf,flag,recv_ts,relay_state,source)
                            VALUES(?,?,?,?,?,?,?,?,?,?,0,?,?,?)''',
                            (dev, boot, seq, stamp, *values, now, relay, source))
                        conn.execute('''INSERT INTO phase8_dirty_slots VALUES(?,?,1)
                            ON CONFLICT(device_id,slot) DO UPDATE SET version=version+1''',
                            (dev, stamp // SLOT_SECONDS * SLOT_SECONDS))
                        newest = conn.execute('''SELECT boot,seq FROM clean_samples
                            WHERE device_id=? AND flag=0 ORDER BY ts DESC,recv_ts DESC,
                            boot DESC,seq DESC LIMIT 1''', (dev,)).fetchone()
                        conn.execute('''INSERT INTO phase8_device_state
                            (device_id,last_message_at,last_valid_at,last_boot,last_seq)
                            VALUES(?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET
                            last_message_at=MAX(COALESCE(last_message_at,0),excluded.last_message_at),
                            last_valid_at=MAX(COALESCE(last_valid_at,0),excluded.last_valid_at),
                            last_boot=excluded.last_boot,last_seq=excluded.last_seq''',
                            (dev, now, now, newest[0], newest[1]))
                        _threshold_alerts(conn, dev, now, values[0], values[1], values[2])
                        outcome, detail = 'accepted', 'valid_telemetry'
        except Invalid as exc:
            outcome, detail = 'invalid', str(exc)
        raw_id = conn.execute('''INSERT INTO raw_samples(device_id,recv_ts,topic,payload)
            VALUES(?,?,?,?)''', (dev, now, topic, raw)).lastrowid
        conn.execute('''INSERT INTO rx_log(raw_id,recv_ts,topic,device_id,source,boot,seq,
            outcome,detail,gap_hint,out_of_order,qos,retained) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (raw_id, now, topic, dev, source, boot, seq, outcome, detail, gap, late, qos, int(retained)))
        if dev == device_id and source == source_name:
            conn.execute('''INSERT INTO phase8_device_state(device_id,last_message_at)
                VALUES(?,?) ON CONFLICT(device_id) DO UPDATE SET
                last_message_at=MAX(COALESCE(last_message_at,0),excluded.last_message_at)''',
                (dev, now))
            if topic.endswith(('/samples', '/telemetry')):
                _stat(conn, dev, now, 'recv')
                if outcome != 'accepted':
                    _stat(conn, dev, now, 'dup' if outcome == 'duplicate' else outcome)
                if gap:
                    _stat(conn, dev, now, 'gap_hint', gap)
                if late:
                    _stat(conn, dev, now, 'out_of_order')
            elif topic.endswith(('/status', '/presence')):
                _stat(conn, dev, now, 'presence_' + detail if outcome == 'presence' else 'invalid_presence')
            else:
                _stat(conn, dev, now, 'relay_state' if outcome == 'relay_state' else 'invalid_relay_state')
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return outcome, detail, gap, late
