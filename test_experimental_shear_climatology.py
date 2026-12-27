import unittest, math, json, csv
from pathlib import Path
from datetime import date
import build_experimental_shear_climatology as s

class TestShear(unittest.TestCase):
    def test_fill_only_bracketed_wind_heights(self):
        rows=[(900,1000,(1,0)),(800,None,(2,0)),(700,3000,(3,0)),(600,None,(4,0))]
        result,n=s.fill_wind_heights(rows)
        self.assertEqual(n,1)
        self.assertAlmostEqual(result[1][1],3000-2000*math.log(800/700)/math.log(900/700))
        self.assertIsNone(result[3][1])
        self.assertEqual(result[0],rows[0])
    def test_refuse_nonmonotone_and_wide_anchors(self):
        for rows in [[(900,2000,None),(800,None,(2,0)),(700,1000,None)],
                     [(1000,0,None),(850,None,(2,0)),(700,3000,None)]]:
            self.assertEqual(s.fill_wind_heights(rows)[1],0)
    def test_wind_gap_and_vector(self):
        self.assertEqual(s.bulk_shear([(1000,0,(0,0)),(900,1000,(3,4))],1000),5)
        self.assertIsNone(s.bulk_shear([(1000,0,(0,0)),(700,3000,(3,4))],1000))
        self.assertIsNone(s.bulk_shear([(1000,0,None),(900,700,(0,0)),(800,1700,(3,4))],1000))
    def test_daily_median_preference_and_circular_window(self):
        day=date(2020,12,31)
        daily=s.daily_values({day:[('observed',4),('observed',6),('reconstructed',20)],
                              date(2021,1,1):[('reconstructed',10)]})
        self.assertEqual(daily[day],(5,'observed',2,1))
        row=s.annual(daily)[0]
        self.assertEqual(row['strict']['n'],1)
        self.assertEqual(row['expanded']['n'],2)
        self.assertEqual(row['n_reconstructed'],1)
        self.assertEqual(row['expanded']['raw_percentiles']['p50'],7.5)
class TestPublishedCurves(unittest.TestCase):
    def test_strict_curves_match_production_and_daily_provenance(self):
        root=Path(__file__).parent/'climatology'
        for depth in (1,3,6):
            key=f'shear_0_{depth}km_ms'
            with open(root/'dashboard'/(key+'.json')) as f:
                original=json.load(f)['days']
            with open(root/'experimental_shear'/(key+'.json')) as f:
                result=json.load(f)['days']
            self.assertEqual(len(result),366)
            self.assertEqual(len(original),366)
            for a,b in zip(result,original):
                self.assertEqual(a['day'],b['day'])
                self.assertEqual(a['strict']['n'],b['n'])
                for field in ('p10','p25','p50','p75','p90'):
                    self.assertAlmostEqual(a['strict'][field],b[field],places=2)
                self.assertEqual(a['expanded']['n'],a['strict']['n']+a['n_reconstructed'])
                for variant in ('strict','expanded'):
                    values=[a[variant][f'p{p}'] for p in s.PCTS]
                    self.assertEqual(values,sorted(values))
            with open(root/'experimental_shear'/(key+'_daily.csv')) as f:
                daily=list(csv.DictReader(f))
            self.assertEqual(len(daily),len({x['date'] for x in daily}))
            self.assertTrue(all(x['method'] in ('observed','reconstructed') for x in daily))
            self.assertTrue(all((int(x['observed_profiles'])>0)==(x['method']=='observed') for x in daily))
if __name__=='__main__':
    unittest.main()
