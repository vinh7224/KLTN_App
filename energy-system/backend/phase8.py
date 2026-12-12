"""Phase 8 workspace lifecycle and end-to-end checks for the existing KLTN_App."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
from getpass import getpass
import hashlib
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

from phase8_common import Config, ID, SIM_ID, connection, install_meta, load

BACKEND = Path(__file__).resolve().parent
MODES = {"simulation": "simulation", "hardware": "unverified", "review": "synthetic_aggregate_fixture"}


def dump(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


def utc(value):
    return None if value is None else datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def _preserve_snapshot(snapshot, working):
    from db_phase4 import ro, objects, columns, fingerprint, integrity, ident
    fingerprints = {}
    with closing(ro(snapshot)) as before, closing(ro(working)) as after:
        before.execute("BEGIN")
        after.execute("BEGIN")
        integrity(before)
        integrity(after)
        for name in objects(before, "table"):
            old_columns = columns(before, name)
            if not set(old_columns).issubset(columns(after, name)):
                raise RuntimeError("Original columns lost: " + name)
            a, b = fingerprint(before, name, old_columns), fingerprint(after, name, old_columns)
            if a != b:
                raise RuntimeError("Original rows changed during initialization: " + name)
            fingerprints[name] = {"rows": a[0], "sha256": a[1], "columns": old_columns}
    return fingerprints


def init_workspace(workspace, *, mode="simulation", device_id=None, source_db=None,
                   mqtt_host="127.0.0.1", mqtt_port=1883, mqtt_user="backend", allowed_origins=None):
    """Create a new integration DB or additive working copy; never edit a source DB."""
    from db_phase4 import backup, integrity, columns
    import aggregate_v5
    import pipeline_v8
    import forecast_v8

    if mode not in MODES:
        raise ValueError("Unknown profile")
    device_id = device_id or {"simulation": "esp32_sim_01", "hardware": "esp32-01",
                             "review": "esp32_sim_phase7_fixture"}[mode]
    if not isinstance(device_id, str) or not ID.fullmatch(device_id):
        raise ValueError("Invalid device_id")
    if mode == "simulation" and not SIM_ID.fullmatch(device_id):
        raise ValueError("Simulation device_id must start with esp32_sim_")
    if mode == "hardware" and SIM_ID.fullmatch(device_id):
        raise ValueError("Hardware profile cannot use a simulation identifier")
    if mode == "review" and source_db is not None:
        raise ValueError("Review imports use forecast_v8.py import-review, not --source-db")
    if not mqtt_host or not mqtt_user or type(mqtt_port) is not int or not 1 <= mqtt_port <= 65535:
        raise ValueError("Invalid MQTT configuration")
    source = Path(source_db).expanduser().resolve(strict=True) if source_db else None
    folder = Path(workspace).expanduser().resolve()
    if folder.exists():
        raise FileExistsError(f"Workspace already exists: {folder}; select a new name, keep existing results")
    if source is not None:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as c:
            c.execute("PRAGMA query_only=ON")
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='phase8_meta'").fetchone():
                raise ValueError("A Phase 8 DB already has workspace identity; use its existing workspace")
            integrity(c)
    folder.mkdir(parents=True, exist_ok=False)
    db = folder / "working.sqlite3"
    run_id = uuid.uuid4().hex
    try:
        if source is not None:
            backup(source, folder / "snapshot.sqlite3")
            backup(folder / "snapshot.sqlite3", db)
        else:
            with db.open("xb"):
                pass
        with closing(sqlite3.connect(db, timeout=5)) as c:
            c.execute("PRAGMA foreign_keys=ON")
            c.executescript((BACKEND / "db" / "schema.sql").read_text(encoding="utf-8"))
            for table, name, kind in (("forecast_metrics", "wape", "REAL"),
                    ("clean_samples", "relay_state", "INTEGER"),
                    ("events", "commanded_state", "TEXT"),
                    ("events", "verified_contact_state", "TEXT")):
                if name not in columns(c, table):
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            c.commit()
            install_meta(c)
            pipeline_v8.install(c)
            aggregate_v5.install(c)
            forecast_v8.install(c)
            c.execute("PRAGMA synchronous=FULL")
            with c:
                c.executemany("INSERT INTO phase8_meta(key,value) VALUES(?,?)", [
                    ("run_id", run_id), ("created_at", utc(time.time())),
                    ("mode", mode), ("source", MODES[mode]), ("device_id", device_id)])
                c.execute("CREATE INDEX IF NOT EXISTS ix_p8_latest ON clean_samples(device_id,ts DESC) WHERE flag=0")
                c.execute("CREATE INDEX IF NOT EXISTS ix_p8_rx_time ON rx_log(device_id,recv_ts)")
                # Existing accepted samples need a first V5 review when a legacy copy is used.
                c.execute("""INSERT OR IGNORE INTO phase8_dirty_slots(device_id,slot,version)
                    SELECT device_id,(ts/900)*900,1 FROM clean_samples
                    WHERE device_id=? AND typeof(ts)='integer' AND ts>0 GROUP BY device_id,(ts/900)*900""", (device_id,))
            integrity(c)
            if mode != "review":
                sources = {r[0] for r in c.execute("SELECT DISTINCT source FROM clean_samples WHERE device_id=?", (device_id,))}
                if sources and sources != {MODES[mode]}:
                    raise ValueError(f"Existing device provenance {sources} does not match profile {MODES[mode]}")
        preservation = _preserve_snapshot(folder / "snapshot.sqlite3", db) if source else {}
        dump(folder / "initialization.json", {"source_read_only": str(source) if source else None,
            "preserved_tables": preservation, "initialized_utc": utc(time.time()),
            "note": "Additive working copy. Original input columns/rows verified; not live hardware acceptance."})
        fd = os.open(folder / "api_secret.txt", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(secrets.token_urlsafe(48) + "\n")
        dump(folder / "phase8.json", {"schema_version": 8, "run_id": run_id,
            "database": "working.sqlite3", "mode": mode, "source": MODES[mode],
            "device_id": device_id, "mqtt_host": mqtt_host, "mqtt_port": mqtt_port,
            "mqtt_user": mqtt_user, "allowed_origins": allowed_origins or ["http://localhost:8081", "http://127.0.0.1:8081"]})
        cfg = load(folder)
        from grafana_v8 import generate
        generate(cfg)
        print("WORKSPACE:", folder)
        print("DATABASE:", db)
        print("PROFILE:", mode, "SOURCE:", MODES[mode], "DEVICE:", device_id)
        print("MQTT:", mqtt_host, mqtt_port, "USER:", mqtt_user)
        print("ORIGINAL INPUT TABLES PRESERVED:", len(preservation))
        print("GRAFANA DASHBOARD:", folder / "phase8_dashboard.json")
        print("RESULT: PHASE8 INITIALIZATION PASSED")
        return cfg
    except BaseException as exc:
        (folder / "INIT_FAILED.txt").write_text(type(exc).__name__ + ": " + str(exc) + "\nKeep this folder for diagnosis; retry with a new workspace.\n", encoding="utf-8")
        raise


def create_user(cfg, username, password, role="viewer"):
    import bcrypt
    if not username or len(username) > 64 or role not in ("viewer", "admin"):
        raise ValueError("Invalid username/role")
    encoded = password.encode("utf-8")
    if not 8 <= len(encoded) <= 72:
        raise ValueError("API password must be 8..72 UTF-8 bytes (bcrypt limit)")
    hashed = bcrypt.hashpw(encoded, bcrypt.gensalt()).decode("ascii")
    with connection(cfg) as c, c:
        c.execute("INSERT INTO users(username,pw_hash,role) VALUES(?,?,?)", (username, hashed, role))
    print("API USER CREATED:", username, "ROLE:", role)


def report(cfg, *, expected_samples=None, min_accepted_slots=None):
    from db_phase4 import integrity
    from forecast_v8 import latest_status
    with connection(cfg, readonly=True) as c:
        c.execute("BEGIN")
        integrity(c)
        counts = {t: c.execute(f"SELECT COUNT(*) FROM {t} WHERE device_id=?", (cfg.device_id,)).fetchone()[0]
                  for t in ("raw_samples", "rx_log", "clean_samples", "agg_15min", "phase5_slot_quality", "forecasts")}
        outcomes = dict(c.execute("SELECT outcome,COUNT(*) FROM rx_log WHERE device_id=? GROUP BY outcome", (cfg.device_id,)))
        quality = dict(c.execute("SELECT status,COUNT(*) FROM phase5_slot_quality WHERE device_id=? GROUP BY status", (cfg.device_id,)))
        latest = c.execute("SELECT ts,recv_ts,boot,seq,source FROM clean_samples WHERE device_id=? AND flag=0 ORDER BY ts DESC,recv_ts DESC LIMIT 1", (cfg.device_id,)).fetchone()
        boots = []
        for b in c.execute("""SELECT boot,COUNT(*) AS n,MIN(seq) AS first,MAX(seq) AS last,MIN(ts),MAX(ts)
                FROM clean_samples WHERE device_id=? AND flag=0 GROUP BY boot ORDER BY MAX(ts)""", (cfg.device_id,)):
            boots.append({"boot": b[0], "samples": b[1], "first_seq": b[2], "last_seq": b[3],
                          "missing_within_observed_sequence_span": max(0, b[3]-b[2]+1-b[1]),
                          "first_ts_utc": utc(b[4]), "last_ts_utc": utc(b[5])})
        time_gaps = c.execute("""WITH stamps AS (SELECT DISTINCT ts FROM clean_samples WHERE device_id=? AND flag=0),
            gaps AS (SELECT ts,LAG(ts) OVER(ORDER BY ts) AS prev FROM stamps)
            SELECT COUNT(*),COALESCE(MAX(ts-prev),0) FROM gaps WHERE ts-prev>2""", (cfg.device_id,)).fetchone()
        published_kind = "review" if cfg.mode == "review" else "live"
        eligible = c.execute("""SELECT COUNT(*) FROM forecasts WHERE device_id=? AND made_at=(
            SELECT MAX(made_at) FROM phase8_forecast_runs WHERE device_id=? AND source=? AND kind=?
            AND (kind='review' OR origin_utc+86400>?))""", (cfg.device_id,cfg.device_id,cfg.source,published_kind,int(time.time()))).fetchone()[0]
        dirty = c.execute("SELECT COUNT(*) FROM phase8_dirty_slots WHERE device_id=?", (cfg.device_id,)).fetchone()[0]
        states = [dict(x) for x in c.execute("SELECT * FROM phase8_runtime ORDER BY component")]
        for state in states:
            state["detail"] = json.loads(state["detail"])
        data = {"workspace": str(cfg.workspace), "database": str(cfg.db_path), "run_id": cfg.run_id,
                "mode": cfg.mode, "source": cfg.source, "device_id": cfg.device_id,
                "rows": counts, "outcomes": outcomes, "slot_quality": quality,
                "latest": dict(latest) if latest else None, "boots": boots,
                "timestamp_gaps_gt_2s": time_gaps[0], "max_timestamp_gap_s": time_gaps[1],
                "pending_dirty_slots": dirty, "published_current_forecast_rows": eligible, "runtime": states,
                "forecast_status": latest_status(c, cfg.device_id), "integrity": "ok"}
        if latest:
            data["latest"]["time_utc"] = utc(latest["ts"])
            data["latest"]["age_seconds"] = round(time.time()-latest["ts"], 3)
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
    if expected_samples is not None and counts["clean_samples"] != expected_samples:
        raise ValueError(f"Expected {expected_samples} clean samples, found {counts['clean_samples']}")
    if min_accepted_slots is not None and quality.get("accepted", 0) < min_accepted_slots:
        raise ValueError(f"Need at least {min_accepted_slots} closed accepted slots; current {quality.get('accepted',0)}")
    print("RESULT: PHASE8 DATABASE CHECK PASSED" if expected_samples is not None or min_accepted_slots is not None else "RESULT: PHASE8 REPORT READY (not hardware acceptance)")
    return data


def doctor(cfg=None, check_mqtt=False):
    print("PYTHON:", sys.version.replace("\n", " "))
    print("EXECUTABLE:", sys.executable)
    print("SQLITE:", sqlite3.sqlite_version)
    for module, dist in (("paho.mqtt.client", "paho-mqtt"), ("fastapi", "fastapi"),
            ("uvicorn", "uvicorn"), ("jwt", "PyJWT"), ("bcrypt", "bcrypt"),
            ("numpy", "numpy"), ("scipy", "scipy"), ("statsmodels", "statsmodels"), ("xgboost", "xgboost")):
        importlib.import_module(module)
        print("LIBRARY:", dist, importlib.metadata.version(dist))
    import paho.mqtt.client as mqtt
    if not hasattr(mqtt, "CallbackAPIVersion"):
        raise RuntimeError("paho-mqtt 2.x is required")
    if cfg:
        print("DATABASE:", cfg.db_path)
        print("PROFILE:", cfg.mode, "SOURCE:", cfg.source, "DEVICE:", cfg.device_id)
        if check_mqtt:
            with socket.create_connection((cfg.mqtt_host, cfg.mqtt_port), timeout=3):
                pass
            print("MQTT TCP REACHABLE (authentication/subscription still require receiver READY)")
    print("RESULT: PHASE8 ENVIRONMENT CHECK PASSED")


def backup_workspace(cfg):
    from db_phase4 import backup
    target = cfg.workspace / "backups"
    target.mkdir(exist_ok=True)
    dest = target / ("backup_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ") + ".sqlite3")
    backup(cfg.db_path, dest)
    print("SQLITE ONLINE BACKUP:", dest)
    return dest


def simulate(cfg, count, seed):
    if cfg.mode != "simulation":
        raise ValueError("Simulator may only publish to a simulation profile")
    import simulator_v2 as sim
    sim.DEVICE_ID, sim.HOST, sim.PORT, sim.USERNAME = cfg.device_id, cfg.mqtt_host, cfg.mqtt_port, cfg.mqtt_user
    sim.TOPIC = f"energy/diagnostics/phase2/{cfg.device_id}/samples"
    sim.STATUS_TOPIC = f"energy/diagnostics/phase2/{cfg.device_id}/presence"
    previous = sys.argv
    previous_password = os.environ.get("MQTT_PASS")
    try:
        if os.getenv("PHASE8_MQTT_PASSWORD"):
            os.environ["MQTT_PASS"] = os.environ["PHASE8_MQTT_PASSWORD"]
        sys.argv = [str(BACKEND / "simulator_v2.py"), "--count", str(count), "--seed", str(seed)]
        return sim.main() or 0
    finally:
        sys.argv = previous
        if previous_password is None:
            os.environ.pop("MQTT_PASS", None)
        else:
            os.environ["MQTT_PASS"] = previous_password


def serve(cfg, *, host="127.0.0.1", port=8008, forecast_every=3600):
    """Supervise explicit child processes; no old start_all or implicit energy.db."""
    if type(port) is not int or not 1 <= port <= 65535 or forecast_every < 0:
        raise ValueError("Invalid API port or forecast interval")
    jobs = [("api", "api_v8.py", ["--host", host, "--port", str(port)])]
    env = os.environ.copy()
    if cfg.mode != "review":
        password = os.getenv("PHASE8_MQTT_PASSWORD") or getpass("MQTT password (receiver): ")
        if not password:
            raise ValueError("MQTT password is empty")
        env["PHASE8_MQTT_PASSWORD"] = password
        jobs = [("ingest", "ingest_v8.py", []), ("scheduler", "scheduler_v8.py", ["--forecast-every", str(forecast_every)])] + jobs
    children = []
    stopped_by_user = False
    print("DATABASE:", cfg.db_path, flush=True)
    print("API:", f"http://{host}:{port}", "PROFILE:", cfg.mode, flush=True)
    print("Wait for receiver READY and API startup. Ctrl+C stops this Phase 8 stack.", flush=True)
    try:
        for name, script, extra in jobs:
            kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
            child_env = env if name == "ingest" else {k:v for k,v in env.items() if k != "PHASE8_MQTT_PASSWORD"}
            p = subprocess.Popen([sys.executable, "-u", str(BACKEND / script), "--workspace", str(cfg.workspace), *extra],
                                 cwd=BACKEND, env=child_env, stdin=subprocess.DEVNULL, **kwargs)
            children.append((name, p))
        while True:
            for name, p in children:
                code = p.poll()
                if code is not None:
                    raise RuntimeError(f"{name} exited with status {code}; stopping companion Phase 8 processes")
            time.sleep(0.3)
    except KeyboardInterrupt:
        stopped_by_user = True
        print("Stopping Phase 8 processes...", flush=True)
    finally:
        for _, p in children:
            if p.poll() is None:
                try:
                    if os.name == "nt":
                        p.send_signal(signal.CTRL_BREAK_EVENT)
                    else:
                        p.send_signal(signal.SIGINT)
                except OSError:
                    pass
        deadline = time.monotonic() + 6
        for _, p in children:
            if p.poll() is None:
                try:
                    p.wait(timeout=max(0.1, deadline-time.monotonic()))
                except subprocess.TimeoutExpired:
                    p.terminate()
        for _, p in children:
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=3)
    return 0 if stopped_by_user else 1


def check_api(cfg, url, username, password):
    base = url.rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise ValueError("API URL must begin with http:// or https://")
    def request(route, *, payload=None, token=None):
        headers = {"Accept": "application/json"}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(base + route, body, headers)
        with urllib.request.urlopen(req, timeout=5) as response:
            return json.load(response)
    health = request("/health")
    if health.get("workspace_id") != cfg.run_id:
        raise ValueError("Wrong API/workspace identity; check the server URL and port")
    login = request("/auth/login", payload={"username": username, "password": password})
    token = login["token"]
    status = request("/phase8/status", token=token)
    if status.get("workspace_id") != cfg.run_id:
        raise ValueError("Authenticated API workspace identity mismatch")
    latest = request("/latest", token=token)
    if latest.get("is_valid") and latest.get("device_id") != cfg.device_id:
        raise ValueError("API returned another device")
    for model in ("naive", "arima", "xgboost"):
        rows = request("/forecast?model=" + model, token=token)
        if rows and (len(rows) != 96 or {r["step"] for r in rows} != set(range(1,97))):
            raise ValueError("Incomplete forecast horizon: " + model)
        print("API FORECAST", model, "ROWS:", len(rows))
    print("API IDENTITY:", cfg.run_id)
    print("API DEVICE:", cfg.device_id, "SOURCE:", cfg.source)
    print("LATEST:", json.dumps(latest, ensure_ascii=False, allow_nan=False))
    print("RESULT: PHASE8 HTTP CHECK PASSED (App/Grafana visual checks remain separate)")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest="action", required=True)
    init = subs.add_parser("init")
    init.add_argument("--workspace", required=True)
    init.add_argument("--mode", choices=tuple(MODES), default="simulation")
    init.add_argument("--device-id")
    init.add_argument("--source-db")
    init.add_argument("--mqtt-host", default="127.0.0.1")
    init.add_argument("--mqtt-port", type=int, default=1883)
    init.add_argument("--mqtt-user", default="backend")
    init.add_argument("--allowed-origin", action="append")
    for name in ("report", "verify", "backup", "create-user", "serve", "simulate", "check-api", "grafana", "doctor"):
        sub = subs.add_parser(name)
        sub.add_argument("--workspace", required=name != "doctor")
        if name == "verify":
            sub.add_argument("--expected-samples", type=int)
            sub.add_argument("--min-accepted-slots", type=int)
        elif name == "create-user":
            sub.add_argument("--username", default="phase8_viewer")
            sub.add_argument("--role", choices=("viewer", "admin"), default="viewer")
        elif name == "serve":
            sub.add_argument("--host", default="127.0.0.1")
            sub.add_argument("--port", type=int, default=8008)
            sub.add_argument("--forecast-every", type=int, default=3600)
        elif name == "simulate":
            sub.add_argument("--count", type=int, default=60)
            sub.add_argument("--seed", type=int, default=42)
        elif name == "check-api":
            sub.add_argument("--url", default="http://127.0.0.1:8008")
            sub.add_argument("--username", default="phase8_viewer")
        elif name == "doctor":
            sub.add_argument("--check-mqtt", action="store_true")
    a = p.parse_args(argv)
    try:
        if a.action == "init":
            init_workspace(a.workspace, mode=a.mode, device_id=a.device_id, source_db=a.source_db,
                           mqtt_host=a.mqtt_host, mqtt_port=a.mqtt_port, mqtt_user=a.mqtt_user,
                           allowed_origins=a.allowed_origin)
            return 0
        cfg = load(a.workspace) if a.workspace else None
        if a.action == "doctor":
            doctor(cfg, a.check_mqtt)
        elif a.action == "report":
            report(cfg)
        elif a.action == "verify":
            if a.expected_samples is None and a.min_accepted_slots is None:
                raise ValueError("verify needs --expected-samples and/or --min-accepted-slots")
            if any(x is not None and x < 0 for x in (a.expected_samples, a.min_accepted_slots)):
                raise ValueError("Expected counts must be non-negative")
            report(cfg, expected_samples=a.expected_samples, min_accepted_slots=a.min_accepted_slots)
        elif a.action == "backup":
            backup_workspace(cfg)
        elif a.action == "create-user":
            first = getpass("New Phase 8 API password: ")
            second = getpass("Repeat password: ")
            if first != second:
                raise ValueError("Passwords do not match")
            create_user(cfg, a.username, first, a.role)
        elif a.action == "serve":
            return serve(cfg, host=a.host, port=a.port, forecast_every=a.forecast_every)
        elif a.action == "simulate":
            return simulate(cfg, a.count, a.seed)
        elif a.action == "check-api":
            check_api(cfg, a.url, a.username, getpass("Phase 8 API password: "))
        elif a.action == "grafana":
            from grafana_v8 import generate, check_queries
            generate(cfg)
            check_queries(cfg)
        return 0
    except (OSError, ValueError, RuntimeError, sqlite3.Error, urllib.error.URLError, ImportError) as exc:
        print("PHASE8 FAILED:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
