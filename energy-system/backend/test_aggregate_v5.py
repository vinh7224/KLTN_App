"""Deterministic Phase 5 tests using the existing project's SQLite schema.

All samples are synthetic fixtures, explicitly labelled simulation when the
schema supports provenance. Only temporary databases are written. Run this
file from energy-system/backend, alongside common.py and pipeline_v3.py.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

from common import init_db
from pipeline_v3 import prepare_db, process
import aggregate_v5 as aggregation


T = (1_700_000_000 // 900) * 900
DEVICE = "esp32_sim_01"
NOW = T + 3 * 86400
AGG_COLUMNS = ["device_id", "slot", "p_avg", "n_samples", "completeness"]
LEGACY_VIEW_COLUMNS = [
    "window_start_utc", "device_id", "avg_power_w", "energy_kwh",
    "sample_count", "coverage_ratio",
]


def fingerprint(connection, table):
    """Hash actual persisted values, not just their row count."""
    digest = hashlib.sha256()
    count = 0
    for row in connection.execute('SELECT * FROM "' + table + '" ORDER BY rowid'):
        digest.update(repr(tuple(row)).encode("utf-8") + b"\n")
        count += 1
    return count, digest.hexdigest()


class AggregationTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.path = self.directory / "simulation.sqlite3"
        self.c = self.make_database(self.path, simulation=True)
        self.addCleanup(self.c.close)
        aggregation.install(self.c)

    @staticmethod
    def make_database(path, *, simulation):
        init_db(path)
        c = sqlite3.connect(path, timeout=5)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        if simulation:
            with c:
                c.execute("ALTER TABLE clean_samples ADD COLUMN source TEXT NOT NULL DEFAULT 'simulation'")
        return c

    def add(self, count, *, slot=T, offset=0, power=1000.0, device=DEVICE,
            boot=1, seq_start=None, flag=0, source="simulation", c=None):
        c = self.c if c is None else c
        has_source = "source" in {row[1] for row in c.execute("PRAGMA table_info(clean_samples)")}
        names = "device_id,boot,seq,ts,v,i,p,e,f,pf,flag,recv_ts,relay_state"
        if has_source:
            names += ",source"
        records = []
        for index in range(count):
            timestamp = slot + offset + index
            seq = timestamp - T if seq_start is None else seq_start + index
            p = power(index) if callable(power) else power
            current = p / 209.0 if isinstance(p, (int, float)) else 1.0
            record = (device, boot, seq, timestamp, 220.0, current, p, 0.0,
                      50.0, 0.95, flag, timestamp + 0.1, 1)
            records.append(record + (source,) if has_source else record)
        if records:
            with c:
                c.executemany(
                    "INSERT INTO clean_samples (" + names + ") VALUES ("
                    + ",".join("?" for _ in records[0]) + ")", records,
                )

    def run_aggregation(self, **kwargs):
        return aggregation.aggregate(self.c, now=kwargs.pop("now", NOW), **kwargs)

    def quality(self, slot=T, device=DEVICE, c=None):
        c = self.c if c is None else c
        row = c.execute(
            "SELECT * FROM phase5_slot_quality WHERE device_id=? AND slot=?",
            (device, slot),
        ).fetchone()
        return dict(row) if row is not None else None

    def aggregate_row(self, slot=T, device=DEVICE, c=None):
        c = self.c if c is None else c
        row = c.execute(
            "SELECT * FROM agg_15min WHERE device_id=? AND slot=?", (device, slot),
        ).fetchone()
        return tuple(row) if row is not None else None

    def output_rows(self):
        return {
            table: [tuple(row) for row in self.c.execute(
                "SELECT * FROM " + table + " ORDER BY device_id,slot")]
            for table in ("agg_15min", "phase5_slot_quality")
        }

    def test_full_slot_constant_and_zero_power(self):
        self.add(900)
        self.add(900, slot=T + 900, power=0.0)
        summary = self.run_aggregation()
        self.assertEqual(summary["processed_slots"], 2)
        self.assertEqual(summary["accepted_slots"], 2)
        first, zero = self.quality(), self.quality(T + 900)
        self.assertEqual(first["covered_seconds"], 900)
        self.assertEqual(first["coverage"], 1.0)
        self.assertAlmostEqual(first["p_avg_observed_w"], 1000.0)
        self.assertAlmostEqual(first["energy_observed_nominal_kwh"], 0.25)
        self.assertAlmostEqual(first["energy_full_nominal_kwh"], 0.25)
        self.assertEqual(zero["covered_seconds"], 900)
        self.assertEqual(zero["p_avg_observed_w"], 0.0)
        self.assertEqual(zero["energy_full_nominal_kwh"], 0.0)

    def test_719_rejected_and_720_accepted(self):
        self.add(719)
        self.add(720, slot=T + 900)
        self.run_aggregation()
        first, second = self.quality(), self.quality(T + 900)
        self.assertEqual(first["status"], "insufficient")
        self.assertEqual(first["missing_seconds"], 181)
        self.assertIsNone(self.aggregate_row())
        self.assertEqual(second["status"], "accepted")
        self.assertEqual(second["coverage"], 0.8)
        self.assertEqual(self.aggregate_row(T + 900)[3], 720)

    def test_partial_power_and_energy_have_distinct_meanings(self):
        self.add(720, power=lambda index: 1000.0 if index < 360 else 2000.0)
        self.run_aggregation()
        row = self.quality()
        self.assertAlmostEqual(row["p_avg_observed_w"], 1500.0)
        self.assertAlmostEqual(row["energy_observed_nominal_kwh"], 0.3)
        self.assertAlmostEqual(row["energy_estimated_kwh"], 0.375)
        self.assertIsNone(row["energy_full_nominal_kwh"])
        self.assertEqual(row["covered_seconds"], 720)
        self.assertEqual(row["missing_seconds"], 180)

    def test_same_second_equal_values_and_conflicting_boot(self):
        self.add(900)
        self.add(5, offset=10, boot=2, seq_start=0)
        self.run_aggregation()
        row = self.quality()
        self.assertEqual(row["valid_rows"], 905)
        self.assertEqual(row["same_second_extra_rows"], 5)
        self.assertEqual(row["covered_seconds"], 900)
        self.assertEqual(row["conflicting_seconds"], 0)
        self.add(1, offset=10, boot=3, seq_start=0, power=2000.0)
        self.run_aggregation()
        row = self.quality()
        self.assertEqual(row["valid_rows"], 906)
        self.assertEqual(row["same_second_extra_rows"], 6)
        self.assertEqual(row["conflicting_seconds"], 1)
        self.assertEqual(row["covered_seconds"], 899)
        self.assertEqual(row["missing_seconds"], 1)
        self.assertAlmostEqual(row["p_avg_observed_w"], 1000.0)
        self.assertLessEqual(row["coverage"], 1.0)

    def test_bad_flags_power_and_keys_do_not_become_zero_samples(self):
        self.add(719)
        self.add(1, offset=719, flag=1)
        self.add(1, offset=720, flag=2)
        for index, p in enumerate((None, -1.0, float("inf"), "not-a-number"), 721):
            self.add(1, offset=index, power=p)
        self.add(3, offset=725)
        with self.c:
            self.c.execute("UPDATE clean_samples SET seq=NULL WHERE ts=?", (T + 725,))
            self.c.execute("UPDATE clean_samples SET boot=-1 WHERE ts=?", (T + 726,))
            self.c.execute("UPDATE clean_samples SET seq=? WHERE ts=?", (2**32, T + 727))
        self.run_aggregation()
        row = self.quality()
        self.assertEqual(row["input_rows"], 728)
        self.assertEqual(row["valid_rows"], 719)
        self.assertEqual(row["rejected_rows"], 9)
        self.assertEqual(row["covered_seconds"], 719)
        self.assertIsNone(self.aggregate_row())
        self.assertAlmostEqual(row["p_avg_observed_w"], 1000.0)

    def test_invalid_timestamp_or_device_is_unassigned(self):
        self.add(720)
        self.add(4, offset=720)
        with self.c:
            self.c.execute("UPDATE clean_samples SET ts=NULL WHERE seq=720")
            self.c.execute("UPDATE clean_samples SET ts=? WHERE seq=721", (T + 721.5,))
            self.c.execute("UPDATE clean_samples SET ts=0 WHERE seq=722")
            self.c.execute("UPDATE clean_samples SET device_id=NULL WHERE seq=723")
        summary = self.run_aggregation()
        self.assertEqual(summary["unassigned_rows"], 4)
        self.assertEqual(self.quality()["covered_seconds"], 720)
        self.assertEqual(self.quality()["input_rows"], 720)

    def test_utc_boundary_open_slot_and_grace_period(self):
        self.add(1, offset=899)
        self.add(1, slot=T + 900)
        summary = self.run_aggregation(now=T + 900 + 29, grace_seconds=30)
        self.assertEqual(summary["processed_slots"], 0)
        self.assertIsNone(self.quality())
        self.run_aggregation(now=T + 900 + 30, grace_seconds=30)
        self.assertEqual(self.quality()["covered_seconds"], 1)
        self.assertIsNone(self.quality(T + 900))
        self.run_aggregation(now=T + 1800 + 30, grace_seconds=30)
        self.assertEqual(self.quality(T + 900)["covered_seconds"], 1)
        self.assertEqual(self.quality()["slot"], T)

    def test_empty_interior_slot_is_reported_without_imputation(self):
        self.add(900)
        self.add(900, slot=T + 1800)
        summary = self.run_aggregation()
        empty = self.quality(T + 900)
        self.assertEqual(summary["processed_slots"], 3)
        self.assertEqual(summary["empty_slots"], 1)
        self.assertEqual(empty["status"], "empty")
        self.assertEqual(empty["coverage"], 0.0)
        self.assertEqual(empty["covered_seconds"], 0)
        self.assertEqual(empty["missing_seconds"], 900)
        self.assertIsNone(empty["p_avg_observed_w"])
        self.assertIsNone(empty["energy_full_nominal_kwh"])
        self.assertIsNone(self.aggregate_row(T + 900))

    def test_phase3_late_message_promotes_old_slot_and_rerun_is_idempotent(self):
        self.add(719)
        as_of = T + 8 * 900
        self.run_aggregation(now=as_of)
        self.assertIsNone(self.aggregate_row())
        payload = {
            "id": DEVICE, "boot": 1, "seq": 719, "ts": T + 719,
            "v": 220.0, "i": 1000.0 / 209.0, "p": 1000.0, "e": 0.0,
            "f": 50.0, "pf": 0.95, "relay_state": 1, "is_simulated": True,
        }
        with closing(prepare_db(self.path)) as incoming:
            outcome = process(
                incoming, "energy/diagnostics/phase2/" + DEVICE + "/samples",
                json.dumps(payload).encode("utf-8"), now=as_of,
            )
        self.assertEqual(outcome[0], "accepted")
        self.run_aggregation(now=as_of)
        self.assertEqual(self.aggregate_row()[3], 720)
        self.assertEqual(self.quality()["status"], "accepted")
        before = self.output_rows()
        self.run_aggregation(now=as_of)
        self.assertEqual(self.output_rows(), before)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM agg_15min").fetchone()[0], 1)

    def test_quality_demotion_removes_only_target_aggregate(self):
        self.add(900)
        self.add(900, slot=T + 900)
        self.run_aggregation()
        untouched = self.aggregate_row(T + 900)
        with self.c:
            self.c.execute("UPDATE clean_samples SET flag=1 WHERE ts>=? AND ts<?", (T, T + 181))
        self.run_aggregation(start=T, end=T + 900)
        self.assertIsNone(self.aggregate_row())
        self.assertEqual(self.quality()["covered_seconds"], 719)
        self.assertEqual(self.aggregate_row(T + 900), untouched)

    def test_removed_entire_history_requires_range_and_demotes_with_saved_source(self):
        self.add(900)
        self.run_aggregation()
        before = self.output_rows()
        with self.c:
            self.c.execute("DELETE FROM clean_samples WHERE device_id=?", (DEVICE,))
        # The former monitoring range must not silently disappear when its last
        # input row is removed. The caller must choose the range to recompute.
        with self.assertRaises(ValueError):
            self.run_aggregation(device_id=DEVICE)
        self.assertEqual(self.output_rows(), before)
        summary = self.run_aggregation(device_id=DEVICE, start=T, end=T + 900)
        self.assertEqual(summary["processed_slots"], 1)
        self.assertEqual(summary["empty_slots"], 1)
        self.assertIsNone(self.aggregate_row())
        row = self.quality()
        self.assertEqual(row["source"], "simulation")
        self.assertEqual(row["status"], "empty")
        self.assertEqual(row["covered_seconds"], 0)
        self.assertEqual(row["missing_seconds"], 900)

    def test_unknown_device_refused_and_explicit_range_includes_quality_only_device(self):
        with self.assertRaises(ValueError):
            self.run_aggregation(device_id="never_seen", start=T, end=T + 900)
        other = "still_present"
        self.add(900)
        self.add(900, device=other, source="unverified", power=2000.0)
        self.run_aggregation()
        other_before = self.aggregate_row(device=other)
        with self.c:
            self.c.execute("DELETE FROM clean_samples WHERE device_id=?", (DEVICE,))
        summary = self.run_aggregation(start=T, end=T + 900)
        self.assertEqual(summary["processed_slots"], 2)
        self.assertEqual(summary["accepted_slots"], 1)
        self.assertEqual(summary["empty_slots"], 1)
        self.assertIsNone(self.aggregate_row())
        self.assertEqual(self.quality()["source"], "simulation")
        self.assertEqual(self.quality()["status"], "empty")
        self.assertEqual(self.aggregate_row(device=other), other_before)

    def test_device_filter_keeps_other_device_untouched(self):
        other = "legacy_device"
        self.add(900)
        self.add(900, device=other, source="unverified", power=2000.0)
        self.run_aggregation(device_id=DEVICE)
        self.assertIsNotNone(self.aggregate_row())
        self.assertIsNone(self.aggregate_row(device=other))
        self.run_aggregation()
        self.assertEqual(self.quality(device=DEVICE)["source"], "simulation")
        self.assertEqual(self.quality(device=other)["source"], "unverified")
        self.assertAlmostEqual(self.aggregate_row(device=other)[2], 2000.0)

    def test_mixed_source_for_same_device_refused_even_outside_selected_range(self):
        self.add(900)
        self.run_aggregation()
        before = self.output_rows()
        self.add(1, slot=T + 1800, source="unverified")
        with self.assertRaises(ValueError):
            self.run_aggregation(start=T, end=T + 900)
        self.assertEqual(self.output_rows(), before)
        self.assertFalse(self.c.in_transaction)

    def test_injected_failure_rolls_back_all_slots_and_quality(self):
        self.add(900)
        self.add(900, slot=T + 900)
        self.run_aggregation()
        before = self.output_rows()
        with self.c:
            self.c.execute("UPDATE clean_samples SET p=1100.0")
            self.c.execute(
                "CREATE TRIGGER reject_second_quality BEFORE INSERT ON phase5_slot_quality "
                "WHEN NEW.slot=" + str(T + 900) + " "
                "BEGIN SELECT RAISE(ABORT, 'injected quality failure'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_aggregation()
        self.assertEqual(self.output_rows(), before)
        self.assertFalse(self.c.in_transaction)

    def test_legacy_contracts_source_and_input_preservation(self):
        legacy = self.directory / "legacy.sqlite3"
        with closing(self.make_database(legacy, simulation=False)) as c:
            self.add(720, c=c)
            old_clean_columns = [row[1] for row in c.execute("PRAGMA table_info(clean_samples)")]
            original_inputs = {name: fingerprint(c, name) for name in ("clean_samples", "raw_samples")}
            aggregation.install(c)
            aggregation.aggregate(c, now=NOW)
            self.assertEqual([row[1] for row in c.execute("PRAGMA table_info(agg_15min)")], AGG_COLUMNS)
            self.assertEqual([row[1] for row in c.execute("PRAGMA table_info(clean_samples)")], old_clean_columns)
            legacy_columns = [item[0] for item in c.execute("SELECT * FROM telemetry_15min LIMIT 0").description]
            self.assertEqual(legacy_columns, LEGACY_VIEW_COLUMNS)
            self.assertEqual(self.quality(c=c)["source"], "unverified")
            # Legacy view keeps its explicitly documented full-slot estimate.
            self.assertAlmostEqual(c.execute("SELECT energy_kwh FROM telemetry_15min").fetchone()[0], 0.25)
            self.assertAlmostEqual(self.quality(c=c)["energy_observed_nominal_kwh"], 0.2)
            self.assertIsNone(self.quality(c=c)["energy_full_nominal_kwh"])
            for name, expected in original_inputs.items():
                self.assertEqual(fingerprint(c, name), expected)
            history = c.execute(
                "SELECT slot,p_avg,n_samples,completeness,completeness AS coverage_ratio "
                "FROM agg_15min WHERE slot BETWEEN ? AND ? AND completeness>=0.8 ORDER BY slot",
                (T, T + 900),
            ).fetchall()
            self.assertEqual(len(history), 1)
            self.assertEqual(tuple(history[0]), (T, 1000.0, 720, 0.8, 0.8))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM telemetry_15min_v5").fetchone()[0], 1)

    def test_install_is_additive_and_repeatable(self):
        self.add(900)
        self.run_aggregation()
        before = self.output_rows()
        input_before = fingerprint(self.c, "clean_samples")
        aggregation.install(self.c)
        self.assertEqual(self.output_rows(), before)
        self.assertEqual(fingerprint(self.c, "clean_samples"), input_before)

    def test_active_caller_transaction_is_not_committed(self):
        self.c.execute("INSERT INTO link_stats VALUES (?,?,?,?)", (DEVICE, T, "test", 1.0))
        self.assertTrue(self.c.in_transaction)
        with self.assertRaises((ValueError, RuntimeError)):
            aggregation.install(self.c)
        self.assertTrue(self.c.in_transaction)
        with self.assertRaises((ValueError, RuntimeError)):
            self.run_aggregation()
        self.assertTrue(self.c.in_transaction)
        self.c.rollback()
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM link_stats").fetchone()[0], 0)


if __name__ == "__main__":
    print("Runtime: Python " + sys.version.split()[0] + "; SQLite " + sqlite3.sqlite_version, flush=True)
    unittest.main(verbosity=2)
