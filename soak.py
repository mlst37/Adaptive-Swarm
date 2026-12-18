"""Accelerated local clock exercise only. Not a game simulator or a server."""
from __future__ import annotations
from datetime import datetime,timezone
from tempfile import TemporaryDirectory
from unittest.mock import patch
from collections import Counter
import main
import swarm.engine as engine
from tests.test_core import mouse
from swarm.store import *

class Virtual:
    def __init__(self):
        self.v=0
        self.start=CLOCK()
    def monotonic(self):return self.start+self.v
    def time(self):return 1800000000+self.v
    def sleep(self,delay):
        self.v+=delay
        # Give the real recorder and trainer time to drain between simulated ticks.
        if delay>.1:time.sleep(.0001)

class Fixture:
    def __init__(self,clock):
        self.c=clock
        self.path=Counter()
        self.sends=set()
        self.observed=set()
        self.recent=[]
    def request(self,name,body,timeout):
        now=self.c.v
        self.recent=[v for v in self.recent if now-v<1]
        self.recent.append(now)
        assert len(self.recent)<=3
        self.path[name]+=1
        rid=str(int(now//1350))
        turn=int(now%1350//1.5)+1
        if name=='rounds':
            iso=lambda t:datetime.fromtimestamp(t,timezone.utc).isoformat()
            start=self.c.time()-now%1350
            return 200,dict(now=iso(self.c.time()),rounds=[dict(name=rid,startAt=iso(start),endAt=iso(start+1350))]),0
        if name=='arena':
            self.observed.add((rid,turn))
            return 200,dict(roundId=rid,turnNo=turn,size=[81,81],nextTurnIn=1.5-now%1.5,
                cells=[[i,j] for j in (3,7,11,15,19) for i in range(1,8)],
                mice=[mouse(i,(2+turn%3,3+i*4)) for i in range(5)],
                moves=[dict(mouseId=str(i),steps=1,completed=False) for i in range(5)] if turn>1 else []),0
        if name=='logs':return 200,[],0
        assert name=='move' and key(body)==(rid,turn)
        assert key(body) not in self.sends
        self.sends.add(key(body))
        return 200,dict(code=0,errors=[]),0
    def close(self):pass

def exercise(hours):
    c=Virtual()
    fixture=Fixture(c)
    with TemporaryDirectory() as tmp:
        home=Path(tmp);folder=home/'session';folder.mkdir()
        data=dict(mode='Training',server='test',until=c.time()+hours*3600,profile='A0',
                  config=main.config(),profile_hash=digest(model()))
        ctor=Gateway
        def factory(*args):return ctor(*args,clock=c.monotonic)
        with patch('swarm.control.Wire',side_effect=AssertionError('no live transport')),patch.object(
                engine,'time',c),patch.object(engine,'CLOCK',c.monotonic),patch.object(engine,'Gateway',factory):
            reason=engine.active(folder,home,data,'',lambda:None,fixture)
        db=readonly(folder/'session.db')
        result=dict(virtual_seconds=c.v,elapsed_real_s=round(CLOCK()-c.start,3),reason=reason,
                    frames=db.execute("select count(*) from frames").fetchone()[0],
                    rounds=db.execute("select count(*) from rounds").fetchone()[0],transport=fixture.path,
                    integrity=db.execute("pragma integrity_check").fetchone()[0],attempts=len(fixture.sends),
                    recording_errors=read(folder/'heartbeat.json')['drops'])
        db.close()
        db=readonly(home/'training'/'experience.sqlite3')
        result['learned_rows']=db.execute("select count(*) from samples").fetchone()[0]
        result['learner_integrity']=db.execute("pragma integrity_check").fetchone()[0]
        db.close()
        result['expected_rows']=5*sum((r,t+1) in fixture.observed for r,t in fixture.sends)
        result['training_warning']=read(folder/'learning-warning.json')
        result['snapshot_count']=len(list((home/'backups').glob('*.db')))
        assert result['reason']=='duration' and result['transport']['move']==result['attempts']
        assert result['frames']==result['transport']['arena'] and result['recording_errors']==0
        assert result['learned_rows']==result['expected_rows'],result
        assert not result['training_warning'],result
        return result

if __name__=='__main__':
    import sys
    d=exercise(float(sys.argv[1]) if len(sys.argv)>1 else 12)
    print(json.dumps(d,indent=2))

