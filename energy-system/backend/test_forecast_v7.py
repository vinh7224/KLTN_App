import unittest,sqlite3,tempfile
from pathlib import Path
from contextlib import closing
import numpy as np
from forecast_v7 import *

class Phase7Test(unittest.TestCase):
    def test_split_and_origins(self):
        a,b=splits(4032);self.assertEqual((a,b),(2822,3427));self.assertEqual(len(origins(a,b)),6);self.assertTrue(all(o+96<=b for o in origins(a,b)));self.assertEqual(origins(b,4032)[0],b)
    def test_demo_deterministic_missing(self):
        g,y,c=demo_data();g2,y2,c2=demo_data();np.testing.assert_array_equal(y,y2);self.assertEqual(np.isfinite(y).sum(),4024);self.assertTrue(np.isnan(c).all());self.assertEqual(check_input(g,y,c),(2822,3427))
    def test_features_use_only_prefix(self):
        g,y,_=demo_data();o=900;x=features(y[:o],g[o:o+96]);z=y.copy();z[o:]=1e9;np.testing.assert_array_equal(x,features(z[:o],g[o:o+96]));np.testing.assert_array_equal(x[:,6],y[o-96:o].astype(np.float32));np.testing.assert_array_equal(x[:,7],y[o-672:o-576].astype(np.float32))
    def test_train_cutoff(self):
        g,y,_=demo_data();a,_=splits(len(y));z=y.copy();z[a:]=99999;x,t=training_matrix(g,y,a);x2,t2=training_matrix(g,z,a);np.testing.assert_array_equal(x,x2);np.testing.assert_array_equal(t,t2);self.assertLess(t.max(),99999)
    def test_naive_fallback(self):
        y=np.arange(700,dtype=float);y[-96]=np.nan;y[-672]=np.nan;y[-95]=np.nan;p,fb,fb2=baseline(y);self.assertEqual((fb,fb2),(2,1));self.assertEqual(p[0],699);self.assertEqual(p[1],y[-671]);self.assertEqual(p[2],y[-94])
    def test_metrics(self):
        s=metrics([0,100],[0,80]);self.assertEqual(s['mae'],10);self.assertAlmostEqual(s['rmse'],np.sqrt(200));self.assertEqual(s['wape'],20);self.assertAlmostEqual(s['smape'],100*20/180);self.assertIsNone(metrics([0],[10])['wape']);self.assertEqual(metrics([0],[0])['smape'],0)
    def test_reject_short_or_sparse(self):
        g,y,c=demo_data();self.assertRaises(ValueError,check_input,g[:8],y[:8],c[:8]);y[:1000]=np.nan;self.assertRaises(ValueError,check_input,g,y,c)
    def test_readonly_v5_and_source(self):
        g,y,cov=demo_data();start=int(g[0]);end=int(g[-1]+900)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'test.sqlite3'
            with closing(sqlite3.connect(p)) as c, c:
                c.executescript('CREATE TABLE phase5_slot_quality(device_id,slot,source,status,covered_seconds,coverage,p_avg_observed_w); CREATE TABLE agg_15min(device_id,slot,p_avg,n_samples,completeness);')
                c.execute('INSERT INTO phase5_slot_quality VALUES(?,?,?,?,?,?,?)',('dev',start,'simulation','accepted',720,.8,100.));c.execute('INSERT INTO agg_15min VALUES(?,?,?,?,?)',('dev',start,100.,720,.8));c.execute('INSERT INTO phase5_slot_quality VALUES(?,?,?,?,?,?,?)',('dev',start+900,'simulation','insufficient',719,719/900,100.))
            # Ensure the fixture connection is actually closed before cleanup (Windows).
            with self.assertRaises(sqlite3.ProgrammingError):
                c.execute("SELECT 1")
            before=p.read_bytes();gg,yy,cc=load_v5(p,'dev','simulation',start,end);self.assertEqual(yy[0],100);self.assertTrue(np.isnan(yy[1]));self.assertAlmostEqual(cc[1],719/900);self.assertRaises(ValueError,load_v5,p,'dev','real',start,end);self.assertEqual(before,p.read_bytes())
    def test_unseen_test_values_do_not_change_first_origin(self):
        g,y,_=demo_data();a,b=splits(len(y));r=evaluate(None,'naive',g,y,b,len(g),b);z=y.copy();z[b:]+=1e6;r2=evaluate(None,'naive',g,z,b,len(g),b);np.testing.assert_array_equal([q[5] for q in r[:96]],[q[5] for q in r2[:96]])

if __name__=='__main__':unittest.main(verbosity=2)
