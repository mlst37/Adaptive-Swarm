"""Frozen, explainable contextual estimates. Support shrinks sparse leaves to their parents."""
from .models import *
from .world import travel

def features(w,m,cmd):
    p=pos(m)
    path=travel(cmd)
    novel=sum(not w.touched[q] for q in set(path))
    near=any(t==w.t and e.get('dashCooldown')==0 and md(pos(e),p)<=9+2*bool(equip(e,'boots'))+3*bool(pocket(e,'cheese'))
             for t,e in w.enemies.values()) and not m.get('immunityTurns')
    action=('dash' if 'target' in cmd else 'move' if path else 'heal' if 'heal' in cmd else
            'face' if 'facing' in cmd else 'wait')
    return [action,int(bool(near)),int(any(q in w.now for q in [p]+path)),min(2,novel),
            int(m['hp']<=50),int(bool(equip(m,'cap'))),int(bool(pocket(m,'coins')))]

def prefixes(f):
    for i in range(len(f)+1):
        yield '/'.join(map(str,f[:i]))

def estimates(table,f):
    risk,death,utility,support=.015,.004,0,0
    for k in prefixes(f):
        row=table.get(k)
        if not row:continue
        n,h,d,u,l=row
        risk=(h+40*risk)/(40+n)
        death=(d+65*death)/(65+n)
        utility=(u+70*utility)/(70+l)
        support=n
    return risk,death,max(-1,min(1,utility)),support

def update(table,f,hurt,death,outcome=None):
    for k in prefixes(f):
        r=table.setdefault(k,[0,0,0,0,0])
        r[0]+=1
        r[1]+=int(hurt)
        r[2]+=int(death)
        if outcome is not None:
            r[3]=round(r[3]+outcome,6)
            r[4]+=1

