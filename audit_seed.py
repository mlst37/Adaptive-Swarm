"""Reproduce the C1 seed from our Training ZIP and test prior-map hints chronologically."""
import itertools
import json
import sys
from pathlib import Path
from audit_final import load_zip
from main import config
from swarm.store import model, digest
from swarm.world import World
from swarm.memory import attach, decode_map
from swarm.engine import decide, CLOCK, validate
from swarm.training import labels
from swarm.value import update

def verify(path):
    reference=model('C1')
    seed=model('A0')
    seed['version']='C1'
    cfg=config()
    result={}
    previous=[]
    for rid,frames in itertools.groupby(load_zip(path),lambda f:f['a']['roundId']):
        hist=list(frames)
        block,summary=labels(hist,'live')
        for _,_,_,x,h,d,y,_,_ in block:
            update(seed['table'],json.loads(x),h,d,y)
        stats=dict(rows=len(block),excluded=summary.get('spawn_excluded',0),
                   priors=len(previous),tested=0,invalid=0,errors=0)
        if previous:
            w=World(rid,cfg)
            attach(w,hist[0]['a']['size'],previous)
            profile=model()
            for f in hist:
                a=f['a']
                w.observe(a,f['stamp'],f['stats']['remaining'])
                if w.past:
                    b,d,ms,err=decide(a,w,profile,cfg,CLOCK()+.8,False)
                    stats['tested']+=1
                    stats['invalid']+=int(bool(validate(a,b,w)))
                    stats['errors']+=int(bool(err))
                w.remember(f['body'],f['state']);w.ingest(f['logs'])
            stats['atlas_bonuses']=w.atlas_hits
            stats['layouts']=[dict(matches=len(match),conflicts=len(bad),disabled=i in w._atlas.disabled)
                for i,(_,match,bad) in enumerate(w._atlas.layouts)] if w._atlas else []
        assert not stats['errors'] and not stats['invalid']
        result[rid]=stats
        card=next((x for x in sorted((Path(__file__).parent/'atlas').glob('*.map')) if x.stem==rid),None)
        if card:previous.append(decode_map(card.read_bytes()))
    assert digest(reference)==digest(seed),(digest(seed),digest(reference))
    return dict(blocks=result,hash=digest(seed))

if __name__=='__main__':print(json.dumps(verify(sys.argv[1]),indent=2))
