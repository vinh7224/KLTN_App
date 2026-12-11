
import argparse
import json
import math
import os
import statistics
import threading
import time
import uuid

from getpass import getpass

import paho.mqtt.client as mqtt


HOST = os.getenv("MQTT_HOST", "127.0.0.1")
PORT = int(os.getenv("MQTT_PORT", "1883"))
USERNAME = os.getenv("MQTT_USER", "backend")

DEVICE_ID = "esp32_sim_01"

TOPIC = (
    f"energy/diagnostics/phase2/{DEVICE_ID}/samples"
)

REQUIRED_FIELDS = {
    "id", "boot", "seq", "ts",
    "v", "i", "p", "e", "f", "pf",
    "relay_state", "is_simulated"
}

ready = threading.Event()
completed = threading.Event()

samples = []
arrival_times = []
seen = set()
errors = []

duplicates = 0


def validate_sample(data):

    if not isinstance(data, dict):
        raise ValueError("JSON must be an object")

    missing = REQUIRED_FIELDS - data.keys()

    if missing:
        raise ValueError(
            f"Missing fields: {missing}"
        )

    if data["id"] != DEVICE_ID:
        raise ValueError("Unexpected device ID")

    if data["is_simulated"] is not True:
        raise ValueError(
            "Simulation marker missing"
        )

    for field in ("boot", "seq", "ts"):

        if type(data[field]) is not int:
            raise ValueError(
                f"Invalid integer: {field}"
            )

        if data[field] < 0:
            raise ValueError(
                f"Negative value: {field}"
            )

    for field in ("v", "i", "p", "e", "f", "pf"):

        value = data[field]

        if type(value) not in (int, float):
            raise ValueError(
                f"Invalid number: {field}"
            )

        if not math.isfinite(value):
            raise ValueError(
                f"Non-finite number: {field}"
            )

    # Simulation-specific operating ranges.
    # These are not hardware safety limits.

    if not 218.0 <= data["v"] <= 226.0:
        raise ValueError("Voltage outside range")

    if data["i"] < 0:
        raise ValueError("Negative current")

    if data["p"] < 0:
        raise ValueError("Negative power")

    if data["e"] < 0:
        raise ValueError("Negative energy")

    if not 49.9 <= data["f"] <= 50.1:
        raise ValueError("Frequency outside range")

    if not 0.92 <= data["pf"] <= 0.99:
        raise ValueError("Invalid power factor")

    if type(data["relay_state"]) is not int:
        raise ValueError("Invalid relay type")

    if data["relay_state"] not in (0, 1):
        raise ValueError("Invalid relay state")

    if abs(time.time() - data["ts"]) > 30:
        raise ValueError("Timestamp outside tolerance")

    calculated_power = (
        data["v"] * data["i"] * data["pf"]
    )

    # Allow rounding error in current.
    tolerance = max(
        0.2, data["p"] * 0.01
    )

    if abs(
        calculated_power - data["p"]
    ) > tolerance:

        raise ValueError("Power equation mismatch")


def on_connect(client, userdata, flags,
               reason_code, properties):

    if reason_code.is_failure:

        errors.append(
            f"Connection rejected: {reason_code}"
        )

        completed.set()
        return

    print("[PASS] MQTT connected")

    client.subscribe(TOPIC, qos=1)


def on_subscribe(client, userdata, mid,
                 reason_codes, properties):

    if not reason_codes or any(
        code.is_failure
        for code in reason_codes
    ):

        errors.append("Subscription rejected")
        completed.set()
        return

    print("[PASS] Subscription accepted")
    print("READY: Start simulator_v2.py")

    ready.set()


def on_message(client, userdata, message):

    global duplicates

    received_at = time.monotonic()

    try:

        data = json.loads(message.payload)

        validate_sample(data)

        key = (
            data["id"],
            data["boot"],
            data["seq"]
        )

        if key in seen:

            duplicates += 1

            print(
                "[DUPLICATE] seq =", data["seq"]
            )

            return

        if samples:

            previous = samples[-1]

            if data["boot"] != previous["boot"]:
                raise ValueError(
                    "Unexpected boot change"
                )

            if data["seq"] <= previous["seq"]:
                raise ValueError(
                    "Out-of-order sequence"
                )

            if data["ts"] < previous["ts"]:
                raise ValueError(
                    "Timestamp moved backwards"
                )

            if data["e"] < previous["e"]:
                raise ValueError(
                    "Accumulated energy decreased"
                )

        seen.add(key)

        samples.append(data)
        arrival_times.append(received_at)

        print(
            f"[RX] seq={data['seq']:04d} | "
            f"P={data['p']:.1f} W | "
            f"E={data['e']:.8f} kWh"
        )

        if len(samples) >= userdata["expected"]:
            completed.set()

    except Exception as exc:

        errors.append(str(exc))

        print("[INVALID]", exc)


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--count",
        type=int,
        default=60
    )

    parser.add_argument(
        "--timeout",
        type=int,
        default=180
    )

    args = parser.parse_args()

    if args.count < 2 or args.timeout <= 0:
        parser.error(
            "count >= 2 and timeout > 0 required"
        )

    password = (
        os.getenv("MQTT_PASS")
        or getpass("MQTT password: ")
    )

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"test_{uuid.uuid4().hex[:12]}",
        userdata={"expected": args.count}
    )

    client.username_pw_set(
        USERNAME, password
    )

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message

    try:

        client.connect(HOST, PORT, 30)
        client.loop_start()

        if not ready.wait(timeout=10):
            errors.append(
                "Subscriber readiness timeout"
            )

        else:

            completed.wait(
                timeout=args.timeout
            )

    except KeyboardInterrupt:

        errors.append("Test interrupted")

    except Exception as exc:

        errors.append(str(exc))

    finally:

        client.disconnect()
        client.loop_stop()

    intervals = [
        arrival_times[i] - arrival_times[i - 1]
        for i in range(1, len(arrival_times))
    ]

    missing = []

    actual_sequences = {
        sample["seq"] for sample in samples
    }

    for seq in range(args.count):

        if seq not in actual_sequences:
            missing.append(seq)

    if actual_sequences - set(range(args.count)):
        errors.append(
            "Unexpected sequence numbers"
        )
    mean_interval = (
        statistics.mean(intervals)
        if intervals else 0
    )

    within_tolerance_count = sum(
        0.8 <= interval <= 1.2
        for interval in intervals
    )

    interval_tolerance_ratio = (
        within_tolerance_count / len(intervals)
        if intervals else 0.0
    )

    interval_pass = (
        bool(intervals)
        and 0.98 <= mean_interval <= 1.02
        and interval_tolerance_ratio >= 0.99
        and max(intervals) <= 2.0
    )

    passed = (
        len(samples) == args.count
        and not missing
        and not errors
        and duplicates == 0
        and interval_pass
    )

    print("\n" + "=" * 60)
    print("SIMULATOR TEST REPORT")
    print("=" * 60)

    print("Expected:", args.count)
    print("Unique received:", len(samples))
    print("Missing:", len(missing))
    print("Duplicates:", duplicates)
    print("Errors:", len(errors))

    print(
        "Delivery ratio:",
        f"{len(samples) / args.count * 100:.2f}%"
    )

    if intervals:

        print(
            "Mean interval:",
            f"{mean_interval:.3f} s"
        )

        print(
            "Min interval:",
            f"{min(intervals):.3f} s"
        )

        print(
            "Max interval:",
            f"{max(intervals):.3f} s"
        )

        print(
            "Intervals within 0.8-1.2 s:",
            f"{interval_tolerance_ratio * 100:.2f}%"
        )

        print(
            "Interval tolerance:",
            "PASS" if interval_pass else "FAIL"
        )

    if samples:

        print(
            "Mean power:",
            round(
                statistics.mean(
                    s["p"] for s in samples
                ),
                2
            ),
            "W"
        )

        print(
            "Final energy:",
            f"{samples[-1]['e']:.8f}",
            "kWh"
        )

    print("-" * 60)
    print("RESULT:", "PASS" if passed else "FAIL")


if __name__ == "__main__":
    main()
