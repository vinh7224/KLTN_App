KLTN - Phase 4 SQLite Database (trial tooling)

Copy db_phase4.py and test_db_phase4.py into energy-system/backend.
Use the existing activated .venv. No new dependencies.

python -m py_compile db_phase4.py test_db_phase4.py
python test_db_phase4.py
python db_phase4.py audit
python db_phase4.py audit --phase3-run normal900
python db_phase4.py prepare --run legacy_review
python db_phase4.py prepare --phase3-run normal900 --run sim900_review
python db_phase4.py audit-copy --run legacy_review
python db_phase4.py audit-copy --run sim900_review

All original databases are opened read-only. Each prepare command creates a
new directory under Python's LOCALAPPDATA/KLTN/phase4, containing snapshot.sqlite3
and working.sqlite3. Existing run names are refused. Use a new run name for retries.
Do not upload these database copies to GitHub: they may contain personal data
and account password hashes. No automatic deletion or retention is implemented.
Do not point the production App, Grafana, scheduler, or ingest at the trial copies.
The migration preserves existing columns and rows, adds indexes, rx_log if missing,
and a phase4_telemetry_source view. Legacy rows are unverified, not measured data.
The WAL probe writes only a temporary scratch database, not the original or copies.
FULL synchronous is connection-specific; production common.py is not changed.
