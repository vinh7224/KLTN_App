"""Isolated 15-minute forecasting experiment for KLTN_App. Source DB is read-only."""
from __future__ import annotations
import argparse, csv, hashlib, json, math, platform, sqlite3, sys, time, warnings
from datetime import datetime, timezone
from pathlib import Path
from contextlib import closing
import numpy as np
import scipy, statsmodels, xgboost
from statsmodels.tsa.statespace.sarimax import SARIMAX
from xgboost import XGBRegressor

SLOT, H, WEEK, MIN_SLOTS, MAX_SLOTS = 900, 96, 672, 4032, 35040
SEED = 42
MODELS = ('naive','arima','xgboost')
ORDERS = [(1,0,0),(2,0,0)]
DEPTHS = [3,5]
FEATURES = ['h','last','lag1','lag4','mean4','mean96','day_target','week_target','day_sin','day_cos','week_sin','week_cos']
XGB_CONFIG = dict(n_estimators=120,learning_rate=.05,subsample=.9,colsample_bytree=.9,objective='reg:squarederror',tree_method='hist',n_jobs=2,random_state=SEED)


def epoch(s):
    d=datetime.fromisoformat(s.replace('Z','+00:00'))
    if d.tzinfo is None or d.microsecond or int(d.timestamp())%SLOT:
        raise ValueError('Use ISO timestamp with timezone and 15-minute alignment')
    return int(d.timestamp())


def iso(t): return datetime.fromtimestamp(int(t),timezone.utc).isoformat().replace('+00:00','Z')


def splits(n):
    if not MIN_SLOTS<=n<=MAX_SLOTS: raise ValueError(f'Need {MIN_SLOTS}..{MAX_SLOTS} grid slots; got {n}')
    return n*70//100,n*85//100


def readonly(path):
    c=sqlite3.connect(Path(path).resolve(strict=True).as_uri()+'?mode=ro',uri=True,timeout=5)
    c.execute('PRAGMA query_only=ON');return c


def load_v5(path,device,source,start,end):
    if start%SLOT or end%SLOT or end<=start or end+30>int(time.time()): raise ValueError('Use an aligned closed UTC range, including 30s grace')
    n=(end-start)//SLOT;splits(n)
    grid=start+np.arange(n,dtype=np.int64)*SLOT
    y=np.full(n,np.nan);covs=np.full(n,np.nan)
    with closing(readonly(path)) as c:
        c.execute('BEGIN')
        srcs={r[0] for r in c.execute('SELECT DISTINCT source FROM phase5_slot_quality WHERE device_id=?',(device,))}
        if srcs!={source}: raise ValueError(f'Expected one source {source}; got {srcs}')
        bad=c.execute('''SELECT COUNT(*) FROM agg_15min a LEFT JOIN phase5_slot_quality q ON a.device_id=q.device_id AND a.slot=q.slot WHERE a.device_id=? AND a.slot>=? AND a.slot<? AND (q.slot IS NULL OR q.status!='accepted')''',(device,start,end)).fetchone()[0]
        if bad: raise ValueError('Aggregate without accepted V5 quality')
        rows=c.execute('''SELECT q.slot,q.status,q.covered_seconds,q.coverage,q.p_avg_observed_w,a.p_avg,a.n_samples,a.completeness FROM phase5_slot_quality q LEFT JOIN agg_15min a ON a.device_id=q.device_id AND a.slot=q.slot WHERE q.device_id=? AND q.slot>=? AND q.slot<? ORDER BY q.slot''',(device,start,end))
        for t,status,secs,cov,p,ap,an,ac in rows:
            if not isinstance(t,int) or t%SLOT or not isinstance(secs,int) or not 0<=secs<=900 or cov is None or not math.isclose(cov,secs/900,abs_tol=1e-12): raise ValueError('Invalid V5 quality')
            i=(t-start)//SLOT;covs[i]=cov
            if status=='accepted':
                if secs<720 or an!=secs or ac is None or not math.isclose(ac,cov,abs_tol=1e-12) or p is None or ap is None or not math.isfinite(p) or p<0 or not math.isclose(ap,p,rel_tol=1e-10,abs_tol=1e-9): raise ValueError('V5 quality/aggregate mismatch')
                y[i]=p
            elif status not in ('empty','insufficient') or secs>=720 or ap is not None: raise ValueError('Invalid nonaccepted V5 quality')
    return grid,y,covs


def demo_data():
    grid=epoch('2026-09-01T00:00:00+07:00')+np.arange(MIN_SLOTS,dtype=np.int64)*SLOT
    rng=np.random.default_rng(SEED);hour=((grid+25200)//SLOT)%96/4
    weekday=((grid+25200)//86400+3)%7
    load=120+280*np.exp(-((hour-7.5)/1.5)**2)+350*np.exp(-((hour-12.5)/1.8)**2)+700*np.exp(-((hour-19.5)/2)**2)
    y=np.maximum(0,load*(1+.08*(weekday>=5)+rng.normal(0,.06,42)[np.arange(MIN_SLOTS)//96])+rng.normal(0,22,MIN_SLOTS))
    y[150:153]=np.nan;y[3000:3003]=np.nan;y[3600:3602]=np.nan
    return grid,np.round(y,3),np.full(MIN_SLOTS,np.nan) # aggregate-only synthetic fixture; no claimed raw coverage


def check_input(grid,y,cov):
    a,b=splits(len(grid))
    if len(y)!=len(grid) or len(cov)!=len(grid) or np.any(np.diff(grid)!=SLOT) or np.any(grid%SLOT): raise ValueError('Invalid regular grid')
    if np.isinf(y).any() or (y[np.isfinite(y)]<0).any(): raise ValueError('Invalid power')
    for s,e in ((0,a),(a,b),(b,len(y))):
        if np.isfinite(y[s:e]).sum()<.8*(e-s): raise ValueError('Each split needs >=80% observed slots; collect more data')
    return a,b


def mean(a):
    a=a[np.isfinite(a)];return float(a.mean()) if len(a) else np.nan


def calendar(grid):
    d=((grid+25200)//SLOT)%96;w=(((grid+25200)//SLOT)+3*96)%672
    return np.column_stack([np.sin(2*np.pi*d/96),np.cos(2*np.pi*d/96),np.sin(2*np.pi*w/672),np.cos(2*np.pi*w/672)])


def fourier(grid):
    d=((grid+25200)//SLOT)%96
    return np.column_stack([np.ones(len(grid))]+[f(2*np.pi*k*d/96) for k in (1,2,3) for f in (np.sin,np.cos)]+[calendar(grid)[:,2],calendar(grid)[:,3]])


def features(history,future):
    n=len(history)
    if n<WEEK or len(future)!=H: raise ValueError('Need 7 days of history and 96 targets')
    return np.column_stack([np.arange(1,H+1),np.full(H,history[-1]),np.full(H,history[-2]),np.full(H,history[-5]),np.full(H,mean(history[-4:])),np.full(H,mean(history[-96:])),history[n-H:n],history[n-WEEK:n-WEEK+H],calendar(future)]).astype(np.float32)


def training_matrix(grid,y,stop):
    xs=[];ys=[]
    for o in range(WEEK,stop-H+1,4):
        t=y[o:o+H];ok=np.isfinite(t)
        xs.append(features(y[:o],grid[o:o+H])[ok]);ys.append(t[ok])
    if not xs or sum(map(len,ys))<H: raise ValueError('Insufficient training targets')
    return np.concatenate(xs),np.concatenate(ys)


def baseline(history):
    p=history[-H:].copy();d=~np.isfinite(p);w=history[-WEEK:-WEEK+H];p[d]=w[d]
    r=~np.isfinite(p);valid=history[np.isfinite(history)]
    if not len(valid): raise ValueError('No observed history')
    p[r]=valid[-1];return p,int(d.sum()),int(r.sum())


def metrics(a,p):
    a=np.asarray(a,float);p=np.asarray(p,float)
    if a.shape!=p.shape or not len(a) or not np.isfinite(a).all() or not np.isfinite(p).all(): raise ValueError('Invalid paired observations')
    e=np.abs(a-p);den=np.abs(a)+np.abs(p)
    return dict(n=len(a),mae=float(e.mean()),rmse=float(np.sqrt(np.mean(e**2))),wape=float(100*e.sum()/np.abs(a).sum()) if np.abs(a).sum()>0 else None,smape=float(np.mean(np.divide(200*e,den,out=np.zeros_like(e),where=den>0))))


def fit_arima(g,y,order):
    m=SARIMAX(y/1000.,exog=fourier(g),order=order,trend='n',enforce_stationarity=True,enforce_invertibility=True)
    with warnings.catch_warnings(record=True) as notes:
        warnings.simplefilter('always');r=m.fit(disp=False,maxiter=200)
    if not r.mle_retvals.get('converged',False) or not np.isfinite(r.params).all(): raise RuntimeError(f'ARIMA {order} failed convergence: {[str(w.message) for w in notes]}')
    return r


def fit_xgb(g,y,depth):
    x,t=training_matrix(g,y,len(y));m=XGBRegressor(max_depth=depth,missing=np.nan,**XGB_CONFIG);m.fit(x,t);return m


def origins(a,b):return list(range(a,b-H+1,H))


def evaluate(model,kind,g,y,a,b,fit_stop):
    rows=[];state=model;known=fit_stop
    for o in origins(a,b):
        future=g[o:o+H];history=y[:o];fb=fb2=0
        if kind=='naive':p,fb,fb2=baseline(history)
        elif kind=='xgboost':p=model.predict(features(history,future))
        elif kind=='arima':
            if o>known:state=state.extend(y[known:o]/1000.,exog=fourier(g[known:o]));known=o
            p=1000*np.asarray(state.forecast(H,exog=fourier(future)))
        else:raise ValueError(kind)
        p=np.maximum(np.asarray(p,float),0)
        if p.shape!=(H,) or not np.isfinite(p).all():raise RuntimeError('Invalid 96-step forecast')
        for i,(t,actual,pred) in enumerate(zip(future,y[o:o+H],p),1):rows.append((kind,int(g[o]),int(t),i,float(actual) if np.isfinite(actual) else None,float(pred),fb,fb2))
    if not rows:raise ValueError('No complete evaluation horizons')
    return rows


def score(rows):
    pairs=[(r[4],r[5]) for r in rows if r[4] is not None]
    if not pairs:raise ValueError('No observed targets')
    return metrics(*zip(*pairs))


def dump(path,data):path.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')


def table(path,header,rows):
    with path.open('w',newline='',encoding='utf-8') as f:w=csv.writer(f);w.writerow(header);w.writerows(rows)


def save_arima(path,r,order,stop):dump(path,dict(order=list(order),fit_slots=stop,param_names=list(r.param_names),params=[float(x) for x in r.params],power_scale=1000,converged=True))


def save_db(path,device,source,g,y,cov,generated,future,preds,scores):
    with closing(sqlite3.connect(path)) as c,c:
        c.executescript('''CREATE TABLE forecasts(device_id TEXT,made_at INTEGER,slot INTEGER,step INTEGER,p_hat REAL,model TEXT,PRIMARY KEY(device_id,made_at,slot,model));
        CREATE TABLE forecast_metrics(made_at INTEGER,model TEXT,mae REAL,rmse REAL,wape REAL,smape REAL,n INTEGER,PRIMARY KEY(made_at,model));
        CREATE TABLE phase7_series(device_id TEXT,slot INTEGER,source TEXT,power_w REAL,coverage REAL,PRIMARY KEY(device_id,slot));
        CREATE TABLE phase7_run(device_id TEXT,source TEXT,generated_at INTEGER,forecast_start_utc INTEGER,note TEXT);
        CREATE VIEW forecast_results AS SELECT made_at AS run_id,slot AS target_ts_utc,p_hat AS predicted_power_w,model AS model_name FROM forecasts;''')
        c.executemany('INSERT INTO phase7_series VALUES(?,?,?,?,?)',[(device,int(t),source,float(v) if np.isfinite(v) else None,float(cv) if np.isfinite(cv) else None) for t,v,cv in zip(g,y,cov)])
        c.execute('INSERT INTO phase7_run VALUES(?,?,?,?,?)',(device,source,generated,int(future[0]),'Retrospective experiment; not production'))
        c.executemany('INSERT INTO forecasts VALUES(?,?,?,?,?,?)',[(device,generated,int(t),i,float(p),m) for m in MODELS for i,(t,p) in enumerate(zip(future,preds[m]),1)])
        c.executemany('INSERT INTO forecast_metrics VALUES(?,?,?,?,?,?,?)',[(generated,m,scores[m]['mae'],scores[m]['rmse'],scores[m]['wape'],scores[m]['smape'],scores[m]['n']) for m in MODELS])
        if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RuntimeError('Output DB integrity failed')


def run(g,y,cov,device,source,workspace,input_desc):
    a,b=check_input(g,y,cov);n=len(y);work=Path(workspace).resolve();work.mkdir(parents=True,exist_ok=False)
    table(work/'input_series.csv',['slot_utc','power_w','coverage','source'],[(int(t),float(v) if np.isfinite(v) else None,float(c) if np.isfinite(c) else None,source) for t,v,c in zip(g,y,cov)])
    print(f'SOURCE: {source}; DEVICE: {device}; SLOTS: {n}; OBSERVED: {np.isfinite(y).sum()}',flush=True)
    print(f'SPLIT: train={a}; validation={b-a}; test={n-b}',flush=True)
    print(f'VALIDATION ORIGINS: {len(origins(a,b))}; TEST ORIGINS: {len(origins(b,n))}',flush=True)
    candidates=[]
    for order in ORDERS:
        try:
            m=fit_arima(g[:a],y[:a],order);s=score(evaluate(m,'arima',g,y,a,b,a));candidates.append(('arima',order,s));print('VALIDATION ARIMA',order,s,flush=True)
        except RuntimeError as e:print('VALIDATION ARIMA FAILED',order,str(e),flush=True);candidates.append(('arima',order,None))
    for depth in DEPTHS:
        m=fit_xgb(g[:a],y[:a],depth);s=score(evaluate(m,'xgboost',g,y,a,b,a));candidates.append(('xgboost',depth,s));print('VALIDATION XGBOOST',depth,s,flush=True)
    selected={}
    for kind in ('arima','xgboost'):
        good=[r for r in candidates if r[0]==kind and r[2] is not None]
        if not good:raise RuntimeError('No convergent '+kind+' candidate')
        selected[kind]=min(good,key=lambda r:r[2]['mae'])[1]
    dump(work/'validation.json',dict(candidates=candidates,naive=score(evaluate(None,'naive',g,y,a,b,a)),selected=selected))
    ar=fit_arima(g[:b],y[:b],selected['arima']);xg=fit_xgb(g[:b],y[:b],selected['xgboost'])
    save_arima(work/'arima_evaluation.json',ar,selected['arima'],b);xg.save_model(str(work/'xgboost_evaluation.json'))
    rows=[];scores={}
    for kind,m in zip(MODELS,(None,ar,xg)):
        r=evaluate(m,kind,g,y,b,n,b);scores[kind]=score(r);rows.extend(r)
    keys=lambda m:[r[1:5] for r in rows if r[0]==m]
    if not all(keys(m)==keys('naive') for m in MODELS):raise RuntimeError('Unequal test targets')
    table(work/'test_predictions.csv',['model','origin_utc','target_utc','step','actual_w','predicted_w','origin_daily_missing','origin_weekly_missing'],rows)
    dump(work/'test_metrics.json',scores)
    for m in MODELS:print('TEST',m,scores[m],flush=True)
    # Lock evaluation before final refit on all history; final model is not the tested model.
    ar=fit_arima(g,y,selected['arima']);xg=fit_xgb(g,y,selected['xgboost']);save_arima(work/'arima_final.json',ar,selected['arima'],n);xg.save_model(str(work/'xgboost_final.json'))
    future=g[-1]+np.arange(1,H+1,dtype=np.int64)*SLOT;naive,fb,fb2=baseline(y)
    preds={'naive':naive,'arima':1000*np.asarray(ar.forecast(H,exog=fourier(future))),'xgboost':xg.predict(features(y,future))}
    for m in MODELS:
        preds[m]=np.maximum(np.asarray(preds[m],float),0)
        if preds[m].shape!=(H,) or not np.isfinite(preds[m]).all():raise RuntimeError('Invalid final forecast')
    table(work/'forecast_24h.csv',['target_utc','step','naive_w','arima_w','xgboost_w'],[(int(t),i+1,*[float(preds[m][i]) for m in MODELS]) for i,t in enumerate(future)])
    generated=int(time.time());save_db(work/'forecast_review.sqlite3',device,source,g,y,cov,generated,future,preds,scores)
    dump(work/'manifest.json',dict(status='complete',source=source,device_id=device,input=input_desc,generated_at=iso(generated),start=iso(g[0]),end_exclusive=iso(g[-1]+SLOT),train_end=iso(g[a]),validation_end=iso(g[b]),split_sizes=[a,b-a,n-b],observed_per_split=[int(np.isfinite(y[s:e]).sum()) for s,e in ((0,a),(a,b),(b,n))],validation_origins=len(origins(a,b)),test_origins=len(origins(b,n)),unused_tail=[(b-a)%H,(n-b)%H],selected=selected,seed=SEED,features=FEATURES,train_origin_stride=4,xgb_config=XGB_CONFIG,arima_maxiter=200,forecast_start=iso(future[0]),forecast_end_exclusive=iso(future[-1]+SLOT),final_naive_fallback=[fb,fb2],versions=dict(python=platform.python_version(),numpy=np.__version__,scipy=scipy.__version__,statsmodels=statsmodels.__version__,xgboost=xgboost.__version__,sqlite=sqlite3.sqlite_version),input_sha256=hashlib.sha256((work/'input_series.csv').read_bytes()).hexdigest(),code_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),limitation='Retrospective final snapshot; late-arrival availability at historical origins not reconstructed. Not physical measurement validation.'))
    print('FORECAST ROWS: 288 (96 per model)');print('WORKSPACE:',work);print('RESULT: PHASE7 EXPERIMENT PASSED')


def main():
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest='cmd',required=True)
    d=s.add_parser('demo');d.add_argument('--workspace',required=True)
    r=s.add_parser('run');r.add_argument('--db',required=True);r.add_argument('--device-id',required=True);r.add_argument('--source',required=True,choices=['simulation','unverified','real']);r.add_argument('--start',required=True);r.add_argument('--end',required=True);r.add_argument('--workspace',required=True)
    a=p.parse_args()
    try:
        if a.cmd=='demo':run(*demo_data(),'esp32_sim_phase7_fixture','synthetic_aggregate_fixture',a.workspace,'Generated 15-minute aggregate fixture, not MQTT or measurement')
        else:run(*load_v5(a.db,a.device_id,a.source,epoch(a.start),epoch(a.end)),a.device_id,a.source,a.workspace,str(Path(a.db).resolve()))
    except (ValueError,OSError,sqlite3.Error,RuntimeError) as e:print('PHASE7 FAILED:',e,file=sys.stderr);return 1
    return 0

if __name__=='__main__':raise SystemExit(main())
