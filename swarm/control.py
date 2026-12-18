"""Single-owner transport. No automatic retries, redirects, cookies or global token."""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import sqlite3
import time
from pathlib import Path
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from .models import *
from .rules import dash_range

SERVERS = {"test": "games-test.datsteam.dev", "final": "games.datsteam.dev"}
MODES = ("Tournament", "Training")
CLOCK = time.monotonic
ROOT = Path(__file__).resolve().parents[1]
SHARED = (Path(os.environ["LOCALAPPDATA"]) / "DatsEscape" / "v4" if os.name == "nt"
        else Path.home() / ".local/share/DatsEscape/v4")


HOME = SHARED / 'final'

def guard_root(home):
    return SHARED if home==HOME else home

def check_mode(mode, server):
    if mode not in MODES or server not in SERVERS or (mode == 'Training' and server != 'test'):
        raise ValueError("Недопустимый режим или сервер. Training доступен только на тесте.")


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(canonical(data)).hexdigest()


def key(a):
    return a['roundId'], a['turnNo']


def sane(a):
    try:
        if not valid_arena(a) or a.get('errors'):
            return False
        for m in rows(a,'mice')+rows(a,'enemy'):
            if (m.get('facing') not in FACING or type(m.get('hp')) is not int or m['hp'] <= 0
                    or any(type(m.get(k,0)) is not int or m.get(k,0)<0 for k in ('dashCooldown','immunityTurns'))
                    or ('speed' in m and (type(m['speed']) is not int or not 1<=m['speed']<=100))
                    or not isinstance(m.get('seenBy',[]),list)):
                return False
        return not set(entities(a)).intersection(entities(a,'enemy'))
    except (ValueError,TypeError,OverflowError,KeyError):
        return False


def accepted(status, reply):
    return (status == 200 and isinstance(reply,dict) and type(reply.get('code')) is int
            and reply['code'] == 0 and reply.get('errors') == [])


def validate(a, body, w):
    """Return a reason on failure. Never silently change what the planner recorded."""
    try:
        if not sane(a) or not isinstance(body,dict) or key(a)!=key(body) or type(body['turnNo']) is not int:
            return 'stale'
        allies, enemies = entities(a), entities(a,'enemy')
        if not allies or not isinstance(body.get('mice'),list):
            return 'empty'
        if 'recall' in body:
            return None if (set(body)=={'roundId','turnNo','recall','mice'} and body['recall'] is True
                            and not body['mice'] and 1<=len(allies)<=3) else 'recall'
        if set(body)!={'roundId','turnNo','mice'}:
            return 'fields'
        used=set()
        starts={pos(m):mid for mid,m in allies.items()}
        ends=set()
        for cmd in body['mice']:
            mid=cmd['id']
            if mid in used or mid not in allies:
                return 'id'
            used.add(mid)
            m=allies[mid]
            p=pos(m)
            fields=set(cmd)-{'id','equip'}
            if fields=={'heal'}:
                if type(cmd['heal']) is not int or not 1<=cmd['heal']<=pocket(m,'cheese'):
                    return 'heal'
            elif fields=={'facing'}:
                if cmd['facing'] not in FACING:
                    return 'facing'
            elif fields in ({'path'},{'path','target'},{'path','target','boost'}):
                path=cmd['path']
                if not isinstance(path,list) or any(xy(q) is None or len(q)!=2 for q in path):
                    return 'path'
                attack='target' in cmd
                bs=cmd.get('boost',False)
                trail=path[:-1] if attack else path
                if len(trail)>(dash_range(m,bs) if attack else m['speed']):
                    return 'length'
                for j,q in enumerate(trail):
                    q=xy(q)
                    if (md(p,q)!=1 or not in_bounds(q,w.size) or q in w.walls or (p,q) in w.blocked
                            or (q in w.spawn and p not in w.spawn)
                            or (q not in w.free and (attack or j!=len(trail)-1))):
                        return 'geometry'
                    p=q
                if attack:
                    e=enemies.get(cmd['target'])
                    if (not path or not e or mid not in e.get('seenBy',[]) or m.get('dashCooldown')!=0
                            or type(bs) is not bool or (bs and not pocket(m,'cheese'))
                            or pos(e)!=xy(path[-1]) or add(p,FACING[m['facing']])!=pos(e)):
                        return 'dash'
            elif fields:
                return 'actions'
            # The planner uses distinct landings even when walking through an ally.
            if p in ends or (p in starts and starts[p]!=mid):
                return 'conflict'
            ends.add(p)
            slots=cmd.get('equip',[])
            if not isinstance(slots,list) or len(set(slots))!=len(slots):
                return 'slots'
            if any(not any(v==s and equip(m,s) and p in points(a,k) for k,v in SLOTS.items()) for s in slots):
                return 'equip'
    except (KeyError,IndexError,TypeError,ValueError,AttributeError):
        return 'malformed'
    return None


class Busy(Exception):
    pass


@contextmanager
def lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as f:
        if not f.tell():
            f.write(b'1')
            f.flush()
        f.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as exc:
            raise Busy('Профиль занят другим процессом') from exc
        yield


class Ledger:
    """One local writer. Reservations survive mode changes and ambiguous failures."""
    def __init__(self, path):
        self.db=sqlite3.connect(path,timeout=.035)
        self.db.execute("PRAGMA synchronous=FULL")
        if self.db.execute('PRAGMA quick_check').fetchone()!=('ok',):
            raise sqlite3.DatabaseError('journal integrity')
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS attempts(server TEXT,rid TEXT,t INTEGER,sha TEXT,status TEXT,
          PRIMARY KEY(server,rid,t)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS limits(server TEXT PRIMARY KEY,until REAL);
        """)

    def reserve(self,server,body):
        with self.db:
            row=self.db.execute("INSERT OR IGNORE INTO attempts VALUES(?,?,?,?,'reserved')",
                                (server,*key(body),digest(body)))
        return row.rowcount==1

    def mark(self,server,body,state):
        with self.db:
            self.db.execute("UPDATE attempts SET status=? WHERE server=? AND rid=? AND t=?",
                            (state,server,*key(body)))

    def close(self):
        self.db.close()


class Wire:
    def __init__(self,host,token):
        if not token or not token.isascii() or any(ord(c)<33 or ord(c)>126 for c in token):
            raise ValueError('Некорректный токен')
        self.host=host
        self._token=token
        self.conn=None

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn=None

    def request(self,route,body,timeout):
        if self.conn is None:
            self.conn=http.client.HTTPSConnection(self.host,timeout=timeout)
        self.conn.timeout=timeout
        if self.conn.sock is not None:
            self.conn.sock.settimeout(timeout)
        headers={'X-Auth-Token':self._token,'Accept':'application/json'}
        if body is not None:
            headers['Content-Type']='application/json'
        self.conn.request('POST' if body is not None else 'GET','/api/'+route,
                          canonical(body) if body is not None else None,headers)
        r=self.conn.getresponse()
        raw=r.read(8_000_001)
        if len(raw)>8_000_000:
            self.close()
            return r.status,None,0
        delay=r.getheader('Retry-After','')
        try:
            delay=max(0,float(delay))
        except ValueError:
            try:
                delay=max(0,parsedate_to_datetime(delay).timestamp()-time.time())
            except Exception:
                delay=0
        # A server echo must not appear in a trace.
        try:
            data=json.loads(raw.replace(self._token.encode(),b'[REDACTED]'),parse_constant=lambda _:None)
            if self._token in json.dumps(data,ensure_ascii=False):
                data=None
        except (ValueError,UnicodeError,RecursionError):
            data=None
        return r.status,data,delay


class Gateway:
    def __init__(self,mode,server,token,ledger,transport=None,clock=CLOCK):
        check_mode(mode,server)
        self.mode,self.server,self.ledger=mode,server,ledger
        self.io=transport or Wire(SERVERS[server],token)
        self.clock=clock
        resume=ledger.db.execute("SELECT until FROM limits WHERE server=?",(server,)).fetchone()
        self.ready=clock()+max(1.05,resume[0]-time.time() if resume else 0)
        self.latest=None
        self.until=0
        self.errors=0
        self.count=0
        self.last_ms=0
        self.retry=0

    def _call(self,route,body=None):
        check_mode(self.mode,self.server)
        t=self.clock()
        if t<self.ready or (route=='move' and t>=self.until):
            return 0,None
        self.ready=t+.345
        self.count+=1
        self.latest=None if route=='arena' else self.latest
        try:
            status,data,delay=self.io.request(route,body,1.8 if body is None else .85)
        except (OSError,http.client.HTTPException,ValueError,TimeoutError):
            self.io.close()
            status,data,delay=-1,None,0
        self.last_ms=round((self.clock()-t)*1000,2)
        self.ready=max(self.ready,self.clock()+.345)
        if status in (401,403):
            raise PermissionError('Проверьте токен и сервер')
        if status==429 or status>=500 or status<0:
            self.errors+=1
            self.retry+=1
            hold=max(delay, min(30, (1.2 if status==429 else .45)*2**min(6,self.retry-1)))
            self.ready=self.clock()+hold
            if status==429:
                with self.ledger.db:
                    self.ledger.db.execute("INSERT OR REPLACE INTO limits VALUES(?,?)",(self.server,time.time()+hold))
        else:
            self.retry=0
        if route=='arena' and status==200 and sane(data):
            self.latest=key(data)
            self.until=t+data['nextTurnIn']-.16
        return status,data

    def read(self,route):
        if route not in ('arena','rounds','logs'):
            raise ValueError('route')
        return self._call(route)

    def send(self,a,body,w,deadline):
        if self.latest!=key(a) or self.clock()>=min(deadline,self.until):
            return 'stale',None
        if not body.get('recall') and not any(set(x)-{'id'} for x in body.get('mice',[])):
            self.latest=None
            return 'waiting',None
        reason=validate(a,body,w)
        if reason:
            return 'invalid:'+reason,None
        if self.clock()<self.ready:
            return 'limited',None
        if not body.get('recall'):
            body=dict(body,mice=[cmd for cmd in body['mice'] if set(cmd)-{'id'}])
        if not self.ledger.reserve(self.server,body):
            return 'duplicate',None
        self.until=min(self.until,deadline)
        if self.clock()>=self.until:
            return 'late',None
        status,data=self._call('move',body)
        self.latest=None
        state='accepted' if accepted(status,data) else ('rejected' if status==200 and isinstance(data,dict)
                 and (data.get('errors') or data.get('code') not in (0,None)) else 'unknown')
        self.ledger.mark(self.server,body,state)
        return state,{'status':status,'reply':data}

