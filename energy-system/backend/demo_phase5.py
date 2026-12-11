"""Create an explicitly synthetic, UTC-aligned Phase 5 acceptance example.

No MQTT publication and no writes to an existing project database. The example
contains eight closed slots and one open slot. It is not a hardware measurement.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import sys

from common import init_db
import phase5


START = int(datetime(2026, 12, 11, tzinfo=timezone.utc).timestamp())
AS_OF = START + 8 * 900 + 35
DEVICE = "esp32_sim_phase5_demo"


def make_input(path):
    if Path(path).exists():
        raise FileExistsError("Synthetic input already exists: " + str(path))
    init_db(path)
    rows = []

    def add(slot, second, power, *, boot=1, flag=0):
        ts = START + slot * 900 + second
        current = power / (220 * .95) if isinstance(power, (int, float)) and power >= 0 else 0
        rows.append((DEVICE, boot, len(rows), ts, 220, current, power, 0, 50, .95,
                     flag, ts + .1, 1, "simulation"))

    for slot, count, power in ((0, 900, 1000), (1, 720, 1000), (2, 719, 1000),
                                (4, 900, 200), (5, 900, 200), (6, 718, 500),
                                (7, 900, 0), (8, 1, 1000)):
        for second in range(count):
            add(slot, second, power)
    add(4, 0, 200, boot=2)  # Same second/equal power: count only once.
    add(5, 0, 350, boot=2)  # Same second/conflicting power: exclude that second.
    add(6, 718, 500, flag=1)
    add(6, 719, None)
    add(6, 720, -5)
    add(6, 721, float("inf"))
    with closing(sqlite3.connect(path)) as c:
        with c:
            c.execute("ALTER TABLE clean_samples ADD COLUMN source TEXT NOT NULL DEFAULT 'unverified'")
            c.executemany("""INSERT INTO clean_samples
                (device_id,boot,seq,ts,v,i,p,e,f,pf,flag,recv_ts,relay_state,source)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    return len(rows)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workspace", type=Path, required=True, help="New parent directory for the synthetic example")
    args = p.parse_args(argv)
    try:
        root = args.workspace.resolve()
        root.parent.mkdir(parents=True, exist_ok=True)
        root.mkdir(exist_ok=False)
        print("DATA SOURCE: SYNTHETIC SOFTWARE FIXTURE; NOT MQTT OR HARDWARE MEASUREMENT")
        source = root / "synthetic_input.sqlite3"
        count = make_input(source)
        working = phase5.prepare(source, root / "review")
        first = phase5.run(root / "review", now=AS_OF)
        if (first["processed_slots"], first["accepted_slots"],
                first["insufficient_slots"], first["empty_slots"]) != (8, 5, 2, 1):
            raise RuntimeError("Unexpected acceptance totals: " + str(first))
        with closing(phase5.p4.ro(working)) as c:
            actual = c.execute("""SELECT slot,covered_seconds,status
                FROM phase5_slot_quality WHERE device_id=? ORDER BY slot""", (DEVICE,)).fetchall()
            expected = [(START + n * 900, samples, status) for n, samples, status in (
                (0, 900, "accepted"), (1, 720, "accepted"), (2, 719, "insufficient"),
                (3, 0, "empty"), (4, 900, "accepted"), (5, 899, "accepted"),
                (6, 718, "insufficient"), (7, 900, "accepted"))]
            if actual != expected:
                raise RuntimeError("Unexpected per-slot result: " + str(actual))
            fingerprint1 = phase5.p4.fingerprint(c, "agg_15min", phase5.p4.columns(c, "agg_15min"))
        second = phase5.run(root / "review", now=AS_OF)
        with closing(phase5.p4.ro(working)) as c:
            fingerprint2 = phase5.p4.fingerprint(c, "agg_15min", phase5.p4.columns(c, "agg_15min"))
        if fingerprint1 != fingerprint2 or second["changed_rows"] != 0:
            raise RuntimeError("Repeated aggregation changed an unchanged input result")
        phase5.verify(root / "review")
        phase5.report(root / "review")
        print("SYNTHETIC INPUT ROWS:", count)
        print("EXPECTED CLOSED SLOTS: 8; ACCEPTED: 5; INSUFFICIENT: 2; EMPTY: 1")
        print("OPEN SLOT EXCLUDED: yes")
        print("SECOND RUN CHANGED ROWS:", second["changed_rows"])
        print("RESULT: PHASE5 DEMO PASSED")
        return 0
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print("ERROR:", exc, file=sys.stderr)
        if isinstance(exc, FileExistsError):
            print("Use a new workspace name; keep existing results.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
