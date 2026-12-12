"""Phase 6: generate importable Grafana JSON; execute its SQL read-only for checks.
No MQTT, no DB migration, no connection to the production energy.db.
"""
from __future__ import annotations
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import sys

PLUGIN = 'frser-sqlite-datasource'
DS = {'type': PLUGIN, 'uid': '${DS_PHASE6_SQLITE}'}
PROFILES = {
    'demo': ('esp32_sim_phase5_demo', 'SYNTHETIC SOFTWARE FIXTURE - NOT MQTT OR HARDWARE', '2026-12-11T00:00:00Z', '2026-12-11T02:00:00Z'),
    'normal900': ('esp32_sim_01', 'MQTT SIMULATION - NOT HARDWARE MEASUREMENT', '2026-12-11T16:15:00Z', '2026-12-11T16:45:00Z'),
    'live': ('esp32_sim_01', 'LIVE MQTT SIMULATION - NOT HARDWARE MEASUREMENT', 'now-5m', 'now'),
}
MODELS = ('naive', 'arima', 'xgboost')

def epoch(text):
    return int(datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp())

def utc(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()

def target(sql, ref='A', series=False):
    sql = sql.strip()
    return {'datasource': dict(DS), 'refId': ref, 'queryText': sql, 'rawQueryText': sql,
            'queryType': 'time series' if series else 'table',
            'timeColumns': ['time'] if series else []}

def panel(pid, title, ptype, pos, sql=None, *, description='', unit='none', decimals=2, series=False, extra=None):
    x,y,w,h = pos
    defaults = {'unit':unit, 'decimals':decimals, 'noValue':'No data', 'color':{'mode':'palette-classic'}}
    p = {'id':pid,'title':title,'description':description,'type':ptype,
         'gridPos':{'x':x,'y':y,'w':w,'h':h}, 'datasource':dict(DS),
         'fieldConfig':{'defaults':defaults,'overrides':[]}}
    if sql is not None:
        p['targets'] = [target(sql, series=series)]
    if ptype=='timeseries':
        # Points, not interpolation, for irregular observations. Explicit NULLs
        # in quality series prevent drawing insufficient power as zero.
        defaults['custom'] = {'drawStyle':'line','lineWidth':0,'showPoints':'always',
                              'pointSize':4,'spanNulls':False,'fillOpacity':0}
        p['options']={'legend':{'displayMode':'list','placement':'bottom','showLegend':True},
                      'tooltip':{'mode':'multi','sort':'none'}}
    elif ptype=='stat':
        p['options']={'reduceOptions':{'calcs':['lastNotNull'],'fields':'','values':False},
                      'graphMode':'none','colorMode':'value','textMode':'auto','justifyMode':'auto'}
    elif ptype=='table':
        p['options']={'showHeader':True,'cellHeight':'sm','footer':{'show':False}}
    if extra:
        p.update(extra)
    return p

def dashboard(profile):
    dev,label,start,end = PROFILES[profile]
    # Fixed known device IDs (no free-form interpolation). The only variables
    # are Grafana's numeric global time bounds, which are in milliseconds.
    raw_filter = f"device_id = '{dev}' AND source = 'simulation' AND ts >= $__from / 1000.0 AND ts < $__to / 1000.0"
    valid = raw_filter + " AND flag = 0 AND typeof(p) IN ('integer','real') AND p >= 0 AND p <= 1.7976931348623157e308"
    quality_filter = f"device_id = '{dev}' AND source = 'simulation' AND slot >= $__from / 1000.0 AND slot < $__to / 1000.0"
    latest = f"FROM clean_samples WHERE {valid} ORDER BY ts DESC, boot DESC, seq DESC LIMIT 1"
    panels = [
        {'id':1,'type':'text','title':'PHASE 6 | SIMULATION ONLY','gridPos':{'x':0,'y':0,'w':24,'h':3},
         'options':{'mode':'markdown','content':f'**{label}**  \nDevice: `{dev}`. SQLite read-only. Timezone: Asia/Ho_Chi_Minh. ' + ('Live refresh is polling, not a measurement of end-to-end latency. No relay commands.' if profile=='live' else 'Historical snapshot, not live. Coverage threshold: 720/900. Forecasts are displayed only if stored; no model is run.') }},
    ]
    for k,(title,field,unit,dp) in enumerate([
        ('Điện áp - mẫu cuối trong khoảng','v','volt',1),('Dòng điện - mẫu cuối','i','amp',3),
        ('Công suất - mẫu cuối','p','watt',2),('Bộ đếm điện năng e - mẫu cuối','e','kwatth',6),
    ]):
        panels.append(panel(2+k,title,'stat',(k*6,3,6,4),f'SELECT {field} AS value {latest}',unit=unit,decimals=dp,
                            description='Mẫu hợp lệ cuối trong time picker; e là bộ đếm, không phải tổng điện năng của khoảng chọn.'))
    panels += [
        panel(6,'Công suất 1 giây (W) - điểm quan sát','timeseries',(0,7,24,8),
              f'SELECT ts AS time, MIN(p) AS power_w FROM clean_samples WHERE {valid} GROUP BY ts HAVING MIN(p)=MAX(p) ORDER BY ts',
              unit='watt',series=True,description='Cùng giây cùng power tính một điểm; loại giây có xung đột power. Chỉ vẽ điểm, không nối qua khoảng thiếu.'),
        panel(7,'Điện áp RMS (V)','timeseries',(0,15,12,6),
              f'SELECT ts AS time, AVG(v) AS voltage_v FROM clean_samples WHERE {valid} GROUP BY ts HAVING MIN(p)=MAX(p) ORDER BY ts',
              unit='volt',series=True,description='Giá trị trung bình các dòng hợp lệ cùng giây không xung đột power.'),
        panel(8,'Dòng điện (A)','timeseries',(12,15,12,6),
              f'SELECT ts AS time, AVG(i) AS current_a FROM clean_samples WHERE {valid} GROUP BY ts HAVING MIN(p)=MAX(p) ORDER BY ts',
              unit='amp',series=True),
        panel(9,'Mẫu cuối: timestamp, PF, tần số và relay','table',(0,21,24,5),
              f"SELECT datetime(ts,'unixepoch') || ' UTC' AS timestamp_utc, device_id, source, f AS frequency_hz, pf, relay_state FROM clean_samples WHERE {valid} ORDER BY ts DESC, boot DESC, seq DESC LIMIT 1",
              description='Relay NULL = chưa biết; 0/1 là báo cáo của simulator, không xác nhận tiếp điểm vật lý.'),
    ]
    if profile=='live':
        panels += [
            panel(10,'Mẫu hợp lệ trong khoảng chọn','stat',(0,26,8,4),f'SELECT COUNT(*) AS samples FROM clean_samples WHERE {valid}',decimals=0),
            panel(11,'Tuổi mẫu mới nhất (giây)','stat',(8,26,8,4),f"SELECT unixepoch() - MAX(ts) AS age_s FROM clean_samples WHERE device_id='{dev}' AND source='simulation' AND flag=0",unit='s',decimals=0,
                  description='Chỉ số tuổi telemetry, không phải độ trễ MQTT/Grafana. Tăng sau khi dừng publisher.'),
            panel(12,'Trạng thái presence cuối cùng','table',(16,26,8,4),f"SELECT datetime(recv_ts,'unixepoch') || ' UTC' AS received_utc, payload AS presence FROM raw_samples WHERE topic='energy/diagnostics/phase2/{dev}/presence' ORDER BY id DESC LIMIT 1",description='Presence của simulator; retained có thể là dữ liệu cũ, không thay cho tuổi mẫu.'),
            panel(13,'Kết quả xử lý bản tin (rx_log)','table',(0,30,24,6),f"SELECT outcome, detail, COUNT(*) AS messages FROM rx_log WHERE device_id='{dev}' AND source='simulation' AND recv_ts >= $__from/1000.0 AND recv_ts < $__to/1000.0 GROUP BY outcome,detail ORDER BY outcome,detail"),
        ]
    else:
        panels += [
            panel(10,'Khoảng đạt / thiếu / rỗng','table',(0,26,12,5),f"SELECT COUNT(*) AS total_slots, COUNT(CASE WHEN status='accepted' THEN 1 END) AS accepted, COUNT(CASE WHEN status='insufficient' THEN 1 END) AS insufficient, COUNT(CASE WHEN status='empty' THEN 1 END) AS empty FROM telemetry_15min_v5 WHERE {quality_filter}",decimals=0),
            panel(11,'Khoảng đủ coverage trong agg_15min','stat',(12,26,12,5),f"SELECT COUNT(*) AS accepted_slots FROM telemetry_15min_v5 q JOIN agg_15min a USING(device_id,slot) WHERE q.device_id='{dev}' AND q.source='simulation' AND q.slot >= $__from/1000.0 AND q.slot < $__to/1000.0 AND q.status='accepted' AND a.completeness>=0.8",decimals=0),
            panel(12,'Coverage theo khoảng 15 phút (%)','timeseries',(0,31,24,7),f'SELECT slot AS time, 100.0*coverage AS coverage_percent, 80.0 AS threshold_percent FROM telemetry_15min_v5 WHERE {quality_filter} ORDER BY slot',unit='percent',series=True,description='Bao gồm cả khoảng thiếu và khoảng rỗng; 80% là ngưỡng nghiệm thu.'),
            panel(13,'Công suất trung bình 15 phút - chỉ khoảng đạt (W)','timeseries',(0,38,24,7),f"SELECT slot AS time, CASE WHEN status='accepted' THEN p_avg_observed_w END AS accepted_power_w FROM telemetry_15min_v5 WHERE {quality_filter} ORDER BY slot",unit='watt',series=True,description='NULL ở các khoảng thiếu hoặc rỗng; không thay bằng 0.'),
            panel(14,'Điện năng danh định có mẫu / ngoại suy đủ 15 phút','timeseries',(0,45,24,7),f"SELECT slot AS time, CASE WHEN covered_seconds>0 THEN energy_observed_nominal_kwh END AS observed_nominal_kwh, CASE WHEN status='accepted' THEN energy_estimated_kwh END AS estimated_full_slot_kwh FROM telemetry_15min_v5 WHERE {quality_filter} ORDER BY slot",unit='kwatth',decimals=6,series=True,description='Giả định 1 giây/mẫu. Ước tính chỉ vẽ khoảng đạt; không phải điện năng thực đo toàn khoảng.'),
            panel(15,'Chi tiết chất lượng từng khoảng UTC','table',(0,52,24,9),f"SELECT datetime(slot,'unixepoch') || ' UTC' AS slot_utc, status, covered_seconds, missing_seconds, ROUND(coverage*100,6) AS coverage_percent, same_second_extra_rows AS extra_rows, conflicting_seconds, rejected_rows, p_avg_observed_w, CASE WHEN covered_seconds>0 THEN energy_observed_nominal_kwh END AS observed_nominal_kwh, CASE WHEN status='accepted' THEN energy_estimated_kwh END AS estimated_full_slot_kwh FROM telemetry_15min_v5 WHERE {quality_filter} ORDER BY slot",description='Công suất quan sát của khoảng thiếu chỉ dùng chẩn đoán. Khoảng rỗng không được diễn giải là tiêu thụ 0.'),
            panel(16,'Dự báo 24h - lần chạy mới nhất theo mô hình','timeseries',(0,61,24,7),f"SELECT slot AS time,p_hat AS naive FROM forecasts WHERE device_id='{dev}' AND model='naive' AND made_at=(SELECT MAX(made_at) FROM forecasts WHERE device_id='{dev}' AND model='naive') AND slot >= $__from/1000.0 AND slot < $__to/1000.0 ORDER BY slot",unit='watt',series=True,description='Chỉ đọc forecasts. No data khi chưa có dự báo hoặc nằm ngoài time picker. Không sinh giá trị giả.'),
            panel(17,'Số bước của lần dự báo mới nhất (mọi thời điểm)','table',(0,68,24,5),f"SELECT model, datetime(made_at,'unixepoch') || ' UTC' AS made_at_utc, COUNT(*) AS steps, MIN(step) AS first_step, MAX(step) AS last_step FROM forecasts f WHERE device_id='{dev}' AND made_at=(SELECT MAX(made_at) FROM forecasts g WHERE g.device_id=f.device_id AND g.model=f.model) GROUP BY model,made_at ORDER BY model",decimals=0,description='Chuẩn bị Giai đoạn 7, không đánh giá chất lượng mô hình tại đây.'),
        ]
        for k,model in enumerate(MODELS[1:],start=1):
            panels[-2]['targets'].append(target(f"SELECT slot AS time,p_hat AS {model} FROM forecasts WHERE device_id='{dev}' AND model='{model}' AND made_at=(SELECT MAX(made_at) FROM forecasts WHERE device_id='{dev}' AND model='{model}') AND slot >= $__from/1000.0 AND slot < $__to/1000.0 ORDER BY slot",chr(65+k),True))
        panels[11]['fieldConfig']['defaults'].update({'min':0,'max':100}) # panel 12, coverage
    return {'__inputs':[{'name':'DS_PHASE6_SQLITE','label':'SQLite Phase 6 - '+profile,'description':'Choose ONLY matching simulation datasource','type':'datasource','pluginId':PLUGIN,'pluginName':'SQLite'}],
            '__requires':[{'type':'datasource','id':PLUGIN,'name':'SQLite','version':'4.0.6'}],
            'id':None,'uid':'kltn-phase6-'+profile,'title':'KLTN Phase 6 | '+profile+' | SIMULATION',
            'tags':['KLTN','phase6','simulation'], 'timezone':'Asia/Ho_Chi_Minh', 'schemaVersion':39,
            'version':1,'editable':True,'refresh':'5s' if profile=='live' else '',
            'time':{'from':start,'to':end},'templating':{'list':[]},'annotations':{'list':[]},
            'panels':panels}

def write_dashboards(folder):
    folder.mkdir(parents=True,exist_ok=True)
    for profile in PROFILES:
        path=folder / f'phase6_{profile}.json'
        with path.open('x',encoding='utf-8') as out:
            json.dump(dashboard(profile),out,ensure_ascii=False,indent=2)
            out.write('\n')
        print('CREATED:',path)

def require(condition, message):
    if not condition:
        raise ValueError(message)

def read_only(path):
    p=Path(path).resolve(strict=True)
    require(p.is_file() and p.name.lower() not in {'energy.db','energy_old.db','snapshot.sqlite3'},'Use the designated simulation working/trial database, not production or snapshot')
    c=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=5)
    c.execute('PRAGMA query_only=ON')
    return c

def check_db(profile,path,expected=None):
    dev,label,start,end=PROFILES[profile]
    d=dashboard(profile)
    # Test the actual delivered JSON, when present, against the generator.
    file=Path(__file__).resolve().parent/f'phase6_{profile}.json'
    if file.is_file():
        require(json.loads(file.read_text(encoding='utf-8'))==d,'Dashboard JSON differs from generator')
    print('PROFILE:',profile,'|',label)
    print('DB (read-only):',Path(path).resolve())
    print('PYTHON SQLITE:',sqlite3.sqlite_version)
    with closing(read_only(path)) as c:
        c.execute('BEGIN')
        require(c.execute('PRAGMA integrity_check').fetchall()==[('ok',)],'Integrity check failed')
        require(c.execute('PRAGMA foreign_key_check').fetchone() is None,'Foreign key violation')
        require(c.execute('SELECT DISTINCT device_id,source FROM clean_samples').fetchall()==[(dev,'simulation')], 'Source/device mismatch; do not use production or mixed data')
        total,lo,hi=c.execute('SELECT COUNT(*),MIN(ts),MAX(ts) FROM clean_samples').fetchone()
        if profile=='live':
            require(expected is not None and expected>0,'Use --expected to specify planned live count')
            # Historical full-run check after stopping the subscriber; the live
            # dashboard itself uses the moving time picker.
            lower,upper=int(lo),int(hi)+1
            require(total==expected,f'Expected {expected} clean rows; found {total}')
            boots=c.execute('SELECT boot,COUNT(*),MIN(seq),MAX(seq) FROM clean_samples GROUP BY boot').fetchall()
            require(len(boots)==1 and boots[0][1:]==(expected,0,expected-1),'Live run must be one complete boot, seq 0..expected-1')
            outcomes=dict(c.execute("SELECT outcome,COUNT(*) FROM rx_log WHERE topic LIKE '%/samples' GROUP BY outcome"))
            require(outcomes=={'accepted':expected},f'Unexpected telemetry outcomes: {outcomes}')
            print('LIVE TELEMETRY OUTCOMES:',outcomes)
        else:
            lower,upper=epoch(start),epoch(end)
            require(total=={'demo':5764,'normal900':900}[profile],f'Unexpected clean count: {total}')
        print('SQL CHECK RANGE UTC:',utc(lower),'to',utc(upper),'(exclusive)')
        print('CLEAN:',total)
        results={}
        queries=0
        for p in d['panels']:
            for q in p.get('targets',[]):
                sql=q['rawQueryText'].replace('$__from',str(lower*1000)).replace('$__to',str(upper*1000))
                cur=c.execute(sql); rows=cur.fetchall(); cols=[col[0] for col in cur.description]
                if q['timeColumns']:
                    require(cols[0]=='time' and all(type(r[0]) is int and lower<=r[0]<upper for r in rows),'Time field must be integer epoch seconds in selected range')
                    require(all(a[0]<b[0] for a,b in zip(rows,rows[1:])), 'Time series not strictly increasing')
                    require(all(v is None or (isinstance(v,(int,float)) and math.isfinite(v)) for r in rows for v in r[1:]),'Nonfinite or nonnumeric chart value')
                results[(p['id'],q['refId'])]=rows
                queries+=1
                print(f"SQL OK panel={p['id']} ref={q['refId']} rows={len(rows)} | {p['title']}")
        if profile!='live':
            exp={'demo':(8,5,2,1),'normal900':(2,0,2,0)}[profile]
            require(results[10,'A']==[exp],f'Wrong quality totals: {results[10,"A"]}')
            require(results[11,'A']==[(exp[1],)],'Wrong accepted agg count')
            points=results[13,'A']
            expected_power=[1000,1000,None,None,200,200,None,0] if profile=='demo' else [None,None]
            require([r[1] for r in points]==expected_power,'Accepted power/nulls mismatch')
            counts=[900,720,719,0,900,899,718,900] if profile=='demo' else [556,344]
            require([r[2] for r in results[15,'A']]==counts,'Coverage per slot mismatch')
            require(all(abs(r[1]-n/9)<1e-9 and r[2]==80 for r,n in zip(results[12,'A'],counts)),'Coverage plot mismatch')
            if profile=='demo':
                e=results[14,'A'];require(abs(e[1][1]-.2)<1e-9 and abs(e[1][2]-.25)<1e-9 and e[3][1:]==(None,None) and e[-1][1:]==(0.0,0.0),'Energy/empty/zero semantics mismatch')
            require(not results[17,'A'],'These historical Phase 5 fixtures are expected to have no forecasts')
            print('QUALITY TOTALS (all,accepted,insufficient,empty):',exp)
            print('COVERED SECONDS:',counts)
            print('ACCEPTED POWER (NULL means not accepted):',expected_power)
            print('FORECASTS: none (expected before Phase 7)')
        else:
            require(len(results[6,'A'])==expected,'Live unique-second plot count differs; inspect sample timestamps')
            require(results[10,'A']==[(expected,)],'Live sample stat differs')
        print('SQL QUERIES:',queries,'OK')
        print('INTEGRITY: ok; FOREIGN KEY CHECK: ok')
    print('RESULT: PHASE6 SQL CHECK PASSED (Grafana UI/plugin still needs verification)')

def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='cmd',required=True)
    g=sub.add_parser('generate');g.add_argument('--out',type=Path,required=True)
    v=sub.add_parser('check');v.add_argument('--profile',choices=PROFILES,required=True);v.add_argument('--db',type=Path,required=True);v.add_argument('--expected',type=int)
    a=p.parse_args()
    try:
        if a.cmd=='generate':write_dashboards(a.out)
        else:check_db(a.profile,a.db,a.expected)
    except (OSError,ValueError,sqlite3.Error) as exc:
        print('ERROR:',exc,file=sys.stderr);return 1
    return 0
if __name__=='__main__':raise SystemExit(main())
