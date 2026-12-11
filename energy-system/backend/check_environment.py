
import sys
import struct
import platform
import sqlite3
import socket
import importlib
from importlib.metadata import version

print("=" * 65)
print("KLTN - DEVELOPMENT ENVIRONMENT CHECK")
print("=" * 65)

errors = []

print("\n[1] SYSTEM INFORMATION")
print("OS:", platform.platform())
print("Python:", sys.version.split()[0])
print("Architecture:", struct.calcsize("P") * 8, "bit")
print("Python path:", sys.executable)

print("\n[2] VIRTUAL ENVIRONMENT")

if sys.prefix != sys.base_prefix:
    print("[PASS] Virtual environment is active")
else:
    print("[FAIL] Virtual environment is not active")
    errors.append("Virtual environment")

print("\n[3] PYTHON LIBRARIES")

packages = {
    "paho-mqtt": "paho.mqtt.client",
    "numpy": "numpy",
    "pandas": "pandas",
    "scipy": "scipy",
    "scikit-learn": "sklearn",
    "statsmodels": "statsmodels",
    "xgboost": "xgboost",
    "fastapi": "fastapi",
    "uvicorn": "uvicorn",
    "pydantic": "pydantic",
    "PyJWT": "jwt",
    "bcrypt": "bcrypt",
    "websockets": "websockets",
}

for package, module in packages.items():
    try:
        importlib.import_module(module)
        print(f"[PASS] {package}: {version(package)}")

    except Exception as exc:
        print(f"[FAIL] {package}: {exc}")
        errors.append(package)

print("\n[4] SQLITE TEST")

conn = None

try:
    conn = sqlite3.connect(":memory:")

    conn.execute("""
        CREATE TABLE test (
            id INTEGER PRIMARY KEY,
            power_w REAL NOT NULL
        )
    """)

    conn.execute(
        "INSERT INTO test (power_w) VALUES (?)",
        (150.0,)
    )

    conn.commit()

    result = conn.execute(
        "SELECT power_w FROM test"
    ).fetchone()

    if result != (150.0,):
        raise RuntimeError("Unexpected SQLite result")

    print("[PASS] SQLite:", sqlite3.sqlite_version)
    print("[PASS] Create, insert and select")

except Exception as exc:
    print("[FAIL] SQLite:", exc)
    errors.append("SQLite")

finally:
    if conn is not None:
        conn.close()

print("\n[5] MQTT TCP CONNECTION")

host = "localhost"
port = 1883

try:
    with socket.create_connection(
        (host, port), timeout=3
    ):
        print(f"[PASS] TCP port {host}:{port}")
        print("MQTT publish/subscribe not verified yet")

except OSError as exc:
    print("[FAIL] MQTT TCP connection:", exc)
    errors.append("MQTT TCP connection")

print("\n" + "=" * 65)

if errors:
    print("RESULT: ENVIRONMENT NOT READY")

    for error in errors:
        print(" -", error)

    sys.exit(1)

else:
    print("RESULT: BASIC ENVIRONMENT CHECK PASSED")
    print("Complete MQTT message testing before approval.")

print("=" * 65)
