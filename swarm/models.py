"""Small, lossless API adapters. Unknown keys stay in the original dictionaries.

Coordinate, pocket and capacity helpers derive from Adaptive Swarm v0.1.
"""
from __future__ import annotations

import math
from datetime import datetime

FACING = {'up': (0, -1), 'right': (1, 0), 'down': (0, 1), 'left': (-1, 0)}
DIRS = tuple(FACING.values())
ITEMS = ('coins', 'cheese', 'boots', 'belts', 'armors', 'caps', 'bags')
SLOTS = {'boots': 'boots', 'belts': 'belt', 'armors': 'armor', 'caps': 'cap'}


def xy(value):
    if isinstance(value, (list, tuple)) and len(value) >= 2 and all(type(n) is int for n in value[:2]):
        return tuple(value[:2])
    return None


def pos(value):
    return xy(value.get('position')) if isinstance(value, dict) else xy(value)


def rows(obj, key):
    value = obj.get(key, [])
    return value if isinstance(value, list) else []


def points(obj, key):
    return {p for item in rows(obj, key) if (p := pos(item)) is not None}


def entities(obj, key='mice'):
    return {m['id']: m for m in rows(obj, key)
            if isinstance(m, dict) and isinstance(m.get('id'), str) and pos(m) is not None}


def integer(n, default=0):
    return n if type(n) is int else default


def pocket(m, kind):
    return max(0, integer((m.get('pocket') or {}).get(kind)))


def equip(m, kind):
    return max(0, integer((m.get('equipment') or {}).get(kind)))


def capacity(m, kind='coins'):
    return (5 if kind == 'coins' else 2) + 2 * bool(equip(m, 'belt'))


def md(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def add(a, b):
    return a[0] + b[0], a[1] + b[1]


def neighbors(p):
    return (add(p, d) for d in DIRS)


def in_bounds(p, size):
    return min(p) >= 0 and (size is None or (p[0] < size[0] and p[1] < size[1]))


def parse_time(value):
    try:
        d = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return d.timestamp() if d.tzinfo else None
    except (ValueError, TypeError, AttributeError):
        return None


def valid_arena(a):
    if not isinstance(a, dict) or not isinstance(a.get('roundId'), str) or not a['roundId']:
        return False
    if type(a.get('turnNo')) is not int or a['turnNo'] < 0:
        return False
    t = a.get('nextTurnIn')
    if type(t) not in (int, float) or not math.isfinite(t) or t < 0:
        return False
    if 'code' in a and a['code'] != 0:
        return False
    # Empty arrays may be omitted, as in the actual 623--627 snapshots.
    if any(k in a and not isinstance(a[k], list) for k in ('mice', 'cells', 'walls', 'enemy', 'moves', 'traps', 'trapEvents', *ITEMS)):
        return False
    if 'size' in a and (xy(a['size']) is None or len(a['size']) != 2 or min(a['size']) <= 0):
        return False
    for k in ('mice', 'enemy'):
        seen = set()
        for m in rows(a, k):
            if not isinstance(m, dict) or not isinstance(m.get('id'), str) or not m['id'] or m['id'] in seen:
                return False
            seen.add(m['id'])
            if pos(m) is None or not in_bounds(pos(m), xy(a.get('size'))):
                return False
            if k == 'mice' and any(type(m.get(n)) is not int for n in ('hp', 'speed')):
                return False
            if any(n in m and not isinstance(m[n], dict) for n in ('equipment', 'pocket')):
                return False
    return True
