"""Controller of one supervised session. Only this process can send orders."""
from __future__ import annotations
from .store import *
from .plan import choose,fallback
from .memory import preload,attach,resume_round,retain
from .models import parse_time
import sys
import statistics
from collections import deque


def schedule(data):
    now=parse_time(data.get('now')) if isinstance(data,dict) else None
    if not now:return None
    future=[]
    for r in data.get('rounds') or []:
        if not isinstance(r,dict):continue
        start,end=parse_time(r.get('startAt')),parse_time(r.get('endAt'))
        if not start or not end:continue
        if start<=now<end and r.get('status')!='finished':
            return dict(left=end-now,name=r.get('name'),duration=end-start)
        if start>now:future.append(start-now)
    return dict(wait=min(future)) if future else None


def decide(a,w,profile,cfg,deadline,training):
    cutoff=min(CLOCK()+cfg['max_plan_ms']/1000,deadline-.04)
    start=CLOCK()
    error=''
    try:
        body,details=choose(a,w,profile,cutoff,training)
        why=validate(a,body,w)
        if why:raise ValueError(why)
    except Exception as exc:
        error=type(exc).__name__
        body,details=fallback(a,w)
    for mid,d in details.items():
        if mid in w.missions:d['lease']=w.missions[mid]
    if not body.get('recall'):
        body=dict(body,mice=[cmd for cmd in body['mice'] if set(cmd)-{'id'}])
    return body,details,round(1000*(CLOCK()-start),3),error


def frame(w,a,stamp,body,details,state,logs,ms,reply,metrics,profile):
    return dict(a=a,stamp=stamp,body=body,decisions=details,state=state,logs=logs,
                ms=ms,reply=reply,stats=w.stats(),profile=profile['version'],metrics=metrics,
                actual=w.realized,traces=w.traces)


def active(folder,home,session,token,tick,wire=None):
    mode,server=session['mode'],session['server']
    check_mode(mode,server)
    cfg=session['config']
    profile=model(session['profile'],home)
    if digest(profile)!=session['profile_hash']:raise ValueError('Изменился профиль')
    # No login, network nor training writes before the mode/profile gate.
    with lock(guard_root(home)/'owner.lock'):
        archive=preload(home) if cfg.get('use_atlas',True) and wire is None else []
        ledger=Ledger(guard_root(home)/'attempts.sqlite3')
        gateway=Gateway(mode,server,token,ledger,wire)
        writer=Recorder(folder,cfg)
        trainer=None
        if mode=='Training':
            from .training import Trainer
            trainer=Trainer(home,folder,profile)
        stop=folder/'stop'
        finish=folder/'finish'
        end=session['until']
        hard=CLOCK()+max(0,end-time.time()) if end else math.inf
        def stopping():
            return (stop.exists() or CLOCK()>=hard or (end and time.time()>=end))
        def wait_until(when):
            while CLOCK()<when:
                if stopping():return False
                time.sleep(min(.15,max(0,when-CLOCK())))
                tick()
            return not stopping()
        w=None
        next_get=CLOCK()
        scan=0
        round_end=None
        period=cfg['turn_seconds_hint']
        last_seen=None
        hints=deque(maxlen=32)
        post_times=deque(maxlen=100)
        bad=0
        schedule_name=None
        prior_boundary=None
        latched=None
        last_round_start=0
        try:
            while not stopping():
                tick()
                if finish.exists() and latched is None:
                    if w is None or round_end is None:return 'finish-safe'
                    latched=round_end
                if latched and CLOCK()>=latched-.15:return 'round-end'
                if CLOCK()>=scan or (round_end is not None and CLOCK()>=round_end):
                    if not wait_until(gateway.ready):break
                    base=CLOCK()
                    code,data=gateway.read('rounds')
                    plan=schedule(data) if code==200 else None
                    scan=base+75
                    if (w and trainer and prior_boundary!=w.rid and plan and
                        ('wait' in plan or (schedule_name and schedule_name!=plan.get('name')))):
                        trainer.boundary(w.rid,writer.drops)
                        prior_boundary=w.rid
                    if plan and 'wait' in plan:
                        if latched:return 'round-end'
                        round_end=None
                        scan=base+min(45,plan['wait']+.15)
                        if not wait_until(scan):break
                        continue
                    if plan:
                        if latched and schedule_name!=plan['name']:return 'round-end'
                        round_end=base+plan['left']
                        schedule_name=plan['name']
                        last_round_start=round_end-plan['duration']
                    elif round_end and round_end<CLOCK():
                        round_end=None
                if not wait_until(max(next_get,gateway.ready)):break
                if latched and CLOCK()>=latched-.15:return 'round-end'
                if round_end and CLOCK()>=round_end:continue
                start=CLOCK()
                status,a=gateway.read('arena')
                stamp=time.time()
                get_ms=gateway.last_ms
                if status!=200 or not sane(a):
                    bad+=1
                    if bad%8==1:report(folder/'notice.json',dict(status=status,reason='Пауза или несовместимый ответ арены',time=stamp))
                    next_get=CLOCK()+min(8,.4*bad)
                    continue
                bad=0
                t=a['turnNo']
                edge=start+a['nextTurnIn']
                next_get=min(CLOCK()+max(2,2*period),max(CLOCK()+.03,edge+max(.028,min(.2,get_ms/1000))))
                if w is None or w.rid!=a['roundId']:
                    if w and latched:return 'round-end'
                    if w:
                        if cfg.get('use_atlas',True) and wire is None:retain(archive,w)
                        scan=0
                        if trainer and w.rid!=prior_boundary:trainer.boundary(w.rid,writer.drops)
                    if trainer:profile=trainer.take()
                    try:w=resume_round(folder,home,cfg,server,session.get('team','local'),a)
                    except (OSError,ValueError,TypeError,sqlite3.Error,zlib.error,KeyError):
                        w=None
                        report(folder/'notice.json',dict(reason='Восстановление только по текущему кадру',time=stamp))
                    w=w or World(a['roundId'],cfg)
                    try:attach(w,a.get('size'),archive)
                    except Exception:w._atlas=None
                    hints.clear()
                    last_seen=None
                    period=cfg['turn_seconds_hint']
                if t<=w.t:
                    if w.t-t>1:next_get=CLOCK()+1
                    continue
                if last_seen and t>last_seen[0]:
                    delta=(edge-last_seen[1])/(t-last_seen[0])
                    if .15<delta<60:
                        hints.append(delta)
                        period=statistics.median(hints)
                last_seen=t,edge
                left=max(1,1+round((round_end-edge)/period)) if round_end and round_end>start else None
                w.observe(a,stamp,left)
                safety=max(.2,(max(post_times,default=200)/1000)+.07)
                deadline=min(hard,edge-safety)
                state='empty';body={};details={};reply=None;ms=0;err='';post_ms=None
                if w.past:
                    state='skipped'
                    if max(CLOCK(),gateway.ready)<deadline-.01:
                        body,details,ms,err=decide(a,w,profile,cfg,deadline,mode=='Training')
                        if not body.get('mice') and not body.get('recall'):
                            state='waiting'
                        elif wait_until(gateway.ready) and not stopping():
                            state,reply=gateway.send(a,body,w,deadline)
                            if reply is not None:
                                post_ms=gateway.last_ms
                                post_times.append(min(post_ms,500))
                w.remember(body,state)
                logs=[]
                # Keep the next arena slot free. When the tick is too short, omit noncritical reads.
                if max(gateway.ready,CLOCK())+.41<next_get and wait_until(gateway.ready):
                    code,data=gateway.read('logs')
                    if code==200 and isinstance(data,list):
                        logs=[{'time':e['time'],'message':e['message']} for e in data
                              if isinstance(e,dict) and isinstance(e.get('time'),str) and isinstance(e.get('message'),str)
                              and e['time']+' '+e['message'] not in w.events
                              and (parse_time(e['time']) or 0)>=w.timestamps[0][0]-.05]
                        w.ingest(logs)
                metrics=dict(get_ms=get_ms,post_ms=post_ms,http=gateway.count,errors=gateway.errors,issue=err,
                             storage=writer.problem,period=period,margin=round(edge-CLOCK(),3),
                             started=last_round_start)
                f=frame(w,a,stamp,body,details,state,logs,ms,reply,metrics,profile)
                try:writer.post(w,f)
                except Exception:writer.drops+=1
                if trainer:trainer.feed(f)
                tick()
            return 'manual' if stop.exists() else 'duration'
        finally:
            gateway.io.close()
            ledger.close()
            writer.close()
            if trainer:trainer.close()


def worker(folder,home):
    session=read(folder/'session.json')
    token=sys.stdin.readline().rstrip('\r\n')
    last=[0.]
    def pulse():
        if CLOCK()-last[0]>.7:
            print('tick',flush=True)
            last[0]=CLOCK()
    try:
        reason=active(folder,home,session,token,pulse)
        print('end '+reason,flush=True)
        return 0
    except Busy:return 12
    except PermissionError as e:
        print('error '+type(e).__name__,flush=True)
        return 13 if 'токен' in str(e) else 5
    except Exception as e:
        import traceback
        lines=traceback.extract_tb(e.__traceback__)
        print('error '+type(e).__name__+' '+' '.join(Path(x.filename).name+'@'+str(x.lineno) for x in lines[-4:]),flush=True)
        return 5

