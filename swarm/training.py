"""Auditable labels from confirmed orders. SQLite evidence and sealed policies are separate."""
from __future__ import annotations
import bisect
import gzip
from collections import Counter, defaultdict
from .store import *
from .models import entities, parse_time, pocket
from .value import update,estimates,features
from .world import travel

SCHEMA="""
CREATE TABLE IF NOT EXISTS samples(
 rid TEXT,turn INTEGER,mid TEXT,context TEXT,hurt INTEGER,death INTEGER,
 outcome REAL,reason TEXT,source TEXT,PRIMARY KEY(rid,turn,mid)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS reports(rid TEXT PRIMARY KEY,summary BLOB);
PRAGMA user_version=4;
"""

def training_db(path):
    path.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(path,timeout=3)
    if db.execute('PRAGMA user_version').fetchone()[0] not in (0,4):
        db.close()
        raise ValueError('Неизвестная схема')
    db.executescript(SCHEMA)
    if db.execute('PRAGMA quick_check').fetchone()!=('ok',):
        db.close()
        raise sqlite3.DatabaseError('corrupt')
    return db


def archive_before(block,cfg):
    """Populate only predictors available before each historical choice."""
    w=World(block[0]['a']['roundId'],cfg)
    for f in block:
        a=f['a']
        w.observe(a,f['stamp'])
        f['decisions']={}
        if f['state']=='accepted':
            for cmd in f['body'].get('mice',[]):
                m=w.past.get(cmd['id'])
                if m:f['decisions'][cmd['id']]={'f':features(w,m,cmd)}
        w.remember(f['body'],f['state'])
        if f['logs']:w.ingest(f['logs'])


def labels(block,source):
    """No horizon crosses a gap, outing, disappearance or incomplete round."""
    byturn={r['a']['turnNo']:r for r in block}
    times=[x['stamp'] for x in block]
    events=defaultdict(set)
    rid=block[0]['a']['roundId']
    summary=Counter(frames=len(block))
    for f in block:
        for msg in f.get('logs',[]):
            ts=parse_time(msg.get('time'))
            if not ts:continue
            i=bisect.bisect_right(times,ts)-1
            if i<0:continue
            text=msg['message']
            if (m:=re.match(r'mouse ([\w-]+) (.*)',text)):
                events[block[i]['a']['turnNo'],m[1]].add(m[2])
    # Some clocks differ. Local server messages about pre-move spawn damage
    # are anchored to the observed previous turn as well as the timestamp.
    spawn_hits=set()
    if source=='live':
        for f in block:
            for msg in f.get('logs',[]):
                text=msg.get('message','')
                if 'spawn damage for overstaying' in text or 'died from overstaying' in text:
                    if text.startswith('mouse '):spawn_hits.add((f['a']['turnNo']-1,text.split()[1]))
    actors={t:entities(r['a']) for t,r in byturn.items()}
    def outcome(t,mid):
        return ' '.join(events.get((t,mid),()))
    out=[]
    for t,f in byturn.items():
        if f['state'] not in ('accepted','waiting'):continue
        cmds=list(f['body'].get('mice',[]))
        sent={c['id'] for c in cmds}
        for mid,decision in f['decisions'].items():
            if mid not in sent and decision.get('f',[None])[0]=='wait':
                cmds.append({'id':mid})
        if f['body'].get('recall'):summary['recalls']+=1;continue
        if t+1 not in byturn:
            summary['gap']+=len(cmds)
            continue
        moved={v['mouseId']:v for v in byturn[t+1]['a'].get('moves',[]) if isinstance(v,dict) and 'mouseId' in v}
        for cmd in cmds:
            mid=cmd['id']
            m=actors[t].get(mid);n=actors[t+1].get(mid)
            feats=f['decisions'].get(mid,{}).get('f')
            if not m or not feats:summary['missing']+=1;continue
            sign=outcome(t,mid)
            if source=='live' and ((t,mid) in spawn_hits or 'overstaying' in sign):
                summary['spawn_excluded']+=1
                continue
            death='died at ' in sign
            evac='evacuated' in sign
            if not n and not (death or evac):
                summary['unresolved']+=1
                continue
            if (n and (death or evac)) or (death and evac):
                summary['ambiguous']+=1
                continue
            if feats[0]=='wait':
                summary['wait']+=1
                summary['wait_dead']+=int(death)
            elif mid not in moved and not (death or evac):
                summary['no_execution']+=1
                continue
            hurt=death or bool(n and n['hp']<m['hp'])
            # Tactical signal, NOT tournament score. A positive contribution only for
            # confirmed credit or evacuation. Unbanked loot and distance pay nothing.
            result=0.0
            reason='alive'
            for j in range(12):
                u=t+j
                if u not in actors or u+1 not in actors or mid not in actors[u] or byturn[u]['body'].get('recall'):
                    result=None
                    break
                msg=outcome(u,mid)
                if source=='live' and ((u,mid) in spawn_hits or 'overstaying' in msg
                       or byturn[u]['state'] not in ('accepted','waiting')):
                    result=None
                    break
                weight=.82**j
                if 'killed enemy ' in msg:result+=weight
                if mid not in actors[u+1]:
                    if 'evacuated' in msg:
                        coins=re.search(r'(\d+) coins?',msg)
                        result+=weight*((1+15*int(coins[1]))/12 if coins else 1)
                        reason='evac'
                    elif 'died at ' in msg:
                        lost=pocket(actors[u][mid],'coins')
                        result-=weight*(.5+.15*lost)
                        reason='death'
                    else:result=None
                    break
            if result is not None:result=round(min(10,max(-2,result)),5)
            if death:summary['deaths']+=1
            if evac:summary['evac']+=1
            summary['samples']+=1
            summary['hurt']+=int(hurt)
            summary['horizon']+=int(result is not None)
            out.append((rid,t,mid,json.dumps(feats,separators=(',',':')),int(hurt),int(death),result,reason,source))
    return out,dict(summary)


def write_samples(db,rows,summary,rid):
    with db:
        before=db.total_changes
        db.executemany("INSERT OR IGNORE INTO samples VALUES(?,?,?,?,?,?,?,?,?)",rows)
        inc=db.total_changes-before
        if inc or not db.execute("SELECT 1 FROM reports WHERE rid=?",(rid,)).fetchone():
            db.execute("INSERT OR REPLACE INTO reports VALUES(?,?)",(rid,canonical(summary)))
    return inc

def fit(db,where='',args=(),base=None):
    tab={k:v[:] for k,v in (base or {}).items()}
    sql="SELECT context,hurt,death,outcome FROM samples "+where+" ORDER BY rid,turn,mid"
    for context,h,d,y in db.execute(sql,args):update(tab,json.loads(context),h,d,y)
    return tab

def quality(table,rows):
    brier=deaths=loss=pred=actual=0
    for rid,t,mid,x,h,d,y,r,source in rows:
        prob,fatal,_,_=estimates(table,json.loads(x))
        brier+=(h-prob)**2
        deaths+=(d-fatal)**2
        loss-=math.log(prob if h else 1-prob)
        pred+=prob;actual+=h
    n=max(1,len(rows))
    return dict(n=len(rows),logloss=round(loss/n,7),brier=round(brier/n,8),
                fatal_brier=round(deaths/n,8),predicted=round(pred,2),events=actual)


def backup(db,home):
    dest=home/'backups'
    dest.mkdir(parents=True,exist_ok=True)
    p=dest/(str(time.time_ns())+'.db')
    temp=p.with_suffix('.partial')
    copy=sqlite3.connect(temp)
    try:
        db.backup(copy)
        if copy.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise sqlite3.DatabaseError('backup')
    finally:copy.close()
    os.replace(temp,p)
    atomic(p.with_suffix('.sha256'),hashlib.sha256(p.read_bytes()).hexdigest().encode())
    for old in sorted(dest.glob('*.db'))[:-5]:
        old.unlink(missing_ok=True)
        old.with_suffix('.sha256').unlink(missing_ok=True)
    return p


def publish(table,home,created_from):
    version='B_'+digest(table)[:16]
    profile=dict(schema=1,version=version,risk_weight=.85,table=table)
    freeze(profile,home/'releases'/(version+'.json'))
    report(home/'releases'/(version+'.meta'),created_from)
    return profile


def baseline(db,home):
    base=model('C1',home)
    extra=fit(db,"WHERE source='live'",base=base['table'])
    return extra

def advance(home,folder,db,block,champion,complete,dropped,prior):
    rid=block[0]['a']['roundId']
    rows,summary=labels(block,'live')
    before=quality(champion['table'],rows)
    challenger=quality(prior,rows)
    trials=sum('experiment' in d for f in block for d in f['decisions'].values())
    exploratory=sum(bool(d.get('experiment',[0,0])[1]) for f in block for d in f['decisions'].values())
    summary.update(experimental_choices=trials,alternative_used=exploratory)
    summary.update(complete=complete,dropped=dropped,before=before,challenger=challenger,
                   first=block[0]['a']['turnNo'],last=block[-1]['a']['turnNo'],
                   score=block[-1]['stats'].get('score'),stalls=block[-1]['stats'].get('stalls',0))
    inc=write_samples(db,rows,summary,rid)
    info=dict(rid=rid,new=inc,summary=summary,active=champion['version'],status='сбор данных')
    trained=prior
    if inc:
        if inc==len(rows):
            trained={k:v[:] for k,v in prior.items()}
            for _,_,_,x,h,d,y,_,_ in rows:
                update(trained,json.loads(x),h,d,y)
        else:
            trained=baseline(db,home)
        last=backup(db,home)
        info['backup']=last.name
        # The candidate is reviewable now. Its latest block cannot validate itself.
        candidate=publish(trained,home,summary)
        info['candidate']=candidate['version']
        if (complete and not dropped and not summary.get('spawn_excluded')
            and not summary.get('unresolved') and not summary.get('ambiguous') and len(rows)>=150 and summary['first']<=2
            and block[-1]['stats'].get('active') and block[-1]['stats'].get('remaining') in (1,2,3)
            and inc==len(rows)
            and len(block)>=.98*(summary['last']-summary['first']+1)
            and challenger['logloss']<before['logloss']*.995
            and challenger['brier']<=before['brier'] and challenger['fatal_brier']<=before['fatal_brier']*1.01):
            champion=publish(prior,home,dict(validated_on=rid,**summary))
            info.update(active=champion['version'],status='прошлая версия прошла проверку риска')
            report(home/'training'/'active.json',dict(version=champion['version']))
        elif challenger['logloss']>before['logloss']*1.10:
            info['status']='отклонён рост ошибки'
    info['experience']=db.execute("SELECT COUNT(*) FROM samples WHERE source='live'").fetchone()[0]
    report(folder/'learning.json',info)
    report(folder/'reviews'/(digest([rid,block[0]['stamp']])[:24]+'.json'),info)
    return champion,trained


class Trainer:
    """Consume only test-server frames that originate in Training. No tournament handles."""
    def __init__(self,home,folder,profile):
        self.home,self.folder=home,folder
        self.current=profile
        active=read(home/'training'/'active.json')
        if active and profile['version']=='A0':
            try:self.current=model(active['version'],home)
            except Exception:pass
        self.q=queue.Queue(512)
        self.drops=0
        self.thread=threading.Thread(target=self.worker,daemon=True)
        self.thread.start()

    def feed(self,f):
        try:self.q.put_nowait(f)
        except queue.Full:self.drops+=1
    def boundary(self,rid,drops):
        self.drops=max(self.drops,drops)
        try:self.q.put_nowait('boundary')
        except queue.Full:self.drops+=1
    def take(self):return self.current
    def close(self):
        try:self.q.put(None,timeout=1)
        except queue.Full:return
        self.thread.join(10)
        if self.thread.is_alive() or self.drops:
            report(self.folder/'learning-warning.json',dict(unprocessed=self.q.qsize(),drops=self.drops,
                    recovery='tools.py rebuild '+self.folder.name))

    def worker(self):
        db=None
        try:
            db=training_db(self.home/'training'/'experience.sqlite3')
            block=[]
            first=True
            prior=baseline(db,self.home)
            while True:
                x=self.q.get()
                if first and isinstance(x,dict):
                    first=False
                    # A watchdog restart in the middle of a round can recover raw pre-crash observations.
                    path=self.folder/'session.db'
                    if path.exists():
                        old=None
                        try:
                            old=readonly(path)
                            block=[unpack(b) for b, in old.execute(
                                'SELECT body FROM frames WHERE rid=? AND t<? ORDER BY t',key(x['a']))]
                        except (sqlite3.Error,zlib.error,ValueError):
                            self.drops+=1
                        finally:
                            if old:old.close()
                if block and (x is None or x=='boundary' or block[-1]['a']['roundId']!=x['a']['roundId']):
                    self.current,prior=advance(self.home,self.folder,db,block,self.current,x is not None,self.drops,prior)
                    block=[]
                if x is None:break
                if x!='boundary':block.append(x)
        except Exception as exc:
            self.drops+=1
            report(self.folder/'learning.json',dict(status='обучение изолировано',error=type(exc).__name__))
        finally:
            if db is not None:db.close()

