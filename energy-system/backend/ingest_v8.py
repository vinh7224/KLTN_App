"""Run Phase 8's exact-device MQTT receiver with commit-before-ack semantics."""
from __future__ import annotations

import argparse
from collections import Counter
from getpass import getpass
import hashlib
import logging
from logging.handlers import RotatingFileHandler
import math
import os
import signal
import sqlite3
import threading
import time

from phase8_common import connection, load, process_lock, runtime
from pipeline_v8 import process, topics


def run(config, *, password, duration=None, startup_timeout=30.0):
    import paho.mqtt.client as mqtt

    subscriptions = topics(config.device_id, config.mode)
    log = logging.getLogger('ingest_v8')
    stop = threading.Event()
    failed = threading.Event()
    ever_ready = threading.Event()
    ready = threading.Event()
    outcomes = Counter()
    started = time.monotonic()
    failure_detail = []
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
        client_id='kltn_p8_' + hashlib.sha256(config.run_id.encode()).hexdigest()[:16],
        protocol=mqtt.MQTTv311, clean_session=True, manual_ack=True)
    client.username_pw_set(config.mqtt_user, password)
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_timeout = 5.0

    def record(state, detail=None):
        with connection(config) as conn:
            runtime(conn, 'ingest', state, detail)

    def fail(message):
        failed.set()
        stop.set()
        failure_detail.append(message)
        log.error('%s', message)
        try:
            record('failed', {'reason': message})
        except Exception:
            log.error('Could not persist failure state')
        client.disconnect()

    def on_connect(c, userdata, flags, reason_code, properties):
        try:
            ready.clear()
            if reason_code.is_failure:
                fail('CONNACK rejected: ' + str(reason_code))
                return
            record('subscribing', {'topics': [item[0] for item in subscriptions]})
            log.info('MQTT connected; waiting for SUBACK')
            rc, _ = c.subscribe(subscriptions)
            if rc != mqtt.MQTT_ERR_SUCCESS:
                fail('Subscribe request failed: ' + str(rc))
        except Exception as exc:
            fail('Connect callback failed: ' + type(exc).__name__)

    def on_subscribe(c, userdata, mid, reason_codes, properties):
        try:
            if len(reason_codes) != len(subscriptions) or any(code.is_failure for code in reason_codes):
                fail('SUBACK rejected: ' + str(reason_codes))
                return
            record('ready', {'topics': [item[0] for item in subscriptions],
                             'granted_qos': [code.value for code in reason_codes]})
            ever_ready.set()
            ready.set()
            log.info('READY: Phase 8 subscriber; device=%s; mode=%s; source=%s',
                     config.device_id, config.mode, config.source)
        except Exception as exc:
            fail('Subscribe callback failed: ' + type(exc).__name__)

    def on_disconnect(c, userdata, flags, reason_code, properties):
        ready.clear()
        log.info('MQTT disconnected: %s', reason_code)
        if not stop.is_set():
            try:
                record('disconnected', {'reason': str(reason_code)})
            except Exception as exc:
                fail('Disconnect status write failed: ' + type(exc).__name__)

    def on_connect_fail(c, userdata):
        log.warning('TCP connection failed; retrying with backoff')
        try:
            record('reconnecting', {'reason': 'TCP connection failed'})
        except Exception as exc:
            fail('Reconnect status write failed: ' + type(exc).__name__)

    def on_message(c, userdata, message):
        try:
            # Each callback owns and closes its connection in the network thread.
            with connection(config) as conn:
                outcome, detail, gap, late = process(conn, message.topic, bytes(message.payload),
                    device_id=config.device_id, mode=config.mode, qos=message.qos,
                    retained=bool(message.retain))
                outcomes[outcome] += 1
                runtime(conn, 'ingest', 'ready', {'last_outcome': outcome,
                        'last_topic': message.topic, 'outcomes': dict(outcomes)})
            log.info('%s | %s | %s | gap_hint=%d out_of_order=%d qos=%d retained=%s',
                outcome.upper(), message.topic, detail, gap, late, message.qos, message.retain)
            if message.qos:
                rc = c.ack(message.mid, message.qos)
                if rc != mqtt.MQTT_ERR_SUCCESS:
                    fail('MQTT ACK failed after commit: ' + str(rc))
        except Exception as exc:
            # A database exception rolls back the current transaction. Never ACK it.
            # If a later status-write failed after telemetry commit, reconnect can
            # redeliver that key; persistent deduplication still protects clean rows.
            fail('Database/pipeline failure; message not ACKed: ' + type(exc).__name__)

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_disconnect = on_disconnect
    client.on_connect_fail = on_connect_fail
    client.on_message = on_message
    thread_started = False
    with process_lock(config, 'ingest'):
        record('starting', {'topics': [item[0] for item in subscriptions]})
        log.info('DB: %s', config.db_path)
        log.info('Broker: %s:%d; exact topics: %s', config.mqtt_host, config.mqtt_port,
                 ', '.join(item[0] for item in subscriptions))
        try:
            client.connect_async(config.mqtt_host, config.mqtt_port, keepalive=30)
            rc = client.loop_start()
            if rc != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError('MQTT loop failed to start')
            thread_started = True
            while not stop.wait(0.1):
                elapsed = time.monotonic() - started
                if not ever_ready.is_set() and elapsed >= startup_timeout:
                    fail('Startup timeout: no successful SUBACK')
                    break
                if duration is not None and elapsed >= duration:
                    if not ever_ready.is_set():
                        fail('Duration ended before subscriber became ready')
                    break
        except KeyboardInterrupt:
            log.info('Stopped by user')
        except Exception as exc:
            fail('Receiver failed: ' + type(exc).__name__)
        finally:
            stop.set()
            client.disconnect()
            if thread_started:
                client.loop_stop()
            try:
                record('failed' if failed.is_set() else 'stopped',
                       {'outcomes': dict(outcomes), 'ever_ready': ever_ready.is_set(),
                        'failure': failure_detail[-1] if failure_detail else None})
            except Exception:
                failed.set()
                log.error('Could not persist final receiver state')
    log.info('Receiver outcomes: %s', dict(outcomes))
    return int(failed.is_set())


def main(argv=None):
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True)
    parser.add_argument('--duration', type=float, help='Optional maximum runtime in seconds')
    parser.add_argument('--startup-timeout', type=float, default=30.0)
    args = parser.parse_args(argv)
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        parser.error('--duration must be positive and finite')
    if not math.isfinite(args.startup_timeout) or args.startup_timeout <= 0:
        parser.error('--startup-timeout must be positive and finite')
    try:
        cfg = load(args.workspace)
        topics(cfg.device_id, cfg.mode)
        logging.basicConfig(level=logging.INFO,
            format='%(asctime)s %(levelname)s %(message)s',
            handlers=[logging.StreamHandler(), RotatingFileHandler(
                cfg.workspace / 'ingest_v8.log', maxBytes=2_000_000,
                backupCount=3, encoding='utf-8')], force=True)
        password = os.environ.get('PHASE8_MQTT_PASSWORD')
        if password is None:
            password = getpass('MQTT password: ')
        return run(cfg, password=password, duration=args.duration,
                   startup_timeout=args.startup_timeout)
    except (OSError, ValueError, RuntimeError, ImportError, sqlite3.Error) as exc:
        # Do not echo broker credentials, payload bodies or local config secrets.
        print('PHASE8 INGEST FAILED:', str(exc))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
