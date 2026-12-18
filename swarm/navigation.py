"""Frontier assignments and persistent, per-life exploration. All coordinates are observed."""
from __future__ import annotations
from .models import *
from math import hypot,ceil
from collections import deque
from .control import CLOCK

def launch(w,mid):
    return bool(w.birth and w.inside.get(mid) and
                (len(w.birth)>=3 or w.t-w.start>=2) and
                max(md(w.birth[0],z) for z in w.birth)<=10)

def trapped(w,mid):
    return w.recent.get(mid,-1)>=w.t or w.ban.get(mid,[-1])[0]>=w.t

def radial(w,p):
    return hypot(p[0]-(w.size[0]-1)/2,p[1]-(w.size[1]-1)/2) if w.size else 0.

def door_value(w,q):
    # Prefer the same short way out if an ally already crossed. Distinct ends still required.
    if q in w.spawn:return -15
    a=min(md(q,z) for z in w.birth)
    d=min((md(q,z) for z in w.doors),default=100)
    return 17+min(18,3*a)+max(0,12-2*d)+min(20,2*(w.t-w.start))

def frontier_list(w,m,fronts,dist,reserved,deadline):
    """Rank tasks separately from the value of the next walk.
    Distant unexplored branches are viable even when the first move is backwards.
    """
    i=m['id'];p=pos(m);speed=m['speed']
    escape=trapped(w,i)
    cargo=pocket(m,'coins')
    origin=radial(w,p)
    radius=min(w.size)/2 if w.size else 0
    task=w.tours.get(i)
    hist=w.history.get(i,[])[-10:]
    viable=[]
    for j,(q,unknown) in enumerate(fronts):
        if j%48==0 and CLOCK()>deadline:break
        length=dist[q]
        if q in w.spawn:continue
        dr=origin-radial(w,q)
        ticks=max(1,ceil(length/speed))
        # Radius is a preference. It cannot outweigh an entire branch on a long detour.
        score=max(-9,min(14,.64*dr))-min(23,1.1*ticks+.03*length)
        if radius and (.44<origin/radius<.57 or origin/radius>.91) and dr>=4:score+=4
        if radius and q[1]>(w.size[1]-1)/2 and dr>1:score+=.6
        score+=min(3,len(unknown))*1.6-min(10,w.touched[q]*2)
        if q in hist:score-=9
        if q==p:score-=5
        if w.regions.get(str(q),0)>w.t:score-=28
        engaged=task and tuple(task[0])==q and task[1]>=w.t and task[3]<4
        if engaged:score+=24
        if any(md(q,u)<9 for u in reserved):score-=12 if engaged else 20
        if escape and length<4 and q in hist:score-=16
        viable.append((score,q,unknown,length,engaged))
    # Verify a few most promising viewpoints against an optional atlas.
    shortlist=sorted(viable,reverse=True)[:20]
    ranked=[]
    for score,q,unknown,n,held in shortlist:
        if w._atlas and CLOCK()<deadline:
            score+=w._atlas.preference(w,q,unknown)
        # Group adjacent viewpoints, don't spend the whole small beam on one junction.
        if len(ranked)>=4 and any(md(q,r[1])<=4 for r in ranked):continue
        u=22+max(-10,min(14,score))
        if escape and n>0:u+=17
        if held:u+=9
        if cargo and (w.due or 999)<n/speed+4:u-=14
        ranked.append((u,q,unknown))
    return sorted(ranked,reverse=True)[:8]

def update_task(w,i,o):
    """Remember the intended viewpoint, not the last short step. Retry, then retire it."""
    old=w.tours.get(i)
    p=pos(w.past[i])
    if o.task in ('explore','return','peek'):
        q=o.goal
        n=o.length
        if old and tuple(old[0])==q:
            missed=old[3]+1 if n>=old[2] else 0
            until=old[1]
        else:
            missed=0
            until=w.t+max(6,ceil(n/w.past[i]['speed'])*2+4)
        if missed>=3 or until<=w.t:
            w.regions[str(q)]=w.t+14
            w.tours.pop(i,None)
        else:
            w.tours[i]=[q,until,n,missed]
    elif old and (tuple(old[0])==p or old[1]<w.t):
        w.tours.pop(i,None)
    if len(w.regions)>200:
        w.regions={k:v for k,v in w.regions.items() if v>=w.t}

def return_path(w,p,deadline):
    """An exhausted, disconnected pocket may still have a long known way back.
    Search outside the usual personal scan radius and cache the result briefly."""
    if p not in w.free:return []
    q=deque([p]);prev={p:None}
    while q and len(prev)<35000:
        if len(prev)%32==0 and CLOCK()>deadline:return []
        u=q.popleft()
        for v in neighbors(u):
            if v in prev or v in w.walls or v in w.spawn or (u,v) in w.blocked:continue
            if v not in w.free:
                if in_bounds(v,w.size) and md(p,u)>5 and w.regions.get(str(u),0)<=w.t:
                    path=[]
                    while prev[u] is not None:
                        path.append(u);u=prev[u]
                    return path[::-1]
                continue
            if v in w.traps:continue
            prev[v]=u;q.append(v)
    return []
