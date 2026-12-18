"""Round state. Only revealed cells and confirmed prefixes are added to explored paths."""
from collections import Counter
import math
import re
from .models import *
from .rules import penalty

def sweep(p,d,walls,n):
    result=[p]
    for _ in range(n):
        if add(p,d) in walls:
            d=(-d[0],-d[1])
        q=add(p,d)
        if q not in walls:
            p=q
        result.append(p)
    return result,d

def bounded(p,d,walls,free):
    for sign in (-1,1):
        q=p
        while True:
            q=add(q,(sign*d[0],sign*d[1]))
            if q in walls:
                break
            if q not in free:
                return False
    return True

def rank_points(rank,score):
    if score is None or rank is None:return None
    if not score or rank>=50:return 0
    return (0,150,114,89,69,58,50)[rank] if 1<=rank<=6 else 51-rank


def travel(cmd):
    path=[xy(p) for p in cmd.get('path',[])]
    return path[:-1] if 'target' in cmd else path


class World:
    def __init__(self,rid,settings):
        self.rid=rid
        self.cfg=settings
        self.t=-1
        self.size=None
        self.free=set()
        self.walls=set()
        self.spawn=set()
        self.blocked=set()
        self.touched=Counter()
        self.items={}
        self.traps={}
        self.tracks=[]
        self.past={}
        self.history={}
        self.missions={}
        self.ban={}
        self.enemies={}
        self.last={}
        self.timestamps=[]
        self.events={}
        self.count=Counter()
        self.score=None
        self.official=None
        self.losses=0
        self.start=0
        self.roster=0
        self.ids=set()
        self.gone={}
        self.guessed=set()
        self.confirmed=set()
        self.reject={}
        self.due=None
        self.target_set=set()
        self.uncertain=False
        self.outcome_ids=set()
        self.last_contact={}
        self.speed=settings.get('ball_speed',6)
        self.oldest=None
        self.flags=[]
        self.outings=0
        self.lives=[]
        self.inside={}
        self.birth=[]
        self.doors=[]
        self.locate={}
        self.hitlines={}
        self.regions={}
        self.scouted={}
        self.tours={}
        self.restored=0
        self.atlas_hits=0
        self._atlas=None
        self._memo={}
        self.camps={}
        self.recent={}
        self._known_edges=set()

    def snapshot(self):
        # No pickle. All state which is not derived from the next frame is preserved.
        out={k:v for k,v in vars(self).items() if not k.startswith('_') and k not in
             ('cfg','now','later','traces','maybe','incoming','realized','target_set','last_enemy')}
        for k in ('free','walls','spawn','blocked','ids','guessed','confirmed','outcome_ids'):
            out[k]=sorted(out[k])
        for k in ('touched','items','traps','reject'):
            out[k]=list(out[k].items())
        return out

    @classmethod
    def restore(cls,data,cfg):
        w=cls(data['rid'],cfg)
        w.__dict__.update(data)
        for k in ('free','walls','spawn','guessed','confirmed'):
            setattr(w,k,set(map(tuple,data[k])))
        w._known_edges=set(w.walls)
        w.ids=set(data['ids'])
        w.outcome_ids=set(data.get('outcome_ids',[]))
        w.blocked={(tuple(p),tuple(q)) for p,q in data['blocked']}
        for k in ('touched','items','traps','reject'):
            setattr(w,k,{tuple(p):v for p,v in data[k]})
        w.touched=Counter(w.touched)
        w.count=Counter(w.count)
        w.birth=list(map(tuple,w.birth))
        w.doors=list(map(tuple,w.doors))
        w.tracks=[(tuple(p),tuple(d),n,h) for p,d,n,h in data['tracks']]
        w.history={k:list(map(tuple,v)) for k,v in data['history'].items()}
        return w

    def remember(self,body,state):
        self.last=body if state=='accepted' else {}
        if self.last.get('recall'):
            self.count['recall_requests']+=1

    def _stationary(self,p,kind,t):
        if p and kind in ('hatch','teleport') and (p not in self.traps or t>=self.traps[p][1]):
            self.traps[p]=(kind,t)

    def ingest(self,records):
        """Map timestamped logs onto actually observed turns. Quarantine pre-start rows."""
        if not self.timestamps:return
        for e in sorted((e for e in records or [] if isinstance(e,dict)),key=lambda x:str(x.get('time'))):
            stamp=parse_time(e.get('time'))
            msg=e.get('message')
            if not stamp or not isinstance(msg,str) or stamp<self.timestamps[0][0]-.05:
                continue
            tag=str(e.get('time'))+' '+msg
            if tag in self.events:continue
            u=next((k for dt,k in reversed(self.timestamps) if dt<=stamp),None)
            if u is None:continue
            self.events[tag]=u
            mid=(msg.split()+['',''])[1]
            for typ,rx in [('hatch',r'(?:hatch at|absorbing hatch at) \[(\d+)[ ,]+(\d+)\]'),
                           ('teleport',r'teleported \[(\d+)[ ,]+(\d+)\] ->')]:
                if (f:=re.search(rx,msg)):
                    self._stationary((int(f[1]),int(f[2])),typ,u)
            if (k:=re.search(r'killed enemy [\w-]+, \+(\d+) points \(total (\d+)\)',msg)):
                self.count['kills']+=1
                self.count['earned']+=int(k[1])
            if 'spawn damage for overstaying' in msg and u>=self.start:
                # The damage phase precedes movement. Keep the actual origin.
                origin=next((tuple(q) for tick,q in reversed(self.locate.get(mid,[])) if tick==u),None)
                if origin:
                    self.spawn.add(origin)
                    if mid in self.past and not self.past[mid].get('immunityTurns') and pos(self.past[mid])==origin:
                        self.inside[mid]=True
            if 'rolling ball at' in msg:
                pt=re.search(r'rolling ball at \[(\d+)[ ,]+(\d+)\]',msg)
                if pt:self.hitlines[pt[1]+','+pt[2]]=u
            if 'died at [' in msg or 'evacuated' in msg:
                kind='evac' if 'evacuated' in msg else 'death'
                life=next((s for s in reversed(self.lives) if s<=u),0)
                tag_id=str(life)+'/'+mid
                if tag_id not in self.outcome_ids:
                    self.outcome_ids.add(tag_id)
                    self.count[kind]+=1
                    if life!=self.start:continue
                    if self.gone.get(mid)=='recall' and self.count['recall']:
                        self.count['recall']-=1
                    if self.gone.get(mid)=='unknown' and kind=='evac':
                        self.losses=max(0,self.losses-1)
                    self.gone[mid]=kind
                    if kind=='evac':
                        if (n:=re.search(r'(\d+) coins?',msg)): self.count['delivered']+=int(n[1])
            if 'rolling ball at' in msg:self.count['ball_contacts']+=1
            if 'fell into a hatch at' in msg:self.count['hatches']+=1
            if (k:=re.search(r'points penalty -(\d+)',msg)):
                self.count['penalty']+=int(k[1])
        if self.events and records:
            val=None
            for tag in sorted(self.events):
                if (k:=re.search(r'\+\d+ points \(total (\d+)\)',tag)):
                    val=int(k[1])
                elif 'evacuated' in tag and val is not None:
                    coins=re.search(r'(\d+) coins?',tag)
                    val=(val+1+15*int(coins[1])) if coins else None
                elif val is not None and (k:=re.search(r'points penalty -(\d+)',tag)):
                    val=max(0,val-int(k[1]))
            self.score=val

    def _balls(self,a,gap):
        seen={pos(b) for b in rows(a,'traps') if isinstance(b,dict) and b.get('type')=='ball'}
        visible=points(a,'cells')
        tracks=[] if gap else [(p,d,t,h) for p,d,t,h in self.tracks
                               if p not in visible and p not in seen and self.t-t<=(60 if h else 2)]
        for b in rows(a,'traps'):
            if not isinstance(b,dict) or b.get('type')!='ball' or b.get('active') is False:continue
            p,d=pos(b),FACING.get(b.get('facing'))
            if p and d:
                tracks.append((p,d,self.t,bounded(p,d,self.walls,self.free)))
        self.now=set()
        self.later=set()
        self.maybe=set()
        self.tracks=[]
        self.traces=[]
        for p,d,t,h in tracks:
            line,nd=sweep(p,d,self.walls,self.speed)
            future,_=sweep(line[-1],nd,self.walls,self.speed)
            strong=h or t==self.t
            (self.now if strong else self.maybe).update(line)
            if strong:self.later.update(future)
            self.traces.append([line,future,self.t-t,h])
            if h or all(q in self.free for q in line):
                self.tracks.append((line[-1],nd,t,h))

    def observe(self,a,stamp=None,remaining=None):
        t=a['turnNo']
        if a['roundId']!=self.rid or t<=self.t:return False
        gap=self.t!=t-1
        if gap and self.t>=0:
            self.count['gaps']+=t-self.t-1
            self.uncertain=True
            self.missions.clear()
            self.history.clear()
            self.tours.clear()
            self.items.clear()
            self.enemies.clear()
            self.camps.clear()
            self.recent.clear()
        if self.oldest is None:self.oldest=t
        self.t=t
        if stamp is not None:self.timestamps.append([stamp,t])
        self.flags=[]
        own=entities(a)
        self.realized={}
        if 'size' in a:
            size=xy(a['size'])
            if self.size and tuple(self.size)!=size:
                self.flags.append('Изменение размера')
                self.free.clear();self.walls.clear();self.tracks.clear()
                self.confirmed.clear();self.spawn.clear();self.blocked.clear()
                self.traps.clear();self.touched.clear();self.items.clear()
                self.missions.clear();self.history.clear()
                self._known_edges.clear();self._atlas=None
                self.ban.clear();self.tours.clear();self.recent.clear();self.regions.clear()
                self.birth=[];self.inside.clear();self.doors=[];self.scouted.clear()
                self.camps.clear();self.enemies.clear();self.hitlines.clear();self.reject.clear()
                self.last={};self.locate.clear();self.restored=0
            self.size=size
        self.due=remaining
        total=a.get(self.cfg.get('limit_field') or 'totalTurns')
        if type(total) is int and total>=t:self.due=total-t+1
        official=a.get(self.cfg.get('score_field') or 'score')
        if type(official) is int and official>=0:self.official=official
        else:self.official=None
        if own and not set(own).intersection(self.past):
            self.outings+=1
            self.start=t
            self.lives.append(t)
            self.gone.clear()
            self.ban.clear()
            self.tours.clear()
            self.scouted.clear()
            self.locate.clear()
            self.inside.clear()
            self.birth=[]
            self.doors=[]
            self.losses=0
            self.roster=max(self.roster,len(own))
            self.missions.clear();self.history.clear()
            if self.oldest<=2 or self.outings>1 or self.count['empty']:
                self.birth=list(map(pos,own.values()))
                self.spawn.update(self.birth)
                self.inside={i:True for i in own}
        if not own:self.count['empty']+=1
        self.ids.update(own)
        if not gap:
            for mid in self.past.keys()-own.keys():
                if mid not in self.gone:
                    self.gone[mid]='recall' if self.last.get('recall') else 'unknown'
                    if self.last.get('recall'):self.count['recall']+=1
                if own and self.gone[mid]!='evac':self.losses+=1
        before=len(self.free)+len(self.walls)
        seenwalls=points(a,'walls')
        self.walls.update(seenwalls)
        visible=points(a,'cells')|{pos(m) for m in own.values()}
        self.walls.difference_update(visible)
        fresh=(visible-self.free)|(seenwalls-self._known_edges)
        self._known_edges.update(seenwalls)
        self.free.update(visible)
        self.free.difference_update(self.walls)
        for p in list(self.items):
            if p in visible or t-self.items[p][1]>35:del self.items[p]
        for kind in ITEMS:
            for row in rows(a,kind):
                if (p:=pos(row)) is not None:
                    if p not in self.items:self.items[p]=[{},t]
                    self.items[p][0][kind]=max(1,integer(row[2],1)) if isinstance(row,list) and len(row)>2 else 1
        cmds={v['id']:v for v in self.last.get('mice',[])} if not gap else {}
        for mv in rows(a,'moves'):
            if not isinstance(mv,dict):continue
            mid=mv.get('mouseId')
            n=max(0,integer(mv.get('steps')))
            self.count['steps']+=n
            if mid not in cmds or mid not in self.past:continue
            path=travel(cmds[mid])
            if n>len(path):continue
            origin=pos(self.past[mid])
            reached=path[n-1] if n else origin
            self.touched.update(path[:n])
            self.free.update(q for q in path[:n] if q not in self.walls)
            self.realized[mid]=[origin]+path[:n]
            reason=mv.get('reason')
            if reason=='spawn' and n<len(path):
                self.blocked.add((reached,path[n]))
                self.spawn.add(path[n])
            if reason=='wall' and n<len(path):
                # Fresh direct observations outrank the inferred cause of a truncated path.
                if path[n] in visible:
                    self.flags.append('Преграда на видимом полу')
                else:
                    self.walls.add(path[n]);self.free.discard(path[n])
            if reason=='teleport' and n:self._stationary(reached,'teleport',t-1)
            if reason in ('spawn','wall','trap','collision','teleport'):
                self.missions.pop(mid,None)
            if reached in self.guessed and mid in own and pos(own[mid])==reached:
                self.reject[reached]=t+12
        for b in rows(a,'trapEvents'):
            if isinstance(b,dict):self._stationary(pos(b),b.get('type'),t-1)
        self._balls(a,gap)
        self._memo.clear()
        if self._atlas:self._atlas.observe(self,visible,seenwalls)
        self.hitlines={k:u for k,u in self.hitlines.items() if t-u<=65}
        for mid,m in own.items():
            p=pos(m)
            self.locate[mid]=(self.locate.get(mid,[])+[[t,p]])[-16:]
            if any(md(p,q)<=12 for q in fresh):
                self.scouted[mid]=t
            if self.inside.get(mid):
                # Infer the interior from the observed room, not only occupied squares.
                # Never remove a forbidden directed transition reported by the server.
                far=min((md(p,z) for z in self.birth),default=100)>2
                if m.get('immunityTurns') or far:
                    self.inside.pop(mid,None)
                    if m.get('immunityTurns') and p not in self.doors:
                        self.doors.append(p)
                else:
                    self.spawn.add(p)
        if self.birth and any(self.inside.values()):
            xs,ys=zip(*self.birth)
            if max(xs)-min(xs)<=7 and max(ys)-min(ys)<=7:
                self.spawn.update((x,y) for x in range(min(xs),max(xs)+1)
                    for y in range(min(ys),max(ys)+1) if (x,y) in self.free
                    and (x,y) not in self.doors)
        self.scouted={i:j for i,j in self.scouted.items() if i in own}
        self.history={mid:(self.history.get(mid,[])+[pos(m)])[-24:] for mid,m in own.items()}
        for mid,m in own.items():
            p=pos(m)
            self.touched[p]+=1
            if m.get('immunityTurns',0)>0:self.spawn.discard(p)
            h=self.history[mid]
            if (len(h)>=5 and h[-1]==h[-3]==h[-5] and h[-2]==h[-4]) or (len(h)>=12 and len(set(h[-12:]))<=3):
                if self.ban.get(mid,[0])[0]<t:
                    self.ban[mid]=[t+6,list(set(h[-8:]))]
                    self.missions.pop(mid,None)
                    self.count['stalls']+=1
        for i,m in own.items():
            h=self.history[i]
            if len(h)>=9 and self.t-self.scouted.get(i,self.start)>=8:
                xs,ys=zip(*h[-9:])
                if max(xs)-min(xs)<=12 and max(ys)-min(ys)<=12:
                    if self.recent.get(i,0)<t:self.count['pockets']+=1
                    self.recent[i]=t+7
            if self.scouted.get(i)==t:self.recent.pop(i,None)
        self.enemies={i:v for i,v in self.enemies.items() if t-v[0]<=3 and pos(v[1]) not in visible and not gap}
        camps={}
        for eid,e in entities(a,'enemy').items():
            old=self.enemies.get(eid)
            camps[eid]=self.camps.get(eid,0)+1 if old and old[0]==t-1 and pos(old[1])==pos(e) else 1
            self.enemies[eid]=[t,e]
        self.camps=camps
        self.guessed=set()
        if self.size:
            for x in {int((self.size[0]-1)/2),self.size[0]//2}:
                for y in {int((self.size[1]-1)/2),self.size[1]//2}:
                    self.guessed.update((x+i,y+j) for i in range(-2,3) for j in range(-2,3))
        field=self.cfg.get('exit_field')
        if not field:
            field=next((k for k in ('evacuationCells','exitCells','evacuationZone','exitZone')
                        if isinstance(a.get(k),list) and a[k] and len(a[k])<=100
                        and all(pos(v) is not None and in_bounds(pos(v),self.size) for v in a[k])),None)
        if field and isinstance(a.get(field),list):
            self.confirmed.update(q for q in points(a,field) if in_bounds(q,self.size))
        self.target_set={q for q in (self.confirmed or self.guessed) if q in self.free and self.reject.get(q,0)<=t}
        # No admission of unverified evacuation on disappearance. A consistent
        # entry requires a tagged log or authoritative configured API record.
        self.past=own
        self.last={}
        self.count['frames']+=1
        return True

    def stats(self):
        value=self.official if self.official is not None else self.score
        return dict(self.count,score=value,source='arena' if self.official is not None else
                    ('logs' if self.score is not None else 'unknown'),losses=self.losses,
                    at_end=None if value is None else value-penalty(value,self.losses),
                    active=self.count['steps']>=501,roster=self.roster,remaining=self.due,
                    outings=self.outings,unresolved=sum(x=='unknown' for x in self.gone.values()),
                    inside=sum(bool(self.inside.get(i)) for i in self.past),
                    restored=self.restored,atlas=self.atlas_hits,area=len(self.free),flags=self.flags,first=self.oldest)

