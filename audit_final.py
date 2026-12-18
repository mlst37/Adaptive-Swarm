"""One-way historical regression. Never opens a connection. Pass training ZIP and optional v4.zip."""
import sys,zipfile,io,itertools,statistics
from collections import Counter
from main import config
from swarm.engine import *
from swarm.navigation import launch
from swarm.plan import trapped
from swarm.world import travel
from swarm.training import labels
from swarm.models import md

def load_zip(path):
    with zipfile.ZipFile(path) as a:
        if 'frames.jsonl' not in a.namelist():
            return load_zip(io.BytesIO(a.read(next(k for k in a.namelist() if '/exports/' in k and k.endswith('.zip')))))
        manifest=json.loads(a.read('manifest.json'))
        for k,h in manifest.items():assert hashlib.sha256(a.read(k)).hexdigest()==h
        return [json.loads(v) for v in a.read('frames.jsonl').splitlines()]

def check(path,full=True,isolated=False):
    cfg=config()
    profile=model()
    result=[]
    for rid,h in itertools.groupby(load_zip(path),lambda f:f['a']['roundId']):
        r=list(h)
        counts=Counter()
        times=[]
        w=World(rid,cfg)
        examples={}
        deaths=sum('died at [' in x['message'] for f in r for x in f['logs'])
        for f in r:
            a=f['a'];u=a['turnNo']
            w.observe(a,f['stamp'],f['stats']['remaining'])
            keyframe=(rid.startswith('18563') and u in (211,225,450,700) or
                      rid.startswith('18564') and u in (101,250,251,292,300,340))
            if w.past and (full or keyframe or f['state']=='rejected'):
                if isolated:
                    w.tours.clear();w.missions.clear();w.regions.clear()
                if rid.startswith('18563') and (428<=u<=529 or 630<=u<=758):
                    ix='428' if u<=529 else '630'
                    counts['trapped_'+ix]+=int(any(trapped(w,i) for i in w.past))
                body,d,ms,err=decide(a,w,profile,cfg,CLOCK()+.8,False)
                times.append(ms)
                counts['decisions']+=1
                counts['error']+=int(bool(err))
                counts['invalid']+=int(bool(validate(a,body,w)))
                counts['fallback']+=int(any(z['task']=='fallback' for z in d.values()))
                counts['intentional_wait']+=int(not body['mice'] and not body.get('recall'))
                if f['state']=='rejected':
                    counts['old_rejections']+=1
                    counts['no_empty_post']+=int(all(set(o)-{'id'} for o in body['mice']))
                if keyframe:
                    examples[str(u)]=[dict(start=pos(w.past[i]),hp=w.past[i]['hp'],task=o['task'],
                        goal=o.get('goal'),end=(travel(o.get('cmd',{})) or [pos(w.past[i])])[-1],stuck=trapped(w,i))
                        for i,o in d.items()]
                if rid.startswith('18564') and 243<=u<=342:
                    counts['corner']+=1
                    counts['leaves_strip']+=int(any(q[1]<71 for o in body['mice'] for q in travel(o)))
            w.remember(f['body'],f['state'])
            w.ingest(f['logs'])
        counts.update(deaths=deaths,recount=w.count['death'],kills=w.count['kills'])
        assert counts['deaths']==counts['recount'] and not counts['invalid'] and not counts['error'],counts
        _,ll=labels(r,'live')
        result.append(dict(rid=rid,frames=len(r),checks=counts,samples=ll,examples=examples,
             p99=sorted(times)[int(.99*len(times))] if times else None))
        print(rid,dict(counts),flush=True)
    return result

if __name__=='__main__':
    data=[check(p,'--quick' not in sys.argv,'--isolated' in sys.argv) for p in sys.argv[1:] if not p.startswith('--')]
    print(json.dumps(data,ensure_ascii=False))
