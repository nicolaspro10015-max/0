# analytics.py
import sqlite3
import math
import json
from datetime import datetime, timedelta
from typing import Dict, Tuple, List, Any
import logging
import os

logger = logging.getLogger("dota_finder")

DB_PATH = "dota_hist.db"
HALF_LIFE_DAYS = 30.0

def decay_weight(days_ago: float, half_life: float = HALF_LIFE_DAYS) -> float:
    return 2 ** (-days_ago / half_life)

def get_recent_matches_cutoff(days: int = 90):
    return int((datetime.utcnow() - timedelta(days=days)).timestamp())

def build_player_hero_pool(db: str = DB_PATH, lookback_days: int = 90) -> Dict[int, Dict[int, Dict[str, Any]]]:
    conn = sqlite3.connect(db)
    cur = conn.cursor()
    cutoff = get_recent_matches_cutoff(lookback_days)
    q = """
    SELECT account_id, hero_id, kills, deaths, assists, gpm, xpm, win, talents, (SELECT start_time FROM matches WHERE matches.match_id = player_matches.match_id) as start_time
    FROM player_matches pm
    JOIN matches m ON m.match_id = pm.match_id
    WHERE m.start_time >= ?
    """
    cur.execute(q, (cutoff,))
    rows = cur.fetchall()
    conn.close()
    pool: Dict[int, Dict[int, Dict[str, Any]]] = {}
    now_ts = int(datetime.utcnow().timestamp())
    for r in rows:
        account_id, hero_id, kills, deaths, assists, gpm, xpm, win, talents_json, start_time = r
        days_ago = (now_ts - (start_time or now_ts)) / 86400.0
        w = decay_weight(days_ago)
        pl = pool.setdefault(account_id, {})
        he = pl.setdefault(hero_id, {"games":0.0,"wins":0.0,"gpm_sum":0.0,"xpm_sum":0.0,"impact_sum":0.0,"talent_counts":{}})
        he["games"] += w
        he["wins"] += w * (1 if win else 0)
        he["gpm_sum"] += w * (gpm or 0)
        he["xpm_sum"] += w * (xpm or 0)
        impact = (kills + 0.5*assists) / max(1, (deaths or 1))
        he["impact_sum"] += w * impact
        if talents_json:
            try:
                talents = json.loads(talents_json)
            except:
                talents = []
            for t_id in talents:
                he["talent_counts"][t_id] = he["talent_counts"].get(t_id, 0.0) + w
    for pid in pool:
        for hid in pool[pid]:
            he = pool[pid][hid]
            g = he["games"] or 1.0
            he["winrate"] = he["wins"] / g
            he["avg_gpm"] = he["gpm_sum"] / g
            he["avg_xpm"] = he["xpm_sum"] / g
            he["avg_impact"] = he["impact_sum"] / g
    return pool

def build_global_talent_profiles(player_hero_pool: Dict[int, Dict[int, Dict[str, Any]]]) -> Dict[int, Dict[str, Any]]:
    hero_agg: Dict[int, Dict[str, Any]] = {}
    for player_id, hero_map in player_hero_pool.items():
        for hero_id, stats in hero_map.items():
            tc = stats.get("talent_counts", {})
            entry = hero_agg.setdefault(hero_id, {"talent_counts": {}})
            for t,k in tc.items():
                entry["talent_counts"][t] = entry["talent_counts"].get(t, 0.0) + k
    for hid, data in hero_agg.items():
        total = sum(data["talent_counts"].values()) or 1.0
        sorted_t = sorted(data["talent_counts"].items(), key=lambda x: -x[1])
        data["top_talents"] = [{"talent_id": t, "weight": v/total} for t,v in sorted_t[:6]]
    return hero_agg

def build_hero_meta(db: str = DB_PATH, lookback_days: int = 90) -> Dict[int, Dict[str, Any]]:
    conn = sqlite3.connect(db)
    cur = conn.cursor()
    cutoff = get_recent_matches_cutoff(lookback_days)
    q = """
    SELECT hero_id, COUNT(1) as games, SUM(win) as wins
    FROM player_matches pm
    JOIN matches m ON m.match_id = pm.match_id
    WHERE m.start_time >= ?
    GROUP BY hero_id
    """
    cur.execute(q, (cutoff,))
    rows = cur.fetchall()
    conn.close()
    meta: Dict[int, Dict[str, Any]] = {}
    total_games = sum(r[1] for r in rows) or 1
    for hero_id, games, wins in rows:
        meta[hero_id] = {"games": games, "winrate": wins / max(1, games), "pickrate": games / total_games}
    return meta

def build_pairwise_synergy(db: str = DB_PATH, lookback_days: int = 90) -> Dict[Tuple[int,int], Dict[str,Any]]:
    conn = sqlite3.connect(db)
    cur = conn.cursor()
    cutoff = get_recent_matches_cutoff(lookback_days)
    cur.execute("SELECT match_id, start_time FROM matches WHERE start_time >= ?", (cutoff,))
    matches = cur.fetchall()
    pair_stats: Dict[Tuple[int,int], Dict[str, Any]] = {}
    for mid, start_time in matches:
        cur.execute("SELECT hero_id, player_slot, win FROM player_matches WHERE match_id = ?", (mid,))
        rows = cur.fetchall()
        rad = [r for r in rows if r[1] < 128]
        dire = [r for r in rows if r[1] >= 128]
        ts = int(start_time or datetime.utcnow().timestamp())
        days_ago = (int(datetime.utcnow().timestamp()) - ts) / 86400.0
        w = decay_weight(days_ago)
        for team in (rad, dire):
            heroes = [r[0] for r in team]
            team_win = 1 if any(r[2] == 1 for r in team) else 0
            for i in range(len(heroes)):
                for j in range(i+1, len(heroes)):
                    a, b = sorted((heroes[i], heroes[j]))
                    st = pair_stats.setdefault((a, b), {"games": 0.0, "wins": 0.0})
                    st["games"] += w
                    st["wins"] += w * team_win
    conn.close()
    result: Dict[Tuple[int,int], Dict[str, Any]] = {}
    for k,v in pair_stats.items():
        games = v["games"]
        wins = v["wins"]
        result[k] = {"games": games, "winrate": wins / max(1.0, games)}
    return result

def role_from_slot(player_slot: int) -> str:
    s = player_slot % 128
    if s in (0,1,2):
        return "core"
    return "support"

def build_counter_matrix(db: str = DB_PATH, lookback_days: int = 90, role_specific: bool = True) -> Dict:
    conn = sqlite3.connect(db)
    cur = conn.cursor()
    cutoff = get_recent_matches_cutoff(lookback_days)
    cur.execute("SELECT match_id, start_time, (SELECT SUM(win) FROM player_matches WHERE match_id = matches.match_id AND player_slot < 128) as radiant_wins FROM matches WHERE start_time >= ?", (cutoff,))
    matches = cur.fetchall()
    overall = {}
    by_role = {}
    for mid, start_time, radiant_wins in matches:
        cur.execute("SELECT hero_id, player_slot FROM player_matches WHERE match_id = ?", (mid,))
        rows = cur.fetchall()
        radiant = [(r[0], r[1]) for r in rows if r[1] < 128]
        dire = [(r[0], r[1]) for r in rows if r[1] >= 128]
        radiant_win = 1 if radiant_wins and radiant_wins > 0 else 0
        ts = int(start_time or datetime.utcnow().timestamp())
        days_ago = (int(datetime.utcnow().timestamp()) - ts) / 86400.0
        w = decay_weight(days_ago)
        for hr, slotr in radiant:
            for hd, slotd in dire:
                key = (hr, hd)
                st = overall.setdefault(key, {"games":0.0, "wins":0.0})
                st["games"] += w
                if radiant_win == 0:
                    st["wins"] += w
                if role_specific:
                    rr = role_from_slot(slotr)
                    rd = role_from_slot(slotd)
                    k2 = (hr, rr, hd, rd)
                    st2 = by_role.setdefault(k2, {"games":0.0, "wins":0.0})
                    st2["games"] += w
                    if radiant_win == 0:
                        st2["wins"] += w
    conn.close()
    def finalize(d):
        out = {}
        for k,v in d.items():
            games = v["games"]
            wins = v["wins"]
            rate = wins / max(1.0, games)
            out[k] = {"games": games, "wins": wins, "winrate": rate, "counter_strength": rate}
        return out
    result = {"overall": finalize(overall)}
    if role_specific:
        result["by_role"] = finalize(by_role)
    return result

def build_h2h(db: str = DB_PATH, lookback_days: int = 90) -> Dict[Tuple[int,int], Dict[str,Any]]:
    conn = sqlite3.connect(db)
    cur = conn.cursor()
    cutoff = get_recent_matches_cutoff(lookback_days)
    cur.execute("SELECT radiant_team_id, dire_team_id, (SELECT SUM(win) FROM player_matches WHERE match_id = matches.match_id AND player_slot < 128) as radiant_wins, start_time FROM matches WHERE start_time >= ? AND radiant_team_id IS NOT NULL AND dire_team_id IS NOT NULL", (cutoff,))
    rows = cur.fetchall()
    h2h = {}
    now_ts = int(datetime.utcnow().timestamp())
    for rtid, dtid, radiant_wins, st in rows:
        if rtid is None or dtid is None:
            continue
        days_ago = (now_ts - (st or now_ts)) / 86400.0
        w = decay_weight(days_ago)
        key = (rtid, dtid)
        rec = h2h.setdefault(key, {"games":0.0,"wins_r":0.0})
        rec["games"] += w
        if radiant_wins is not None:
            rec["wins_r"] += w * (1 if radiant_wins > 0 else 0)
    conn.close()
    return h2h

def save_artifacts(path: str = "data"):
    os.makedirs(path, exist_ok=True)
    pool = build_player_hero_pool()
    with open(os.path.join(path, "player_hero_pool.json"), "w", encoding="utf-8") as f:
        json.dump(pool, f, default=float)
    hero_meta = build_hero_meta()
    with open(os.path.join(path, "hero_meta.json"), "w", encoding="utf-8") as f:
        json.dump(hero_meta, f, default=float)
    pairwise = build_pairwise_synergy()
    with open(os.path.join(path, "pairwise_synergy.json"), "w", encoding="utf-8") as f:
        json.dump({f"{k[0]}_{k[1]}":v for k,v in pairwise.items()}, f, default=float)
    counter = build_counter_matrix()
    with open(os.path.join(path, "counter_matrix.json"), "w", encoding="utf-8") as f:
        json.dump({"overall": {f"{k[0]}_{k[1]}":v for k,v in counter.get("overall", {}).items()},
                   "by_role": {"_".join(map(str,k)):v for k,v in counter.get("by_role",{}).items()}}, f, default=float)
    talent_profiles = build_global_talent_profiles(pool)
    with open(os.path.join(path, "talent_profiles.json"), "w", encoding="utf-8") as f:
        json.dump(talent_profiles, f, default=float)
    return path