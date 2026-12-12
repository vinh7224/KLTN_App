"""Phase 8 monitoring API, compatible with the existing KLTN_App client.

All connections target an explicitly initialized workspace. Importing this module
does not open a database or start MQTT. Command endpoints are deliberately disabled
in this commissioning server; the original api.py is left unchanged.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import logging
import sqlite3
import threading
import time

import bcrypt
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi import WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from pydantic import BaseModel, Field

from phase8_common import connection, load, process_lock, runtime, secret

LOG = logging.getLogger("api_v8")
STALE_SECONDS = 10
LOGIN_WINDOW = 300
LOGIN_LIMIT = 5
TOKEN_SECONDS = 86400


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


def decode_access_token(token: str, signing_key: str, run_id: str) -> dict:
    """Validate expiry and bind sessions to one workspace, including WebSockets."""
    try:
        data = jwt.decode(
            token, signing_key, algorithms=["HS256"],
            options={"require": ["exp", "sub", "role", "workspace"]},
        )
        if (data.get("workspace") != run_id
                or data.get("role") not in ("admin", "viewer")
                or not isinstance(data.get("sub"), str) or not data["sub"]):
            raise ValueError("Invalid session claims")
        return data
    except (jwt.InvalidTokenError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=401, detail="Token không hợp lệ hoặc đã hết hạn") from exc


def create_app(workspace) -> FastAPI:
    cfg = load(workspace)
    signing_key = secret(cfg)
    security = HTTPBearer(auto_error=False)
    attempts: dict[str, list[float]] = {}
    attempts_lock = threading.Lock()
    started_at = time.time()

    @asynccontextmanager
    async def lifespan(app):
        with connection(cfg) as conn:
            runtime(conn, "api", "running", {"device_id": cfg.device_id, "mode": cfg.mode})
        try:
            yield
        finally:
            try:
                with connection(cfg) as conn:
                    runtime(conn, "api", "stopped")
            except (sqlite3.Error, OSError, ValueError):
                LOG.exception("Cannot record API shutdown status")

    app = FastAPI(title="KLTN Phase 8 — Monitoring integration", lifespan=lifespan)
    app.state.phase8_config = cfg
    app.add_middleware(
        CORSMiddleware, allow_origins=list(cfg.allowed_origins),
        allow_credentials=False, allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(sqlite3.Error)
    async def database_failure(request: Request, exc: sqlite3.Error):
        LOG.error("Database request failed: %s", type(exc).__name__)
        return JSONResponse(status_code=503, content={
            "detail": "Database chưa sẵn sàng; kiểm tra workspace và tiến trình Phase 8."
        })

    @app.exception_handler(OSError)
    async def workspace_failure(request: Request, exc: OSError):
        LOG.error("Workspace request failed: %s", type(exc).__name__)
        return JSONResponse(status_code=503, content={
            "detail": "Không truy cập được workspace Phase 8."
        })

    def authenticate(credentials: HTTPAuthorizationCredentials = Depends(security)):
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise HTTPException(status_code=401, detail="Thiếu token xác thực")
        return decode_access_token(credentials.credentials, signing_key, cfg.run_id)

    def table_exists(conn, name):
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone() is not None

    def latest_payload():
        with connection(cfg, readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM clean_samples WHERE device_id=? AND source=? AND flag=0 "
                "ORDER BY ts DESC,recv_ts DESC,boot DESC,seq DESC LIMIT 1",
                (cfg.device_id, cfg.source),
            ).fetchone()
        now = time.time()
        result = {
            "device_id": cfg.device_id, "source": cfg.source, "profile": cfg.mode,
            "server_ts": now, "is_valid": 0, "exp05_enabled": False,
            "stale": True, "age_seconds": None, "receive_age_seconds": None,
            "database_commit_time_measured": False,
        }
        if row is None:
            return result
        result.update(dict(row))
        sample_ts = float(row["ts"])
        recv_ts = float(row["recv_ts"]) if row["recv_ts"] is not None else None
        age = max(0.0, now - sample_ts)
        receive_age = max(0.0, now - recv_ts) if recv_ts is not None else None
        result.update({
            "is_valid": 1,
            "record_id": f"{cfg.device_id}:{row['boot']}:{row['seq']}",
            "last_seen_utc": int(sample_ts * 1000),
            # Legacy field retained for App compatibility. It is not an EXP-05
            # commit measurement; logging is disabled and the semantics explicit.
            "t_database_commit_utc": int(recv_ts * 1000) if recv_ts is not None else None,
            "received_at_utc_ms": int(recv_ts * 1000) if recv_ts is not None else None,
            "commit_field_semantics": "legacy_receive_time_proxy",
            "age_seconds": round(age, 3),
            "receive_age_seconds": round(receive_age, 3) if receive_age is not None else None,
            "stale": age > STALE_SECONDS or receive_age is None or receive_age > STALE_SECONDS,
        })
        return result

    def published_run(conn, model=None):
        if not table_exists(conn, "phase8_forecast_runs"):
            return None
        kind = "review" if cfg.mode == "review" else "live"
        sql = ("SELECT r.* FROM phase8_forecast_runs r WHERE r.device_id=? "
               "AND r.source=? AND r.kind=?")
        params = [cfg.device_id, cfg.source, kind]
        if model is not None:
            sql += (" AND EXISTS (SELECT 1 FROM forecasts f WHERE f.device_id=r.device_id "
                    "AND f.made_at=r.made_at AND f.model=?)")
            params.append(model)
        sql += " ORDER BY r.made_at DESC LIMIT 1"
        return conn.execute(sql, params).fetchone()

    @app.get("/health")
    def health_check():
        # Health is process/database liveness, never proof of an MQTT connection.
        with connection(cfg, readonly=True) as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "ok", "time": time.time(), "workspace_id": cfg.run_id,
                "device_id": cfg.device_id, "profile": cfg.mode, "source": cfg.source}

    @app.post("/auth/login")
    def login(req: LoginRequest):
        now = time.time()
        username = req.username.strip()
        # Count attempts before checking the hash so concurrent requests cannot
        # bypass the per-user limit. Successful login clears its own bucket.
        with attempts_lock:
            expired = [key for key, times in attempts.items()
                       if not times or times[-1] < now - LOGIN_WINDOW]
            for key in expired:
                del attempts[key]
            bucket = [t for t in attempts.get(username, []) if t > now - LOGIN_WINDOW]
            if len(bucket) >= LOGIN_LIMIT:
                raise HTTPException(status_code=429, detail="Đăng nhập sai quá nhiều lần; thử lại sau 5 phút.")
            if username not in attempts and len(attempts) >= 10000:
                raise HTTPException(status_code=429, detail="Tạm giới hạn đăng nhập; thử lại sau.")
            attempts[username] = bucket + [now]
        with connection(cfg, readonly=True) as conn:
            row = conn.execute(
                "SELECT username,pw_hash,role FROM users WHERE username=?", (username,)
            ).fetchone()
        match = False
        if row is not None:
            try:
                match = bcrypt.checkpw(req.password.encode("utf-8"), row["pw_hash"].encode("utf-8"))
            except (ValueError, TypeError, UnicodeError):
                match = False
        if not match or row["role"] not in ("viewer", "admin"):
            raise HTTPException(status_code=401, detail="Sai tên đăng nhập hoặc mật khẩu")
        with attempts_lock:
            attempts.pop(username, None)
        token = jwt.encode({"sub": username, "role": row["role"],
                            "workspace": cfg.run_id, "iat": int(now),
                            "exp": int(now) + TOKEN_SECONDS}, signing_key, algorithm="HS256")
        return {"token": token, "role": row["role"], "username": username}

    @app.get("/latest")
    def latest(user=Depends(authenticate)):
        return latest_payload()

    @app.get("/history")
    def history(frm: int = Query(..., ge=0), to: int = Query(..., ge=0),
                user=Depends(authenticate)):
        if to < frm or to - frm > 366 * 86400:
            raise HTTPException(status_code=400, detail="Khoảng thời gian không hợp lệ hoặc vượt quá 366 ngày.")
        with connection(cfg, readonly=True) as conn:
            rows = conn.execute(
                "SELECT slot,p_avg,n_samples,completeness,completeness AS coverage_ratio "
                "FROM agg_15min WHERE device_id=? AND slot BETWEEN ? AND ? "
                "AND completeness>=0.80 ORDER BY slot",
                (cfg.device_id, frm, to),
            ).fetchall()
        return [dict(row) for row in rows]

    @app.get("/forecast")
    def forecast(model: str = Query("xgboost", pattern="^(xgboost|naive|arima)$"),
                 user=Depends(authenticate)):
        with connection(cfg, readonly=True) as conn:
            run = published_run(conn, model)
            selected = model
            if run is None and model == "xgboost":
                run = published_run(conn, "naive")
                selected = "naive"
            if run is None:
                return []
            rows = conn.execute(
                "SELECT f.slot,f.step,f.p_hat,f.model,a.p_avg AS actual_power_w "
                "FROM forecasts f LEFT JOIN agg_15min a ON a.device_id=f.device_id "
                "AND a.slot=f.slot AND a.completeness>=0.80 "
                "WHERE f.device_id=? AND f.made_at=? AND f.model=? ORDER BY f.step",
                (cfg.device_id, run["made_at"], selected),
            ).fetchall()
        if not rows:
            return []
        if cfg.mode != "review" and max(row["slot"] for row in rows) + 900 <= time.time():
            return []
        return [dict(row, device_id=cfg.device_id, source=run["source"],
                     made_at=run["made_at"], forecast_kind=run["kind"],
                     requested_model=model, fallback_from=model if selected != model else None)
                for row in rows]

    @app.get("/forecast/metrics")
    def forecast_metrics(user=Depends(authenticate)):
        with connection(cfg, readonly=True) as conn:
            run = published_run(conn)
            if run is None:
                return []
            rows = conn.execute(
                "SELECT m.made_at,m.model,m.mae,m.rmse,m.wape,m.smape,m.n "
                "FROM forecast_metrics m JOIN phase8_forecast_runs r ON r.made_at=m.made_at "
                "WHERE r.device_id=? AND r.made_at=? ORDER BY m.model",
                (cfg.device_id, run["made_at"]),
            ).fetchall()
        return [dict(row, source=run["source"], forecast_kind=run["kind"],
                     evaluation_scope="historical_backtest_not_final_forecast_accuracy") for row in rows]

    @app.get("/events")
    def events(user=Depends(authenticate)):
        with connection(cfg, readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM events WHERE device_id=? ORDER BY detected_at DESC,id DESC LIMIT 200",
                (cfg.device_id,),
            ).fetchall()
        return [dict(row, record_id=f"alert:{row['id']}",
                     t_database_commit_utc=None, database_commit_time_measured=False,
                     exp05_enabled=False) for row in rows]

    @app.get("/config")
    def device_config(user=Depends(authenticate)):
        with connection(cfg, readonly=True) as conn:
            row = conn.execute("SELECT * FROM device_config WHERE device_id=?",
                               (cfg.device_id,)).fetchone()
        if row is not None:
            return dict(row, configuration_source="stored", commands_enabled=False)
        return {"device_id": cfg.device_id, "v_min": 200.0, "v_max": 245.0,
                "i_max": 10.0, "p_max": 2000.0, "updated_at": None,
                "configuration_source": "firmware_defaults_reference", "commands_enabled": False}

    @app.get("/relay/{cmd_id}")
    def relay_status(cmd_id: str, user=Depends(authenticate)):
        with connection(cfg, readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM events WHERE device_id=? AND cmd_id=? ORDER BY id DESC LIMIT 1",
                (cfg.device_id, cmd_id),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Không tìm thấy lệnh của thiết bị này")
        return dict(row)

    @app.post("/relay")
    @app.post("/config")
    @app.post("/relay/{cmd_id}/timeout")
    def command_disabled(user=Depends(authenticate)):
        if user["role"] != "admin":
            raise HTTPException(status_code=403, detail="Tài khoản viewer chỉ có quyền giám sát")
        raise HTTPException(status_code=409, detail=(
            "API Phase 8 đang ở chế độ kiểm thử giám sát. Điều khiển relay và thay đổi "
            "cấu hình ESP32 chưa được bật; yêu cầu này không phát MQTT và không sửa dữ liệu."
        ))

    @app.post("/api/metrics/client-ack")
    def client_ack(user=Depends(authenticate)):
        return {"logged": False,
                "reason": "EXP-05 disabled: database commit timestamp is not instrumented"}

    @app.get("/diagnostics")
    def diagnostics(user=Depends(authenticate)):
        with connection(cfg, readonly=True) as conn:
            stats = conn.execute(
                "SELECT kind,COUNT(*) AS cnt,AVG(value) AS avg_val FROM link_stats "
                "WHERE device_id=? GROUP BY kind", (cfg.device_id,),
            ).fetchall()
            boots = conn.execute(
                "SELECT boot,MIN(seq) AS min_seq,MAX(seq) AS max_seq,COUNT(*) AS received "
                "FROM clean_samples WHERE device_id=? AND source=? AND flag=0 AND boot IS NOT NULL "
                "GROUP BY boot ORDER BY MAX(ts) DESC LIMIT 10", (cfg.device_id, cfg.source),
            ).fetchall()
            outcomes = conn.execute(
                "SELECT outcome,COUNT(*) AS n FROM rx_log WHERE device_id=? GROUP BY outcome",
                (cfg.device_id,),
            ).fetchall()
        summary = {"recv": 0, "dup": 0, "disconnect": 0, "reconnect_avg_s": 0.0}
        for row in stats:
            if row["kind"] in ("recv", "dup", "disconnect"):
                summary[row["kind"]] = row["cnt"]
            elif row["kind"] == "reconnect_s":
                summary["reconnect_avg_s"] = round(float(row["avg_val"] or 0), 3)
        result = []
        for row in boots:
            expected = row["max_seq"] - row["min_seq"] + 1
            gap = max(0, expected - row["received"])
            result.append(dict(row, expected=expected, loss_rate=round(gap / expected, 4)))
        return {"link_stats": summary, "boot_packet_loss": result,
                "rx_outcomes": {row["outcome"]: row["n"] for row in outcomes},
                "device_id": cfg.device_id, "source": cfg.source,
                "loss_definition": "Sequence gaps inside observed range; not total network packet loss"}

    @app.get("/phase8/status")
    def phase8_status(user=Depends(authenticate)):
        with connection(cfg, readonly=True) as conn:
            states = conn.execute("SELECT * FROM phase8_runtime ORDER BY component").fetchall()
            device = conn.execute("SELECT * FROM phase8_device_state WHERE device_id=?",
                                  (cfg.device_id,)).fetchone()
            counts = {}
            for table in ("clean_samples", "raw_samples", "rx_log", "agg_15min", "phase5_slot_quality"):
                counts[table] = (conn.execute(f"SELECT COUNT(*) FROM {table} WHERE device_id=?",
                                             (cfg.device_id,)).fetchone()[0]
                                 if table_exists(conn, table) else 0)
            from forecast_v8 import latest_status
            forecast_state = latest_status(conn, cfg.device_id)
        state_rows = []
        for row in states:
            item = dict(row)
            try:
                item["detail"] = json.loads(item["detail"])
            except (ValueError, TypeError):
                item["detail"] = {"parse_error": True}
            item["age_seconds"] = round(max(0, time.time() - item["updated_at"]), 3)
            state_rows.append(item)
        return {"workspace_id": cfg.run_id, "workspace": str(cfg.workspace),
                "database": str(cfg.db_path), "device_id": cfg.device_id,
                "profile": cfg.mode, "source": cfg.source,
                "commands_enabled": False, "api_uptime_seconds": round(time.time() - started_at, 3),
                "runtime": state_rows, "device": dict(device) if device else None,
                "rows": counts, "forecast": forecast_state,
                "review_only": cfg.mode == "review"}

    @app.websocket("/ws/live")
    async def websocket_live(websocket: WebSocket, token: str = Query("")):
        origin = websocket.headers.get("origin")
        if origin and "*" not in cfg.allowed_origins and origin not in cfg.allowed_origins:
            await websocket.close(code=1008, reason="Origin không được phép")
            return
        await websocket.accept()
        try:
            while True:
                try:
                    decode_access_token(token, signing_key, cfg.run_id)
                except HTTPException:
                    await websocket.close(code=1008, reason="Token không hợp lệ hoặc đã hết hạn")
                    return
                # A fresh short-lived read transaction cannot pin the WAL while
                # a client stays connected, and the connection closes on every tick.
                data = await asyncio.to_thread(latest_payload)
                await websocket.send_json(data)
                await asyncio.sleep(1.0)
        except WebSocketDisconnect:
            pass
        except (sqlite3.Error, OSError, ValueError):
            LOG.error("WebSocket database read failed")
            await websocket.close(code=1011, reason="Database chưa sẵn sàng")

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8008)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("port must be in 1..65535")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        cfg = load(args.workspace)
        with process_lock(cfg, "api"):
            app = create_app(cfg.workspace)
            LOG.info("Phase 8 monitoring API: %s:%s; device=%s; mode=%s; DB=%s",
                     args.host, args.port, cfg.device_id, cfg.mode, cfg.db_path)
            import uvicorn
            # Do not log the WebSocket query string, which contains a JWT.
            uvicorn.run(app, host=args.host, port=args.port, access_log=False)
        return 0
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        LOG.error("PHASE8 API FAILED: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
