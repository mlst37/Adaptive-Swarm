"""Offline data management. Never authenticates or requests a game endpoint."""
from pathlib import Path
import argparse
import csv
import tempfile
import zipfile
import sys
import io
from main import folder_for,config
from swarm.importer import *


def export(folder,target,home=HOME):
    target=Path(target).resolve()
    target.parent.mkdir(parents=True,exist_ok=True)
    session=read(folder/'session.json')
    if not session:raise ValueError('Не найдена сессия')
    manifest={}
    temp=target.with_name(target.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED,compresslevel=3) as z:
            def save(name,data):
                z.writestr(name,data)
                manifest[name]=hashlib.sha256(data).hexdigest()
            for name in ['session.json','status.json','learning.json','heartbeat.json','notice.json','learning-warning.json']:
                if (folder/name).is_file():
                    item=read(folder/name)
                    if name=='session.json':item.pop('team',None)
                    save(name,canonical(item))
            for p in (folder/'reviews').glob('*.json'):
                save('reviews/'+p.name,canonical(read(p)))
            if (folder/'session.db').is_file():
                db=readonly(folder/'session.db')
                try:
                    # Fixed high-water mark protects export from new appends.
                    db.execute('BEGIN')
                    last=db.execute('SELECT MAX(id) FROM frames').fetchone()[0]
                    if last is None:raise ValueError('Пока нет кадров сессии')
                    versions={session['profile']}
                    for info in (folder/'reviews').glob('*.json'):
                        tag=read(info,{}).get('candidate')
                        if tag:versions.add(tag)
                    from swarm.memory import geometry
                    for rid,idx in db.execute('select rid,max(id) from frames group by rid'):
                        try:
                            w,_=replay(db,idx,session['config'])
                            g=geometry(rid,w.size,w.free,w.walls,w.t)
                            g['traps']=[[list(q),v] for q,v in w.traps.items()]
                            save('maps/'+digest(rid)[:16]+'.json',canonical(g))
                        except Exception as exc:
                            save('maps/'+digest(rid)[:16]+'.issue',type(exc).__name__.encode())
                    buf=io.StringIO()
                    csvout=csv.writer(buf)
                    csvout.writerow(['roundId','source','score','steps','active','kills','death','recall','evac','penalty','frames','gaps','stalls','unresolved'])
                    for rid,value in db.execute('SELECT * FROM rounds'):
                        s=json.loads(value)
                        csvout.writerow([("'"+rid if rid[:1] in '=+-@' else rid),s.get('source'),s.get('score')]+
                                       [s.get(k,0) for k in ('steps','active','kills','death','recall','evac','penalty','frames','gaps','stalls','unresolved')])
                    save('rounds.csv',buf.getvalue().encode('utf-8-sig'))
                    h=hashlib.sha256()
                    with z.open('frames.jsonl','w',force_zip64=True) as out:
                        for b, in db.execute('SELECT body FROM frames ORDER BY id'):
                            line=zlib.decompress(b)+b'\n'
                            versions.add(json.loads(line)['profile'])
                            out.write(line);h.update(line)
                    manifest['frames.jsonl']=h.hexdigest()
                    for name in sorted(versions):
                        try:save('profiles/'+name+'.json',canonical(model(name,home)))
                        except (ValueError,TypeError):continue
                finally:db.close()
            save('manifest.json',canonical(manifest))
        if target.exists():raise FileExistsError(target)
        os.replace(temp,target)
        return target
    finally:
        if temp.exists():temp.unlink(missing_ok=True)

def restore(home,name):
    if not re.fullmatch(r'\d+\.db',name):raise ValueError('Требуется имя резервной копии')
    p=home/'backups'/name
    data=p.read_bytes()
    if hashlib.sha256(data).hexdigest()!=p.with_suffix('.sha256').read_text('ascii'):
        raise ValueError('Резервная копия повреждена')
    db=readonly(p)
    try:
        if db.execute('PRAGMA integrity_check').fetchone()!=('ok',) or db.execute('PRAGMA user_version').fetchone()[0]!=4:
            raise ValueError('Некорректная БД')
        db.execute('SELECT outcome FROM samples LIMIT 1')
    finally:db.close()
    dest=home/'training'/'experience.sqlite3'
    dest.parent.mkdir(parents=True,exist_ok=True)
    if any(Path(str(dest)+ext).exists() for ext in ('-wal','-shm','-journal')):
        raise ValueError('Обнаружен незакрытый журнал. Восстановление остановлено.')
    if dest.exists():
        archive=home/'recovery'/(str(time.time_ns())+'.db')
        atomic(archive,dest.read_bytes())
    # Only the training evidence store is restored. Never roll back the command ledger.
    atomic(dest,data)
    atomic(home/'training'/'active.json',canonical({'version':'A0'}))


def manage():
    p=argparse.ArgumentParser()
    subs=p.add_subparsers(dest='command',required=True)
    q=subs.add_parser('import')
    q.add_argument('source',type=Path)
    q=subs.add_parser('export')
    q.add_argument('--session')
    q.add_argument('--out',type=Path)
    subs.add_parser('candidate')
    q=subs.add_parser('restore');q.add_argument('name')
    q=subs.add_parser('rebuild');q.add_argument('session')
    subs.add_parser('list')
    args=p.parse_args()
    if args.command=='export':
        folder=folder_for(args.session or read(HOME/'current.json'))
        from swarm.results import archive_results
        print(export(folder,args.out) if args.out else archive_results(folder))
        return
    if args.command=='list':
        for name in ['sessions','backups','releases']:
            print(name,[x.name for x in sorted((HOME/name).glob('*')) if x.suffix in ('','.json','.db')])
        print('A0',digest(model()))
        return
    with lock(SHARED/'supervisor.lock'),lock(SHARED/'owner.lock'):
        if args.command=='import':
            result=import_data(args.source,HOME,config())
            print(result['summary'],'inserted',result['inserted'],'sha256',result['normalized'])
        elif args.command=='restore':restore(HOME,args.name)
        else:
            db=training_db(HOME/'training'/'experience.sqlite3')
            try:
                if args.command=='rebuild':
                    folder=folder_for(args.session)
                    session=read(folder/'session.json')
                    if session['mode']!='Training' or session['server']!='test':raise ValueError('Только Training на тесте')
                    src=readonly(folder/'session.db')
                    try:
                        for rid, in src.execute('SELECT rid FROM rounds ORDER BY rowid'):
                            block=[unpack(b) for b, in src.execute('SELECT body FROM frames WHERE rid=? ORDER BY id',(rid,))]
                            rows,info=labels(block,'live')
                            print(rid,write_samples(db,rows,info,rid))
                    finally:src.close()
                    backup(db,HOME)
                else:
                    if not db.execute("SELECT COUNT(*) FROM samples WHERE source='live'").fetchone()[0]:
                        raise ValueError('Нет данных Training')
                    version=publish(baseline(db,HOME),HOME,dict(source='manual'))
                    print(version['version'],digest(version))
            finally:db.close()

if __name__=='__main__':manage()

