"""Receding-horizon squad decisions, endpoint reservations and bounded joint search."""
from __future__ import annotations
from collections import deque
from dataclasses import dataclass
from math import ceil, hypot
import random
from .models import *
from .rules import damage,dash_range,penalty,final_score
from .control import validate,CLOCK,digest
from .value import features,estimates
from .world import travel
from .navigation import launch, trapped, door_value, frontier_list, update_task, return_path

NAMES={'return':'Возврат','explore':'Поиск ветви','move':'Разведка','delivery':'Доставка','fight':'Атака','guard':'Защита',
       'loot':'Сбор','escape':'Прорыв','heal':'Лечение','wait':'Ожидание','peek':'Обзор',
       'recall':'Отзыв','fallback':'Резерв','detour':'Обход','shelter':'Укрытие'}

def packet(a,orders,recall=False):
    b={'roundId':a['roundId'],'turnNo':a['turnNo'],'mice':orders}
    if recall:b['recall']=True
    return b

def direction(p,q):
    return next((d for d,v in FACING.items() if add(p,v)==q),None)

def toward(p,q):
    x,y=q[0]-p[0],q[1]-p[1]
    return ('right' if x>0 else 'left') if abs(x)>abs(y) else ('down' if y>0 else 'up')

def cost(w,q):
    if not w.size:return 0
    return hypot(q[0]-(w.size[0]-1)/2,q[1]-(w.size[1]-1)/2)

def trap(w,q,offset=0):
    entry=w.traps.get(q)
    return entry[0] if entry and w.t+offset>=entry[1]+6 else None

def clear(w,p,q):
    return q in w.free and (p,q) not in w.blocked and (p in w.spawn or q not in w.spawn)

def path_to(prev,q):
    r=[]
    while prev[q] is not None:
        r.append(q)
        q=prev[q]
    return r[::-1]

def fallback(a,w):
    taken=set(map(pos,entities(a).values()))
    orders=[]; details={}
    for mid,m in entities(a).items():
        p=pos(m)
        cmd={'id':mid}
        if (m['hp']<=50 or (p in w.now and m['hp']<=75)) and pocket(m,'cheese'):
            cmd['heal']=1
        else:
            nearby=[e for e in entities(a,'enemy').values() if e.get('dashCooldown')==0 and md(p,pos(e))<=10]
            if nearby and not m.get('immunityTurns'):
                cmd['facing']=toward(p,pos(min(nearby,key=lambda e:md(p,pos(e)))))
            else:
                opts=[q for q in neighbors(p) if clear(w,p,q) and q not in taken|w.now|w.later
                      and not trap(w,q,1)]
                if opts:
                    q=min(opts,key=lambda z:(w.touched[z],cost(w,z)))
                    cmd['path']=[list(q)]
                    taken.add(q)
        orders.append(cmd)
        details[mid]={'task':'fallback','why':'Короткий план на случай нехватки времени','cmd':cmd,
                      'f':features(w,m,cmd)}
    return packet(a,orders),details


def route_field(w,deadline):
    """One reverse distance field shared by every carrier; directed spawn entrances."""
    distance={q:0 for q in w.target_set}
    queue=deque(sorted(distance))
    expanded=0
    while queue and expanded<40000:
        if not expanded%64 and CLOCK()>deadline:break
        q=queue.popleft()
        expanded+=1
        for p in neighbors(q):
            if p in distance or p not in w.free or (p,q) in w.blocked:continue
            if q in w.spawn and p not in w.spawn:continue
            distance[p]=distance[q]+1
            queue.append(p)
    return distance

def projected(w,e):
    """Predict a short continuation, clipped at walls. Never grants personal vision."""
    p=pos(e)
    walked=[xy(q) for q in e.get('walked',[]) if xy(q)] if isinstance(e.get('walked'),list) else []
    delta=FACING[e['facing']]
    if len(walked)>1 and md(walked[-2],p)==1:
        delta=p[0]-walked[-2][0],p[1]-walked[-2][1]
    result=[p]
    for j in range(3):
        q=add(result[-1],delta)
        if not clear(w,result[-1],q):break
        result.append(q)
    return result

def reachable(w,m,limit,deadline):
    """Known floor graph. A short time-expanded prefix avoids current and next sweeps."""
    start=pos(m)
    prev={start:None}; dist={start:0}; queue=deque([start])
    fronts=[];near=[];targets=[];items=[]
    speed=m['speed']
    while queue and len(prev)<limit:
        if len(prev)%64==0 and CLOCK()>=deadline:break
        p=queue.popleft()
        d=dist[p]
        if d<=speed:near.append(p)
        if d>max(32,speed*6) and len(fronts)>30 and not trapped(w,m['id']) and m['id'] not in w.tours:
            break
        if p in w.target_set:targets.append(p)
        if p in w.items:items.append(p)
        unknown=[]
        for q in neighbors(p):
            if q in prev or q in w.walls or not in_bounds(q,w.size) or (p,q) in w.blocked:continue
            if q not in w.free:
                unknown.append(q)
                continue
            if not clear(w,p,q):continue
            eta=d//speed
            if (eta==0 and q in w.now and start not in w.now) or (eta==1 and q in w.later):
                continue
            if trap(w,q,eta):
                if not (equip(m,'cap') and trap(w,q,eta)=='hatch' and d<speed):continue
            prev[q]=p;dist[q]=d+1
            if not trap(w,q,eta):queue.append(q)
            elif d+1<=speed:near.append(q)
        if unknown:fronts.append((p,unknown))
    return prev,dist,near,targets,items,fronts


def dash_path(w,m,e):
    dest=pos(e)
    dx,dy=FACING[m['facing']]
    q=dest[0]-dx,dest[1]-dy
    p=pos(m)
    n=dash_range(m,bool(pocket(m,'cheese')))
    if md(p,q)>n:return None
    prev={p:None}; queue=deque([(p,0)])
    while queue:
        z,k=queue.popleft()
        if z==q:return path_to(prev,z)
        if k>=n:continue
        for u in neighbors(z):
            if (u not in prev and u!=dest and md(u,q)+k+1<=n and clear(w,z,u)
                and u not in w.now and not trap(w,u)):
                prev[u]=z;queue.append((u,k+1))
    return None

def possible_damage(w,e,p,face,age=0):
    if e.get('dashCooldown',0)>age:return 0
    dist=md(pos(e),p)
    if dist>dash_range(e,bool(pocket(e,'cheese')))+1+age*7:return 0
    dx,dy=FACING[e['facing']]
    if age==0:
        q=p[0]-dx,p[1]-dy
        if q in w.walls or md(pos(e),q)>dash_range(e,bool(pocket(e,'cheese'))):return 0
    return damage(e['facing'],face)

@dataclass
class Option:
    cmd:dict
    task:str
    goal:tuple
    end:tuple
    u:float
    why:str
    f:list
    risk:float
    hit:int=0
    angle:str=''
    sector:tuple|None=None
    length:int=0


def combat_value(group,e,exposed):
    """One credit per lethal target. A legal turn, heal, armor and dash are separate replies."""
    if e.get('immunityTurns',0)>0:return 0
    face=e['facing']
    def result(f,hp):
        hits=[damage(o.angle,f) for o in group]
        dmg=sum(hits)-(max(hits) if equip(e,'armor') else 0)
        return (58 if dmg>=hp else 0)+min(hp,dmg)*.18
    base=result(face,e['hp'])
    worst=min(result(f,e['hp']) for f in FACING)
    healing=result(face,min(100,e['hp']+50*pocket(e,'cheese')))
    score=.55*base+.25*worst+.2*healing
    if e.get('dashCooldown')==0:score*=.82
    if exposed and base>=58:score+=9
    return score


def options(a,w,m,profile,reserved,deadline,limit,field):
    mid=m['id'];p=pos(m);speed=m['speed'];hp=m['hp'];ch=pocket(m,'cheese')
    coins=pocket(m,'coins');cap=bool(equip(m,'cap'));armor=bool(equip(m,'armor'))
    starts={pos(u) for u in entities(a).values()}-{p}
    table=profile['table']
    hazard=profile.get('risk_weight',1.0)
    enemies=entities(a,'enemy')
    hist=w.history.get(mid,[p])
    expiry,banned=w.ban.get(mid,[-1,[]])
    stuck=trapped(w,mid)
    departing=launch(w,mid)
    bad=set(map(tuple,banned)) if expiry>=w.t else set()
    mission=w.missions.get(mid)
    prev,dist,near,targets,items,fronts=reachable(w,m,limit,deadline)
    nearest=min((dist[q] for q in targets),default=None)
    if nearest is None:nearest=field.get(p)
    eta=ceil(nearest/speed) if nearest is not None else ceil(max(0,cost(w,p)-3)/speed)
    tight=w.due is not None and w.due<=eta+6
    endgame=w.due is not None and w.due<eta and eta>0 and w.size
    active=w.count['steps']>=501
    choices={}
    near_exit=nearest is not None and nearest<=speed
    urgency_left=max(0,501-w.count['steps'])
    must_step=bool(w.due and urgency_left>0 and urgency_left>=max(1,w.due-2)*sum(
        u['speed'] for u in w.past.values())*.65)
    score_now=w.official if w.official is not None else w.score
    threats_to_cargo=[e for e in enemies.values() if any(
        i!=mid and pocket(other,'coins') and possible_damage(w,e,pos(other),other['facing'])
        for i,other in w.past.items())]
    interceptions=[(e,projected(w,e)) for e in enemies.values() if
                   not coins and hp>50 and md(pos(e),p)<=15 and
                   (e in threats_to_cargo or e['hp']<=30 and e.get('dashCooldown',0)>0)]

    raw_in=[(possible_damage(w,e,p,m['facing']),e) for e in enemies.values()]
    threats=[e for dmg,e in raw_in if dmg]
    pressure=bool(threats and not m.get('immunityTurns'))
    urgent=(p in w.now and not cap) or pressure or bool(trap(w,p))
    fresh_life=w.t-w.start<10 and (p in w.spawn or not w.touched[p]>1)
    recent_hits={tuple(map(int,key.split(','))):max(2,20-(w.t-tick)*.5)
                 for key,tick in w.hitlines.items()}
    def score(cmd,task,val,why,goal=None,sector=None):
        path=travel(cmd)
        q=path[-1] if path else p
        if q in starts:return
        if path and any(z in w.now for z in path) and p not in w.now and not cap:return
        if any(trap(w,z) for z in path[:-1]):return
        if path and trap(w,q) and not (cap and trap(w,q)=='hatch' and 'target' not in cmd):return
        if departing and 'target' not in cmd and task!='delivery':
            val+=door_value(w,q)
            if path and q not in w.spawn:
                task='escape';why='Выход из стартовой комнаты'
        if path and not cap and recent_hits:
            val-=max((recent_hits.get(z,0) for z in path),default=0)*(1.6 if hp<=75 else 1)
        life=hp
        guarded=cap
        if trap(w,p)=='hatch':
            if not guarded:life-=50
            guarded=False
        if departing and w.t-w.start>=10:life-=10
        if 'heal' in cmd and life>0:life=min(100,life+50*cmd['heal'])
        face=cmd.get('facing',m['facing'])
        pivot=q if 'target' in cmd else p
        inc=[] if (m.get('immunityTurns') and 'target' not in cmd) else [
            possible_damage(w,e,pivot,face) for e in threats]
        if armor and inc:inc.remove(min(inc))
        threat=sum(inc)
        scaled=threat*.56
        if threat>=life and life>0:val-=50+coins*6
        if path and trap(w,q)=='hatch':
            if not guarded:life-=50
            guarded=False
        crossed=sum(bool(set(line).intersection([p]+path)) for line,_,age,solid in w.traces if solid or not age)
        if crossed:life-=75*max(0,crossed-int(guarded))
        if life<=0:val-=550+coins*60
        elif life<=scaled:val-=45
        if q in w.later and q not in w.target_set:val-=52 if life<=75 else 26
        if any(z in w.maybe for z in path):val-=5+coins*1.5
        val-=scaled*.8
        if stuck and task=='move' and not urgent:val-=11
        if q in bad and not urgent and task not in ('delivery','fight','heal','loot'):val-=36
        if path and 'target' not in cmd:
            face=direction(path[-2] if len(path)>1 else p,q) or face
        if q not in w.target_set:
            for age,e in w.enemies.values():
                age=w.t-age
                if md(pos(e),q)<=12+age*4 and e.get('dashCooldown',0)<=age+1:
                    v=possible_damage(w,e,q,face,age+1)
                    val-=v*(.14+.025*coins)/(1+age)
                    if md(pos(e),q)<=3 and coins:val-=3*coins
        f=features(w,m,cmd)
        risk,death,u,support=estimates(table,f)
        val-=hazard*(risk*35+death*(65+12*coins))
        if support>=20:val+=min(3,max(-3,u*4))
        novel=sum(w.touched[z]==0 for z in path)
        if hp<=50 and not guarded and not ch and task not in ('escape','delivery','fight'):
            val-=max(0,novel-1)*(2.3+coins if task in ('explore','return') else 5+coins*2)
        if 'target' not in cmd and q in w.target_set:
            val+=125+coins*54-len(path)*.8
            task='delivery';goal=q;why='Конечная клетка выхода' if w.confirmed else 'Проверка центральной зоны'
        if path and not active and task!='delivery':val+=len(path)*(4.5 if must_step else .55)
        if active and path:val-=.04*len(path)
        # A late death may cross the next rounding threshold and lose earned score.
        if score_now is not None:
            extra=penalty(score_now,w.losses+1)-penalty(score_now,w.losses)
            val-=extra*(14*death+(9 if life<=threat or life<=0 else 0))
        if path and task in ('move','detour') and not near_exit:
            for foe,line in interceptions:
                future=line[-1]
                dist_to=md(q,future)
                dx,dy=FACING[face]
                landing=future[0]-dx,future[1]-dy
                if md(landing,q)<=dash_range(m) and landing in w.free and (future[0]-q[0])*dx+(future[1]-q[1])*dy>=0:
                    val+=max(0,(22 if foe in threats_to_cargo else 16)-dist_to)
                    task='guard'
                    why='Подход к возможному перехвату • повторная проверка в следующем кадре'
                    goal=future
                    break
        if q in w.spawn and w.t-w.start>=6:val-=24
        if task in ('explore','return','move') and not urgent:
            for eid,nframes in w.camps.items():
                if nframes>=2 and eid in enemies and md(q,pos(enemies[eid]))<=9:
                    val-=min(15,nframes*3)+coins*2
        ident=(tuple(path),cmd.get('target'),cmd.get('facing'),cmd.get('heal'))
        if ident not in choices or val>choices[ident].u:
            choices[ident]=Option(cmd,task,goal or q,q,val,why,f,risk,
                                   0,m['facing'],sector,dist.get(goal or q,len(path)))
    def walk(path,task,val,why,goal=None,sector=None):
        path=path[:speed]
        if not path:return
        if path[-1] in starts:
            while path and path[-1] in starts:path=path[:-1]
        if path:score({'id':mid,'path':list(map(list,path))},task,val,why,goal,sector)

    blocked_exit=p not in w.now and p not in w.later and any(q in w.now for q in neighbors(p))
    score({'id':mid},'wait',13 if blocked_exit and not stuck and not urgent else (-9 if not urgent else -3),
          'Пропустить шар до следующего кадра' if blocked_exit else 'Удержание позиции')
    if hp<100 and ch:
        needed=min(ch,max(1,ceil((100-hp)/50)))
        score({'id':mid,'heal':needed},'heal',30 if hp<=50 or urgent else 7,'Лечение до ударов и шаров')
    if pressure:
        for face in FACING:
            if face!=m['facing']:score({'id':mid,'facing':face},'guard',10,'Уменьшение входящего урона')
    if (p in w.later or pressure) and not trap(w,p):
        for q in near:
            if q==p or q in w.later or q in w.now:continue
            if all(md(q,pos(e))>md(p,pos(e)) for e in threats):
                walk(path_to(prev,q),'shelter',19+dist[q],'Позиция после фазы ударов, следующий ход свободнее')
    if not m.get('dashCooldown') and not trap(w,p):
        for eid,e in enemies.items():
            if mid not in e.get('seenBy',[]) or e.get('immunityTurns') or CLOCK()>deadline:continue
            path=dash_path(w,m,e)
            if path is None:continue
            cmd={'id':mid,'path':list(map(list,path+[pos(e)])),'target':eid}
            if len(path)>dash_range(m):cmd['boost']=True
            penalty_cost=bool(m.get('immunityTurns'))*8+('boost' in cmd)*(10 if hp<=50 else 3)+coins*1.2
            score(cmd,'fight',9-penalty_cost,'Личная видимость и свободная позиция удара',pos(e))
    for q in sorted(targets,key=dist.get)[:10]:
        path=path_to(prev,q)
        if w.due is not None and len(path)>speed*w.due:continue
        value=46+coins*7+int(tight)*15-min(24,dist[q]/4)
        walk(path,'delivery',value,'Путь к зоне сдачи по известной карте',q)
    if p in field and not targets and not endgame:
        # Even if the exit lies beyond the per-mouse BFS budget, follow the shared
        # field by a locally safe endpoint. Allow a detour around a timed obstruction.
        for q in near:
            if q!=p and q in field and field[q]<field[p]:
                val=42+coins*6+2*(field[p]-field[q])+int(tight)*13
                walk(path_to(prev,q),'delivery',val,'Общий маршрут к известной зоне через изученные проходы',q)
    loot=[]
    for q in items:
        obj,stamp=w.items[q];n=dist[q]
        if not n or n>speed*10:continue
        def need(slot):return not equip(m,slot)
        gain=(min(obj.get('coins',0),capacity(m)-coins)*(0 if endgame else 10)
              +min(obj.get('cheese',0),capacity(m,'cheese')-ch)*(32 if hp<=50 and not ch else 7)
              +sum(v for k,v in [('boots',18),('caps',21 if hp<=50 else 13),('armors',15),
                                    ('belts',10 if coins>=4 else 4)] if k in obj and need(SLOTS[k]))
              +('bags' in obj)*(13 if hp<=50 else 7))
        if gain<=0:continue
        delta=cost(w,q)-cost(w,p)
        detour=max(0,n+delta)
        util=(11+gain)/(1+(w.t-stamp)*.15)-detour*(.9 if coins else .48)-n*.2
        if tight and coins:util-=20
        if q in reserved:util-=55
        loot.append((util,q))
    for util,q in sorted(loot,reverse=True)[:5]:
        walk(path_to(prev,q),'loot',util,'Ценность с учётом вместимости и обхода',q,q)

    # Rank view positions, not just individual unseen squares. Reuse an existing mission
    # until interrupted and allow an outward detour through an explored junction.
    ranked=frontier_list(w,m,fronts,dist,reserved,deadline)
    leader_base={q:value for value,q,_ in ranked}
    if not ranked and stuck and not targets and CLOCK()<deadline:
        back=return_path(w,p,deadline)
        if back:
            dist[back[-1]]=len(back)
            walk(back,'return',39,'Возврат к дальней развилке',back[-1],back[-1])
    for value,q,unknown in ranked:
        path=path_to(prev,q)
        edge=min(unknown,key=lambda u:cost(w,u))
        if path:
            walk(path,'return' if stuck else 'explore',value,
                 ('Выход из петли' if stuck else 'Разведка ветви')+f' • до границы {len(path)} кл.',q,q)
        if len(path)<speed:
            walk(path+[edge],'explore',value-2 if path else value,
                 'Проверка одной неизвестной клетки',q,q)
        if not path and direction(p,edge)!=m['facing']:
            score({'id':mid,'facing':direction(p,edge)},'peek',value-1,'Обзор новой ветви',q,q)
    # Followers in a bottleneck can shorten a shared prefix while keeping their own goal.
    # Only rescore the best long path. The whole prefix must still pass every local check.
    if stuck and not departing and CLOCK()<deadline:
        leader=max((o for o in choices.values() if o.task=='return' and o.length>speed),
                   key=lambda o:o.u,default=None)
        if leader:
            path=travel(leader.cmd)
            for k in range(1,min(5,len(path))):
                end=path[-k-1]
                if end in starts or end in w.later:continue
                walk(path[:-k],'return',max(0,leader_base.get(leader.goal,39)-2.5*k),
                     'Общая дверь • уступить клетку и сохранить цель',leader.goal,leader.sector)
    if departing:
        for q in sorted(near,key=lambda q:(q in w.spawn,-dist[q])):
            if q==p or q in w.spawn or q in w.now or q in w.later:continue
            walk(path_to(prev,q),'escape',4+dist[q],'Выход со старта • разнести конечные клетки',q)
    # Bound per-mouse near-field scoring on large open rooms.
    if len(near)>60:
        near=sorted(near,key=lambda q:(q in w.later or q in starts,
            (cost(w,q)-cost(w,p))*.9+min(w.touched[q],5)-dist[q]*.12,q))[:42]
    for q in near:
        if q==p:continue
        d=dist[q]
        path=path_to(prev,q)
        gain=cost(w,p)-cost(w,q)
        new=sum(not w.touched[z] for z in path)
        value=1.05*gain+(.40 if not active else -.08)*d+1.35*new-min(8,w.touched[q])*.7
        if q in hist[-6:]:value-=8
        if stuck and new:value+=11
        if fresh_life:value+=d
        if tight and coins:value+=gain
        if endgame and active and not enemies:value-=12
        if not active and not new:value+=d*.3
        if d>0 and 'cheese' in w.items.get(q,({},0))[0] and hp<=50 and not ch:value+=8
        if any(md(q,u)<=2 for u in reserved):value-=7
        walk(path,'detour' if stuck else 'move',value,
             'Новая ветвь после повторов' if stuck else 'Продвижение без пересечения с прогнозом')
    result=sorted(choices.values(),key=lambda o:-o.u)
    shortlist=result[:6]
    for group in (('fight',),('delivery',),('heal','guard'),('wait',),('move','escape','detour','return','explore')):
        extras=[o for o in result if o.task in group and o not in shortlist]
        shortlist.extend(extras[:3 if group==('fight',) else 1])
    return shortlist


def choose(a,w,profile,deadline,training=False):
    base=fallback(a,w)
    if not w.past or deadline<=CLOCK():return base
    order=sorted(w.past,key=lambda i:(not launch(w,i),-pocket(w.past[i],'coins'),-w.past[i]['hp'],i))
    now=CLOCK()
    slice_end=now+(deadline-now)*.89
    reserved=set();opts={}
    field=route_field(w,deadline)
    enemies=entities(a,'enemy')
    exposed={i:any(pocket(m,'coins') and possible_damage(w,e,pos(m),m['facing']) for m in w.past.values())
             for i,e in enemies.items()}
    for index,mid in enumerate(order):
        if CLOCK()>=slice_end:
            # Preserve the already computed moves while reserving stationary starts.
            opts[mid]=[Option({'id':mid},'fallback',pos(w.past[mid]),pos(w.past[mid]),0,
                'Резерв времени • ожидание',features(w,w.past[mid],{}),0)]
            continue
        slot=CLOCK()+(slice_end-CLOCK())/max(1,len(order)-index)
        opts[mid]=options(a,w,w.past[mid],profile,reserved,slot,max(800,17000//len(order)),field)
        if not opts[mid]:return base
        top=opts[mid][0]
        if top.sector:reserved.add(top.sector)
    # Give priority to scarce alternatives in narrow passages.
    order.sort(key=lambda i:(not launch(w,i),-(opts[i][0].u-opts[i][1].u if len(opts[i])>1 else 1000)))
    beam=[(0,{},set(),{},set())]
    for mid in order:
        nxt=[]
        for total,selection,ends,attacks,sectors in beam:
            for opt in opts[mid]:
                if opt.end in ends:continue
                bonus=0;new_attacks=attacks
                if (eid:=opt.cmd.get('target')):
                    group=attacks.get(eid,[])
                    addgroup=group+[opt]
                    bonus=combat_value(addgroup,enemies[eid],exposed[eid])
                    if group:bonus-=combat_value(group,enemies[eid],exposed[eid])+9
                    new_attacks={**attacks,eid:addgroup}
                if opt.sector and opt.task!='escape':
                    if opt.sector in sectors:bonus-=18
                    elif any(md(opt.sector,s)<7 for s in sectors):bonus-=8
                nxt.append((total+opt.u+bonus,{**selection,mid:opt},ends|{opt.end},new_attacks,
                            sectors|({opt.sector} if opt.sector else set())))
        if not nxt or CLOCK()>=deadline:return base
        beam=sorted(nxt,key=lambda b:-b[0])[:18]
    value,best,*_=beam[0]
    score=w.stats()['score']
    living=len(order)
    remaining=w.due
    stale=all(w.ban.get(mid,[-1])[0]>=w.t or len(set(w.history[mid]))<=4 and len(w.history[mid])>=14
              for mid in order)
    urgent=any(o.task in ('delivery','fight','heal','loot') for o in best.values())
    if (1<=living<=3 and living<w.roster and stale and not urgent and w.t-w.start>14 and all(len(w.history[i])>=12 for i in order)
        and remaining is not None and remaining>=35 and not any(pos(v) in field for v in w.past.values()) and
        all(m['hp']<=50 and not pocket(m,'cheese') for m in w.past.values())):
        cargo=sum(pocket(m,'coins') for m in w.past.values())
        s=score or 0
        extra=penalty(s,w.losses+living)-penalty(s,w.losses)
        # Expected fresh combat yield. Deliberately conservative with unknown score or cargo.
        rate=max(.001,min(.012,(w.count['kills']+4)/(w.count['frames']+800)))
        benefit=(remaining-12)*rate*(1-living/w.roster)
        if benefit>extra+.65*cargo+(.9 if score is None else .35):
            body=packet(a,[],True)
            return body,{mid:dict(task='recall',why=f'Застой, оценка новой волны {benefit:.2f}, доп. штраф {extra}')
                         for mid in order}
    experiment=None
    # One near-tied, noncritical frontier substitution, never a learned exploratory move on final.
    if training and w.count['steps']>=501 and not enemies and remaining and remaining>30:
        rng=random.Random(digest([w.rid,w.t,profile.get('version')]))
        for mid,o in best.items():
            m=w.past[mid]
            if o.task not in ('move','explore') or trapped(w,mid) or pocket(m,'coins') or m['hp']<=75 or pos(m) in w.now:continue
            others={v.end for i,v in best.items() if i!=mid}
            alt=next((x for x in opts[mid] if x.task==o.task and x.end!=o.end and x.end not in others
                      and x.u>=o.u-2 and x.end not in w.later and x.risk<=o.risk+.005),None)
            if alt:
                selected=rng.random()<.05
                if selected:best[mid]=alt
                experiment=(mid,.05 if selected else .95,selected,alt.cmd,o.cmd)
                break
    body=packet(a,[o.cmd for o in best.values()])
    if validate(a,body,w):return base
    details={}
    for mid,o in best.items():
        group=beam[0][3].get(o.cmd.get('target'),[])
        why=o.why
        if len(group)>1:why='Согласованный удар с разных сторон'
        if o.cmd.get('target') in exposed and exposed[o.cmd['target']]:why+=' • защита носителя'
        d=details[mid]=dict(task=o.task,goal=o.goal,why=why,cmd=o.cmd,f=o.f,risk=round(o.risk,5),
                       value=round(o.u,2),alternatives=[[x.task,round(x.u,2),x.goal] for x in opts[mid] if x!=o][:2])
        if o.task in ('wait','peek'):d['review_turn']=w.t+1
        update_task(w,mid,o)
        if mid in w.tours:d['tour']=w.tours[mid]
        d['inside']=bool(w.inside.get(mid))
        d['stuck']=trapped(w,mid)
        if o.task in ('move','escape','detour','delivery','loot','return','explore'):
            w.missions[mid]=[o.goal,w.t+5]
        if experiment and experiment[0]==mid:d['experiment']=experiment[1:]
    return body,details

