from tests.test_core import arena,mouse,unittest,TemporaryDirectory,patch
from swarm.engine import *
from swarm.plan import choose,packet
from tests.test_core import pick
from swarm.training import *
from swarm.importer import archive_before
from tools import export,restore
from main import config
import gzip,zipfile
import os

def episode(n=5,mode='Tournament',rid='local'):
    w=World(rid,config());result=[]
    for t in range(1,n+1):
        a=arena(2,t)
        a['roundId']=rid
        a['moves']=[dict(mouseId=str(i),steps=0,reason='wall') for i in range(2)]
        w.observe(a,float(t),n-t+1)
        b,d,ms,err=decide(a,w,model(),config(),CLOCK()+.5,mode=='Training')
        w.remember(b,'accepted')
        result.append(frame(w,a,float(t),b,d,'accepted',[],ms,None,{},model()))
    return result

def recorder(home,mode='Tournament'):
    folder=home/'sessions'/'run'
    folder.mkdir(parents=True)
    report(home/'current.json','run')
    report(folder/'session.json',dict(mode=mode,server='test',until=None,profile='A0',
            profile_hash=digest(model()),config=config()))
    report(folder/'status.json',dict(state='running',time=time.time()))
    writer=Recorder(folder,config())
    w=World('local',config())
    for f in episode(6):
        w.observe(f['a'],f['stamp'])
        w.remember(f['body'],f['state'])
        writer.post(w,f)
    writer.close()
    return folder

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.home=Path(self.temp.name)
    def tearDown(self):
        self.temp.cleanup()
    def test_checkpoint_and_export(self):
        folder=recorder(self.home)
        w=recovered(folder,config(),'local')
        self.assertEqual(w.t,6)
        self.assertEqual(w.count['frames'],6)
        self.assertIsNone(recovered(folder,config(),'other'))
        before=digest(model())
        file=export(folder,self.home/'export.zip',self.home)
        with zipfile.ZipFile(file) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(len(z.read('frames.jsonl').splitlines()),6)
            for name,sha in json.loads(z.read('manifest.json')).items():
                self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(),sha)
        self.assertEqual(digest(model()),before)
    def test_seed_and_training(self):
        before=(ROOT/'profiles'/'A0.json').read_bytes()
        folder=recorder(self.home,'Training')
        trainer=Trainer(self.home,folder,model())
        for f in episode(15,'Training'):trainer.feed(f)
        trainer.close()
        status=read(folder/'learning.json')
        self.assertGreater(status['new'],0)
        self.assertIn('candidate',status)
        version=status['candidate']
        self.assertIsNotNone(model(version,self.home))
        self.assertEqual((ROOT/'profiles'/'A0.json').read_bytes(),before)
        p=self.home/'releases'/(version+'.json')
        p.write_bytes(b'{}')
        with self.assertRaises(ValueError):model(version,self.home)
    def test_import_idempotent(self):
        db=training_db(self.home/'history.db')
        block=episode(4)
        archive_before(block,config())
        rows,summary=labels(block,'v31')
        n=write_samples(db,rows,summary,'local')
        self.assertEqual(n,6)
        self.assertEqual(write_samples(db,rows,summary,'local'),0)
        snap=backup(db,self.home)
        db.close()
        restore(self.home,snap.name)
        db=training_db(self.home/'training'/'experience.sqlite3')
        self.assertEqual(db.execute('select count(*) from samples').fetchone()[0],6)
        db.close()
        snap.write_bytes(b'bad')
        with self.assertRaises(ValueError):restore(self.home,snap.name)
    def test_hurt_before_first_step_and_wait(self):
        b=episode(2)
        b[0]['body']=packet(b[0]['a'],[{'id':'0'},{'id':'1'}])
        b[1]['a']['mice'].pop()
        b[1]['a']['moves']=[]
        b[1]['logs']=[dict(time='1970-01-01T00:00:01.600Z',message='mouse 1 died at [5, 5]')]
        archive_before(b,config())
        data,s=labels(b,'v31')
        self.assertEqual((s['wait'],s['wait_dead']),(2,1))
        self.assertTrue(data[1][6]<0)
        b[1]['logs']=[]
        data,s=labels(b,'v31')
        self.assertEqual(s['unresolved'],1)
        self.assertEqual(len(data),1)
    def test_evac_synthetic(self):
        b=episode(2)
        b[1]['a']['mice'].pop()
        b[1]['logs']=[dict(time='1970-01-01T00:00:01.600Z',message='mouse 1 evacuated 2 coins')]
        data,s=labels(b,'live')
        self.assertEqual(s['evac'],1)
        self.assertGreater(next(v[6] for v in data if v[2]=='1'),0)
    def test_gap(self):
        b=episode(3)
        data,s=labels([b[0],b[2]],'live')
        self.assertEqual(len(data),0)
        self.assertEqual(s['gap'],4)
    def test_score_from_logs(self):
        w=World('local',{});w.observe(arena(),1)
        logs=[dict(time='1970-01-01T00:00:01.1Z',message='mouse 0 killed enemy foo, +1 points (total 22)'),
              dict(time='1970-01-01T00:00:01.2Z',message='trip lost 3 mice points penalty -1')]
        w.ingest(logs);w.ingest(logs)
        self.assertEqual(w.score,21);self.assertEqual(w.count['kills'],1)
    def test_sample(self):
        with gzip.open(ROOT/'examples/sample.jsonl.gz') as src:fs=[json.loads(line) for line in src]
        self.assertEqual(fs[13]['a']['turnNo'],73)
        self.assertEqual(fs[14]['a']['moves'][2]['steps'],7)
        self.assertEqual(len(travel(fs[13]['decisions'][fs[13]['a']['mice'][2]['id']]['cmd'])),7)
    def test_missing_size(self):
        a=arena()
        del a['size']
        self.assertIsNone(pick(a)[2].size)
    def test_synthetic_clock(self):
        self.assertEqual(schedule(dict(now='2026-01-01T00:00:00Z',rounds=[dict(
            startAt='2026-01-01T00:00:05Z',endAt='2026-01-01T00:10:05Z')]))['wait'],5)
    def test_fail_closed(self):
        f=recorder(self.home)
        s=read(f/'session.json');s.update(mode='Training',server='final')
        with patch('swarm.control.Wire') as io:
            with self.assertRaises(ValueError):active(f,self.home,s,'',lambda:None)
            io.assert_not_called()
    def test_session_no_profile_writes(self):
        home=self.home
        folder=recorder(home)
        conf=read(folder/'session.json')
        class Sim:
            requests=[]
            def request(self,name,body,timeout):
                self.requests.append((CLOCK(),name))
                if name=='arena':return 200,arena(2,7),0
                if name=='move':
                    (folder/'stop').touch()
                    return 200,{'code':0,'errors':[]},0
                return 200,{},0
            def close(self):pass
        before=(ROOT/'profiles/A0.json').read_bytes()
        conf['until']=time.time()+6
        active(folder,home,conf,'',lambda:None,Sim())
        self.assertEqual([x[1] for x in Sim.requests],['rounds','arena','move'])
        self.assertEqual((ROOT/'profiles/A0.json').read_bytes(),before)
        self.assertFalse((home/'training').exists())
        self.assertEqual(recovered(folder,config(),'local').t,7)

