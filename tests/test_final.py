"""Final-specific tests. No game client or external data needed."""
import copy
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from main import config
from swarm.control import CLOCK, Gateway, Ledger, validate, digest
from swarm.engine import decide
from swarm.memory import Atlas, attach, decode_map, encode_map, geometry, preload, resume_round
from swarm.models import pos
from swarm.plan import packet
from swarm.results import archive_results
from swarm.store import model, read, report
from swarm.training import labels
from swarm.world import World, travel
from tests.test_core import arena, Clock, Fake
from tests.test_extended import recorder, episode

def case_at(n):
    raw=Path(__file__).with_name('cases.json.gz').read_bytes()
    item=json.loads(gzip.decompress(raw))[n]
    w=World.restore(item['state'],config())
    a=item['a']
    w.observe(a,item['stamp'],item['left'])
    return a,w

class Storage(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)
        self.folder=recorder(self.home)
    def resume(self,a=None,server='test',team='local'):
        return resume_round(self.home/'sessions'/'second',self.home,config(),server,team,a or arena(2,7))
    def test_same_round_fresh_process(self):
        w=self.resume()
        self.assertEqual((w.t,w.restored,len(w.free)),(6,600,600))
        self.assertFalse(w.items or w.enemies or w.tracks or w.tours or w.missions)
        self.assertFalse(w.observe(arena(2,6)))
        self.assertTrue(w.observe(arena(2,7)))
        self.assertEqual(w.count['frames'],7)
        self.assertEqual(decode_map(next((self.folder/'maps').glob('*.map')).read_bytes())['turn'],6)
    def test_corrupt_checkpoint_replays_journal(self):
        db=sqlite3.connect(self.folder/'session.db')
        with db:db.execute("UPDATE checkpoints SET data=X'00'")
        db.close()
        w=self.resume()
        self.assertEqual((w.t,len(w.free),w.count['frames']),(6,600,6))
    def test_reject_foreign_map(self):
        for changed in [dict(roundId='new'),dict(size=[60,61]),dict(turnNo=4),dict(walls=[[5,3]])]:
            self.assertIsNone(self.resume(dict(arena(2,7),**changed)))
        self.assertIsNone(self.resume(server='final'))
        self.assertIsNone(self.resume(team='someone_else'))
    def test_desktop_export(self):
        dest=self.home/'Desktop'
        s=read(self.folder/'session.json')
        report(self.folder/'session.json',dict(s,team='local-secret'))
        with patch('swarm.results.desktop',return_value=dest):
            path=archive_results(self.folder,self.home)
        self.assertTrue(path.is_relative_to(dest/'DatsEscape'))
        self.assertTrue((path.parent/'rounds.csv').exists())
        with zipfile.ZipFile(path) as z:
            self.assertNotIn('team',json.loads(z.read('session.json')))
            name=next(k for k in z.namelist() if k.startswith('maps/'))
            self.assertEqual(json.loads(z.read(name))['turn'],6)
            self.assertEqual(z.read(name),(path.parent/Path(name).name).read_bytes())
            for k,v in json.loads(z.read('manifest.json')).items():
                self.assertEqual(hashlib.sha256(z.read(k)).hexdigest(),v)
    def test_desktop_failure_backup(self):
        blocked=self.home/'unsupported'
        blocked.touch()
        with patch('swarm.results.desktop',return_value=blocked):
            path=archive_results(self.folder,self.home)
        self.assertTrue(path.is_relative_to(self.home/'exports'))
        self.assertTrue(read(self.folder/'export.json')['fallback'])

class Maps(unittest.TestCase):
    def test_atlas_local_agreement_and_contradiction(self):
        free={(x,y) for x in range(6) for y in range(1,6)}
        walls={(x,0) for x in range(6)}
        old=geometry('old',[61,61],free|{(6,4)},walls,66)
        w=World('new',config())
        a=Atlas([old])
        q=(5,4)
        self.assertEqual(a.preference(w,q,[(6,4)]),0)
        a.observe(w,free,walls)
        self.assertGreater(a.preference(w,q,[(6,4)]),0)
        self.assertFalse(w.free or w.walls)
        a.observe(w,set(),{(6,4)})
        self.assertEqual(a.preference(w,q,[(6,4)]),0)
        self.assertFalse(w.free or w.walls)
    def test_atlas_size_and_round(self):
        with tempfile.TemporaryDirectory() as td:
            old=preload(Path(td))
        self.assertGreaterEqual(len(old),3)
        w=World(old[0]['rid'],config())
        attach(w,[31,31],old)
        self.assertIsNone(w._atlas)
        attach(w,old[0]['size'],old[:1])
        self.assertIsNone(w._atlas)
        attach(w,old[0]['size'],old)
        self.assertIsNotNone(w._atlas)
        self.assertFalse(w.free or w.walls or w.traps)
    def test_new_round_same_session(self):
        from swarm.memory import retain
        prior=World('local',config());prior.observe(arena(1,1))
        archive=[]
        retain(archive,prior);retain(archive,prior)
        self.assertEqual(len(archive),1)
        w=World('next',config());attach(w,[61,61],archive)
        self.assertEqual(len(w._atlas.layouts),1)
        self.assertFalse(w.walls or w.free or w.spawn or w.touched or w.history)
    def test_hash_and_profiles(self):
        from swarm.store import packed,unpack
        m=unpack(encode_map(geometry('x',[10,10],{(2,2)},set(),1)))
        m['payload']['free'].append([5,4])
        with self.assertRaises(ValueError):decode_map(packed(m))
        self.assertNotEqual(digest(model('A0')),digest(model('C1')))
    def test_in_round_size_change_forgets(self):
        w=World('local',config());w.observe(arena(1,1))
        w._atlas=Atlas([]);w.regions['(7, 7)']=12
        w.observe(dict(arena(1,2),size=[20,20],cells=[[5,3]]))
        self.assertEqual(w.free,{(5,3)})
        self.assertIsNone(w._atlas)
        self.assertFalse(w.regions)

class Accounting(unittest.TestCase):
    def test_respawn_same_id_delayed_logs(self):
        w=World('local',config())
        for t in (1,2,3,4):
            w.observe(arena(t%2,t),float(t))
        logs=[dict(time='1970-01-01T00:00:0%d.600Z'%t,message='mouse 0 died at [5 3]') for t in (1,3)]
        w.ingest(logs);w.ingest(logs)
        self.assertEqual(w.count['death'],2)
        self.assertEqual(len(w.outcome_ids),2)
    def test_intentional_wait_and_spawn_harm(self):
        frames=episode(2)
        frames[0]['state']='waiting'
        frames[0]['body']['mice']=[]
        for d in frames[0]['decisions'].values():d['f']=['wait',0,0,0,0,0,0]
        frames[1]['logs']=[dict(time='1970-01-01T00:00:01.600Z',
            message='mouse 0 took 10 spawn damage for overstaying (HP 90)')]
        rows,counts=labels(frames,'live')
        self.assertEqual(counts['spawn_excluded'],1)
        self.assertEqual(counts['wait'],1)
        self.assertEqual([x[2] for x in rows],['1'])
    def test_pure_wait_sends_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            db=Ledger(Path(td)/'ledger')
            try:
                c=Clock();f=Fake(c)
                g=Gateway('Tournament','test','',db,f,c)
                c.t=2;_,a=g.read('arena');c.t+=.4
                w=World('local',config());w.observe(a)
                b=packet(a,[{'id':'0'}])
                self.assertEqual(g.send(a,b,w,100)[0],'waiting')
                self.assertEqual([k for _,k in f.calls],['arena'])
                self.assertTrue(db.reserve('test',b))
            finally:db.close()
    def test_mixed_wait_keeps_rotation(self):
        with tempfile.TemporaryDirectory() as td:
            db=Ledger(Path(td)/'ledger')
            try:
                c=Clock();f=Fake(c);calls=[]
                def request(name,body,timeout):
                    if name=='arena':return 200,arena(2),0
                    calls.append(body);return f.response
                f.request=request
                g=Gateway('Tournament','test','',db,f,c)
                c.t=2;_,a=g.read('arena');c.t+=.4
                w=World('local',config());w.observe(a)
                b=packet(a,[{'id':'0'},{'id':'1','facing':'down'}])
                self.assertEqual(g.send(a,b,w,100)[0],'accepted')
                self.assertEqual(calls[0]['mice'],[{'id':'1','facing':'down'}])
            finally:db.close()

class RealCases(unittest.TestCase):
    def plan(self,a,w):
        b,d,_,err=decide(a,w,model(),config(),CLOCK()+1,False)
        self.assertFalse(err)
        self.assertIsNone(validate(a,b,w))
        return b,d
    def test_room_18563_225(self):
        a,w=case_at(0)
        b,d=self.plan(a,w)
        ends={travel(x)[-1] for x in b['mice']}
        self.assertEqual(len(ends),5)
        self.assertTrue(all(x>=17 for x,y in ends))
        self.assertTrue(all(o['task']=='escape' for o in d.values()))
    def test_corner_18564_292_and_followup(self):
        a,w=case_at(1)
        i=next(i for i,m in w.past.items() if m['hp']==100)
        self.assertEqual(pos(w.past[i]),(490,72))
        b,d=self.plan(a,w)
        self.assertEqual(d[i]['task'],'return')
        end=travel(d[i]['cmd'])[-1]
        self.assertLess(end[1],71)
        goal=d[i]['goal']
        self.assertNotEqual(goal,end)
        # One synthetic transition, all chosen paths completed, no new observation.
        anew=copy.deepcopy(a)
        anew.update(turnNo=293,moves=[],traps=[],enemy=[],walls=[],cells=[])
        for m in anew['mice']:
            path=travel(d[m['id']]['cmd'])
            if path:m['position']=list(path[-1])
            anew['moves'].append(dict(mouseId=m['id'],steps=len(path),reason='ok'))
        w.remember(b,'accepted');w.observe(anew)
        b2,d2=self.plan(anew,w)
        self.assertEqual(d2[i]['goal'],goal)
        self.assertTrue(travel(d2[i]['cmd']))
        self.assertLess(d2[i]['tour'][2],d[i]['tour'][2])
    def test_seven_mice(self):
        a=arena(7);w=World('local',config());w.observe(a)
        b,d=self.plan(a,w)
        self.assertEqual(len(d),7)
        self.assertTrue(b['mice'])
