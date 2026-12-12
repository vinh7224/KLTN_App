"""Shared explicit workspace configuration for Phase 8 (no production defaults)."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time

ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
SIM_ID = re.compile(r"esp32_sim_[A-Za-z0-9_-]{1,48}\Z")

@dataclass(frozen=True)
class Config:
    workspace: Path
    db_path: Path
    run_id: str
    mode: str
    source: str
    device_id: str
    mqtt_host: str
    mqtt_port: int
    mqtt_user: str
    allowed_origins: tuple[str, ...] = ("http://localhost:8081", "http://127.0.0.1:8081")

def load(workspace) -> Config:
    folder = Path(workspace).expanduser().resolve(strict=True)
    data = json.loads((folder / "phase8.json").read_text(encoding="utf-8"))
    if data.get("schema_version") != 8 or data.get("database") != "working.sqlite3":
        raise ValueError("Not a Phase 8 workspace; use phase8.py init first")
    mode = data.get("mode")
    source = {"simulation": "simulation", "hardware": "unverified",
              "review": "synthetic_aggregate_fixture"}.get(mode)
    device = data.get("device_id")
    if source is None or data.get("source") != source:
        raise ValueError("Invalid workspace mode/source")
    if not isinstance(device, str) or ID.fullmatch(device) is None:
        raise ValueError("Invalid device_id")
    if mode == "simulation" and SIM_ID.fullmatch(device) is None:
        raise ValueError("Simulation device must start with esp32_sim_")
    if mode == "hardware" and SIM_ID.fullmatch(device):
        raise ValueError("Hardware profile cannot use a simulation device ID")
    database = folder / "working.sqlite3"
    if database.is_symlink() or database.resolve(strict=True).parent != folder:
        raise ValueError("Workspace database must be an ordinary file inside this workspace")
    host = data.get("mqtt_host")
    port = data.get("mqtt_port")
    user = data.get("mqtt_user")
    run_id = data.get("run_id")
    if not isinstance(host, str) or not host or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid MQTT host/port")
    if not isinstance(user, str) or not user or not isinstance(run_id, str) or not run_id:
        raise ValueError("Invalid MQTT username or run ID")
    origins = data.get("allowed_origins", ["http://localhost:8081", "http://127.0.0.1:8081"])
    if not isinstance(origins, list) or not all(isinstance(v, str) and v for v in origins):
        raise ValueError("Invalid allowed_origins")
    cfg = Config(folder, database, run_id, mode, source, device, host, port, user, tuple(origins))
    with connection(cfg, readonly=True) as conn:
        actual = dict(conn.execute("SELECT key,value FROM phase8_meta WHERE key IN ('run_id','mode','source','device_id')"))
        expected = {"run_id": run_id, "mode": mode, "source": source, "device_id": device}
        if actual != expected:
            raise ValueError("Config/database identity or profile mismatch")
    return cfg

def connect(config: Config, *, readonly: bool = False) -> sqlite3.Connection:
    path = config.db_path.resolve(strict=True)
    if path.parent != config.workspace or path.name != "working.sqlite3":
        raise ValueError("Refusing database outside configured workspace")
    conn = sqlite3.connect(path.as_uri() + ("?mode=ro" if readonly else "?mode=rw"),
                           uri=True, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        if readonly:
            conn.execute("PRAGMA query_only=ON")
        else:
            conn.execute("PRAGMA synchronous=FULL")
        return conn
    except BaseException:
        conn.close()
        raise

@contextmanager
def connection(config: Config, *, readonly: bool = False):
    conn = connect(config, readonly=readonly)
    try:
        yield conn
    finally:
        conn.close()

def install_meta(conn: sqlite3.Connection):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS phase8_meta (
        key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS phase8_runtime (
        component TEXT PRIMARY KEY, updated_at REAL NOT NULL,
        state TEXT NOT NULL, detail TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS phase8_dirty_slots (
        device_id TEXT NOT NULL, slot INTEGER NOT NULL, version INTEGER NOT NULL,
        PRIMARY KEY(device_id,slot));
    CREATE TABLE IF NOT EXISTS phase8_device_state (
        device_id TEXT PRIMARY KEY, presence TEXT, last_presence_at REAL,
        presence_retained INTEGER, last_message_at REAL, last_valid_at REAL,
        last_boot INTEGER, last_seq INTEGER);
    """)

def runtime(conn, component, state, detail=None, *, now=None):
    timestamp = time.time() if now is None else now
    encoded = json.dumps(detail or {}, ensure_ascii=False, allow_nan=False)
    with conn:
        conn.execute("""INSERT INTO phase8_runtime VALUES(?,?,?,?)
            ON CONFLICT(component) DO UPDATE SET updated_at=excluded.updated_at,
            state=excluded.state,detail=excluded.detail""",
            (component, timestamp, state, encoded))

def secret(config: Config) -> str:
    value = (config.workspace / "api_secret.txt").read_text(encoding="ascii").strip()
    if len(value) < 32:
        raise ValueError("Invalid Phase 8 API signing secret")
    return value

@contextmanager
def process_lock(config: Config, role: str):
    if role not in ("ingest", "scheduler", "forecast", "api"):
        raise ValueError("Invalid process role")
    handle = open(config.workspace / ("." + role + ".lock"), "a+b")
    locked = False
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as exc:
            raise RuntimeError(f"Another {role} process already owns this workspace") from exc
        yield
    finally:
        if locked:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()

