"""Deterministic UTC 15-minute aggregation for the existing KLTN schema.

The caller supplies an isolated working-copy connection.  This module does not
open files, modify clean/raw samples, or replace legacy views.  Call install()
once before aggregate().  Both functions own their transactions and refuse an
already active transaction rather than silently committing caller work.

Coverage counts nonconflicting valid seconds, not rows.  Equal power values in
one second collapse; different valid power values exclude that second.  The
nominal observed energy assumes one second per selected sample.  The full-slot
estimate extrapolates the observed mean and is explicitly named an estimate.
"""

from contextlib import contextmanager
import math
import re
import sqlite3


SLOT_SECONDS = 900
MIN_COVERED_SECONDS = 720
UINT32_MAX = 2**32 - 1
QUALITY_TABLE = "phase5_slot_quality"
VIEW_NAME = "telemetry_15min_v5"
DEVICE_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")

AGG_COLUMNS = ("device_id", "slot", "p_avg", "n_samples", "completeness")
CLEAN_REQUIRED = {"device_id", "boot", "seq", "ts", "p", "flag"}
QUALITY_COLUMNS = (
    "device_id", "slot", "source", "input_rows", "valid_rows",
    "rejected_rows", "same_second_extra_rows", "conflicting_seconds",
    "covered_seconds", "missing_seconds", "coverage", "status",
    "p_avg_observed_w", "energy_observed_nominal_kwh",
    "energy_estimated_kwh", "energy_full_nominal_kwh",
)

_QUALITY_DDL = """CREATE TABLE phase5_slot_quality (
    device_id TEXT NOT NULL,
    slot INTEGER NOT NULL CHECK(slot >= 0 AND slot % 900 = 0),
    source TEXT NOT NULL CHECK(length(trim(source)) > 0),
    input_rows INTEGER NOT NULL CHECK(input_rows >= 0),
    valid_rows INTEGER NOT NULL CHECK(valid_rows >= 0),
    rejected_rows INTEGER NOT NULL CHECK(rejected_rows >= 0),
    same_second_extra_rows INTEGER NOT NULL CHECK(same_second_extra_rows >= 0),
    conflicting_seconds INTEGER NOT NULL CHECK(conflicting_seconds >= 0),
    covered_seconds INTEGER NOT NULL CHECK(covered_seconds BETWEEN 0 AND 900),
    missing_seconds INTEGER NOT NULL CHECK(missing_seconds BETWEEN 0 AND 900),
    coverage REAL NOT NULL CHECK(coverage >= 0 AND coverage <= 1),
    status TEXT NOT NULL CHECK(status IN ('accepted', 'insufficient', 'empty')),
    p_avg_observed_w REAL,
    energy_observed_nominal_kwh REAL NOT NULL CHECK(energy_observed_nominal_kwh >= 0),
    energy_estimated_kwh REAL,
    energy_full_nominal_kwh REAL,
    PRIMARY KEY(device_id, slot),
    CHECK(input_rows = valid_rows + rejected_rows),
    CHECK(valid_rows = same_second_extra_rows + conflicting_seconds + covered_seconds),
    CHECK(missing_seconds = 900 - covered_seconds),
    CHECK(coverage = covered_seconds / 900.0),
    CHECK((status = 'accepted' AND covered_seconds >= 720)
       OR (status = 'insufficient' AND covered_seconds < 720 AND input_rows > 0)
       OR (status = 'empty' AND input_rows = 0)),
    CHECK((covered_seconds = 0 AND p_avg_observed_w IS NULL
           AND energy_estimated_kwh IS NULL)
       OR (covered_seconds > 0 AND p_avg_observed_w >= 0
           AND energy_estimated_kwh >= 0)),
    CHECK((covered_seconds = 900 AND energy_full_nominal_kwh IS NOT NULL)
       OR (covered_seconds < 900 AND energy_full_nominal_kwh IS NULL))
)"""

_VIEW_DDL = (
    "CREATE VIEW telemetry_15min_v5 AS SELECT "
    + ", ".join(QUALITY_COLUMNS)
    + " FROM phase5_slot_quality"
)


def _upsert_sql(table, columns, key):
    updates = [name for name in columns if name not in key]
    return (
        f"INSERT INTO {table} ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)}) "
        f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET "
        + ", ".join(f"{name}=excluded.{name}" for name in updates)
        + " WHERE "
        + " OR ".join(f"{table}.{name} IS NOT excluded.{name}" for name in updates)
    )


_QUALITY_UPSERT = _upsert_sql(QUALITY_TABLE, QUALITY_COLUMNS, ("device_id", "slot"))
_AGG_UPSERT = _upsert_sql("agg_15min", AGG_COLUMNS, ("device_id", "slot"))


@contextmanager
def _transaction(connection):
    if connection.in_transaction:
        raise ValueError("Active caller transaction: commit or rollback it before Phase 5")
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        # SQL COMMIT also works for Python connections configured autocommit=True.
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _schema_object(connection, name):
    return connection.execute(
        "SELECT type, sql FROM sqlite_master WHERE name=?", (name,)
    ).fetchone()


def _table_info(connection, name):
    # Names are fixed module constants, never user-provided identifiers.
    return list(connection.execute(f'PRAGMA table_xinfo("{name}")'))


def _primary_key(info):
    return tuple(row[1] for row in sorted(info, key=lambda row: row[5]) if row[5])


def _require_table(connection, name):
    obj = _schema_object(connection, name)
    if obj is None or obj[0] != "table":
        raise ValueError(f"Required table missing or wrong object type: {name}")
    return _table_info(connection, name)


def _validate_legacy(connection):
    clean_info = _require_table(connection, "clean_samples")
    names = {row[1] for row in clean_info}
    if not CLEAN_REQUIRED.issubset(names):
        raise ValueError("clean_samples is missing required Phase 5 input columns")
    if _primary_key(clean_info) != ("device_id", "boot", "seq"):
        raise ValueError("Unexpected clean_samples primary key; no schema repair attempted")
    agg_info = _require_table(connection, "agg_15min")
    if tuple(row[1] for row in agg_info) != AGG_COLUMNS:
        raise ValueError("agg_15min must retain its existing five columns and their order")
    if _primary_key(agg_info) != ("device_id", "slot"):
        raise ValueError("Unexpected agg_15min primary key; no schema repair attempted")
    return "source" in names


def _normalized_sql(sql):
    return " ".join((sql or "").strip().rstrip(";").split()).casefold()


def _validate_installed(connection):
    info = _require_table(connection, QUALITY_TABLE)
    if tuple(row[1] for row in info) != QUALITY_COLUMNS:
        raise ValueError("Existing phase5_slot_quality has an incompatible column layout")
    if _primary_key(info) != ("device_id", "slot"):
        raise ValueError("Existing phase5_slot_quality has an incompatible primary key")
    # Refuse an unrelated table with matching names but different constraints.
    if _normalized_sql(_schema_object(connection, QUALITY_TABLE)[1]) != _normalized_sql(_QUALITY_DDL):
        raise ValueError("Existing phase5_slot_quality schema differs from this version")
    view = _schema_object(connection, VIEW_NAME)
    if view is None or view[0] != "view" or _normalized_sql(view[1]) != _normalized_sql(_VIEW_DDL):
        raise ValueError("telemetry_15min_v5 is missing or differs from this version")


def install(connection: sqlite3.Connection) -> None:
    """Validate the existing schema and atomically add Phase 5 quality objects.

    No legacy table/view is altered.  Repeated calls are idempotent.  Existing
    incompatible Phase 5 objects are rejected, never dropped or replaced.
    """
    with _transaction(connection):
        _validate_legacy(connection)
        if _schema_object(connection, QUALITY_TABLE) is None:
            connection.execute(_QUALITY_DDL)
        if _schema_object(connection, VIEW_NAME) is None:
            connection.execute(_VIEW_DDL)
        _validate_installed(connection)


def _integer(value, minimum=0, maximum=None):
    return (
        type(value) is int and value >= minimum
        and (maximum is None or value <= maximum)
    )


def _device(value):
    return isinstance(value, str) and DEVICE_PATTERN.fullmatch(value) is not None


def _validate_options(now, start, end, device_id, grace_seconds, max_slots):
    if not _integer(now):
        raise ValueError("now must be a nonnegative integer UTC epoch second")
    if not _integer(grace_seconds):
        raise ValueError("grace_seconds must be a nonnegative integer")
    if not _integer(max_slots, 1):
        raise ValueError("max_slots must be a positive integer")
    if device_id is not None and not _device(device_id):
        raise ValueError("device_id must contain 1-64 ASCII letters, digits, '_' or '-'")
    if (start is None) != (end is None):
        raise ValueError("Provide both start and end, or neither")
    if start is not None:
        if not _integer(start) or not _integer(end) or end <= start:
            raise ValueError("start/end must be nonnegative integers with end > start")
        if start % SLOT_SECONDS or end % SLOT_SECONDS:
            raise ValueError("start/end must align to UTC 900-second boundaries")


def _histories(connection, has_source, selected_device, *, explicit_range=False):
    """Stream grouped metadata, not full telemetry, for provenance and ranges."""
    source_expression = "source" if has_source else "'unverified'"
    where = " WHERE device_id=?" if selected_device is not None else ""
    args = (selected_device,) if selected_device is not None else ()
    valid_ts = "typeof(ts)='integer' AND ts>0"
    sql = f"""SELECT device_id, {source_expression},
        MIN(CASE WHEN {valid_ts} THEN ts END),
        MAX(CASE WHEN {valid_ts} THEN ts END),
        SUM(CASE WHEN {valid_ts} THEN 0 ELSE 1 END), COUNT(*)
        FROM clean_samples{where}
        GROUP BY device_id, {source_expression}"""
    histories = {}
    unassigned = 0
    for device, source, first_ts, last_ts, bad_ts, total in connection.execute(sql, args):
        if not _device(device):
            unassigned += total
            continue
        unassigned += bad_ts
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"Invalid/empty source for device {device}; provenance is required")
        if device in histories and histories[device]["source"] != source:
            raise ValueError(f"Mixed sources for device {device}; aggregation would mix provenance")
        histories[device] = {"source": source, "first_ts": first_ts, "last_ts": last_ts}
    # Saved quality records retain provenance when every clean row for a device
    # has been removed.  They establish identity/source, never automatic bounds.
    prior_sources = {}
    prior = connection.execute(
        f"SELECT device_id, source FROM phase5_slot_quality{where} "
        "GROUP BY device_id, source", args
    )
    for device, source in prior:
        if not _device(device) or not isinstance(source, str) or not source.strip():
            raise ValueError("Invalid device/source in existing Phase 5 quality history")
        if device in prior_sources and prior_sources[device] != source:
            raise ValueError(f"Mixed sources in existing Phase 5 quality for device {device}")
        prior_sources[device] = source
        if device in histories and histories[device]["source"] != source:
            raise ValueError(f"Previously aggregated source differs for device {device}")
    quality_only = {device: source for device, source in prior_sources.items()
                    if device not in histories}
    if explicit_range:
        for device, source in quality_only.items():
            histories[device] = {"source": source, "first_ts": None, "last_ts": None}
    elif (selected_device in quality_only or (not histories and quality_only)):
        raise ValueError(
            "No current clean history for the selected device(s); provide an "
            "explicit start/end range to recompute saved Phase 5 slots"
        )
    if selected_device is not None and selected_device not in histories:
        raise ValueError(
            f"Unknown device {selected_device}: no clean or Phase 5 quality history"
        )
    return histories, unassigned


def _slot_values(connection, device, slot, source):
    groups = {}
    input_rows = valid_rows = 0
    rows = connection.execute(
        """SELECT boot, seq, ts, p, flag FROM clean_samples
        WHERE device_id=? AND ts>=? AND ts<? AND typeof(ts)='integer' AND ts>0
        ORDER BY ts""", (device, slot, slot + SLOT_SECONDS)
    )
    for boot, seq, timestamp, power, flag in rows:
        input_rows += 1
        valid = (
            _integer(boot, 0, UINT32_MAX) and _integer(seq, 0, UINT32_MAX)
            and type(flag) is int and flag == 0
            and type(power) in (int, float) and math.isfinite(power) and power >= 0
        )
        if not valid:
            continue
        valid_rows += 1
        prior = groups.get(timestamp)
        if prior is None:
            groups[timestamp] = (power, False)
        elif power != prior[0]:
            groups[timestamp] = (prior[0], True)
    powers = [value for value, conflict in groups.values() if not conflict]
    covered = len(powers)
    conflicting = sum(conflict for _, conflict in groups.values())
    try:
        total_power = math.fsum(powers)
    except OverflowError as error:
        raise ValueError(f"Power sum overflow for {device} at slot {slot}") from error
    if not math.isfinite(total_power):
        raise ValueError(f"Nonfinite power sum for {device} at slot {slot}")
    average = total_power / covered if covered else None
    observed_energy = total_power / 3_600_000.0
    # Divide first to avoid intermediate overflow for a very large finite mean.
    estimated_energy = average / 4000.0 if covered else None
    full_energy = observed_energy if covered == SLOT_SECONDS else None
    status = "accepted" if covered >= MIN_COVERED_SECONDS else (
        "empty" if input_rows == 0 else "insufficient"
    )
    return (
        device, slot, source, input_rows, valid_rows, input_rows - valid_rows,
        valid_rows - len(groups), conflicting, covered, SLOT_SECONDS - covered,
        covered / SLOT_SECONDS, status, average, observed_energy,
        estimated_energy, full_energy,
    )


def aggregate(connection: sqlite3.Connection, *, now: int,
              start: int | None = None, end: int | None = None,
              device_id: str | None = None, grace_seconds: int = 30,
              max_slots: int = 10000) -> dict:
    """Atomically recompute selected closed slots, including empty interior slots.

    Explicit ranges are [start, end), aligned to 900 seconds, and are clipped to
    closed slots satisfying slot+900+grace_seconds <= now.  Without a range,
    each device's observed integer-timestamp span is used; leading/trailing
    offline time outside that span is not invented.  Devices known only through
    saved quality records can be recomputed with an explicit range, retaining
    their saved source.  Unknown selected devices are rejected.  max_slots bounds the total
    slots across selected devices.  Any exception rolls back all writes.

    unassigned_rows counts malformed devices/timestamps in the selected device
    histories, even when an explicit slot range is narrower.  Invalid boot/seq,
    flags or power with usable device/timestamp are rejected within their slot.
    Source validation always considers each selected device's entire history.
    The returned changed_rows counts actual SQLite row modifications; unchanged
    UPSERT values produce zero changes on a repeated identical run.
    """
    if connection.in_transaction:
        raise ValueError("Active caller transaction: commit or rollback it before Phase 5")
    _validate_options(now, start, end, device_id, grace_seconds, max_slots)
    closed_before = max(0, ((now - grace_seconds) // SLOT_SECONDS) * SLOT_SECONDS)
    summary = {
        "processed_slots": 0, "accepted_slots": 0, "insufficient_slots": 0,
        "empty_slots": 0, "unassigned_rows": 0, "changed_rows": 0,
        "source_summary": {}, "device_ranges": {},
        "closed_before": closed_before, "as_of": now,
        "grace_seconds": grace_seconds,
    }
    with _transaction(connection):
        has_source = _validate_legacy(connection)
        _validate_installed(connection)
        histories, summary["unassigned_rows"] = _histories(
            connection, has_source, device_id, explicit_range=start is not None
        )
        plans = []
        planned_slots = 0
        for device in sorted(histories):
            history = histories[device]
            summary["source_summary"][device] = history["source"]
            if start is None:
                if history["first_ts"] is None:
                    continue
                first = (history["first_ts"] // SLOT_SECONDS) * SLOT_SECONDS
                stop = min(
                    (history["last_ts"] // SLOT_SECONDS + 1) * SLOT_SECONDS,
                    closed_before,
                )
            else:
                first, stop = start, min(end, closed_before)
            slots = max(0, (stop - first) // SLOT_SECONDS)
            planned_slots += slots
            if planned_slots > max_slots:
                raise ValueError(
                    f"Requested {planned_slots} slots exceeds max_slots={max_slots}; "
                    "choose a bounded UTC range or explicitly raise the limit"
                )
            summary["device_ranges"][device] = {
                "start": first, "end": max(first, stop), "slots": slots
            }
            plans.append((device, first, stop, history["source"]))
        changes_before = connection.total_changes
        for device, first, stop, source in plans:
            for slot in range(first, stop, SLOT_SECONDS):
                values = _slot_values(connection, device, slot, source)
                connection.execute(_QUALITY_UPSERT, values)
                covered, coverage, status, average = values[8], values[10], values[11], values[12]
                if status == "accepted":
                    connection.execute(_AGG_UPSERT, (device, slot, average, covered, coverage))
                else:
                    connection.execute(
                        "DELETE FROM agg_15min WHERE device_id=? AND slot=?", (device, slot)
                    )
                summary["processed_slots"] += 1
                summary[status + "_slots"] += 1
        summary["changed_rows"] = connection.total_changes - changes_before
    return summary
