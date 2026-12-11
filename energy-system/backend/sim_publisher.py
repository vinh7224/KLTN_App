import json
import math
import os
import random
import signal
import sys
import time
from datetime import datetime, timezone
import paho.mqtt.client as mqtt

MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "esp32")
MQTT_PASS = os.getenv("MQTT_PASS", "matkhau_esp32")
DEVICE_ID = os.getenv("SIM_DEVICE_ID", "esp32_sim_01")

TOPIC_TELEMETRY = f"energy/{DEVICE_ID}/telemetry"
TOPIC_STATUS = f"energy/{DEVICE_ID}/status"

running = True


def handle_signal(sig, frame):
    global running
    running = False


signal.signal(signal.SIGINT, handle_signal)
signal.signal(signal.SIGTERM, handle_signal)


def simulate_load_watts(now_utc: datetime) -> float:
    """Mô phỏng phụ tải hộ gia đình theo giờ trong ngày (UTC+7)."""
    local_hour = (now_utc.hour + 7) % 24 + now_utc.minute / 60.0
    # Tải nền ban đêm ~120W, đỉnh trưa ~650W, đỉnh tối ~1200W
    morning_peak = 400.0 * math.exp(-((local_hour - 7.5) ** 2) / 2.0)
    noon_peak = 500.0 * math.exp(-((local_hour - 12.0) ** 2) / 3.0)
    evening_peak = 1050.0 * math.exp(-((local_hour - 19.5) ** 2) / 4.5)
    base_load = 120.0
    noise = random.gauss(0, 15.0)
    return max(20.0, round(base_load + morning_peak + noon_peak + evening_peak + noise, 1))


def main():
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"sim_{DEVICE_ID}")
    client.username_pw_set(MQTT_USER, MQTT_PASS)
    client.will_set(TOPIC_STATUS, "offline", qos=1, retain=True)
    client.reconnect_delay_set(min_delay=1, max_delay=30)

    print(f"[SIM] Đang kết nối MQTT Broker {MQTT_HOST}:{MQTT_PORT}...")
    client.connect(MQTT_HOST, MQTT_PORT, keepalive=60)
    client.loop_start()
    client.publish(TOPIC_STATUS, "online", qos=1, retain=True)

    boot_id = random.randint(10000, 99999)
    seq = 0
    energy_kwh = 10.0

    print(f"[SIM] Bắt đầu phát telemetry 1 Hz lên topic: {TOPIC_TELEMETRY} (Ctrl+C để dừng)")
    try:
        while running:
            now_utc = datetime.now(timezone.utc)
            voltage_v = round(random.uniform(218.0, 226.0), 1)
            power_w = simulate_load_watts(now_utc)
            pf = round(random.uniform(0.92, 0.99), 2)
            current_a = round(power_w / (voltage_v * pf), 3)
            frequency_hz = round(random.uniform(49.9, 50.1), 1)
            energy_kwh = round(energy_kwh + (power_w / 1000.0) / 3600.0, 4)

            payload = {
                "device_id": DEVICE_ID,
                "boot_id": boot_id,
                "sequence_no": seq,
                "timestamp": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "voltage_v": voltage_v,
                "current_a": current_a,
                "power_w": power_w,
                "energy_kwh": energy_kwh,
                "frequency_hz": frequency_hz,
                "power_factor": pf,
                "relay_state": True,
                "is_simulated": True,
            }

            info = client.publish(TOPIC_TELEMETRY, json.dumps(payload), qos=1, retain=False)
            if info.rc == mqtt.MQTT_ERR_SUCCESS:
                print(f"[SIM] seq={seq} | {payload['timestamp']} | P={power_w}W | U={voltage_v}V | I={current_a}A")
            else:
                print(f"[SIM][WARN] Lỗi publish seq={seq}, rc={info.rc}")

            seq += 1
            time.sleep(1.0)
    finally:
        client.publish(TOPIC_STATUS, "offline", qos=1, retain=True)
        client.loop_stop()
        client.disconnect()
        print("[SIM] Đã dừng simulator an toàn.")


if __name__ == "__main__":
    main()
