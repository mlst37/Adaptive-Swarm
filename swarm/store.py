"""Replay and diagnostics are secondary to the command ledger."""
from __future__ import annotations
from .control import *
from .world import World
import zlib
import threading
import queue
import shutil
import uuid
import re

def atomic(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with tmp.open('xb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for i in range(3):
            try:
                os.replace(tmp,path)
                return
            except PermissionError:
                if i==2:raise
                time.sleep(.015*(i+1))
    finally:
        try:tmp.unlink(missing_ok=True)
        except OSError:pass

def report(path,obj):
    try:
        atomic(path,canonical(obj))
        return True
    except (OSError,ValueError,TypeError):
        return False

def read(path,default=None):
    try:return json.loads(path.read_bytes())
    except (ValueError,OSError):return default

def packed(obj):
    return zlib.compress(canonical(obj),2)

def unpack(b):
    return json.loads(zlib.decompress(b))

def readonly(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)

def model(name='A0',home=HOME):
    if not re.fullmatch('[a-zA-Z0-9_-]{1,64}',name):raise ValueError("Имя профиля")
    p=(ROOT/'profiles' if name in ('A0','C1') else home/'releases')/(name+'.json')
    b=read(p)
    if (not b or b.get('sha256')!=digest(b['payload']) or b['payload']['version']!=name
            or b['payload']['schema']!=1 or not isinstance(b['payload']['table'],dict)):
        raise ValueError('Профиль не прошёл контроль целостности')
    if name=='A0' and b['sha256']!='a30abf09c5739ab3469591e83aa9f770d82681486ef202236395dd5fc34fa605':
        raise ValueError('Не совпадает закреплённый A0')
    if name=='C1' and b['sha256']!='a77a16e460ee46cf1115d43ec9f550097513810d3c46366c9d206cbf473f6aa2':raise ValueError('Проверка C1')
    if name not in ('A0','C1') and name!='B_'+digest(b['payload']['table'])[:16]:
        raise ValueError('Хеш таблицы не совпадает с версией')
    return b['payload']

def freeze(payload,path):
    bundle=dict(sha256=digest(payload),payload=payload)
    if path.exists():
        if read(path)!=bundle:raise ValueError('Существующая версия отличается')
        return
    atomic(path,canonical(bundle))

def session_db(path):
    db=sqlite3.connect(path,timeout=.4)
    db.executescript("""
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=FULL;
    CREATE TABLE IF NOT EXISTS frames(id INTEGER PRIMARY KEY,rid TEXT,t INTEGER,body BLOB,UNIQUE(rid,t));
    CREATE TABLE IF NOT EXISTS checkpoints(id INTEGER PRIMARY KEY,data BLOB);
    CREATE TABLE IF NOT EXISTS rounds(rid TEXT PRIMARY KEY,summary BLOB);
    """)
    return db

def append(db,frame,snapshot=None):
    a=frame['a']
    with db:
        row=db.execute('INSERT OR IGNORE INTO frames(rid,t,body) VALUES(?,?,?)',(*key(a),packed(frame)))
        if not row.rowcount:return
        if snapshot is not None:
            db.execute('INSERT INTO checkpoints VALUES(?,?)',(row.lastrowid,packed(snapshot)))
        db.execute('INSERT OR REPLACE INTO rounds VALUES(?,?)',(a['roundId'],canonical(frame['stats'])))

def replay(db,idx,cfg):
    """Read only one checkpoint and its suffix, never a 12h recording in RAM."""
    row=db.execute('SELECT rid FROM frames WHERE id=?',(idx,)).fetchone()
    if not row:raise LookupError('frame')
    rid=row[0]
    start=0
    w=World(rid,cfg)
    for cp in db.execute('SELECT id,data FROM checkpoints WHERE id<=? AND id IN '
                         '(SELECT id FROM frames WHERE rid=?) ORDER BY id DESC LIMIT 3',(idx,rid)):
        try:
            candidate=World.restore(unpack(cp[1]),cfg)
            if candidate.rid!=rid:continue
            w=candidate;start=cp[0];break
        except Exception:continue
    for n,b in db.execute('SELECT id,body FROM frames WHERE rid=? AND id BETWEEN ? AND ? ORDER BY id',(rid,start,idx)):
        f=unpack(b)
        if n!=start:
            w.observe(f['a'],f['stamp'],f['stats'].get('remaining'))
            w.ingest(f.get('logs'))
            w.remember(f['body'],f['state'])
            for mid,d in f['decisions'].items():
                if 'tour' in d:w.tours[mid]=d['tour']
                if 'lease' in d:w.missions[mid]=d['lease']
    return w,f

def recovered(folder,cfg,rid):
    path=folder/'session.db'
    if not path.exists():return None
    db=readonly(path)
    try:
        row=db.execute('SELECT MAX(id) FROM frames WHERE rid=?',(rid,)).fetchone()
        if row[0]:return replay(db,row[0],cfg)[0]
    finally:db.close()

class Recorder:
    """A slow, denied or full filesystem cannot block the sender on a heartbeat."""
    def __init__(self,folder,cfg):
        self.folder=folder
        self.queue=queue.Queue(32)
        self.drops=0
        self.problem=''
        self.cfg=cfg
        self.session=read(folder/'session.json',{})
        self.key=None
        self.thread=threading.Thread(target=self.worker,daemon=True)
        self.thread.start()

    def post(self,w,f):
        if self.queue.full():
            self.drops+=1
            return
        snap=None
        if self.key!=(w.rid,w.size) or w.count['frames']%25==1 or self.drops and w.t%5==1:
            self.key=w.rid,w.size
            # Convert live dict views now, avoid sharing mutable collections with writer.
            snap=json.loads(canonical(w.snapshot()))
        f['dropped']=self.drops
        self.queue.put_nowait((f,snap))

    def worker(self):
        db=None
        last_round=None
        def flush_map(rid):
            if db is None or rid is None:return
            try:
                from .memory import record_map
                idx=db.execute('SELECT max(id) FROM frames WHERE rid=?',(rid,)).fetchone()[0]
                if idx:
                    w,_=replay(db,idx,self.cfg)
                    record_map(self.folder,w.snapshot(),self.session)
            except Exception as exc:self.problem='Карта: '+type(exc).__name__
        while True:
            item=self.queue.get()
            if item is None:break
            frame,snap=item
            try:
                if db is None:db=session_db(self.folder/'session.db')
                if not frame['a']['turnNo']%10 or not hasattr(self,'space'):
                    self.space=shutil.disk_usage(self.folder).free
                    self.bytes=sum(p.stat().st_size for p in self.folder.glob('session.db*'))
                if self.space<self.cfg['reserve_mib']*1048576 or self.bytes>self.cfg['session_mib']*1048576:
                    self.drops+=1
                    self.problem='Лимит места. Запись приостановлена'
                    continue
                rid=frame['a']['roundId']
                if rid!=last_round:flush_map(last_round)
                append(db,frame,snap)
                last_round=rid
                if snap is not None:
                    try:
                        from .memory import record_map
                        record_map(self.folder,snap,self.session)
                    except Exception as exc:self.problem='Карта: '+type(exc).__name__
                status=dict(rid=frame['a']['roundId'],turn=frame['a']['turnNo'],time=time.time(),
                            drops=self.drops,free=self.space,problem=self.problem)
                if not report(self.folder/'heartbeat.json',status):self.problem='Недоступен heartbeat'
            except Exception as e:
                self.drops+=1
                self.problem=type(e).__name__
                if db:
                    try:db.close()
                    except Exception:pass
                db=None
        flush_map(last_round)
        if db:db.close()

    def close(self):
        try:self.queue.put(None,timeout=1)
        except queue.Full:return
        self.thread.join(3)

