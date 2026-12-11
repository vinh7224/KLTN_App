"""Windows trial MQTT receiver. Never subscribes to production telemetry."""
import argparse
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sqlite3
from getpass import getpass

from pipeline_v3 import prepare_db

TOPICS = [('energy/diagnostics/phase2/+/samples', 1),
          ('energy/diagnostics/phase2/+/presence', 1)]


def main():
    import paho.mqtt.client as mqtt
    from pipeline_v3 import process
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', default='normal60')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', args.run):
        parser.error('Invalid run name')
    base = Path(os.getenv('LOCALAPPDATA', str(Path.home()))) / 'KLTN' / 'phase3'
    base.mkdir(parents=True, exist_ok=True)
    path = base / (args.run + '.sqlite3')
    logging.basicConfig(level=logging.INFO,
        format='%(asctime)s %(levelname)s %(message)s',
        handlers=[logging.StreamHandler(), RotatingFileHandler(
            base / (args.run + '.log'), maxBytes=2_000_000, backupCount=3, encoding='utf-8')])
    log = logging.getLogger('ingest_v3')
    host = os.getenv('MQTT_HOST', '127.0.0.1')
    port = int(os.getenv('MQTT_PORT', '1883'))
    username = os.getenv('MQTT_USER', 'backend')
    password = os.getenv('MQTT_PASS') or getpass('MQTT password: ')
    conn = prepare_db(path)
    failed = False
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id='kltn_phase3_' + args.run,
                         protocol=mqtt.MQTTv311, clean_session=True,
                         manual_ack=True)
    client.username_pw_set(username, password)
    client.reconnect_delay_set(1, 30)
    client.connect_timeout = 5.0

    def fail(c, message):
        nonlocal failed
        failed = True
        log.error(message)
        c.disconnect()

    def on_connect(c, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            fail(c, 'CONNACK rejected: ' + str(reason_code))
            return
        log.info('MQTT connected')
        rc, _ = c.subscribe(TOPICS)
        if rc != mqtt.MQTT_ERR_SUCCESS:
            fail(c, 'Subscribe request failed: ' + str(rc))

    def on_subscribe(c, userdata, mid, reason_codes, properties):
        if len(reason_codes) != len(TOPICS) or any(x.is_failure for x in reason_codes):
            fail(c, 'SUBACK rejected: ' + str(reason_codes))
        else:
            log.info('READY: Phase 3 subscriber (granted QoS: %s)', reason_codes)

    def on_disconnect(c, userdata, flags, reason_code, properties):
        log.info('MQTT disconnected: %s', reason_code)

    def on_message(c, userdata, msg):
        try:
            outcome, detail, gap, late = process(conn, msg.topic, msg.payload,
                                                  qos=msg.qos, retained=msg.retain)
        except Exception:
            # Transaction has rolled back. Do not acknowledge uncommitted data.
            log.exception('Database/pipeline failure; stopping receiver')
            fail(c, 'Uncommitted message; no application ACK')
            return
        log.info('%s | %s | %s | gap_hint=%d out_of_order=%d',
                 outcome.upper(), msg.topic, detail, gap, late)
        if msg.qos:
            rc = c.ack(msg.mid, msg.qos)
            if rc != mqtt.MQTT_ERR_SUCCESS:
                fail(c, 'ACK failed after commit: ' + str(rc))

    def on_connect_fail(c, userdata):
        log.warning('TCP connection failed; retrying with backoff')

    client.on_connect_fail = on_connect_fail
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    log.info('Trial DB: %s', path)
    log.info('Simulation only. No relay commands or production DB writes.')
    try:
        client.connect_async(host, port, keepalive=30)
        client.loop_forever(retry_first_connection=True)
    except KeyboardInterrupt:
        log.info('Stopped by user')
    except (OSError, RuntimeError, sqlite3.Error):
        log.exception('Receiver failed')
        failed = True
    finally:
        client.disconnect()
        conn.close()
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
