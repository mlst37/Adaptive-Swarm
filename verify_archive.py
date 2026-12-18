"""Offline regression on Stage 1. Replays recorded history, never sends a move."""
import sys
import statistics
from collections import Counter
from main import config
from swarm.importer import source,blocks
from swarm.engine import *
from swarm.world import travel

def replay_archive(path):
    profile=model()
    cfg=config()
    cases={(rid,t,tuple(p)):tuple(q) for rid,t,p,q in read(ROOT/'tests'/'contacts.json')}
    stats=Counter()
    measures=[]
    alerts=[]
    with source(path) as (names,op):
        for block in blocks(names,op):
            rid=block[0]['a']['roundId']
            w=World(rid,cfg)
            print('Offline',rid,len(block),flush=True)
            for x in block:
                a=x['a'];t=a['turnNo']
                # This recording has 900-turn scheduled rounds. Never read a future arena.
                w.observe(a,x['stamp'],max(1,901-t))
                stats['frames']+=1
                if w.past:
                    b,d,ms,err=decide(a,w,profile,cfg,CLOCK()+.5,False)
                    measures.append(ms)
                    if validate(a,b,w):stats['illegal']+=1
                    if err:stats['planner_errors']+=1
                    stats['orders']+=len(b['mice'])
                    stats['moves_to_review']+=int(any(o['task']=='fallback' for o in d.values()))
                    stats['attack']+=sum('target' in c for c in b['mice'])
                    stats['recall_proposals']+=int(bool(b.get('recall')))
                    for mid,m in w.past.items():
                        k=rid,t,pos(m)
                        if k in cases:
                            stats['cases']+=1
                            stats['detected']+=int(cases[k] in w.now)
                            cmd=d.get(mid,{}).get('cmd',{})
                            clear=not w.now.intersection(travel(cmd))
                            stats['without_current_sweep']+=int(clear)
                            alerts.append([rid,t,list(pos(m)),cases[k],travel(cmd)])
                w.ingest(x['logs'])
                w.remember(x['body'],x['state'])
    stats.update(computed=len(measures),median_ms=statistics.median(measures),
                 p99_ms=sorted(measures)[int(.99*len(measures))],max_ms=max(measures))
    print(dict(stats))
    assert stats['frames']==13628 and stats['computed']==13503
    assert stats['detected']==len(cases) and not stats['illegal'] and not stats['planner_errors']
    return dict(summary=stats,alerts=alerts,profile=digest(profile))

if __name__=='__main__':
    result=replay_archive(Path(sys.argv[1]))
    if len(sys.argv)>2:
        with open(sys.argv[2],'xb') as f:f.write(canonical(result))
