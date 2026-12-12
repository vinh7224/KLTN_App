"""Read-only verification of a completed Phase 7 workspace; reload saved model parameters."""
import argparse,csv,hashlib,json,math,sqlite3
from pathlib import Path
from contextlib import closing
import numpy as np
from statsmodels.tsa.statespace.sarimax import SARIMAX
from xgboost import XGBRegressor
from forecast_v7 import H,MODELS,SLOT,baseline,features,fourier,metrics,origins,readonly,splits


def need(ok,why):
    if not ok:raise ValueError(why)


def read_csv(p):
    with p.open(encoding='utf-8',newline='') as f:return list(csv.DictReader(f))


def read_json(p):return json.loads(p.read_text(encoding='utf-8'))


def close(a,b):return np.allclose(a,b,rtol=1e-6,atol=1e-5)


def verify(workspace):
    w=Path(workspace).resolve(strict=True);man=read_json(w/'manifest.json')
    need(man['status']=='complete','Run incomplete')
    need(hashlib.sha256((w/'input_series.csv').read_bytes()).hexdigest()==man['input_sha256'],'Input CSV hash mismatch')
    src=read_csv(w/'input_series.csv');g=np.array([int(r['slot_utc']) for r in src],dtype=np.int64);y=np.array([float(r['power_w']) if r['power_w'] else np.nan for r in src]);a,b=splits(len(g))
    need(np.all(np.diff(g)==SLOT),'Input grid mismatch');need({r['source'] for r in src}=={man['source']},'Source mismatch')
    need(man['split_sizes']==[a,b-a,len(g)-b],'Split mismatch')
    test=read_csv(w/'test_predictions.csv');scores=read_json(w/'test_metrics.json');expected=[(int(g[o]),int(g[o+i]),i+1) for o in origins(b,len(g)) for i in range(H)]
    for m in MODELS:
        rows=[r for r in test if r['model']==m]
        need([(int(r['origin_utc']),int(r['target_utc']),int(r['step'])) for r in rows]==expected,'Test origin/target mismatch '+m)
        pairs=[]
        for r in rows:
            v=y[(int(r['target_utc'])-g[0])//SLOT];p=float(r['predicted_w']);need(math.isfinite(p) and p>=0,'Invalid prediction')
            if np.isfinite(v):need(bool(r['actual_w']) and close(v,float(r['actual_w'])),'Actual target mismatch');pairs.append((v,p))
            else:need(not r['actual_w'],'Missing actual was filled')
        s=metrics(*zip(*pairs))
        for k,v in s.items():need((v is None and scores[m][k] is None) or (v is not None and scores[m][k] is not None and close(v,scores[m][k])),'Metric mismatch '+m+' '+k)
    future=g[-1]+np.arange(1,H+1)*SLOT;final=read_csv(w/'forecast_24h.csv')
    need([(int(r['target_utc']),int(r['step'])) for r in final]==[(int(t),i+1) for i,t in enumerate(future)],'Final horizon mismatch')
    p=read_json(w/'arima_final.json');need(p['fit_slots']==len(y),'ARIMA fit range mismatch')
    ar=SARIMAX(y/1000.,exog=fourier(g),order=tuple(p['order']),trend='n',enforce_stationarity=True,enforce_invertibility=True).filter(p['params'])
    x=XGBRegressor(n_jobs=2);x.load_model(str(w/'xgboost_final.json'))
    reloaded={'naive':baseline(y)[0],'arima':1000*np.asarray(ar.forecast(H,exog=fourier(future))),'xgboost':x.predict(features(y,future))}
    with closing(readonly(w/'forecast_review.sqlite3')) as c:
        need(c.execute('PRAGMA integrity_check').fetchone()[0]=='ok','DB integrity')
        need(c.execute('SELECT COUNT(*) FROM forecasts').fetchone()[0]==288,'Forecast row count')
        need(c.execute('SELECT COUNT(*) FROM forecast_metrics').fetchone()[0]==3,'Metrics row count')
        need(c.execute('SELECT device_id,source,forecast_start_utc FROM phase7_run').fetchall()==[(man['device_id'],man['source'],int(future[0]))],'DB run metadata mismatch')
        for m in MODELS:
            saved=np.array([float(r[m+'_w']) for r in final]);need(close(np.maximum(reloaded[m],0),saved),'Reload mismatch '+m)
            db=c.execute('SELECT slot,step,p_hat FROM forecasts WHERE device_id=? AND model=? ORDER BY step',(man['device_id'],m)).fetchall();need(len(db)==H and [(r[0],r[1]) for r in db]==[(int(t),i+1) for i,t in enumerate(future)] and close(saved,[r[2] for r in db]),'DB forecast mismatch '+m)
            d=c.execute('SELECT mae,rmse,wape,smape,n FROM forecast_metrics WHERE model=?',(m,)).fetchone()
            need(d is not None and all((v is None and scores[m][k] is None) or (v is not None and scores[m][k] is not None and close(v,scores[m][k])) for k,v in zip(('mae','rmse','wape','smape','n'),d)),'DB metric mismatch '+m)
    print('INPUT HASH AND SPLITS: OK');print('TEST TARGETS AND METRICS: OK');print('MODEL RELOAD: 96/96 per model');print('SQLITE OUTPUT: 288 forecasts, 3 metric rows; integrity OK');print('RESULT: PHASE7 VERIFY PASSED')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--workspace',required=True);a=p.parse_args();verify(a.workspace)
