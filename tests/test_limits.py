from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
import io
import main
from swarm.engine import *
from swarm.plan import *
from tests.test_core import arena,mouse,Clock,Fake,pick
from tests.test_extended import episode
from swarm.training import Trainer,training_db

class Edges(TestCase):
    def test_long_reverse_field(self):
        a=arena(1)
        a.update(size=[121,121],cells=[[i,j] for i in range(1,120) for j in range(1,120)])
        w=World('local',{});w.observe(a)
        field=route_field(w,CLOCK()+2)
        self.assertEqual(field[(5,3)],108)
        ops=options(a,w,a['mice'][0],model(),set(),CLOCK()+2,800,field)
        self.assertEqual(ops[0].task,'delivery')
        self.assertLess(field[ops[0].end],field[(5,3)])
    def test_recall_choice(self):
        w=World('local',{})
        for t in range(1,30):
            a=arena(5 if t<5 else 1,t)
            a['mice'][0].update(hp=50)
            a['score']=2
            w.observe(a,t,700)
        b,_=choose(a,w,model(),CLOCK()+1)
        self.assertTrue(b.get('recall'))
        w.due=6
        b,_=choose(a,w,model(),CLOCK()+1)
        self.assertFalse(b.get('recall'))
    def test_late_commit(self):
        with TemporaryDirectory() as td:
            led=Ledger(Path(td)/'l')
            c=Clock();f=Fake(c)
            g=Gateway('Tournament','test','',led,f,c)
            c.t=5;_,a=g.read('arena');b,_,w=pick(a);c.t=5.5
            old=led.reserve
            def lag(*args):
                result=old(*args);c.t=7
                return result
            with patch.object(led,'reserve',side_effect=lag):
                self.assertEqual(g.send(a,b,w,6)[0],'late')
            self.assertEqual(len(f.calls),1)
            self.assertFalse(old('test',b));led.close()
    def test_locked_ledger(self):
        with TemporaryDirectory() as td:
            p=Path(td)/'l'
            led=Ledger(p)
            other=sqlite3.connect(p);other.execute('BEGIN IMMEDIATE')
            c=Clock();f=Fake(c)
            g=Gateway('Tournament','test','',led,f,c)
            c.t=5;_,a=g.read('arena');b,_,w=pick(a);c.t=5.5
            with self.assertRaises(sqlite3.OperationalError):g.send(a,b,w,6.1)
            self.assertEqual([k for t,k in f.calls],['arena'])
            other.close();led.close()
    def test_invalid_and_stale(self):
        a=arena(1)
        b,d,w=pick(a)
        a['turnNo']+=1
        self.assertEqual(validate(a,b,w),'stale')
        a['nextTurnIn']=float('nan')
        self.assertFalse(sane(a))
    def test_boots_boost(self):
        a=arena(1)
        m=a['mice'][0]
        m.update(equipment={'boots':1},pocket={'cheese':1},speed=7)
        a['enemy']=[mouse('enemy',(19,3),seenBy=['0'])]
        w=World('local',{});w.observe(a)
        b=packet(a,[dict(id='0',target='enemy',path=[[x,3] for x in range(6,20)],boost=True)])
        self.assertIsNone(validate(a,b,w))
        m['pocket']={}
        self.assertTrue(validate(a,b,w))
    def test_immobile_dash(self):
        a=arena(1);a['enemy']=[mouse('e',(6,3),hp=20,seenBy=['0'])]
        b,d,w=pick(a);self.assertEqual(b['mice'][0].get('target'),'e')
        self.assertEqual(travel(b['mice'][0]),[])
    def test_wait_heal(self):
        a=arena(1);a['mice'][0].update(hp=50,pocket={'cheese':1})
        a['traps']=[dict(type='ball',position=[5,3],facing='right')]
        b,_,_=pick(a);self.assertEqual(b['mice'][0].get('heal'),1)
    def test_real_request_ambiguity(self):
        a=arena(1)
        w=World('local',{})
        w.observe(a)
        b=packet(a,[dict(id='0',path=[[6,3],[7,3]])])
        w.remember(b,'unknown')
        a['turnNo']=2;a['moves']=[dict(mouseId='0',steps=2)]
        w.observe(a)
        self.assertFalse(w.realized)
        self.assertFalse(w.touched[(7,3)])
    def test_training_restart(self):
        with TemporaryDirectory() as td:
            home=Path(td);folder=home/'session';folder.mkdir()
            block=episode(8,'Training')
            db=session_db(folder/'session.db')
            for f in block[:4]:append(db,f)
            db.close()
            tr=Trainer(home,folder,model())
            for f in block[4:]:tr.feed(f)
            tr.close()
            db=training_db(home/'training'/'experience.sqlite3')
            self.assertEqual(db.execute('select count(*) from samples').fetchone()[0],14)
            db.close()
    def test_disk_reserve(self):
        with TemporaryDirectory() as td:
            h=Path(td);w=World('local',{})
            f=episode(1)[0];w.observe(f['a'])
            cfg=main.config();cfg['reserve_mib']=10**15
            rec=Recorder(h,cfg);rec.post(w,f);rec.close()
            self.assertEqual(rec.drops,1)
    def test_watchdog(self):
        class Process:
            pid=123
            def __init__(self):
                self.stdout=io.BytesIO(b'')
                self.stdin=io.BytesIO()
                self.returncode=None
            def poll(self):return self.returncode
            def kill(self):self.returncode=5
            def wait(self,timeout=None):return self.returncode
        c=Clock();p=Process()
        with TemporaryDirectory() as td:
            root=Path(td)
            def tick(seconds):
                c.t+=seconds
            def now():
                c.t+=.1
                return c.t
            def timed_out(**kwargs):
                c.t+=60
                raise queue.Empty
            with patch('main.subprocess.Popen',return_value=p),patch('main.CLOCK',side_effect=now),patch(
                'main.time.sleep',side_effect=tick),patch('main.queue.Queue.get',side_effect=timed_out):
                result=main.supervise(root,dict(until=time.time()+2,config=main.config()),'fake',root)
            self.assertEqual(p.returncode,5)
            self.assertEqual(result,0)
    def test_12h_virtual_deadline(self):
        with TemporaryDirectory() as td:
            root=Path(td)
            absolute=time.time()+12*3600
            c=Clock()
            def delayed(*args,**kwargs):c.t+=43210;return 0
            class Process:
                pid=123
                stdout=io.BytesIO(b'')
                stdin=io.BytesIO()
                def poll(self):return 5
                def wait(self,timeout=None):return 5
                returncode=5
            with patch('main.subprocess.Popen',return_value=Process()) as spawn,patch(
                'main.CLOCK',side_effect=c),patch('main.time.sleep',side_effect=delayed):
                self.assertEqual(main.supervise(root,dict(until=absolute,config=main.config()),'fake',root),0)
                self.assertEqual(spawn.call_count,1)
    def test_boundary_for_duplicate(self):
        w=World('local',{})
        a=arena();self.assertTrue(w.observe(a))
        self.assertFalse(w.observe(a))
        a['roundId']='other';self.assertFalse(w.observe(a))
    def test_no_memorized_vision(self):
        a=arena(1);a['enemy']=[mouse('e',(6,3),hp=20,seenBy=['0'])]
        w=pick(a)[2];a['turnNo']+=1;del a['enemy']
        self.assertNotIn('target',pick(a,w)[0]['mice'][0])
    def test_missing_field_guard(self):
        a=arena(1);a['mice'][0].pop('facing')
        self.assertFalse(sane(a))


class LearningIntegrity(TestCase):
    def test_stream_and_full_rebuild_agree(self):
        from swarm.training import baseline
        with TemporaryDirectory() as td:
            home=Path(td);folder=home/'s';folder.mkdir()
            tr=Trainer(home,folder,model())
            for rid in ('a','b','c'):
                for f in episode(16,'Training',rid):tr.feed(f)
                tr.boundary(rid,0)
            tr.close()
            db=training_db(home/'training'/'experience.sqlite3')
            latest=read(folder/'learning.json')
            self.assertEqual(latest['experience'],90)
            self.assertEqual(baseline(db,home),model(latest['candidate'],home)['table'])
            self.assertEqual(len(list((folder/'reviews').glob('*.json'))),3)
            db.close()
    def test_bad_profile(self):
        with TemporaryDirectory() as td:
            home=Path(td)
            profile=dict(model(),version='B_unknown')
            freeze(profile,home/'releases/B_unknown.json')
            with self.assertRaises(ValueError):model('B_unknown',home)
    def test_redact(self):
        from swarm.control import Wire
        from unittest.mock import MagicMock
        io=Wire('test.invalid','dummy-secret')
        fake=MagicMock()
        fake.getresponse.return_value.read.return_value=b'{"errors":["dummy-secret"]}'
        fake.getresponse.return_value.getheader.return_value=''
        io.conn=fake
        status,obj,_=io.request('logs',None,1)
        self.assertNotIn('dummy-secret',str(obj))
    def test_everlasting_duplicate_view(self):
        w=World('local',{})
        for turn in [1,2,2,2,3]:
            a=arena(2,turn)
            a['moves']=[{'steps':2}]
            w.observe(a)
        self.assertEqual(w.count['steps'],6)
    def test_corrupt_primary(self):
        with TemporaryDirectory() as td:
            path=Path(td)/'l';path.write_bytes(b'bad'*2000)
            with self.assertRaises(sqlite3.DatabaseError):Ledger(path)
    def test_deterministic_tournament(self):
        a=arena(10)
        before=digest(model())
        results=[pick(a)[0] for i in range(3)]
        self.assertEqual(results[0],results[2])
        self.assertEqual(before,digest(model()))
