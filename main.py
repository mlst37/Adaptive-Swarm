"""Adaptive Swarm Final 4.1 — Windows / PowerShell and cross-platform console."""
import argparse
import getpass
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from swarm.store import *
from swarm.engine import worker

def token_input(pipe):
    if not pipe and not sys.stdin.isatty():
        raise ValueError('Для защищённого ввода используйте интерактивный терминал или окно')
    token=(sys.stdin.readline().rstrip('\r\n') if pipe else getpass.getpass('X-Auth-Token (скрытый ввод): ')).strip()
    if not token or not token.isascii() or any(not 33<=ord(c)<=126 for c in token):
        raise ValueError('Некорректный токен')
    return token

def supervise(folder,session,token,home=HOME):
    restarts=[]
    deadline=session['until']
    limit=CLOCK()+max(0,deadline-time.time()) if deadline else math.inf
    info=dict(state='starting',restarts=0,pid=os.getpid(),start=time.time())
    def publish(state,reason=''):
        info.update(state=state,reason=reason,time=time.time())
        report(folder/'status.json',info)
    while True:
        if (folder/'stop').exists() or CLOCK()>=limit or (deadline and time.time()>=deadline):
            publish('stopped','stop or duration')
            return 0
        publish('running')
        proc=subprocess.Popen([sys.executable,'-B',str(ROOT/'main.py'),'_worker',folder.name],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              cwd=ROOT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        info['owner_pid']=proc.pid
        signals=queue.Queue()
        def collect(stream=proc.stdout,q=signals):
            for line in stream:q.put(line.decode('utf8','replace').strip())
        threading.Thread(target=collect,daemon=True).start()
        last=CLOCK()
        published=0
        reason=''
        try:
            proc.stdin.write(token.encode('ascii')+b'\n')
            proc.stdin.close()
            while proc.poll() is None or not signals.empty():
                try:
                    line=signals.get(timeout=.25)
                    if line=='tick':last=CLOCK()
                    elif line.startswith(('end ','error ')):reason=line
                except queue.Empty:pass
                if CLOCK()-published>3:
                    publish('running',reason)
                    published=CLOCK()
                if CLOCK()-last>session['config']['watchdog_seconds']:
                    reason='watchdog'
                    proc.kill()
                    break
                if CLOCK()>=limit:(folder/'stop').touch(exist_ok=True)
        except KeyboardInterrupt:
            (folder/'stop').touch()
            reason='manual'
        finally:
            try:proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()
        if proc.returncode==0 or (folder/'stop').exists():
            publish('stopped',reason)
            return 0
        restarts=[t for t in restarts if CLOCK()-t<600]
        if proc.returncode in (12,13) or len(restarts)>=5:
            publish('failed',{12:'Другой владелец',13:'Проверьте токен и сервер'}.get(proc.returncode,reason))
            return proc.returncode or 5
        wait=(2,5,15,30,60)[len(restarts)]
        restarts.append(CLOCK())
        info['restarts']+=1
        publish('restarting',reason)
        for _ in range(wait*4):
            if (folder/'stop').exists() or CLOCK()>=limit:break
            time.sleep(.25)


def config():
    cfg=json.loads((ROOT/'config.json').read_text('utf-8-sig'))
    for k in ('ball_speed','max_plan_ms','turn_seconds_hint','reserve_mib','session_mib','watchdog_seconds'):
        if type(cfg.get(k)) not in (int,float) or not math.isfinite(cfg[k]) or cfg[k]<=0:
            raise ValueError('Параметр '+k)
    if type(cfg['ball_speed']) is not int or cfg['ball_speed']>128:raise ValueError('ball_speed')
    return cfg


def start(args):
    with lock(SHARED/'supervisor.lock'):
        if args.resume:
            folder=folder_for(args.resume)
            data=read(folder/'session.json')
            if not data:raise ValueError('Сессия не найдена')
            if data['until'] and data['until']<=time.time():raise ValueError('Срок завершён')
            if (folder/'stop').exists() or (folder/'finish').exists():
                raise ValueError('Сессия явно остановлена. Создайте новый запуск.')
        else:
            check_mode(args.mode,args.server)
            if args.hours is not None and not 0<args.hours<=168:raise ValueError('Длительность 0…168 ч')
            if args.mode=='Training' and not args.hours:raise ValueError('Задайте --hours')
            data=dict(server=args.server,mode=args.mode,profile=args.profile,
                      profile_hash=digest(model(args.profile)),config=config(),created=time.time(),
                      until=time.time()+3600*args.hours if args.hours else None)
            folder=HOME/'sessions'/(datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:6])
        check_mode(data['mode'],data['server'])
        if digest(model(data['profile']))!=data['profile_hash']:raise ValueError('Контрольная сумма')
        if not args.pipe:print(data['mode'],data['server'],data['profile'],folder,flush=True)
        token=token_input(args.pipe)
        import hashlib,hmac
        salt=HOME/'local.key'
        if not salt.exists():atomic(salt,os.urandom(32))
        team=hmac.new(salt.read_bytes(),token.encode(),'sha256').hexdigest()[:24]
        if args.resume and team!=data.get('team'):raise ValueError('Ключ сессии изменился')
        data['team']=team
        if not args.resume:
            folder.mkdir(parents=True)
            atomic(folder/'session.json',canonical(data))
        atomic(HOME/'current.json',canonical(folder.name))
        result=supervise(folder,data,token)
        del token
    # Export after releasing ownership. A slow redirected Desktop cannot lock the game.
    if not args.pipe:print(read(folder/'status.json'))
    try:
        from swarm.results import archive_results
        destination=archive_results(folder)
        if not args.pipe:print('Результаты',destination)
    except Exception as exc:
        if not args.pipe:print('Локальные данные сохранены. Ошибка экспорта',type(exc).__name__)
    return result

def folder_for(name):
    if not re.fullmatch('[a-zA-Z0-9_-]+',name or ''):raise ValueError('ID сессии')
    return HOME/'sessions'/name


def main():
    if len(sys.argv)==3 and sys.argv[1]=='_worker':return worker(folder_for(sys.argv[2]),HOME)
    p=argparse.ArgumentParser()
    s=p.add_subparsers(dest='command',required=True)
    play=s.add_parser('play')
    play.add_argument('--mode',choices=MODES,default='Tournament')
    play.add_argument('--server',choices=SERVERS,default='test')
    play.add_argument('--profile',default='A0')
    play.add_argument('--hours',type=float)
    play.add_argument('--resume')
    play.add_argument('--pipe',action='store_true',help=argparse.SUPPRESS)
    s.add_parser('check')
    st=s.add_parser('stop')
    st.add_argument('--finish',action='store_true')
    args=p.parse_args()
    if args.command=='check':
        print(sys.version,HOME,config())
        for name in ('A0','C1'):print(name,digest(model(name)))
        return 0
    if args.command=='stop':
        folder=folder_for(read(HOME/'current.json'))
        (folder/('finish' if args.finish else 'stop')).touch()
        return 0
    if args.command=='play':return start(args)

if __name__=='__main__':
    try:sys.exit(main())
    except (Busy,ValueError,OSError) as exc:
        print(str(exc),file=sys.stderr)
        sys.exit(2)

