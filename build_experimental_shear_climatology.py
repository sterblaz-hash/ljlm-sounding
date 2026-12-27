"""Build separate, experimental IGRA bulk-shear climatology; never changes production.

Observed-only values take priority over pressure-derived heights on each day.
The original 1.5-km maximum *wind* interpolation gap is unchanged. Wider bounds
apply only to the reconstruction of geometric height from measured pressure/height.
"""
from __future__ import annotations
import argparse
import bisect
from collections import defaultdict, Counter
from datetime import date, timedelta
from pathlib import Path
import hashlib
import json
import math
import statistics
import csv
import zipfile
from urllib.request import urlopen
import numpy as np

STATION = 'SIM00014015'
SOURCE = 'https://www.ncei.noaa.gov/pub/data/igra/data/data-por/SIM00014015-data.txt.zip'
DEPTHS = (1000, 3000, 6000)
PCTS = (1, 10, 25, 50, 75, 90, 95, 99)
DAYS = [date(2000,1,1)+timedelta(days=i) for i in range(366)]
MAX_WIND_GAP = 1500
MAX_ANCHOR_PRESSURE_GAP = 205
MAX_ANCHOR_HEIGHT_GAP = 3500

def parse_level(line):
    """Match the original IGRA parsing for baseline pressure/height/wind fields."""
    try:
        p,z,d,s = (int(line[a:b]) for a,b in ((9,15),(16,21),(40,45),(46,51)))
    except ValueError:
        return None
    if not 0 < p <= 110000:
        return None
    z = None if z in (-9999, -8888) else z
    uv = (-s/10*math.sin(math.radians(d)), -s/10*math.cos(math.radians(d))) if 0<=d<=360 and s>=0 else None
    return (p/100,z,uv)

def read_profiles(archive):
    with zipfile.ZipFile(archive) as z, z.open(z.namelist()[0]) as stream:
        day = None
        rows = []
        for raw in stream:
            line = raw.decode('ascii')
            if line.startswith('#'):
                if day and len(rows)>=10:
                    yield day,hour,sorted(rows,key=lambda x:x[0],reverse=True)
                day = None
                rows = []
                if line[1:12].strip() != STATION:
                    continue
                try:
                    candidate = date(int(line[13:17]),int(line[18:20]),int(line[21:23]))
                    hour=int(line[24:26])
                except ValueError:
                    continue
                if 1996<=candidate.year<=2025:
                    day=candidate
            elif day:
                row=parse_level(line)
                if row is not None:
                    rows.append(row)
        if day and len(rows)>=10:
            yield day,hour,sorted(rows,key=lambda x:x[0],reverse=True)

def fill_wind_heights(rows):
    """Interpolate heights, not winds, between bounded observed pressure/height anchors."""
    anchors=defaultdict(list)
    for p,z,uv in rows:
        if z is not None:
            anchors[p].append(z)
    pp=sorted(anchors)
    zz=[statistics.median(anchors[p]) for p in pp]
    filled=0
    result=[]
    for p,z,uv in rows:
        if z is None and uv is not None:
            i=bisect.bisect_left(pp,p)
            if i<len(pp) and pp[i]==p:
                z=zz[i]
            elif 0<i<len(pp):
                p1,p2=pp[i-1:i+1]
                z1,z2=zz[i-1:i+1]
                if p2-p1<=MAX_ANCHOR_PRESSURE_GAP and 0<z1-z2<=MAX_ANCHOR_HEIGHT_GAP:
                    z=z1+(z2-z1)*math.log(p/p1)/math.log(p2/p1)
            filled += z is not None
        result.append((p,z,uv))
    return result,filled

def bulk_shear(rows, depth):
    """Original vector bulk-shear method: lowest valid wind level + depth."""
    wind=sorted([(z,uv) for p,z,uv in rows if z is not None and uv is not None],key=lambda x:x[0])
    if len(wind)<2:
        return None
    base,u0=wind[0]
    if base-min(z for p,z,uv in rows if z is not None)>500:
        return None
    target=base+depth
    exact=next((v for z,v in wind if abs(z-target)<=1),None)
    if exact is not None:
        top=exact
    else:
        lo=None
        hi=None
        for z,v in wind:
            if z<target:
                lo=(z,v)
            elif z>target:
                hi=(z,v)
                break
        if lo is None or hi is None:
            return None
        z1,v1=lo
        z2,v2=hi
        if z2-z1>MAX_WIND_GAP or z2<=z1:
            return None
        f=(target-z1)/(z2-z1)
        top=tuple(a+f*(b-a) for a,b in zip(v1,v2))
    value=math.hypot(top[0]-u0[0],top[1]-u0[1])
    return value if math.isfinite(value) and 0<=value<=120 else None

def daily_values(grouped):
    """Prefer all direct profiles on a day; use reconstructed values only if none direct."""
    result={}
    for day, entries in sorted(grouped.items()):
        direct=[v for method,v in entries if method=='observed']
        reconstructed=[v for method,v in entries if method=='reconstructed']
        if direct:
            value=float(statistics.median(direct));method='observed'
        elif reconstructed:
            value=float(statistics.median(reconstructed));method='reconstructed'
        else:
            continue
        result[day]=(value,method,len(direct),len(reconstructed))
    return result

def calendar_index(day):
    return (date(2000,day.month,day.day)-DAYS[0]).days

def stats(pool):
    if not pool:
        return {'n':0}
    ordered=sorted(pool,key=lambda x:x[1])
    values=np.asarray([v for d,v,method in pool])
    q=np.percentile(values,PCTS)
    return {'n':len(pool),'min':round(float(values.min()),2),'max':round(float(values.max()),2),
            'mean':round(float(values.mean()),2),'min_date':ordered[0][0].isoformat(),
            'max_date':ordered[-1][0].isoformat(),
            **{f'p{p}':round(float(v),2) for p,v in zip(PCTS,q)}}

def annual(daily):
    bins=defaultdict(list)
    for d,(value,method,*_) in daily.items():
        bins[calendar_index(d)].append((d,value,method))
    result=[]
    for i,day in enumerate(DAYS):
        pool=[r for j in range(-15,16) for r in bins[(i+j)%366]]
        strict=[r for r in pool if r[2]=='observed']
        result.append({'day':day.strftime('%m-%d'),'strict':stats(strict),'expanded':stats(pool),
                       'n_reconstructed':len(pool)-len(strict)})
    # Same circular 10-day smoothing as production; preserve raw percentiles explicitly.
    for variant in ('strict','expanded'):
        for i,row in enumerate(result):
            raw=row[variant]
            if not raw['n']:
                continue
            row[variant]['raw_percentiles']={k:raw[k] for k in (f'p{p}' for p in PCTS)}
        for i,row in enumerate(result):
            if not row[variant]['n']:
                continue
            for p in PCTS:
                key=f'p{p}'
                vals=[result[(i+j)%366][variant]['raw_percentiles'][key]
                      for j in range(-5,5) if result[(i+j)%366][variant]['n']]
                row[variant][key]=round(float(np.mean(vals)),2)
    return result

def write_json(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n')

def build(archive,out):
    out.mkdir(parents=True,exist_ok=True)
    grouped={d:defaultdict(list) for d in DEPTHS}
    counts=Counter()
    for day,hour,rows in read_profiles(archive):
        counts['profiles']+=1
        updated,n=fill_wind_heights(rows)
        counts['profiles_with_reconstructed_wind_height']+=bool(n)
        counts['reconstructed_wind_heights']+=n
        for depth in DEPTHS:
            value=bulk_shear(rows,depth)
            method='observed'
            if value is None:
                value=bulk_shear(updated,depth)
                method='reconstructed'
            if value is not None:
                grouped[depth][day].append((method,value))
    meta={'schema_version':1,'station_id':STATION,'station_name':'Ljubljana / Bežigrad',
          'reference_period':'1996-2025','source':SOURCE,
          'source_sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),
          'window_days':15,'smoothing_days':10,'days':366,'status':'experimental',
          'method':'Observed-height bulk shear preferred; recover missing height with bounded log-pressure interpolation only when observed-only shear unavailable. Daily median of observed profiles if any, else recovered profiles.',
          'bounds':{'anchor_pressure_gap_hpa':MAX_ANCHOR_PRESSURE_GAP,'anchor_height_gap_m':MAX_ANCHOR_HEIGHT_GAP,'wind_gap_m':MAX_WIND_GAP},
          'caveat':'Sparse wind observations can carry substantial shear uncertainty; not equivalent to high-resolution soundings. No extrapolation. Most historical launches 06 UTC; near-surface and season-dependent biases possible.',
          'counts':dict(counts),'parameters':[]}
    for depth in DEPTHS:
        key=f'shear_0_{depth//1000}km_ms'
        daily=daily_values(grouped[depth])
        rows=annual(daily)
        fname=key+'.json'
        write_json(out/fname,{'parameter':key,'unit':'m/s','days':rows})
        csvname=key+'_daily.csv'
        with (out/csvname).open('w',newline='') as f:
            w=csv.writer(f)
            w.writerow(['date','shear_ms','method','observed_profiles','reconstructed_profiles'])
            for day,(value,method,a,b) in daily.items():
                w.writerow([day.isoformat(),format(value,'.8f'),method,a,b])
        meta['parameters'].append({'key':key,'curve_file':fname,'daily_file':csvname,
            'observed_days':sum(v[1]=='observed' for v in daily.values()),
            'expanded_days':len(daily)})
    write_json(out/'index.json',meta)
    return meta

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive',type=Path,required=True,help='Local NOAA IGRA ZIP; downloaded if missing.')
    parser.add_argument('--output',type=Path,default=Path(__file__).parent/'climatology'/'experimental_shear')
    args=parser.parse_args()
    if not args.archive.exists():
        with urlopen(SOURCE,timeout=120) as r:
            args.archive.write_bytes(r.read())
    print(json.dumps(build(args.archive,args.output),indent=2,ensure_ascii=False))
if __name__=='__main__':
    main()
