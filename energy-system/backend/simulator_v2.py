
import argparse
import json
import logging
import math
import os
import random
import threading
import time
import uuid

from datetime import datetime, timezone, timedelta
from getpass import getpass

import paho.mqtt.client as mqtt


# ==========================================
# 1. CONFIGURATION
# ==========================================

HOST = os.getenv("MQTT_HOST", "127.0.0.1")
PORT = int(os.getenv("MQTT_PORT", "1883"))
USERNAME = os.getenv("MQTT_USER", "backend")

DEVICE_ID = "esp32_sim_01"

TOPIC = (
    f"energy/diagnostics/phase2/{DEVICE_ID}/samples"
)

STATUS_TOPIC = (
    f"energy/diagnostics/phase2/{DEVICE_ID}/presence"
)

INTERVAL = 1.0

VN_TIMEZONE = timezone(timedelta(hours=7))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

logger = logging.getLogger("simulator")

connected = threading.Event()


# ==========================================
# 2. MQTT CALLBACKS
# ==========================================

def on_connect(client, userdata, flags,
               reason_code, properties):

    if reason_code.is_failure:
        connected.clear()
        logger.error(
            "MQTT connection rejected: %s",
            reason_code
        )
        return

    connected.set()

    client.publish(
        STATUS_TOPIC,
        "online",
        qos=1,
        retain=True
    )

    logger.info("MQTT connected successfully")


def on_disconnect(client, userdata, flags,
                  reason_code, properties):

    connected.clear()

    logger.warning(
        "MQTT disconnected: %s",
        reason_code
    )


# ==========================================
# 3. LOAD SIMULATION
# ==========================================

def simulate_load_watts(now_utc, rng):

    local_time = now_utc.astimezone(VN_TIMEZONE)

    hour = (
        local_time.hour
        + local_time.minute / 60
        + local_time.second / 3600
    )

    base_load = 120.0

    morning = 400.0 * math.exp(
        -((hour - 7.5) ** 2) / 2.0
    )

    noon = 500.0 * math.exp(
        -((hour - 12.0) ** 2) / 3.0
    )

    evening = 1050.0 * math.exp(
        -((hour - 19.5) ** 2) / 4.5
    )

    noise = rng.gauss(0, 15)

    return round(
        max(
            20.0,
            base_load + morning + noon
            + evening + noise
        ),
        1
    )


# ==========================================
# 4. GENERATE TELEMETRY
# ==========================================

def generate_sample(
    boot_id,
    seq,
    energy_kwh,
    elapsed,
    rng,
    now_utc
):

    voltage = round(
        rng.uniform(218.0, 226.0), 1
    )

    pf = round(
        rng.uniform(0.92, 0.99), 2
    )

    power = simulate_load_watts(now_utc, rng)

    current = round(
        power / (voltage * pf), 3
    )

    frequency = round(
        rng.uniform(49.9, 50.1), 1
    )

    # Keep full precision internally.
    energy_kwh += (
        power * elapsed / 3_600_000
    )

    payload = {
        "id": DEVICE_ID,
        "boot": boot_id,
        "seq": seq,
        "ts": int(now_utc.timestamp()),

        "v": voltage,
        "i": current,
        "p": power,
        "e": round(energy_kwh, 8),
        "f": frequency,
        "pf": pf,

        "relay_state": 1,
        "is_simulated": True
    }

    return payload, energy_kwh


# ==========================================
# 5. MAIN PROGRAM
# ==========================================

def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--count",
        type=int,
        default=60,
        help="Number of samples; 0 means continuous"
    )

    parser.add_argument(
        "--seed",
        type=int,
        default=42
    )

    args = parser.parse_args()

    if args.count < 0:
        parser.error("--count must be >= 0")

    rng = random.Random(args.seed)

    password = (
        os.getenv("MQTT_PASS")
        or getpass("MQTT password: ")
    )

    boot_id = uuid.uuid4().int % (2 ** 32)

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"sim_{boot_id}",
        protocol=mqtt.MQTTv311
    )

    client.username_pw_set(
        USERNAME, password
    )

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect

    client.reconnect_delay_set(
        min_delay=1,
        max_delay=30
    )

    client.max_queued_messages_set(10)

    client.will_set(
        STATUS_TOPIC,
        "offline",
        qos=1,
        retain=True
    )

    attempted = 0
    acknowledged = 0
    skipped = 0
    uncertain = 0

    seq = 0
    energy_kwh = 0.0
    last_sample = None

    result = 0

    try:

        logger.info(
            "Connecting to %s:%s", HOST, PORT
        )

        client.connect(
            HOST, PORT, keepalive=30
        )

        client.loop_start()

        if not connected.wait(timeout=10):
            raise TimeoutError(
                "MQTT connection timeout"
            )

        logger.info("Topic: %s", TOPIC)
        logger.info("Device: %s", DEVICE_ID)
        logger.info("Boot ID: %s", boot_id)
        logger.info("Interval: 1 second")
        logger.info("SIMULATION DATA ONLY")

        next_tick = time.monotonic()

        while args.count == 0 or seq < args.count:

            now_monotonic = time.monotonic()
            now_utc = datetime.now(timezone.utc)

            elapsed = (
                0.0 if last_sample is None
                else now_monotonic - last_sample
            )

            last_sample = now_monotonic

            payload, energy_kwh = generate_sample(
                boot_id,
                seq,
                energy_kwh,
                elapsed,
                rng,
                now_utc
            )

            if connected.is_set():

                attempted += 1

                try:

                    info = client.publish(
                        TOPIC,
                        json.dumps(
                            payload,
                            allow_nan=False
                        ),
                        qos=1,
                        retain=False
                    )

                    if info.rc != mqtt.MQTT_ERR_SUCCESS:
                        raise RuntimeError(
                            f"Publish rc={info.rc}"
                        )

                    info.wait_for_publish(
                        timeout=0.8
                    )

                    if info.is_published():

                        acknowledged += 1

                        logger.info(
                            "ACK seq=%04d | "
                            "V=%.1f V | I=%.3f A | "
                            "P=%.1f W | E=%.8f kWh",
                            seq,
                            payload["v"],
                            payload["i"],
                            payload["p"],
                            payload["e"]
                        )

                    else:

                        uncertain += 1

                        logger.warning(
                            "PUBACK timeout seq=%d",
                            seq
                        )

                except (RuntimeError, ValueError) as exc:

                    uncertain += 1

                    logger.warning(
                        "Publish uncertain seq=%d: %s",
                        seq,
                        exc
                    )

            else:

                skipped += 1

                logger.warning(
                    "Offline: skipped seq=%d",
                    seq
                )

            seq += 1

            next_tick += INTERVAL

            remaining = (
                next_tick - time.monotonic()
            )

            # Do not send a burst to catch up.
            if remaining <= 0:

                next_tick = (
                    time.monotonic() + INTERVAL
                )

                remaining = INTERVAL

            if args.count == 0 or seq < args.count:
                time.sleep(remaining)

    except KeyboardInterrupt:

        logger.info("Stopped by user")

    except Exception:

        logger.exception("Simulator failed")
        result = 1

    finally:

        if connected.is_set():

            try:

                info = client.publish(
                    STATUS_TOPIC,
                    "offline",
                    qos=1,
                    retain=True
                )

                info.wait_for_publish(timeout=2)

            except Exception:
                logger.warning(
                    "Unable to confirm offline status"
                )

        client.disconnect()
        client.loop_stop()

        print("\n" + "=" * 60)
        print("SIMULATOR SUMMARY")
        print("=" * 60)

        print("Generated samples:", seq)
        print("Publish attempts:", attempted)
        print("PUBACK received:", acknowledged)
        print("Offline skipped:", skipped)
        print("Uncertain delivery:", uncertain)
        print(
            "Accumulated energy:",
            round(energy_kwh, 8),
            "kWh"
        )

        print("=" * 60)

        if skipped or uncertain:
            result = 1

    return result


if __name__ == "__main__":

    raise SystemExit(main())
