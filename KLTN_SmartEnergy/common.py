"""Minimal sanitized SQLite compatibility layer for the reused V3 pipeline."""
from pathlib import Path
import sqlite3

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / 'energy.db'  # reserved; this software never writes it
SCHEMA_PATH = BASE_DIR / 'db' / 'schema.sql'


def get_db(db_path=None):
    if db_path is None:
        raise ValueError('An explicit trial database is required')
    path = Path(db_path).resolve()
    if path.name.lower() == 'energy.db':
        raise ValueError('Production database is read-only')
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=5, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA synchronous=FULL')
    c.execute('PRAGMA busy_timeout=5000')
    c.execute('PRAGMA foreign_keys=ON')
    return c


def init_db(db_path=None):
    c = get_db(db_path)
    try:
        c.executescript(SCHEMA_PATH.read_text(encoding='utf-8'))
        c.commit()
    finally:
        c.close()
