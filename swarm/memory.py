"""One round per session index. Old layouts can only rank unobserved frontiers."""
from __future__ import annotations
from .store import *
from .models import points,xy,entities,pos
from collections import defaultdict

def signature(server,team,rid,size):
    return digest([2,server,team,rid,size])[:36]

def geometry(rid,size,free,walls,turn):
    return dict(schema=2,rid=rid,size=size,turn=turn,free=sorted(free),walls=sorted(walls))

def encode_map(g):
    return packed(dict(payload=g,sha256=digest(g)))

def decode_map(blob):
    item=unpack(blob)
    g=item['payload']
    if digest(g)!=item['sha256'] or g['schema']!=2:raise ValueError('Карта повреждена')
    return g

def record_map(folder,snap,session):
    if not session or not snap.get('size'):return
    server=session['server'];team=session.get('team','local')
    root=folder.parent.parent
    key=signature(server,team,snap['rid'],snap['size'])
    meta=root/'index'/(key+'.json')
    prev=read(meta,{})
    recent=[folder.name]+[s for s in prev.get('folders',[]) if s!=folder.name][:3]
    if not report(meta,dict(folders=recent)):raise OSError('Индекс карты')
    g=geometry(snap['rid'],snap['size'],snap['free'],snap['walls'],snap['t'])
    atomic(folder/'maps'/(key+'.map'),encode_map(g))

def resume_round(folder,home,cfg,server,team,a):
    size=xy(a.get('size'));rid=a['roundId']
    if not size:return None
    index=home/'index'/(signature(server,team,rid,size)+'.json')
    obj=read(index,{})
    sources=[folder]
    if isinstance(obj,dict):
        for sid in obj.get('folders') or []:
            if isinstance(sid,str) and re.fullmatch('[a-zA-Z0-9_-]+',sid):
                path=home/'sessions'/sid
                if path!=folder:sources.append(path)
    for path in sources[:5]:
        try:
            s=read(path/'session.json',{})
            if s.get('server')!=server or s.get('team','local')!=team:continue
            w=recovered(path,cfg,rid)
            if not w or w.t>a['turnNo'] or w.rid!=rid or tuple(w.size or [])!=size:continue
            if (points(a,'walls')&w.free or points(a,'cells')&w.walls):continue
            # Keep the ledger and phase-independent evidence. Fresh data is authoritative.
            w.restored=len(w.free)
            w.items.clear();w.enemies.clear();w.camps.clear();w.tracks.clear()
            w.missions.clear();w.tours.clear();w.recent.clear()
            w.cfg=cfg;w.speed=cfg['ball_speed']
            return w
        except Exception:
            continue
    return None

class Atlas:
    """Small positive information gain bonus. Never writes to free, walls, spawn or threat sets."""
    def __init__(self,maps):
        self.layouts=[]
        self.memo={}
        self.disabled=set()
        for g in maps:
            layout={tuple(q):1 for q in g['free']}
            layout.update({tuple(q):0 for q in g['walls']})
            self.layouts.append((layout,set(),set()))
    def observe(self,w,visible,walls):
        self.memo.clear()
        for n,(old,ok,bad) in enumerate(self.layouts):
            if n in self.disabled:continue
            for group,v in ((visible,1),(walls,0)):
                for p in group:
                    if p in old:
                        if old[p]==v:ok.add(p)
                        else:bad.add(p)
            if len(bad)>=10 and len(bad)>.18*(len(ok)+len(bad)):self.disabled.add(n)
    def preference(self,w,q,unknown):
        if q in self.memo:return self.memo[q]
        x,y=q
        gain=0.
        for n,(old,ok,bad) in enumerate(self.layouts):
            if n in self.disabled or q not in ok or len(ok)<20:continue
            if not any(old.get(p)==1 for p in unknown):continue
            matches=walls=0;conflict=False
            for a in range(x-6,x+7):
                for b in range(y-6,y+7):
                    cell=(a,b)
                    if cell in bad:
                        conflict=True;break
                    if cell in ok:
                        matches+=1;walls+=int(old[cell]==0)
                if conflict:break
            if not conflict and matches>=20 and walls>=2:
                gain=1.5;break
        self.memo[q]=gain
        if gain:w.atlas_hits+=1
        return gain

def preload(home,limit=8):
    # Read once, before the game loop, not on the critical path of each move.
    found=[]
    try:
        for path in (home/'sessions').glob('*/maps/*.map'):
            try:found.append((path.stat().st_mtime_ns,path))
            except OSError:continue
    except OSError:pass
    files=[path for stamp,path in sorted(found,reverse=True)[:limit]]
    files.extend(sorted((ROOT/'atlas').glob('*.map')))
    result=[]
    for p in files:
        try:
            if p.stat().st_size>5000000:continue
            m=decode_map(p.read_bytes())
            if len(m['free'])+len(m['walls'])<=200000:result.append(m)
        except Exception:continue
    return result

def retain(archive,w):
    # The next round can use this hint even when the recorder is still flushing.
    if not w.size or not w.free or len(w.free)+len(w.walls)>200000:return
    g=dict(rid=w.rid,size=w.size,free=list(w.free),walls=list(w.walls))
    archive[:]=[g]+[v for v in archive if v['rid']!=w.rid][:10]

def attach(w,size,archive):
    if size:
        seen={w.rid};matches=[]
        for g in archive:
            if tuple(g['size'])==tuple(size) and g['rid'] not in seen:
                matches.append(g)
                seen.add(g['rid'])
        if matches:
            w._atlas=Atlas(matches[:6])
            w._atlas.observe(w,w.free,w.walls)

