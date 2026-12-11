
import json
import threading
import uuid
from datetime import datetime, timezone
from getpass import getpass

import paho.mqtt.client as mqtt

HOST = "127.0.0.1"
PORT = 1883
USERNAME = "backend"

PASSWORD = getpass("MQTT password: ")

TEST_ID = uuid.uuid4().hex
TOPIC = f"energy/diagnostics/phase1/{TEST_ID}"

PAYLOAD = json.dumps({
    "test_id": TEST_ID,
    "source": "simulation",
    "timestamp": datetime.now(timezone.utc).isoformat(),
    "message": "KLTN MQTT Phase 1 Test"
})

connected = threading.Event()
subscribed = threading.Event()
received = threading.Event()

errors = []
received_messages = []


def on_connect(client, userdata, flags,
               reason_code, properties):

    if reason_code.is_failure:
        errors.append(f"Connection rejected: {reason_code}")
    else:
        print("[PASS] MQTT connection accepted")

    connected.set()


def on_subscribe(client, userdata, mid,
                 reason_codes, properties):

    if not reason_codes or any(
        code.is_failure for code in reason_codes
    ):
        errors.append(f"Subscribe rejected: {reason_codes}")
    else:
        print("[PASS] MQTT subscription accepted")

    subscribed.set()


def on_message(client, userdata, message):

    print("[PASS] MQTT message received")
    print("Topic:", message.topic)
    print("Payload:", message.payload.decode("utf-8"))

    received_messages.append(
        (message.topic, message.payload)
    )

    received.set()


def main():

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"phase1_{TEST_ID[:12]}"
    )

    client.username_pw_set(USERNAME, PASSWORD)

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message

    try:
        client.connect(HOST, PORT, keepalive=30)
        client.loop_start()

        if not connected.wait(timeout=10):
            raise TimeoutError("MQTT connection timeout")

        if errors:
            raise RuntimeError(errors[0])

        result, _ = client.subscribe(TOPIC, qos=1)

        if result != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError("Subscribe request failed")

        if not subscribed.wait(timeout=10):
            raise TimeoutError("Subscription timeout")

        if errors:
            raise RuntimeError(errors[0])

        info = client.publish(
            TOPIC,
            PAYLOAD,
            qos=1,
            retain=False
        )

        info.wait_for_publish(timeout=10)

        if not info.is_published():
            raise TimeoutError("Publish timeout")

        print("[PASS] MQTT publish acknowledged")

        if not received.wait(timeout=10):
            raise TimeoutError("Message receive timeout")

        expected = (TOPIC, PAYLOAD.encode("utf-8"))

        if expected not in received_messages:
            raise RuntimeError("Payload or topic mismatch")

        print("[PASS] Payload verification successful")
        print("=" * 60)
        print("RESULT: MQTT TEST PASSED")
        print("=" * 60)

        return 0

    except Exception as exc:

        print("[FAIL]", exc)
        print("RESULT: MQTT TEST FAILED")
        return 1

    finally:
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    raise SystemExit(main())
