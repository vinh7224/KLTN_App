
import json
import os
import time
import uuid

from getpass import getpass

import paho.mqtt.publish as publish

from simulator_v2 import TOPIC, DEVICE_ID


HOST = os.getenv("MQTT_HOST", "127.0.0.1")
PORT = int(os.getenv("MQTT_PORT", "1883"))
USERNAME = os.getenv("MQTT_USER", "backend")


def main():

    password = (
        os.getenv("MQTT_PASS")
        or getpass("MQTT password: ")
    )

    boot_id = uuid.uuid4().int % (2 ** 32)
    now = int(time.time())

    def make_sample(seq):

        return {
            "id": DEVICE_ID,
            "boot": boot_id,
            "seq": seq,
            "ts": now - 5 + seq,
            "v": 220.0,
            "i": 1.0,
            "p": 209.0,
            "e": round(seq * 209 / 3_600_000, 8),
            "f": 50.0,
            "pf": 0.95,
            "relay_state": 1,
            "is_simulated": True
        }

    # TEST 1: Valid telemetry
    valid_0 = make_sample(0)

    # TEST 2: Same key, different content
    conflict = valid_0.copy()
    conflict["relay_state"] = 0

    # TEST 3: Sequence gap
    valid_2 = make_sample(2)

    # TEST 4: Out-of-order telemetry
    late_1 = make_sample(1)

    # TEST 5: Future timestamp
    future = make_sample(3)
    future["ts"] = now + 3600

    # TEST 6: Stale timestamp
    stale = make_sample(4)
    stale["ts"] = now - 172800

    # TEST 7: Device/topic mismatch
    wrong_device = make_sample(5)
    wrong_device["id"] = "wrong_device"

    # TEST 8: Missing simulation marker
    missing_marker = make_sample(6)
    missing_marker.pop("is_simulated")

    # TEST 9: Sensor reading error
    sensor_error = {
        "id": DEVICE_ID,
        "boot": boot_id,
        "seq": 7,
        "ts": now,
        "relay_state": 1,
        "is_simulated": True,
        "err": 1
    }

    test_cases = [
        ("VALID_SEQ_0", valid_0),
        ("CONFLICT", conflict),
        ("VALID_SEQ_2", valid_2),
        ("LATE_SEQ_1", late_1),
        ("FUTURE_TIMESTAMP", future),
        ("STALE_TIMESTAMP", stale),
        ("DEVICE_TOPIC_MISMATCH", wrong_device),
        ("MISSING_SIMULATION_MARKER", missing_marker),
        ("SENSOR_ERROR", sensor_error)
    ]

    messages = []

    for name, payload in test_cases:

        messages.append({
            "topic": TOPIC,
            "payload": json.dumps(
                payload,
                allow_nan=False
            ),
            "qos": 1,
            "retain": False
        })

        print("[PREPARED]", name)

    publish.multiple(
        messages,
        hostname=HOST,
        port=PORT,
        auth={
            "username": USERNAME,
            "password": password
        },
        keepalive=30
    )

    print("=" * 60)
    print("EXTENDED PIPELINE TEST")
    print("=" * 60)

    print("Boot ID:", boot_id)
    print("Published messages:", len(messages))
    print("Expected accepted: 3")
    print("Expected conflict: 1")
    print("Expected invalid: 4")
    print("Expected sensor error: 1")
    print("Expected gap hint: 1")
    print("Expected out of order: 1")

    print("=" * 60)
    print("RESULT: EXTENDED INJECTION COMPLETED")


if __name__ == "__main__":
    main()
