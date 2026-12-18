"""Offline local timing on deterministic fixtures. No network."""
from tests.test_core import arena,mouse
from swarm.engine import *
from main import config
import platform,statistics,sys,tempfile

def bench(repeats):
    results={}
    profile=model()
    cfg=config()
    for n in (5,10):
        for stress in (False,True):
            a=arena(n)
            a['size']=[202,177]
            if stress:
                a['cells']=[[i,j] for i in range(1,72) for j in range(1,46)]
                a['enemy']=[mouse('enemy'+str(i),(11,2*i+3),'left',hp=30,
                           seenBy=[m['id'] for m in a['mice']]) for i in range(n)]
                a['traps']=[dict(position=[17,3*i+1],type='ball',facing='right') for i in range(n)]
                a['cheese']=[[17,j,1] for j in range(2,32,2)]
            times=[];fallbacks=0;plans=[];saves=[]
            with tempfile.TemporaryDirectory() as tmp:
                ledger=Ledger(Path(tmp)/'attempts.db')
                for i in range(repeats):
                    a['turnNo']=i+1
                    now=CLOCK()
                    w=World('local',cfg);w.observe(a,now,repeats-i)
                    b,d,ms,err=decide(a,w,profile,cfg,now+.9,False)
                    assert not err and not validate(a,b,w)
                    plans.append(ms)
                    fallbacks+=int(any(v['task']=='fallback' for v in d.values()))
                    start=CLOCK()
                    assert ledger.reserve('test',b)
                    saves.append(1000*(CLOCK()-start))
                    times.append(1000*(CLOCK()-now))
                ledger.close()
            def p99(x):return round(sorted(x)[math.ceil(.99*len(x))-1],3)
            key1=str(n)+(' dense' if stress else ' normal')
            results[key1]=dict(n=repeats,median_ms=round(statistics.median(times),3),p99_ms=p99(times),
                        max_ms=round(max(times),3),plan_p99=p99(plans),reserve_p99=p99(saves),fallback=fallbacks)
            print(key1,results[key1],flush=True)
    return dict(python=platform.python_version(),system=platform.system(),results=results)

if __name__=='__main__':
    import tempfile
    result=bench(int(sys.argv[1]) if len(sys.argv)>1 else 100)
    if len(sys.argv)>2:
        with open(sys.argv[2],'xb') as f:f.write(canonical(result))
