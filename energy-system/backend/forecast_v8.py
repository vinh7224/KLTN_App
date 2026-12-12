"""Phase 8 forecast publication on an explicit integration workspace.

Live mode uses only closed, accepted V5 aggregates. Review mode imports an
already verified synthetic Phase 7 experiment without changing its timestamps.
Neither mode writes a default energy.db or synthesizes sensor measurements.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import shutil
import sqlite3
import sys
import time
import uuid

from phase8_common import Config, connection, load, process_lock

SLOT = 900
HORIZON = 96
GRID_SLOTS = 4032
GRACE = 30
MODELS = ("naive", "arima", "xgboost")
ARTIFACT_FILES = (
    "input_series.csv", "validation.json", "test_predictions.csv",
    "test_metrics.json", "arima_evaluation.json", "xgboost_evaluation.json",
    "arima_final.json", "xgboost_final.json", "forecast_24h.csv",
    "forecast_review.sqlite3", "manifest.json",
)


class WaitingForData(ValueError):
    """A normal unavailable forecast, not a zero-power forecast."""


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _epoch(value):
    if not isinstance(value, str):
        raise ValueError("Expected an ISO timestamp")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.microsecond:
        raise ValueError("Timestamp requires timezone and integer seconds")
    return int(stamp.timestamp())


def _iso(value):
    return datetime.fromtimestamp(int(value), timezone.utc).isoformat().replace("+00:00", "Z")


def _read_json(path):
    def reject(value):
        raise ValueError("Nonfinite JSON number: " + value)
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON field: " + key)
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding="utf-8"),
                      parse_constant=reject, object_pairs_hook=unique)


def _tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def install(conn):
    """Add provenance tables; preserve the legacy forecast table contracts."""
    if conn.in_transaction:
        raise ValueError("Commit the caller transaction before installing Phase 8 forecast tables")
    required = {
        "forecasts": {"device_id", "made_at", "slot", "step", "p_hat", "model"},
        "forecast_metrics": {"made_at", "model", "mae", "rmse", "wape", "smape", "n"},
    }
    for table, columns in required.items():
        actual = {row[1] for row in conn.execute("PRAGMA table_info(" + table + ")")}
        if not columns.issubset(actual):
            raise ValueError("Missing compatible table: " + table)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""CREATE TABLE IF NOT EXISTS phase8_forecast_runs (
            run_key TEXT PRIMARY KEY,
            device_id TEXT NOT NULL, source TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('review','live')),
            origin_utc INTEGER NOT NULL, made_at INTEGER NOT NULL UNIQUE,
            input_signature TEXT NOT NULL, artifact_sha256 TEXT NOT NULL,
            artifact_path TEXT NOT NULL, published_at REAL NOT NULL,
            metadata_json TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS phase8_forecast_state (
            device_id TEXT PRIMARY KEY, state TEXT NOT NULL,
            updated_at REAL NOT NULL, detail_json TEXT NOT NULL)""")
        conn.execute("""CREATE INDEX IF NOT EXISTS ix_p8_forecast_device
            ON phase8_forecast_runs(device_id,made_at DESC)""")
        conn.execute("""CREATE INDEX IF NOT EXISTS ix_p8_forecasts_lookup
            ON forecasts(device_id,model,made_at DESC,step)""")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _set_state_sql(conn, device, state, detail, timestamp):
    conn.execute("""INSERT INTO phase8_forecast_state VALUES (?,?,?,?)
        ON CONFLICT(device_id) DO UPDATE SET state=excluded.state,
        updated_at=excluded.updated_at,detail_json=excluded.detail_json""",
        (device, state, timestamp, _json(detail)))


def _state(cfg, state, detail, timestamp=None):
    timestamp = time.time() if timestamp is None else timestamp
    with connection(cfg) as conn, conn:
        _set_state_sql(conn, cfg.device_id, state, detail, timestamp)
    return {"state": state, "device_id": cfg.device_id, "source": cfg.source, **detail}


def latest_status(conn, device_id):
    """Read-only status; safe to call before a forecast has ever been made."""
    tables = _tables(conn)
    result = {"device_id": device_id, "state": "waiting_for_data",
              "reason": "No published Phase 8 forecast", "latest_run": None}
    if "phase8_forecast_state" in tables:
        row = conn.execute("""SELECT state,updated_at,detail_json
            FROM phase8_forecast_state WHERE device_id=?""", (device_id,)).fetchone()
        if row:
            result.update(state=row[0], updated_at=row[1], detail=json.loads(row[2]))
            result.pop("reason", None)
    if "phase8_forecast_runs" in tables:
        row = conn.execute("""SELECT run_key,source,kind,origin_utc,made_at,
            artifact_path,published_at,metadata_json FROM phase8_forecast_runs
            WHERE device_id=? ORDER BY made_at DESC LIMIT 1""", (device_id,)).fetchone()
        if row:
            result["latest_run"] = dict(zip(
                ("run_key", "source", "kind", "forecast_start_utc", "made_at",
                 "artifact_path", "published_at", "metadata"), row))
            result["latest_run"]["metadata"] = json.loads(row[7])
            result["latest_run"]["forecast_end_exclusive"] = row[3] + HORIZON * SLOT
            result["latest_run"]["metrics_scope"] = "historical_test_windows"
            if "updated_at" not in result:
                result["state"] = "published"
                result.pop("reason", None)
    return result


def latest_metrics(conn, device_id):
    """Legacy metric columns, selected through a device-specific published run."""
    if "phase8_forecast_runs" not in _tables(conn):
        return []
    row = conn.execute("""SELECT made_at FROM phase8_forecast_runs
        WHERE device_id=? ORDER BY made_at DESC LIMIT 1""", (device_id,)).fetchone()
    if row is None:
        return []
    fields = ("made_at", "model", "mae", "rmse", "wape", "smape", "n")
    rows = conn.execute("""SELECT made_at,model,mae,rmse,wape,smape,n
        FROM forecast_metrics WHERE made_at=? ORDER BY model""", (row[0],))
    return [dict(zip(fields, item)) for item in rows]


def _read_inputs(conn, cfg, start, end):
    """Consistent model-input snapshot, including dirty-slot protection."""
    tables = _tables(conn)
    if not {"agg_15min", "phase5_slot_quality"}.issubset(tables):
        raise WaitingForData("Run the Phase 8 scheduler to create V5 aggregates first")
    sources = {r[0] for r in conn.execute(
        "SELECT DISTINCT source FROM phase5_slot_quality WHERE device_id=?", (cfg.device_id,))}
    if not sources:
        raise WaitingForData("No V5 quality records exist for this device")
    if sources != {cfg.source}:
        raise ValueError("V5 source mismatch; expected one source " + cfg.source)
    first = conn.execute("SELECT MIN(slot) FROM phase5_slot_quality WHERE device_id=?",
                         (cfg.device_id,)).fetchone()[0]
    if first is None or first > start:
        raise WaitingForData("Need at least 42 days of V5 history ending at the current closed boundary")
    if "phase8_dirty_slots" in tables:
        dirty = conn.execute("""SELECT COUNT(*) FROM phase8_dirty_slots
            WHERE device_id=? AND slot>=? AND slot<?""", (cfg.device_id, start, end)).fetchone()[0]
        if dirty:
            raise WaitingForData("Aggregation is pending for %d closed slots; run the scheduler first" % dirty)
    data = {}
    schemas = {}
    for table in ("agg_15min", "phase5_slot_quality"):
        schemas[table] = conn.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name=?",
                                     (table,)).fetchone()[0]
        data[table] = [tuple(row) for row in conn.execute(
            "SELECT * FROM " + table + " WHERE device_id=? AND slot>=? AND slot<? ORDER BY slot",
            (cfg.device_id, start, end))]
    a = GRID_SLOTS * 70 // 100
    b = GRID_SLOTS * 85 // 100
    bounds = (start, start + a * SLOT, start + b * SLOT, end)
    counts = []
    for lo, hi in zip(bounds, bounds[1:]):
        counts.append(conn.execute("""SELECT COUNT(*) FROM phase5_slot_quality q
            JOIN agg_15min a ON a.device_id=q.device_id AND a.slot=q.slot
            WHERE q.device_id=? AND q.slot>=? AND q.slot<? AND q.status='accepted'""",
            (cfg.device_id, lo, hi)).fetchone()[0])
    if any(n < .8 * length for n, length in zip(counts, (a, b-a, GRID_SLOTS-b))):
        raise WaitingForData(f"Each chronological split needs >=80% accepted V5 slots; observed={counts}")
    last = conn.execute("""SELECT MAX(slot) FROM phase5_slot_quality
        WHERE device_id=? AND slot>=? AND slot<? AND status='accepted'""",
        (cfg.device_id, start, end)).fetchone()[0]
    if last is None or last < end - 4 * SLOT:
        raise WaitingForData("Latest accepted aggregate is more than one hour behind the forecast origin")
    signature = hashlib.sha256(_json({"device": cfg.device_id, "source": cfg.source,
        "start": start, "end": end, "tables": data}).encode("utf-8")).hexdigest()
    return data, schemas, signature, counts


def _save_snapshot(path, data, schemas):
    with closing(sqlite3.connect(path)) as conn, conn:
        for table in ("agg_15min", "phase5_slot_quality"):
            conn.execute(schemas[table])
            rows = data[table]
            if rows:
                conn.executemany("INSERT INTO " + table + " VALUES (" +
                                 ",".join("?" for _ in rows[0]) + ")", rows)


def _verify(workspace):
    from verify_phase7 import verify
    verify(workspace)


def _execute_v7(snapshot, cfg, start, end, output):
    from forecast_v7 import load_v5, run
    grid, power, coverage = load_v5(snapshot, cfg.device_id, cfg.source, start, end)
    run(grid, power, coverage, cfg.device_id, cfg.source, output,
        "Phase 8 consistent V5 snapshot: " + str(snapshot))


def _artifact_hash(folder):
    hashes = {}
    for name in ARTIFACT_FILES:
        path = folder / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("Missing ordinary Phase 7 artifact: " + name)
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashlib.sha256(_json(hashes).encode("utf-8")).hexdigest(), hashes


@dataclass(frozen=True)
class Bundle:
    manifest: dict
    made_at: int
    origin: int
    forecasts: tuple
    metrics: tuple
    artifact_hash: str
    file_hashes: dict


def _bundle(folder, cfg):
    manifest = _read_json(folder / "manifest.json")
    if manifest.get("status") != "complete":
        raise ValueError("Incomplete Phase 7 run")
    if manifest.get("device_id") != cfg.device_id or manifest.get("source") != cfg.source:
        raise ValueError("Experiment device/source does not match this workspace")
    made_at = _epoch(manifest["generated_at"])
    origin = _epoch(manifest["forecast_start"])
    end = _epoch(manifest["forecast_end_exclusive"])
    if origin % SLOT or end != origin + HORIZON * SLOT:
        raise ValueError("Invalid final forecast horizon")
    if _epoch(manifest["end_exclusive"]) != origin:
        raise ValueError("Forecast origin must equal the end of the input history")
    input_hash = hashlib.sha256((folder / "input_series.csv").read_bytes()).hexdigest()
    if input_hash != manifest.get("input_sha256"):
        raise ValueError("Input artifact hash mismatch")
    db_path = folder / "forecast_review.sqlite3"
    with closing(sqlite3.connect(db_path.resolve(strict=True).as_uri()+"?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Phase 7 output database integrity failed")
        run = conn.execute("SELECT device_id,source,generated_at,forecast_start_utc FROM phase7_run").fetchall()
        if run != [(cfg.device_id, cfg.source, made_at, origin)]:
            raise ValueError("Phase 7 run metadata disagrees with manifest")
        rows = tuple(conn.execute("""SELECT device_id,made_at,slot,step,p_hat,model
            FROM forecasts ORDER BY model,step"""))
        metrics = tuple(conn.execute("""SELECT made_at,model,mae,rmse,wape,smape,n
            FROM forecast_metrics ORDER BY model"""))
    if len(rows) != HORIZON * len(MODELS) or len(metrics) != len(MODELS):
        raise ValueError("Expected 288 forecasts and 3 metric rows")
    for model in MODELS:
        model_rows = [row for row in rows if row[5] == model]
        expected = [(origin+i*SLOT, i+1) for i in range(HORIZON)]
        if [(row[2], row[3]) for row in model_rows] != expected:
            raise ValueError("Invalid 96-step sequence for " + model)
        for device, created, slot, step, power, kind in model_rows:
            if device != cfg.device_id or created != made_at:
                raise ValueError("Mixed device or generated time in forecast rows")
            if type(power) not in (int, float) or not math.isfinite(power) or power < 0:
                raise ValueError("Invalid forecast power")
    if {row[1] for row in metrics} != set(MODELS) or len({row[6] for row in metrics}) != 1:
        raise ValueError("Invalid model set or unequal test target counts")
    for created, model, mae, rmse, wape, smape, n in metrics:
        if created != made_at or type(n) is not int or n <= 0:
            raise ValueError("Invalid metric identity/count")
        for value in (mae, rmse, smape):
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("Invalid error metric")
        if wape is not None and (type(wape) not in (int, float) or not math.isfinite(wape) or wape < 0):
            raise ValueError("Invalid WAPE")
    artifact_hash, file_hashes = _artifact_hash(folder)
    return Bundle(manifest, made_at, origin, rows, metrics, artifact_hash, file_hashes)


def _check_existing(conn, cfg, run_key, bundle=None):
    row = conn.execute("""SELECT made_at,artifact_sha256,artifact_path FROM phase8_forecast_runs
        WHERE run_key=? AND device_id=?""", (run_key, cfg.device_id)).fetchone()
    if row is None:
        return False
    forecast_rows = tuple(conn.execute("""SELECT device_id,made_at,slot,step,p_hat,model
        FROM forecasts WHERE device_id=? AND made_at=? ORDER BY model,step""", (cfg.device_id, row[0])))
    metric_rows = tuple(conn.execute("""SELECT made_at,model,mae,rmse,wape,smape,n
        FROM forecast_metrics WHERE made_at=? ORDER BY model""", (row[0],)))
    if len(forecast_rows) != 288 or len(metric_rows) != 3:
        raise ValueError("Previously published run is incomplete; restore its backup before retrying")
    if bundle is None:
        archive = (cfg.workspace / row[2]).resolve(strict=True)
        if not archive.is_relative_to(cfg.workspace.resolve()):
            raise ValueError("Published artifact path escapes its workspace")
        bundle = _bundle(archive, cfg)
    if row[1] != bundle.artifact_hash or tuple(map(tuple, forecast_rows)) != bundle.forecasts or tuple(map(tuple, metric_rows)) != bundle.metrics:
        raise ValueError("Previously published run differs from the verified artifact")
    return True


def _publish(cfg, folder, bundle, *, kind, run_key, signature, timestamp, expected_input=None):
    """Commit forecasts, evaluation metrics, and provenance together."""
    relative = str(folder.resolve().relative_to(cfg.workspace.resolve()))
    metadata = {
        "metrics_scope": "historical_test_windows",
        "final_forecast_has_actuals": False,
        "manifest": bundle.manifest,
        "file_sha256": bundle.file_hashes,
        "forecast_origin_delay_seconds": timestamp-bundle.origin,
        "source_note": ("Synthetic aggregate experiment; not hardware measurement"
                        if kind == "review" else
                        "V5 snapshot; hardware profile retains unverified source until independently verified"),
    }
    with connection(cfg) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            if expected_input is not None:
                start, end, expected_signature = expected_input
                current = _read_inputs(conn, cfg, start, end)[2]
                if current != expected_signature:
                    raise WaitingForData("V5 inputs changed during model fitting; rerun after aggregation settles")
            if _check_existing(conn, cfg, run_key, bundle):
                conn.rollback()
                return {"state": "already_published", "run_key": run_key,
                        "made_at": bundle.made_at, "forecast_rows": 288}
            collision = conn.execute("""SELECT 1 FROM forecasts WHERE made_at=?
                UNION ALL SELECT 1 FROM forecast_metrics WHERE made_at=? LIMIT 1""",
                (bundle.made_at, bundle.made_at)).fetchone()
            if collision:
                raise ValueError("made_at collision with existing data; refusing to overwrite legacy forecasts/metrics")
            conn.executemany("""INSERT INTO forecasts
                (device_id,made_at,slot,step,p_hat,model) VALUES(?,?,?,?,?,?)""", bundle.forecasts)
            conn.executemany("""INSERT INTO forecast_metrics
                (made_at,model,mae,rmse,wape,smape,n) VALUES(?,?,?,?,?,?,?)""", bundle.metrics)
            conn.execute("""INSERT INTO phase8_forecast_runs
                (run_key,device_id,source,kind,origin_utc,made_at,input_signature,
                 artifact_sha256,artifact_path,published_at,metadata_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (run_key,cfg.device_id,cfg.source,kind,bundle.origin,bundle.made_at,
                 signature,bundle.artifact_hash,relative,timestamp,_json(metadata)))
            detail = {"run_key":run_key,"made_at":bundle.made_at,
                      "forecast_start_utc":bundle.origin,"forecast_rows":288,
                      "kind":kind,"artifact_path":relative,
                      "metrics_scope":"historical_test_windows"}
            _set_state_sql(conn,cfg.device_id,"published",detail,timestamp)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    return {"state":"published","device_id":cfg.device_id,"source":cfg.source,**detail}


def _new_run_folder(cfg, prefix):
    base = cfg.workspace / "forecasts"
    if base.is_symlink():
        raise ValueError("Forecast artifact directory must stay inside its workspace")
    base.mkdir(exist_ok=True)
    folder = base / (prefix + "_" + time.strftime("%Y%m%dT%H%M%SZ",time.gmtime()) + "_" + uuid.uuid4().hex[:12])
    folder.mkdir(exist_ok=False)
    return folder


def import_review(cfg: Config, phase7_workspace):
    """Import a copied and verified synthetic experiment into a review profile only."""
    if cfg.mode != "review" or cfg.source != "synthetic_aggregate_fixture":
        raise ValueError("Phase 7 synthetic results require a separate --mode review workspace")
    original = Path(phase7_workspace).expanduser().resolve(strict=True)
    manifest = _read_json(original / "manifest.json")
    if manifest.get("device_id") != cfg.device_id or manifest.get("source") != cfg.source:
        raise ValueError("Review device/source mismatch")
    with process_lock(cfg,"forecast"):
        original_bundle = _bundle(original,cfg)
        run_key = "review:" + original_bundle.artifact_hash
        with connection(cfg,readonly=True) as conn:
            if _check_existing(conn,cfg,run_key,original_bundle):
                return {"state":"already_published","run_key":run_key,
                        "made_at":original_bundle.made_at,"forecast_rows":288}
        destination = _new_run_folder(cfg,"review") / "results"
        destination.mkdir()
        for name in ARTIFACT_FILES:
            source = original / name
            if not source.is_file() or source.is_symlink():
                raise ValueError("Missing ordinary Phase 7 artifact: " + name)
            shutil.copyfile(source,destination/name)
        _verify(destination)
        bundle = _bundle(destination,cfg)
        run_key = "review:" + bundle.artifact_hash
        result = _publish(cfg,destination,bundle,kind="review",run_key=run_key,
                          signature=bundle.manifest["input_sha256"],timestamp=time.time())
        return result


def run_live(cfg: Config, *, now=None):
    """Train/evaluate on the latest 42 days and publish only a still-current origin.

    The optional clock is for deterministic tests. CLI always uses wall-clock UTC.
    A normal shortage returns waiting_for_data and publishes no replacement.
    """
    if cfg.mode not in ("simulation","hardware") or cfg.source not in ("simulation","unverified"):
        raise ValueError("Live forecasting requires simulation or hardware profile")
    reference = time.time() if now is None else now
    if type(reference) not in (int,float) or not math.isfinite(reference) or reference <= 0:
        raise ValueError("Invalid forecast clock")
    started_monotonic = time.monotonic()
    end = int((reference-GRACE)//SLOT)*SLOT
    start = end-GRID_SLOTS*SLOT
    detail = {"required_grid_slots":GRID_SLOTS,"start_utc":start,"end_exclusive_utc":end}
    with process_lock(cfg,"forecast"):
        try:
            with connection(cfg,readonly=True) as conn:
                conn.execute("BEGIN")
                data,schemas,signature,counts = _read_inputs(conn,cfg,start,end)
                code_hash = hashlib.sha256(Path(__file__).with_name("forecast_v7.py").read_bytes()).hexdigest()
                run_key = "live:" + hashlib.sha256(_json(
                    [cfg.device_id,cfg.source,end,signature,code_hash]).encode()).hexdigest()
                existing = _check_existing(conn,cfg,run_key)
            if existing:
                result = _state(cfg,"published",{**detail,"run_key":run_key,
                    "reason":"The identical input and origin were already published"},reference)
                result["state"] = "already_published"
                return result
            run_folder = _new_run_folder(cfg,"live")
            snapshot = run_folder / "input_snapshot.sqlite3"
            _save_snapshot(snapshot,data,schemas)
            _state(cfg,"training",{**detail,"input_signature":signature,
                "observed_per_split":counts,"run_folder":str(run_folder.relative_to(cfg.workspace))},reference)
            output = run_folder / "results"
            _execute_v7(snapshot,cfg,start,end,output)
            _verify(output)
            bundle = _bundle(output,cfg)
            if bundle.origin != end:
                raise ValueError("Forecast origin changed during the experiment")
            finished = time.time() if now is None else reference+time.monotonic()-started_monotonic
            if int((finished-GRACE)//SLOT)*SLOT != end:
                return _state(cfg,"superseded",{**detail,
                    "reason":"A newer closed interval became available during fitting; rerun for a current origin",
                    "artifact_path":str(output.relative_to(cfg.workspace))},finished)
            return _publish(cfg,output,bundle,kind="live",run_key=run_key,
                signature=signature,timestamp=finished,expected_input=(start,end,signature))
        except WaitingForData as exc:
            return _state(cfg,"waiting_for_data",{**detail,"reason":str(exc)},reference)
        except KeyboardInterrupt:
            _state(cfg,"cancelled",{**detail,"reason":"Model run stopped by the operator"},reference)
            raise
        except Exception as exc:
            _state(cfg,"failed",{**detail,"reason":str(exc)},reference)
            raise


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="command",required=True)
    live=commands.add_parser("live",help="Publish from current accepted V5 history")
    live.add_argument("--workspace",required=True)
    review=commands.add_parser("import-review",help="Import the accepted synthetic Phase 7 run")
    review.add_argument("--workspace",required=True)
    review.add_argument("--phase7-workspace",required=True)
    args=parser.parse_args(argv)
    try:
        cfg=load(args.workspace)
        result=run_live(cfg) if args.command=="live" else import_review(cfg,args.phase7_workspace)
        print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
        if result["state"] in ("published","already_published"):
            print("RESULT: PHASE8 FORECAST PASSED")
        else:
            print("RESULT: PHASE8 FORECAST WAITING (no new forecast published)")
        return 0
    except KeyboardInterrupt:
        print("PHASE8 FORECAST STOPPED; no incomplete run was published",file=sys.stderr)
        return 130
    except (OSError,ValueError,RuntimeError,sqlite3.Error,ImportError) as exc:
        print("PHASE8 FORECAST FAILED:",str(exc),file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
