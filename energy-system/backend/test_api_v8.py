"""Contract and isolation tests for the Phase 8 commissioning API."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import bcrypt
from fastapi.testclient import TestClient
import jwt
from starlette.websockets import WebSocketDisconnect

from api_v8 import create_app
from forecast_v8 import install as install_forecasts
from phase8_common import connection, install_meta, load, secret
from pipeline_v3 import prepare_db


class Phase8ApiTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "workspace"
        self.folder.mkdir()
        self.now = int(time.time())
        self.origin = (self.now // 900 + 1) * 900
        self.device = "esp32_sim_api_test"
        self.other = "esp32_sim_other"
        self.password = "local-test-password"
        self.make_workspace(self.folder, self.device)
        self.cfg = load(self.folder)
        self.app = create_app(self.folder)
        self.client = self.enterContext(TestClient(self.app))
        self.token = self.issue_token()
        self.headers = {"Authorization": "Bearer " + self.token}

    def make_workspace(self, folder, device, mode="simulation"):
        source = {"simulation": "simulation", "hardware": "unverified",
                  "review": "synthetic_aggregate_fixture"}[mode]
        with closing(prepare_db(folder / "working.sqlite3")) as conn:
            install_meta(conn)
            with conn:
                conn.executemany("INSERT INTO phase8_meta VALUES(?,?)", [
                    ("run_id", folder.name), ("mode", mode),
                    ("source", source), ("device_id", device),
                ])
            install_forecasts(conn)
            with conn:
                encoded = bcrypt.hashpw(self.password.encode(), bcrypt.gensalt(rounds=4)).decode()
                conn.executemany("INSERT INTO users VALUES(?,?,?)", [
                    ("viewer", encoded, "viewer"), ("admin", encoded, "admin")])
        (folder / "phase8.json").write_text(json.dumps({
            "schema_version": 8, "database": "working.sqlite3", "run_id": folder.name,
            "mode": mode, "source": source, "device_id": device,
            "mqtt_host": "127.0.0.1", "mqtt_port": 1883, "mqtt_user": "backend",
            "allowed_origins": ["http://localhost:8081"],
        }), encoding="utf-8")
        (folder / "api_secret.txt").write_text("test-only-signing-secret-" * 3, encoding="ascii")

    def issue_token(self, **changes):
        payload = {"sub": "viewer", "role": "viewer", "workspace": self.cfg.run_id,
                   "exp": int(time.time()) + 3600}
        payload.update(changes)
        return jwt.encode(payload, secret(self.cfg), algorithm="HS256")

    def add_clean(self, device=None, power=100.0, ts=None, seq=1, source="simulation"):
        device = device or self.device
        with connection(self.cfg) as conn, conn:
            conn.execute("""INSERT INTO clean_samples
                (device_id,boot,seq,ts,v,i,p,e,f,pf,flag,recv_ts,relay_state,source)
                VALUES (?,?,?,?,230,1,?,0.1,50,0.9,0,?,0,?)""",
                (device, 1, seq, self.now if ts is None else ts, power, self.now, source))

    def add_forecast(self, device=None, made_at=None, value=200.0, kind="live",
                     source="simulation", origin=None, models=("naive", "arima", "xgboost")):
        device = device or self.device
        made_at = self.now if made_at is None else made_at
        origin = self.origin if origin is None else origin
        with connection(self.cfg) as conn, conn:
            conn.execute("""INSERT INTO phase8_forecast_runs
                (run_key,device_id,source,kind,origin_utc,made_at,input_signature,
                artifact_sha256,artifact_path,published_at,metadata_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (f"test-{device}-{made_at}", device, source, kind, origin, made_at,
                 "fixture-input", "fixture-artifact", "fixture", self.now, "{}"))
            for model in models:
                conn.executemany("INSERT INTO forecasts VALUES(?,?,?,?,?,?)", [
                    (device, made_at, origin + (step - 1) * 900, step, value, model)
                    for step in range(1, 97)])
                conn.execute("INSERT INTO forecast_metrics VALUES(?,?,?,?,?,?,?)",
                             (made_at, model, value / 10, value / 9, 10.0, 11.0, 574))

    def test_health_login_and_authentication(self):
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["device_id"], self.device)
        self.assertNotIn("database", health.json())
        for endpoint in ("/latest", "/events", "/config", "/diagnostics", "/forecast",
                         "/forecast/metrics", "/phase8/status"):
            self.assertEqual(self.client.get(endpoint).status_code, 401, endpoint)
        response = self.client.post("/auth/login", json={"username": "viewer", "password": self.password})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"token", "role", "username"})
        headers = {"Authorization": "Bearer " + response.json()["token"]}
        self.assertEqual(self.client.get("/latest", headers=headers).status_code, 200)
        for token in (self.issue_token(exp=self.now - 1), self.issue_token(workspace="another-workspace"),
                      self.issue_token(role="owner"), "bad-token"):
            self.assertEqual(self.client.get("/latest", headers={"Authorization": "Bearer " + token}).status_code, 401)

    def test_login_rate_limit_and_bad_password(self):
        for _ in range(5):
            self.assertEqual(self.client.post("/auth/login", json={
                "username": "viewer", "password": "wrong"}).status_code, 401)
        self.assertEqual(self.client.post("/auth/login", json={
            "username": "viewer", "password": self.password}).status_code, 429)
        self.assertEqual(self.client.post("/auth/login", json={
            "username": "admin", "password": self.password}).status_code, 200)

    def test_latest_preserves_contract_and_device_source_isolation(self):
        empty = self.client.get("/latest", headers=self.headers).json()
        self.assertEqual(empty["is_valid"], 0)
        self.assertIsNone(empty["age_seconds"])
        self.add_clean(power=123.0, ts=self.now - 2)
        self.add_clean(self.other, power=999.0, ts=self.now + 2)
        self.add_clean(power=888.0, seq=2, source="unverified")
        data = self.client.get("/latest", headers=self.headers).json()
        for field in ("v", "i", "p", "e", "f", "pf", "relay_state", "boot", "seq",
                      "device_id", "ts", "recv_ts", "is_valid", "server_ts", "record_id",
                      "last_seen_utc", "t_database_commit_utc", "exp05_enabled"):
            self.assertIn(field, data)
        self.assertEqual(data["p"], 123.0)
        self.assertEqual(data["source"], "simulation")
        self.assertEqual(data["record_id"], self.device + ":1:1")
        self.assertFalse(data["stale"])
        self.assertFalse(data["database_commit_time_measured"])
        self.assertFalse(data["exp05_enabled"])

    def test_stale_sample_is_labeled_and_not_replaced_with_zero(self):
        self.add_clean(power=321.0, ts=self.now - 60)
        data = self.client.get("/latest", headers=self.headers).json()
        self.assertTrue(data["stale"])
        self.assertEqual(data["p"], 321.0)
        self.assertEqual(data["is_valid"], 1)
        self.assertGreaterEqual(data["age_seconds"], 60)

    def test_history_events_and_config_isolation(self):
        with connection(self.cfg) as conn, conn:
            conn.executemany("INSERT INTO agg_15min VALUES(?,?,?,?,?)", [
                (self.device, self.origin, 100, 720, .8),
                (self.device, self.origin + 900, 900, 719, 719 / 900),
                (self.other, self.origin, 999, 900, 1),
            ])
            conn.executemany("INSERT INTO events(device_id,kind,value,detected_at,cmd_id) VALUES(?,?,?,?,?)", [
                (self.device, "relay_cmd", 0, self.now, "own"),
                (self.other, "relay_cmd", 1, self.now + 1, "other-only"),
            ])
            conn.executemany("INSERT INTO device_config VALUES(?,?,?,?,?,?)", [
                (self.device, 201, 245, 10, 2000, self.now),
                (self.other, 99, 255, 90, 9000, self.now),
            ])
        result = self.client.get(f"/history?frm={self.origin}&to={self.origin+900}", headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), [{"slot": self.origin, "p_avg": 100.0,
            "n_samples": 720, "completeness": .8, "coverage_ratio": .8}])
        self.assertEqual(self.client.get("/history?frm=100&to=1", headers=self.headers).status_code, 400)
        self.assertEqual(self.client.get("/events", headers=self.headers).json()[0]["cmd_id"], "own")
        self.assertEqual(len(self.client.get("/events", headers=self.headers).json()), 1)
        self.assertEqual(self.client.get("/config", headers=self.headers).json()["v_min"], 201)
        self.assertEqual(self.client.get("/relay/other-only", headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get("/relay/own", headers=self.headers).json()["device_id"], self.device)

    def test_forecast_and_metrics_use_device_specific_published_run(self):
        self.add_forecast(value=200)
        self.add_forecast(self.other, made_at=self.now + 10, value=999)
        for model in ("naive", "arima", "xgboost"):
            result = self.client.get("/forecast?model=" + model, headers=self.headers).json()
            self.assertEqual(len(result), 96)
            self.assertEqual([row["step"] for row in result], list(range(1, 97)))
            self.assertTrue(all(row["p_hat"] == 200 and row["model"] == model for row in result))
            self.assertTrue(all(row["actual_power_w"] is None for row in result))
            self.assertTrue(all(row["device_id"] == self.device for row in result))
        metrics = self.client.get("/forecast/metrics", headers=self.headers).json()
        self.assertEqual(len(metrics), 3)
        self.assertTrue(all(row["made_at"] == self.now and row["mae"] == 20 for row in metrics))
        self.assertEqual(self.client.get("/forecast?model=unsupported", headers=self.headers).status_code, 422)

    def test_no_forecast_until_publication_and_expired_live_hidden(self):
        with connection(self.cfg) as conn, conn:
            conn.execute("INSERT INTO forecasts VALUES(?,?,?,?,?,?)",
                         (self.device, self.now - 100, self.origin, 1, 222, "xgboost"))
            conn.execute("INSERT INTO forecast_metrics VALUES(?,?,?,?,?,?,?)",
                         (self.now - 100, "xgboost", 1, 1, 1, 1, 20))
        self.assertEqual(self.client.get("/forecast", headers=self.headers).json(), [])
        self.assertEqual(self.client.get("/forecast/metrics", headers=self.headers).json(), [])
        self.add_forecast(origin=self.origin - 3 * 86400)
        self.assertEqual(self.client.get("/forecast", headers=self.headers).json(), [])

    def test_review_forecast_is_labeled_and_not_shifted_to_now(self):
        review = Path(self.temp.name) / "review"
        review.mkdir()
        self.make_workspace(review, self.device, mode="review")
        review_cfg = load(review)
        original = self.cfg
        self.cfg = review_cfg
        historical_origin = 1791824400  # 2026-10-12 17:00 UTC.
        self.add_forecast(origin=historical_origin, kind="review", source="synthetic_aggregate_fixture")
        self.cfg = original
        with TestClient(create_app(review)) as client:
            login = client.post("/auth/login", json={"username": "viewer", "password": self.password}).json()
            headers = {"Authorization": "Bearer " + login["token"]}
            data = client.get("/forecast", headers=headers).json()
            self.assertEqual(len(data), 96)
            self.assertEqual(data[0]["slot"], historical_origin)
            self.assertEqual(data[0]["forecast_kind"], "review")
            self.assertEqual(data[0]["source"], "synthetic_aggregate_fixture")
            self.assertEqual(client.get("/latest", headers=headers).json()["is_valid"], 0)
            self.assertTrue(client.get("/phase8/status", headers=headers).json()["review_only"])

    def test_diagnostics_and_status_are_device_scoped(self):
        self.add_clean(seq=1)
        self.add_clean(seq=3)
        self.add_clean(self.other, seq=200)
        with connection(self.cfg) as conn, conn:
            conn.executemany("INSERT INTO link_stats VALUES(?,?,?,?)", [
                (self.device, self.now, "recv", 1),
                (self.other, self.now, "recv", 1),
                (self.other, self.now, "dup", 1),
            ])
        diag = self.client.get("/diagnostics", headers=self.headers).json()
        self.assertEqual(diag["link_stats"]["recv"], 1)
        self.assertEqual(diag["link_stats"]["dup"], 0)
        self.assertEqual(diag["boot_packet_loss"][0]["received"], 2)
        self.assertEqual(diag["boot_packet_loss"][0]["expected"], 3)
        state = self.client.get("/phase8/status", headers=self.headers).json()
        self.assertEqual(state["rows"]["clean_samples"], 2)
        self.assertEqual(state["database"], str(self.cfg.db_path))
        self.assertFalse(state["commands_enabled"])
        self.assertEqual(state["forecast"]["state"], "waiting_for_data")

    def test_physical_commands_and_latency_writes_are_disabled(self):
        admin = {"Authorization": "Bearer " + self.issue_token(sub="admin", role="admin")}
        for path in ("/relay", "/config", "/relay/unknown/timeout"):
            self.assertEqual(self.client.post(path, headers=self.headers, json={"on": True}).status_code, 403)
            response = self.client.post(path, headers=admin, json={"on": True})
            self.assertEqual(response.status_code, 409)
            self.assertIn("không phát MQTT", response.json()["detail"])
        self.assertFalse(self.client.post("/api/metrics/client-ack", headers=self.headers,
                                         json={"record_id": "anything"}).json()["logged"])
        with connection(self.cfg, readonly=True) as conn:
            for table in ("events", "device_config", "exp05_metrics_log"):
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], 0)

    def test_websocket_contract_auth_and_expiry(self):
        self.add_clean(power=321.0)
        self.add_clean(self.other, power=999.0, ts=self.now + 1)
        with self.client.websocket_connect("/ws/live?token=" + self.token) as ws:
            data = ws.receive_json()
            self.assertEqual(data["p"], 321.0)
            self.assertEqual(data["device_id"], self.device)
            self.assertIn("server_ts", data)
        with self.assertRaises(WebSocketDisconnect) as failure:
            with self.client.websocket_connect("/ws/live?token=invalid") as ws:
                ws.receive_json()
        self.assertEqual(failure.exception.code, 1008)
        with self.assertRaises(WebSocketDisconnect) as failure:
            with self.client.websocket_connect("/ws/live?token=" + self.issue_token(exp=self.now - 1)) as ws:
                ws.receive_json()
        self.assertEqual(failure.exception.code, 1008)

    def test_websocket_rechecks_expiry_after_initial_message(self):
        short_token = self.issue_token(exp=int(time.time()) + 2)
        received = 0
        with self.assertRaises(WebSocketDisconnect) as failure:
            with self.client.websocket_connect("/ws/live?token=" + short_token) as ws:
                for _ in range(5):
                    ws.receive_json()
                    received += 1
        self.assertEqual(failure.exception.code, 1008)
        self.assertGreaterEqual(received, 1)

    def test_websocket_origin_and_http_cors(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws/live?token=" + self.token,
                                               headers={"origin": "https://untrusted.example"}):
                pass
        response = self.client.options("/latest", headers={
            "Origin": "http://localhost:8081", "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["access-control-allow-origin"], "http://localhost:8081")

    def test_database_errors_return_json_without_sql_or_traceback(self):
        with patch("api_v8.connection", side_effect=sqlite3.OperationalError("private SQL details")):
            response = self.client.get("/latest", headers=self.headers)
        self.assertEqual(response.status_code, 503)
        self.assertIn("detail", response.json())
        self.assertNotIn("private SQL", response.text)
        self.assertNotIn("Traceback", response.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
