"""Read the supplied Stage 1 archive without extracting it or touching a live v3.1 DB."""
from __future__ import annotations
from .training import *
from .control import accepted,sane
from zipfile import ZipFile
from contextlib import contextmanager
import tempfile

@contextmanager
def source(path):
    path=Path(path)
    if path.is_file():
        with ZipFile(path) as z:
            yield z.namelist(),z.open
    else:
        yield [p.relative_to(path).as_posix() for p in path.rglob('*') if p.is_file()],lambda name:(path/name).open('rb')


def blocks(names,op):
    segments=[n for n in names if re.search(r'(^|/)run_001/http\.jsonl(\.\d+)?$',n)]
    if not segments:raise ValueError('Не найдены сегменты run_001/http.jsonl')
    group=[];seen=set()
    for name in sorted(segments,key=lambda n:(n.endswith('.jsonl'),n)):
        with op(name) as f:
            for line in f:
                rec=json.loads(line)
                if rec['status']!=200:continue
                resp=rec['response']
                if rec['path']=='/api/arena' and sane(resp):
                    if group and group[-1]['a']['roundId']!=resp['roundId']:
                        yield group
                        group=[]
                    if group and group[-1]['a']['turnNo']>=resp['turnNo']:continue
                    group.append(dict(a=resp,stamp=parse_time(rec['utc']),state='skip',body={},logs=[]))
                elif group and rec['path']=='/api/move' and key(rec['request'])==key(group[-1]['a']):
                    group[-1].update(body=rec['request'],state='accepted' if accepted(rec['status'],resp) else 'rejected')
                elif group and rec['path']=='/api/logs':
                    for e in resp:
                        tag=e['time'],e['message']
                        if tag not in seen:
                            group[-1]['logs'].append(e);seen.add(tag)
    if group:yield group

def inventory(names,op):
    result={}
    for n in sorted(names):
        if not (re.search(r'(^|/)run_001/http\.jsonl(\.\d+)?$',n) or
                (('/backups/' in n or '/seed/' in n) and n.endswith('.sqlite3'))):
            continue
        with op(n) as f:
            data=f.read()
        label={'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data)}
        if n.endswith('sqlite3'):
            if n+'-wal' in names:
                with op(n+'-wal') as wal:
                    if wal.read(1):raise ValueError('Нужен закрытый снимок БД без активного WAL')
            with tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp)/'copy.db'
                p.write_bytes(data)
                db=readonly(p)
                try:
                    label['integrity']=db.execute('pragma integrity_check').fetchone()[0]
                    if label['integrity']!='ok':raise ValueError('Нарушена целостность копии')
                finally:db.close()
        result[n]=label
    return result


def import_data(path,home,cfg):
    dest=home/'training'
    dest.mkdir(parents=True,exist_ok=True)
    stats=Counter()
    # Stage entire import in an isolated file. The final merge is a single transaction.
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        temp=Path(tmp)/'stage.db'
        db=training_db(temp)
        try:
            with source(path) as (names,op):
                manifest=inventory(names,op)
                for group in blocks(names,op):
                    archive_before(group,cfg)
                    rows,info=labels(group,'v31')
                    rid=group[0]['a']['roundId']
                    stats.update(info)
                    write_samples(db,rows,info,rid)
            h=hashlib.sha256()
            for row in db.execute('select * from samples order by rid,turn,mid'):
                h.update(canonical(row))
            if not stats['samples']:raise ValueError('Нет сопоставленных записей')
        finally:db.close()
        live=training_db(dest/'experience.sqlite3')
        try:
            live.execute("ATTACH ? AS stage",(str(temp),))
            with live:
                n=live.execute("INSERT OR IGNORE INTO main.samples SELECT * FROM stage.samples").rowcount
                live.execute("INSERT OR IGNORE INTO main.reports SELECT * FROM stage.reports")
            if n:backup(live,home)
            info=dict(normalized=h.hexdigest(),inserted=n,summary=dict(stats),manifest=manifest,
                      integrity=live.execute('pragma integrity_check').fetchone()[0])
            atomic(dest/'import.json',canonical(info))
            return info
        finally:live.close()

