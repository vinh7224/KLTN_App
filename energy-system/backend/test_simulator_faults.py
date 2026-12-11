
import json
import os
import random
import uuid

from datetime import datetime, timezone
from getpass import getpass

import paho.mqtt.publish as publish

from simulator_v2 import generate_sample, TOPIC


HOST = os.getenv("MQTT_HOST", "127.0.0.1")
PORT = int(os.getenv("MQTT_PORT", "1883"))
USERNAME = os.getenv("MQTT_USER", "backend")


def main():

    password = (
        os.getenv("MQTT_PASS")
        or getpass("MQTT password: ")
    )

    rng = random.Random(42)

    boot_id = uuid.uuid4().int % (2 ** 32)

    now = datetime.now(timezone.utc)

    # ========================================
    # TEST 1: VALID MESSAGE
    # ========================================

    sample_0, energy = generate_sample(
        boot_id=boot_id,
        seq=0,
        energy_kwh=0.0,
        elapsed=0.0,
        rng=rng,
        now_utc=now
    )

    # ========================================
    # TEST 2: DUPLICATE MESSAGE
    # ========================================

    duplicate = sample_0.copy()

    # ========================================
    # TEST 3: MISSING POWER FIELD
    # ========================================

    missing_field = sample_0.copy()

    missing_field.pop("p")

    # ========================================
    # TEST 4: MALFORMED JSON
    # ========================================

    invalid_json = '{"id": "esp32_sim_01",'

    # ========================================
    # TEST 5: INVALID POWER FACTOR
    # ========================================

    invalid_pf = sample_0.copy()

    invalid_pf["pf"] = 1.5

    # ========================================
    # TEST 6: SECOND VALID MESSAGE
    # ========================================

    sample_1, energy = generate_sample(
        boot_id=boot_id,
        seq=1,
        energy_kwh=energy,
        elapsed=1.0,
        rng=rng,
        now_utc=now
    )

    test_cases = [
        (
            "VALID_SEQ_0",
            json.dumps(sample_0)
        ),
        (
            "DUPLICATE",
            json.dumps(duplicate)
        ),
        (
            "MISSING_FIELD",
            json.dumps(missing_field)
        ),
        (
            "INVALID_JSON",
            invalid_json
        ),
        (
            "INVALID_PF",
            json.dumps(invalid_pf)
        ),
        (
            "VALID_SEQ_1",
            json.dumps(sample_1)
        )
    ]

    messages = []

    for name, payload in test_cases:

        messages.append({
            "topic": TOPIC,
            "payload": payload,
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
    print("FAULT INJECTION SUMMARY")
    print("=" * 60)

    print("Published messages: 6")
    print("Expected valid: 2")
    print("Expected duplicates: 1")
    print("Expected invalid: 3")

    print("=" * 60)

    print("RESULT: FAULT INJECTION COMPLETED")


if __name__ == "__main__":
    main()
