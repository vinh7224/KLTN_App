"""Read-only trial DB report. Run from the repository backend folder."""
import argparse
import os
from pathlib import Path
import re
import sqlite3


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--run', default='normal60')
    args = p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', args.run):
        p.error('Invalid run name')
    path = (Path(os.getenv('LOCALAPPDATA', str(Path.home()))) / 'KLTN' / 'phase3' / (args.run + '.sqlite3')).resolve()
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as c:
        print('DB:', path)
        print('RAW:', c.execute('SELECT COUNT(*) FROM raw_samples').fetchone()[0])
        print('RX LOG:', c.execute('SELECT COUNT(*) FROM rx_log').fetchone()[0])
        print('CLEAN:', c.execute('SELECT COUNT(*) FROM clean_samples').fetchone()[0])
        print('OUTCOMES (telemetry only):')
        for row in c.execute("SELECT outcome,COUNT(*) FROM rx_log WHERE topic LIKE '%/samples' GROUP BY outcome ORDER BY outcome"):
            print(*row)
        print('CLEAN PER BOOT:')
        for row in c.execute('SELECT device_id,boot,source,COUNT(*),MIN(seq),MAX(seq) FROM clean_samples GROUP BY device_id,boot,source'):
            print(*row)
        print('REASONS:')
        for row in c.execute("SELECT outcome,detail,COUNT(*) FROM rx_log WHERE outcome NOT IN ('accepted','presence') GROUP BY outcome,detail"):
            print(*row)
        print('INTEGRITY:', c.execute('PRAGMA integrity_check').fetchone()[0])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
