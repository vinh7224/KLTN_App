"""Persistent, bounded V5 aggregation for Phase 8, including late arrivals."""
from __future__ import annotations

import argparse
import json
import logging
import signal
import subprocess
import sys
import time
from pathlib import Path

import aggregate_v5
from phase8_common import connection, load, process_lock, runtime

log = logging.getLogger("scheduler_v8")
SLOT = 900
GRACE = 30


def _ranges(slots):
    start = previous = None
    for slot in sorted(slots):
        if previous is not None and slot != previous + SLOT:
            yield start, previous + SLOT
            start = None
        if start is None:
            start = slot
        previous = slot
    if start is not None:
        yield start, previous + SLOT


def tick(cfg, *, now=None, batch_slots=96):
    if cfg.mode == "review":
        raise ValueError("Review workspaces do not collect or aggregate telemetry")
    now = int(time.time()) if now is None else now
    if type(now) is not int or type(batch_slots) is not int or not 1 <= batch_slots <= 10000:
        raise ValueError("Invalid scheduler time/batch size")
    closed = max(0, ((now-GRACE)//SLOT)*SLOT)
    with connection(cfg) as c:
        first = c.execute("SELECT MIN(ts) FROM clean_samples WHERE device_id=? AND typeof(ts)='integer' AND ts>0", (cfg.device_id,)).fetchone()[0]
        if first is None:
            result = {"state": "waiting_for_telemetry", "processed_slots": 0, "closed_before": closed}
            runtime(c, "scheduler", result["state"], result, now=now)
            return result
        cursor_row = c.execute("SELECT value FROM phase8_meta WHERE key='aggregate_until'").fetchone()
        cursor = int(cursor_row[0]) if cursor_row else int(first)//SLOT*SLOT
        dirty = {r[0]: r[1] for r in c.execute("SELECT slot,version FROM phase8_dirty_slots WHERE device_id=? AND slot<? ORDER BY slot LIMIT ?", (cfg.device_id, closed, batch_slots))}
        forward = set(range(cursor, min(closed, cursor+batch_slots*SLOT), SLOT))
        slots = sorted(forward | set(dirty))[:batch_slots]
        total = {"processed_slots": 0, "accepted_slots": 0, "insufficient_slots": 0, "empty_slots": 0, "changed_rows": 0}
        processed = set()
        for start, end in _ranges(slots):
            part = aggregate_v5.aggregate(c, now=now, start=start, end=end,
                device_id=cfg.device_id, grace_seconds=GRACE, max_slots=batch_slots)
            for key in total:
                total[key] += part[key]
            # A new message may arrive after aggregate() commits. Delete only
            # the snapshotted dirty version, so that late arrival remains pending.
            with c:
                for slot in range(start, end, SLOT):
                    if slot in dirty:
                        c.execute("DELETE FROM phase8_dirty_slots WHERE device_id=? AND slot=? AND version=?", (cfg.device_id, slot, dirty[slot]))
            processed.update(range(start, end, SLOT))
        next_cursor = cursor
        while next_cursor in processed:
            next_cursor += SLOT
        with c:
            c.execute("INSERT INTO phase8_meta(key,value) VALUES('aggregate_until',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(next_cursor),))
        remaining_dirty = c.execute("SELECT COUNT(*) FROM phase8_dirty_slots WHERE device_id=? AND slot<?", (cfg.device_id,closed)).fetchone()[0]
        total.update({"state": "caught_up" if next_cursor >= closed and remaining_dirty == 0 else "backlog",
                      "remaining_closed_dirty_slots": remaining_dirty,
                      "closed_before": closed, "aggregate_until": next_cursor,
                      "source": cfg.source, "device_id": cfg.device_id})
        runtime(c, "scheduler", total["state"], total, now=now)
        return total


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workspace", required=True)
    p.add_argument("--once", action="store_true")
    p.add_argument("--interval", type=float, default=5)
    p.add_argument("--batch-slots", type=int, default=96)
    p.add_argument("--forecast-every", type=int, default=0,
                   help="Run V7-backed forecasting in a separate child every N seconds; 0 disables")
    a = p.parse_args(argv)
    if a.interval < 0.2 or a.forecast_every < 0:
        p.error("interval must be >=0.2 and forecast-every >=0")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [scheduler_v8] %(levelname)s %(message)s")
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    cfg = None
    forecast = None
    try:
        cfg = load(a.workspace)
        with process_lock(cfg, "scheduler"):
            last_state = None
            next_forecast = 0.0
            while True:
                summary = tick(cfg, batch_slots=a.batch_slots)
                if a.once or summary["processed_slots"] or summary["state"] != last_state:
                    log.info("AGGREGATION %s", json.dumps(summary, sort_keys=True))
                last_state = summary["state"]
                if forecast is not None and forecast.poll() is not None:
                    log.info("Forecast worker exited with status %s", forecast.returncode)
                    forecast = None
                if a.forecast_every and forecast is None and time.monotonic() >= next_forecast:
                    forecast = subprocess.Popen([sys.executable, "-u", str(Path(__file__).with_name("forecast_v8.py")),
                        "live", "--workspace", str(cfg.workspace)], stdin=subprocess.DEVNULL)
                    next_forecast = time.monotonic() + a.forecast_every
                if a.once:
                    break
                time.sleep(a.interval if summary["state"] != "backlog" else 0.2)
    except KeyboardInterrupt:
        log.info("Stopped by user")
    except Exception:
        log.exception("Scheduler failed; no silent fallback to the legacy scheduler")
        return 1
    finally:
        if forecast is not None and forecast.poll() is None:
            forecast.terminate()
            try:
                forecast.wait(timeout=5)
            except subprocess.TimeoutExpired:
                forecast.kill()
                forecast.wait(timeout=3)
        if cfg is not None:
            try:
                with connection(cfg) as c:
                    runtime(c, "scheduler", "stopped")
            except Exception:
                log.exception("Could not persist final scheduler state")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
