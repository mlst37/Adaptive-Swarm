import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from swarm.engine import *
from swarm.rules import *
from swarm.plan import *
from swarm.world import rank_points,sweep
import copy

def mouse(i,p,face='right',**kw):
    d=dict(id=str(i),position=list(p),facing=face,hp=100,speed=5,dashCooldown=0,
           immunityTurns=0,pocket={},equipment={})
    d.update(kw)
    return d

def arena(n=5,t=1):
    return dict(roundId='local',turnNo=t,nextTurnIn=1.48,size=[61,61],
                mice=[mouse(i,(5,2*i+3)) for i in range(n)],
                cells=[[i,j] for i in range(2,26) for j in range(1,26)],walls=[])

def pick(a,w=None):
    if not w:w=World(a['roundId'],{})
    w.observe(a)
    b,d=choose(a,w,model(),CLOCK()+2)
    assert validate(a,b,w) is None
    return b,d,w

class Clock:
    def __init__(self):self.t=0
    def __call__(self):return self.t

class Fake:
    def __init__(self,clock):
        self.c=clock;self.calls=[];self.response=(200,{'errors':[],'code':0},0)
    def request(self,name,body,timeout):
        self.calls.append((self.c(),name))
        if name=='arena':return 200,arena(1),0
        if name=='move' and self.response is None:raise TimeoutError()
        return self.response
    def close(self):pass

class TransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.path=Path(self.tmp.name)/'ledger'
        self.c=Clock();self.f=Fake(self.c);self.boot()
    def boot(self):
        self.db=Ledger(self.path)
        self.g=Gateway('Tournament','test','',self.db,self.f,self.c)
        self.c.t+=2
        _,self.a=self.g.read('arena');self.b,_,self.w=pick(self.a)
        self.c.t+=.4
    def tearDown(self):
        self.db.close();self.tmp.cleanup()
    def send(self):
        return self.g.send(self.a,self.b,self.w,100)[0]
    def test_once_after_timeout(self):
        self.f.response=None
        self.assertEqual(self.send(),'unknown')
        self.db.close();self.boot()
        self.assertEqual(self.send(),'duplicate')
        self.assertEqual(sum(r=='move' for t,r in self.f.calls),1)
    def test_crash_before_send(self):
        self.db.reserve('test',self.b)
        self.db.close();self.boot()
        self.assertEqual(self.send(),'duplicate')
    def test_200_errors(self):
        self.f.response=(200,dict(code=0,errors=['stale']),0)
        self.assertEqual(self.send(),'rejected')
        self.assertNotEqual(self.send(),'accepted')
    def test_strict(self):
        for bad in [{},{'code':False,'errors':[]},{'code':0},{'errors':None,'code':0}]:
            self.assertFalse(accepted(200,bad))
    def test_success(self):
        self.assertEqual(self.send(),'accepted')
    def test_no_late(self):
        self.c.t+=1.2
        self.assertEqual(self.send(),'stale')
    def test_limits(self):
        for i in range(500):
            self.g.read('logs');self.c.t+=.013
        times=[x[0] for x in self.f.calls]
        self.assertGreater(len(times),10)
        self.assertTrue(all(b-a>1 for a,b in zip(times,times[3:])))
    def test_backoff(self):
        self.f.response=(429,None,5)
        self.g.read('logs')
        self.c.t+=4.5
        self.assertEqual(self.g.read('arena')[0],0)
    def test_modes(self):
        for mode,server in [('Tournament','final'),('Tournament','test'),('Training','test')]:
            check_mode(mode,server)
        with patch('swarm.control.Wire') as io:
            with self.assertRaises(ValueError):Gateway('Training','final','',self.db)
            io.assert_not_called()
    def test_lock(self):
        with lock(self.path.with_suffix('.lock')):
            with self.assertRaises(Busy):
                with lock(self.path.with_suffix('.lock')):pass
    def test_diagnostics(self):
        with patch('os.replace',side_effect=PermissionError(5,'test')):
            self.assertFalse(report(self.path.with_suffix('.json'),{}))
        self.assertEqual(self.send(),'accepted')

class GameTests(unittest.TestCase):
    def test_sizes(self):
        for n in (1,3,5,10,11):
            a=arena(n);b,d,w=pick(a)
            self.assertEqual(len(b['mice']),n)
            self.assertFalse(any(x['task']=='fallback' for x in d.values()))
    def test_fallback(self):
        a=arena();w=World('local',{});w.observe(a)
        b,d=choose(a,w,model(),0)
        self.assertIsNone(validate(a,b,w))
        self.assertTrue(all(x['task']=='fallback' for x in d.values()))
    def test_contract(self):
        a=arena(1);m=a['mice'][0];w=pick(a)[2]
        for c in [dict(path=[[6,4]]),dict(path=[[i,3] for i in range(6,12)]),dict(heal=1),dict(facing='a'),
                  dict(boost=True),dict(equip=['belt']),dict(heal=1,path=[]),dict(path=[[True,3]])]:
            self.assertTrue(validate(a,packet(a,[dict(c,id='0')]),w),c)
        for n in range(1,6):
            a=arena(n)
            self.assertEqual(validate(a,packet(a,[],True),w) is None,n<=3)
    def test_dash(self):
        a=arena(1)
        e=mouse('e',(9,3),hp=20,seenBy=['0'],dashCooldown=2);a['enemy']=[e]
        b,d,w=pick(a)
        self.assertEqual(b['mice'][0].get('target'),'e')
        e['seenBy']=[]
        self.assertEqual(validate(a,b,w),'dash')
        e['seenBy']=['0'];a['mice'][0]['dashCooldown']=1
        self.assertEqual(validate(a,b,w),'dash')
    def test_focus(self):
        a=arena(2)
        a['mice'][1].update(position=[9,7],facing='up')
        a['enemy']=[mouse('e',(9,3),'left',hp=50,seenBy=['0','1'],dashCooldown=2)]
        b,d,w=pick(a)
        self.assertEqual(sum('target' in c for c in b['mice']),2)
    def test_conflicts(self):
        self.assertEqual(resolve_conflicts({'a':(0,0),'b':(2,0)},{'a':[(1,0)],'b':[(1,0)]}),{'a':[],'b':[]})
        self.assertFalse(resolve_conflicts({'a':(0,0),'b':(1,0)},{'a':[(1,0)]})['a'])
    def test_values(self):
        self.assertEqual([rank_points(r,10) for r in [1,6,7,49,50]],[150,50,44,2,0])
        self.assertEqual(rank_points(1,0),0)
        self.assertEqual(final_score(105,3),103)
        self.assertEqual(final_score(1,1),0)
        self.assertEqual(damage('right','left'),20)
        self.assertIsNone(kill_credit({'a':50,'b':50}))
    def test_trap(self):
        a=arena(1,11);a['trapEvents']=[dict(position=[6,3],type='hatch')]
        w=pick(a)[2]
        self.assertFalse(trap(w,(6,3),4));self.assertTrue(trap(w,(6,3),5))
    def test_reflection(self):
        a=arena(1,195)
        a.update(cells=[[x,131] for x in range(399,413)],size=[823,823],
            walls=[[398,131],[413,131]],traps=[dict(type='ball',position=[405,131],facing='left')])
        w=World('local',{})
        for t in range(195,200):
            a['turnNo']=t;w.observe(a)
            a['cells']=[];a['traps']=[]
        self.assertEqual(w.traces[0][0][3],(404,131))
    def test_exit(self):
        a=arena(2);a['size']=[21,21]
        a['mice'][0]['position']=[6,8];a['mice'][1]['position']=[6,11]
        a['cells']=[[i,j] for i in range(20) for j in range(20)]
        b,d,w=pick(a)
        self.assertEqual(len({tuple(o['cmd']['path'][-1]) for o in d.values()}),2)
        self.assertTrue(all(o['task']=='delivery' for o in d.values()))
    def test_loop(self):
        w=World('local',{})
        for t in range(1,14):
            a=arena(1,t);a['mice'][0].update(position=[6+t%2,3],hp=50)
            w.observe(a)
        self.assertGreater(w.count['stalls'],0)
        b,d=choose(a,w,model(),CLOCK()+.5)
        self.assertNotIn(tuple(b['mice'][0]['path'][-1]),w.history['0'])
    def test_snapshot(self):
        a=arena(5);b,d,w=pick(a)
        w.remember(b,'accepted')
        copy_w=World.restore(json.loads(canonical(w.snapshot())),{})
        a['turnNo']+=1
        self.assertEqual(pick(a,copy_w)[0],pick(a,w)[0])
    def test_activation(self):
        w=World('local',{})
        for t,n in enumerate([500,1],1):
            a=arena(1,t);a['moves']=[dict(steps=n)]
            w.observe(a)
            self.assertEqual(w.stats()['active'],t==2)

