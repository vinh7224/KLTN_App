"""Phase 5: prepare isolated SQLite copies, aggregate closed slots, and report.

Run from the existing backend. Reuses the tested db_phase4.py backup/audit
helpers. No command writes to the supplied source or to production energy.db.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import time

import aggregate_v5 as aggregation
import db_phase4 as p4


FORMAT = "kltn-phase5-workspace-v1"
MANIFEST = "phase5_manifest.json"
SNAPSHOT = "snapshot.sqlite3"
WORKING = "working.sqlite3"
BACKEND_DB = Path(__file__).resolve().parent / "energy.db"
MUTABLE_TABLES = {"agg_15min", "phase5_slot_quality"}


def utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def parse_epoch(value):
    """Accept integer Unix seconds or ISO-8601 with an explicit UTC offset."""
    try:
        if value.isdigit():
            result = int(value)
        else:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None or dt.utcoffset() is None:
                raise ValueError("Include Z or a timezone offset; naive local time is ambiguous")
            ts = dt.timestamp()
            if not ts.is_integer():
                raise ValueError("Use whole seconds")
            result = int(ts)
        if not 0 <= result <= 2**32 - 1:
            raise ValueError("Timestamp is outside the supported epoch-second range")
        return result
    except (ValueError, OverflowError) as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _write_json_new(path, data):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def _same_file(a, b):
    return a.exists() and b.exists() and a.samefile(b)


def managed(workspace):
    """Validate a workspace before opening its existing working copy for writing."""
    folder = Path(workspace).resolve(strict=True)
    meta_path = folder / MANIFEST
    if meta_path.is_symlink():
        raise ValueError("Workspace manifest must not be a symbolic link")
    with meta_path.open(encoding="utf-8") as stream:
        meta = json.load(stream)
    if meta.get("format") != FORMAT or meta.get("state") != "ready":
        raise ValueError("Not a completed Phase 5 workspace; use prepare with a new directory")
    if meta.get("workspace") != str(folder):
        raise ValueError("Workspace was moved; create a new workspace from an explicit source")
    snapshot = folder / SNAPSHOT
    working = folder / WORKING
    for path in (snapshot, working):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Expected an existing regular SQLite file: " + str(path))
        if path.stat().st_nlink > 1:
            raise ValueError("Hard-linked database files are not allowed in a trial workspace")
    source = Path(meta["source"])
    if any(_same_file(working, p) for p in (snapshot, source, BACKEND_DB)):
        raise ValueError("Working copy aliases a protected database")
    return folder, snapshot, working, meta


def writable_copy(path):
    """mode=rw cannot silently create an empty file after a path typo."""
    c = sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=rw", uri=True, timeout=5)
    try:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA busy_timeout=5000")
        if c.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
            raise RuntimeError("Cannot enable WAL on the working copy")
        c.execute("PRAGMA synchronous=FULL")
        return c
    except BaseException:
        c.close()
        raise


def prepare(source, workspace):
    source = Path(source).resolve(strict=True)
    folder = Path(workspace).resolve()
    if not source.is_file():
        raise ValueError("Source is not a regular database file")
    # Read before reserving the output. No schema creation on the source.
    with closing(p4.ro(source)) as c:
        c.execute("BEGIN")
        p4.integrity(c)
        p4.contracts(c)
        if "phase5_slot_quality" in p4.objects(c, "table"):
            raise ValueError("Use a Phase 3/4 source, not a previously aggregated Phase 5 copy")
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.mkdir(exist_ok=False)
    snapshot, working = folder / SNAPSHOT, folder / WORKING
    print("SOURCE (read-only):", source)
    p4.backup(source, snapshot)
    p4.backup(snapshot, working)
    with closing(writable_copy(working)) as c:
        aggregation.install(c)
        aggregation.install(c)  # Schema migration must be repeatable.
    p4.verify_pair(snapshot, working)
    meta = {
        "format": FORMAT, "state": "ready", "workspace": str(folder),
        "source": str(source), "created_at_utc": utc(int(time.time())),
        "sqlite_runtime": sqlite3.sqlite_version,
        "policy": "UTC900; valid unique nonconflicting seconds; minimum720; no fill",
        "legacy_energy": "telemetry_15min.energy_kwh is a full-slot estimate for partial coverage",
    }
    _write_json_new(folder / MANIFEST, meta)
    print("SNAPSHOT:", snapshot)
    print("WORKING:", working)
    print("RESULT: PHASE5 PREPARE PASSED")
    return working


def verify(workspace, *, quiet=False):
    """Verify immutable copied input, old column contracts, and aggregate consistency."""
    _, snapshot, working, _ = managed(workspace)
    with closing(p4.ro(snapshot)) as a, closing(p4.ro(working)) as b:
        a.execute("BEGIN")
        b.execute("BEGIN")
        p4.integrity(a)
        p4.integrity(b)
        if p4.contracts(a) != p4.contracts(b):
            raise RuntimeError("A legacy query output-column contract changed")
        counts = {}
        for name in p4.objects(a, "table"):
            names = p4.columns(a, name)
            if names != p4.columns(b, name):
                raise RuntimeError("Existing table columns changed: " + name)
            if name in MUTABLE_TABLES:
                continue
            old = p4.fingerprint(a, name, names)
            new = p4.fingerprint(b, name, names)
            if old != new:
                raise RuntimeError("Copied input changed: " + name)
            counts[name] = old[0]
        mismatch = b.execute("""
            SELECT COUNT(*) FROM phase5_slot_quality q
            LEFT JOIN agg_15min a ON a.device_id=q.device_id AND a.slot=q.slot
            WHERE (q.status='accepted' AND
                   (a.device_id IS NULL OR a.n_samples IS NOT q.covered_seconds
                    OR a.p_avg IS NOT q.p_avg_observed_w
                    OR a.completeness IS NOT q.coverage))
               OR (q.status!='accepted' AND a.device_id IS NOT NULL)
        """).fetchone()[0]
        if mismatch:
            raise RuntimeError("Aggregate/quality disagreement in " + str(mismatch) + " slots")
    if not quiet:
        for name, n in counts.items():
            print("PRESERVED INPUT", name, n, "rows")
        print("LEGACY QUERY CONTRACTS: 10 OK")
        print("INTEGRITY: ok; FOREIGN KEY CHECK: ok")
        print("RESULT: PHASE5 INPUT PRESERVATION PASSED")
    return counts


def run(workspace, *, now=None, start=None, end=None, device_id=None, grace_seconds=30, max_slots=10000):
    _, _, working, _ = managed(workspace)
    # This CLI operates on fixed snapshots. New live-data ingestion belongs to
    # a separate integration runner; accidental edits to trial input are caught.
    verify(workspace, quiet=True)
    now = int(time.time()) if now is None else now
    with closing(writable_copy(working)) as c:
        result = aggregation.aggregate(c, now=now, start=start, end=end,
                                       device_id=device_id, grace_seconds=grace_seconds,
                                       max_slots=max_slots)
    verify(workspace, quiet=True)
    print("AS OF UTC:", utc(now))
    print("CLOSE GRACE SECONDS:", grace_seconds)
    print("RANGE MODE:", "observed history" if start is None else "explicit UTC range")
    print("SUMMARY:", json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
    print("RESULT: PHASE5 AGGREGATION PASSED")
    return result


def report(workspace, *, limit=30):
    if limit < 1:
        raise ValueError("Report limit must be positive")
    _, _, working, meta = managed(workspace)
    with closing(p4.ro(working)) as c:
        c.execute("BEGIN")
        p4.integrity(c)
        print("PHASE5 AGGREGATION REPORT")
        print("DB:", working)
        print("SOURCE COPY:", meta["source"])
        print("SQLITE RUNTIME:", sqlite3.sqlite_version)
        for name in ("clean_samples", "agg_15min", "phase5_slot_quality"):
            print("ROWS", name, c.execute("SELECT COUNT(*) FROM " + p4.ident(name)).fetchone()[0])
        print("OUTCOMES:")
        for row in c.execute("SELECT status,COUNT(*) FROM phase5_slot_quality GROUP BY status ORDER BY status"):
            print(*row)
        print("SOURCES:")
        for row in c.execute("SELECT device_id,source,COUNT(*) FROM phase5_slot_quality GROUP BY device_id,source ORDER BY device_id,source"):
            print(*row)
        print("SLOT DETAILS (UTC):")
        rows = c.execute("""SELECT device_id,slot,source,status,covered_seconds,
                same_second_extra_rows,conflicting_seconds,rejected_rows,
                p_avg_observed_w,energy_observed_nominal_kwh,energy_estimated_kwh
            FROM phase5_slot_quality ORDER BY device_id,slot LIMIT ?""", (limit,)).fetchall()
        for dev, slot, source, status, n, extra, conflicts, rejected, power, observed, estimate in rows:
            p_text = "NULL" if power is None else f"{power:.6f}"
            e_text = "NULL" if estimate is None else f"{estimate:.9f}"
            print(f"{dev} | {utc(slot)} | {source} | {status} | {n}/900 "
                  f"({n / 900:.6%}) | extra={extra} conflicts={conflicts} rejected={rejected} "
                  f"| P={p_text} W | E_observed_nominal={observed:.9f} kWh "
                  f"| E_estimated={e_text} kWh")
        total = c.execute("SELECT COUNT(*) FROM phase5_slot_quality").fetchone()[0]
        if total > limit:
            print(f"Showing {limit}/{total} slots; increase --limit for more.")
        print("ENERGY NOTE: nominal 1-second sum; partial-slot estimate is not measured full-slot energy.")
        print("LEGACY QUERY CONTRACTS:", len(p4.contracts(c)), "OK")
        print("INTEGRITY: ok; FOREIGN KEY CHECK: ok")
        print("RESULT: PHASE5 REPORT PASSED")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare", help="Backup a source into a NEW isolated workspace")
    p.add_argument("--source", required=True, type=Path)
    p.add_argument("--workspace", required=True, type=Path)
    p = sub.add_parser("run", help="Recompute closed slots in an existing Phase 5 workspace")
    p.add_argument("--workspace", required=True, type=Path)
    p.add_argument("--device-id")
    p.add_argument("--start", type=parse_epoch, help="Inclusive aligned UTC epoch or ISO time with offset")
    p.add_argument("--end", type=parse_epoch, help="Exclusive aligned UTC epoch or ISO time with offset")
    p.add_argument("--as-of", type=parse_epoch, help="Evaluation time for repeatable historical tests")
    p.add_argument("--grace-seconds", type=int, default=30)
    p.add_argument("--max-slots", type=int, default=10000)
    p = sub.add_parser("report", help="Read-only quality and compatibility report")
    p.add_argument("--workspace", required=True, type=Path)
    p.add_argument("--limit", type=int, default=30)
    p = sub.add_parser("verify", help="Compare all copied input tables with the original snapshot")
    p.add_argument("--workspace", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            prepare(args.source, args.workspace)
        elif args.command == "run":
            run(args.workspace, now=args.as_of, start=args.start, end=args.end,
                device_id=args.device_id, grace_seconds=args.grace_seconds, max_slots=args.max_slots)
        elif args.command == "report":
            report(args.workspace, limit=args.limit)
        else:
            verify(args.workspace)
        return 0
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print("ERROR:", exc, file=sys.stderr)
        if isinstance(exc, FileExistsError):
            print("Choose a new workspace name; keep existing backups.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
