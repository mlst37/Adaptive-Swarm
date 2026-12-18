"""Pure rule helpers, shared with the explicitly synthetic test model."""
from collections import defaultdict
from .models import FACING, equip


def penalty(score, losses):
    return (max(0, score) * max(0, losses) + 199) // 200


def final_score(score, losses):
    return max(0, score - penalty(score, losses))


def damage(attacker_facing, target_facing, armor=0, immunity=0):
    if armor or immunity:
        return 0
    a, b = FACING[attacker_facing], FACING[target_facing]
    return 50 if a == b else 20 if a == (-b[0], -b[1]) else 30


def dash_range(m, boost=False):
    return 8 + 2 * bool(equip(m, 'boots')) + 3 * bool(boost)


def kill_credit(damage_by_team, death_from_hits=True):
    """Only a unique maximum of post-protection damage in the lethal hit phase."""
    if not death_from_hits or not damage_by_team:
        return None
    maximum=max(damage_by_team.values())
    winners=[team for team,value in damage_by_team.items() if value==maximum]
    return winners[0] if maximum>0 and len(winners)==1 else None


def resolve_conflicts(starts, paths):
    """One movement phase, all paths already clipped by geometry.

    Moving through a mouse is legal. Unique shortest route wins an endpoint;
    tied shortest routes ALL lose one step. Zero-step occupants always hold.
    """
    paths = {mid: list(paths.get(mid, [])) for mid in starts}
    while True:
        endpoints = defaultdict(list)
        for mid, start in starts.items():
            endpoints[paths[mid][-1] if paths[mid] else start].append(mid)
        trim = set()
        for ids in endpoints.values():
            if len(ids) < 2:
                continue
            minimum = min(len(paths[mid]) for mid in ids)
            shortest = [mid for mid in ids if len(paths[mid]) == minimum]
            trim.update(mid for mid in ids if paths[mid] and (len(shortest) > 1 or mid != shortest[0]))
        if not trim:
            return paths
        for mid in trim:
            paths[mid].pop()
