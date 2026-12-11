"""Phase 4: read-only audit; backup and additive migration on NEW copies only."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from contextlib import closing

BACKEND = Path(__file__).resolve().parent
BASE = Path(r'D:\Study\KLTN\backups')

CORE = ('raw_samples', 'clean_samples', 'agg_15min', 'forecasts',
        'forecast_metrics', 'device_config', 'events', 'link_stats', 'users')
VIEWS = ('telemetry_raw', 'telemetry_15min', 'forecast_results', 'ingest_stats')
INDEXES = (
    'CREATE INDEX IF NOT EXISTS ix_p4_latest_valid ON clean_samples(ts DESC) WHERE flag=0',
    'CREATE INDEX IF NOT EXISTS ix_p4_history_slot ON agg_15min(slot)',
    'CREATE INDEX IF NOT EXISTS ix_p4_forecast_model_run ON forecasts(model,made_at DESC,step)',
    'CREATE INDEX IF NOT EXISTS ix_p4_rx_time ON rx_log(recv_ts)',
)
RX_DDL = '''CREATE TABLE IF NOT EXISTS rx_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, raw_id INTEGER NOT NULL UNIQUE,
    recv_ts REAL NOT NULL, topic TEXT NOT NULL, device_id TEXT, source TEXT,
    boot INTEGER, seq INTEGER, outcome TEXT NOT NULL, detail TEXT NOT NULL,
    gap_hint INTEGER NOT NULL DEFAULT 0, out_of_order INTEGER NOT NULL DEFAULT 0,
    qos INTEGER NOT NULL, retained INTEGER NOT NULL,
    FOREIGN KEY(raw_id) REFERENCES raw_samples(id))'''
QUERIES = {
    'api_latest': ('SELECT * FROM clean_samples WHERE flag=0 ORDER BY ts DESC LIMIT 1', ()),
    'api_history': ('SELECT slot,p_avg,n_samples,completeness,completeness AS coverage_ratio FROM agg_15min WHERE slot BETWEEN ? AND ? AND completeness>=0.8 ORDER BY slot', (0, 2147483647)),
    'ml_series': ('SELECT slot,p_avg FROM agg_15min WHERE device_id=? AND completeness>=0.8 ORDER BY slot', ('esp32-01',)),
    'api_forecast_latest': ('SELECT MAX(made_at) AS latest_made FROM forecasts WHERE model=?', ('naive',)),
    'api_forecast': ('''SELECT f.slot,f.step,f.p_hat,f.model,a.p_avg AS actual_power_w
        FROM forecasts f LEFT JOIN agg_15min a ON f.device_id=a.device_id AND f.slot=a.slot AND a.completeness>=0.8
        WHERE f.made_at=? AND f.model=? ORDER BY f.step''', (0,'naive')),
    'raw_retention': ('SELECT COUNT(*) FROM raw_samples WHERE recv_ts<?', (0,)),
}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def ident(name):
    return '"' + name.replace('"', '""') + '"'


def ro(path):
    path = Path(path).resolve(strict=True)
    c = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
    c.execute('PRAGMA query_only=ON')
    return c


def objects(c, kind):
    return [r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type=? AND name NOT LIKE 'sqlite_%' ORDER BY name", (kind,))]


def columns(c, name):
    return [r[1] for r in c.execute('PRAGMA table_info(' + ident(name) + ')')]


def scalar(c, sql, args=()):
    return c.execute(sql, args).fetchone()[0]


def integrity(c):
    result = [r[0] for r in c.execute('PRAGMA integrity_check')]
    check(result == ['ok'], 'Integrity check failed: ' + str(result[:5]))
    fk = c.execute('PRAGMA foreign_key_check').fetchone()
    check(fk is None, 'Foreign key violation found; no repair attempted: ' + str(fk))


def contracts(c, explain=False):
    result = {}
    for name, (sql, args) in QUERIES.items():
        cur = c.execute(sql, args)
        result[name] = tuple(x[0] for x in cur.description)
        cur.close()
        if explain:
            print('PLAN', name, ':', ' | '.join(r[3] for r in c.execute('EXPLAIN QUERY PLAN ' + sql, args)))
    for name in VIEWS:
        cur = c.execute('SELECT * FROM ' + ident(name) + ' LIMIT 0')
        result[name] = tuple(x[0] for x in cur.description)
    return result


def audit(path):
    print('DB:', Path(path).resolve())
    with closing(ro(path)) as c:
        c.execute('BEGIN')  # consistent read snapshot across all report queries
        integrity(c)
        tables = objects(c, 'table')
        print('SQLITE:', sqlite3.sqlite_version)
        print('JOURNAL:', scalar(c, 'PRAGMA journal_mode'))
        print('INTEGRITY: ok; FOREIGN KEY CHECK: ok')
        print('PAGE SIZE:', scalar(c, 'PRAGMA page_size'))
        print('PAGE COUNT:', scalar(c, 'PRAGMA page_count'))
        print('FREE PAGES:', scalar(c, 'PRAGMA freelist_count'))
        for name in tables:
            print('ROWS', name, scalar(c, 'SELECT COUNT(*) FROM ' + ident(name)))
        check(set(CORE).issubset(tables), 'Missing core tables; inspect local schema first')
        for name in ('clean_samples', 'agg_15min', 'forecasts', 'raw_samples', 'rx_log'):
            if name in tables:
                print('COLUMNS', name, columns(c, name))
                print('PK', name, [r[1] for r in sorted(c.execute('PRAGMA table_info('+ident(name)+')'), key=lambda r:r[5]) if r[5]])
                print('INDEXES', name, [r[1] for r in c.execute('PRAGMA index_list('+ident(name)+')')])
        print('NULL CLEAN KEY:', scalar(c, 'SELECT COUNT(*) FROM clean_samples WHERE device_id IS NULL OR boot IS NULL OR seq IS NULL OR ts IS NULL'))
        print('SAME-SECOND EXTRA VALID ROWS:', scalar(c, '''SELECT COALESCE(SUM(n-1),0) FROM
          (SELECT COUNT(*) n FROM clean_samples WHERE flag=0 GROUP BY device_id,ts HAVING COUNT(*)>1)'''))
        if 'source' in columns(c, 'clean_samples'):
            for row in c.execute('SELECT source,COUNT(*) FROM clean_samples GROUP BY source'):
                print('SOURCE', *row)
        else:
            print('SOURCE: unverified (legacy schema; no provenance column)')
        cutoff = int(time.time()) - 30*86400
        print('RAW OLDER THAN 30D (dry run):', scalar(c, 'SELECT COUNT(*) FROM raw_samples WHERE recv_ts<?',(cutoff,)))
        if 'rx_log' in tables:
            print('LINKED RX OLDER RAW (dry run):', scalar(c, 'SELECT COUNT(*) FROM rx_log l JOIN raw_samples r ON l.raw_id=r.id WHERE r.recv_ts<?',(cutoff,)))
        print('QUERY CONTRACTS:', len(contracts(c, True)), 'OK')
        try:
            for row in c.execute('SELECT name,SUM(pgsize) FROM dbstat GROUP BY name ORDER BY name'):
                print('ALLOCATED BYTES', *row)
        except sqlite3.OperationalError:
            print('DBSTAT unavailable; use page_count * page_size as logical file size')
        print('RESULT: AUDIT PASSED (structural checks only)')


def backup(src, dst):
    dst = Path(dst)
    # Reserve a new file; never overwrite existing backups, including symlinks.
    with dst.open('xb'):
        pass
    with closing(ro(src)) as a, closing(sqlite3.connect(str(dst), timeout=5)) as b:
        a.backup(b, pages=256, sleep=0.05)
        integrity(b)


def fingerprint(c, table, names):
    # All project tables are rowid tables. Stream rows, don't expose content.
    h = hashlib.sha256()
    count = 0
    sql = 'SELECT '+','.join(map(ident,names))+' FROM '+ident(table)+' ORDER BY rowid'
    for row in c.execute(sql):
        h.update(repr(tuple(row)).encode('utf-8', 'backslashreplace') + b'\n')
        count += 1
    return count, h.hexdigest()


def migrate_copy(path):
    with closing(sqlite3.connect(str(path), timeout=5)) as c:
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA busy_timeout=5000')
        check(scalar(c, 'PRAGMA journal_mode=WAL').lower() == 'wal', 'Cannot enable WAL')
        c.execute('PRAGMA synchronous=FULL')
        c.execute('BEGIN IMMEDIATE')
        try:
            c.execute(RX_DDL)
            for ddl in INDEXES:
                c.execute(ddl)
            # No extra column in clean_samples: legacy SELECT * API stays unchanged.
            source = 'source' if 'source' in columns(c,'clean_samples') else "'unverified'"
            c.execute('CREATE VIEW IF NOT EXISTS phase4_telemetry_source AS SELECT device_id,boot,seq,ts,'+source+' AS source FROM clean_samples')
            integrity(c)
            c.commit()
        except BaseException:
            c.rollback()
            raise


def verify_pair(snapshot, working):
    with closing(ro(snapshot)) as a, closing(ro(working)) as b:
        integrity(a); integrity(b)
        check(contracts(a) == contracts(b), 'Existing query output columns changed')
        for name in objects(a, 'table'):
            cols = columns(a, name)
            check(cols == columns(b,name), 'Existing columns changed: '+name)
            x = fingerprint(a,name,cols)
            y = fingerprint(b,name,cols)
            check(x == y, 'Existing rows changed: '+name)
            print('PRESERVED', name, x[0], 'rows')
        print('RESULT: ORIGINAL ROWS AND QUERY CONTRACTS PRESERVED')


def wal_probe(folder):
    # Never insert even synthetic data into the production snapshot or work copy.
    with tempfile.TemporaryDirectory(dir=folder) as d:
        path = Path(d)/'wal_probe.sqlite3'
        with closing(sqlite3.connect(path, timeout=5)) as w, closing(sqlite3.connect(path, timeout=5)) as r:
            check(scalar(w,'PRAGMA journal_mode=WAL') == 'wal','WAL not available')
            w.execute('PRAGMA synchronous=FULL')
            w.execute('CREATE TABLE probe(device_id TEXT NOT NULL, boot INTEGER NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY(device_id,boot,seq))')
            w.commit()
            r.execute('BEGIN')
            check(scalar(r,'SELECT COUNT(*) FROM probe') == 0,'Initial count wrong')
            with w:
                w.execute('INSERT INTO probe VALUES (?,?,?)',('probe',1,0))
            check(scalar(r,'SELECT COUNT(*) FROM probe') == 0,'Snapshot isolation failed')
            r.commit()
            check(scalar(r,'SELECT COUNT(*) FROM probe') == 1,'Committed row not visible')
            try:
                with w:
                    w.execute('INSERT INTO probe VALUES (?,?,?)',('probe',1,1))
                    w.execute('INSERT INTO probe VALUES (?,?,?)',('probe',1,0))
            except sqlite3.IntegrityError:
                pass
            else:
                raise RuntimeError('Duplicate key was not rejected')
            check(scalar(r,'SELECT COUNT(*) FROM probe') == 1,'Rollback failed')
            integrity(w)
    print('RESULT: WAL READER/WRITER, UNIQUE KEY AND ROLLBACK PROBE PASSED')


def prepare(src, run):
    # A new directory is mandatory; no existing user database is writable here.
    folder = (BASE/'phase4'/run).resolve()
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.mkdir(exist_ok=False)
    snapshot, working = folder/'snapshot.sqlite3', folder/'working.sqlite3'
    print('SOURCE (read-only):', Path(src).resolve())
    backup(src,snapshot)
    backup(snapshot,working)
    migrate_copy(working)
    migrate_copy(working)  # idempotence
    verify_pair(snapshot,working)
    wal_probe(folder)
    print('SNAPSHOT:',snapshot)
    print('WORKING:',working)
    print('RESULT: PHASE4 COPY TEST PASSED')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=('audit','prepare','audit-copy'))
    p.add_argument('--phase3-run', help='Phase 3 source, instead of energy.db')
    p.add_argument('--run', help='New Phase 4 run name (prepare), or existing run (audit-copy)')
    args=p.parse_args()
    for name in (args.phase3_run,args.run):
        if name is not None and not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',name):
            p.error('Invalid run name')
    src=BASE/'phase3'/(args.phase3_run+'.sqlite3') if args.phase3_run else BACKEND/'energy.db'
    if args.action=='audit':
        audit(src)
    elif args.action=='audit-copy':
        if not args.run: p.error('--run required')
        audit(BASE/'phase4'/args.run/'working.sqlite3')
    else:
        if not args.run: p.error('--run required')
        prepare(src,args.run)
    return 0


if __name__=='__main__':
    raise SystemExit(main())
