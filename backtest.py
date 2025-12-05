import sqlite3
import json
import random
from typing import Dict, Tuple, List
from analytics import build_player_hero_pool, build_hero_meta, build_pairwise_synergy, build_counter_matrix
from draft_score import compute_draft_total

# Simple backtest harness: sample historical matches, compute draft score and compare to real winner.
def load_artifacts(db_path='dota_hist.db', limit_matches=1000):
    pool = build_player_hero_pool(db=db_path)
    meta = build_hero_meta(db=db_path)
    pairwise = build_pairwise_synergy(db=db_path)
    counter = build_counter_matrix(db=db_path)
    return pool, meta, pairwise, counter

def sample_matches(db_path='dota_hist.db', n=500):
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT match_id FROM matches ORDER BY start_time DESC LIMIT ?", (n,))
    rows = cur.fetchall()
    conn.close()
    return [r[0] for r in rows]

def evaluate(match_ids, pool, meta, pairwise, counter, db_path='dota_hist.db'):
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    results = []
    for mid in match_ids:
        cur.execute("SELECT hero_id, account_id, player_slot FROM player_matches WHERE match_id = ?", (mid,))
        rows = cur.fetchall()
        if not rows or len(rows) < 10:
            continue
        radiant = []; dire = []; match_players=[]
        for hero_id, account_id, player_slot in rows:
            side = 'radiant' if player_slot < 128 else 'dire'
            match_players.append({'account_id': account_id or 0, 'hero_id': hero_id, 'side': side})
            if side=='radiant':
                radiant.append(hero_id)
            else:
                dire.append(hero_id)
        res = compute_draft_total(radiant, dire, match_players, pool, pairwise.get('overall', pairwise), counter.get('overall', counter), meta, h2h_bonus=0.0)
        # get real result
        cur.execute("SELECT (SELECT SUM(win) FROM player_matches WHERE match_id = matches.match_id AND player_slot < 128) as radiant_wins FROM matches WHERE match_id = ?", (mid,))
        rr = cur.fetchone()
        radiant_wins = rr[0] if rr else None
        winner = 'radiant' if radiant_wins and radiant_wins>0 else 'dire'
        results.append({'match_id': mid, 'pred_r': res['radiant_score'], 'pred_d': res['dire_score'], 'pred_winner': 'radiant' if res['radiant_score']>res['dire_score'] else 'dire', 'real_winner': winner})
    conn.close()
    # metrics
    total = len(results)
    if total==0:
        return {'total':0}
    correct = sum(1 for r in results if r['pred_winner']==r['real_winner'])
    acc = correct/total
    return {'total': total, 'accuracy': acc, 'details_sample': results[:10]}

def simple_grid_search(db_path='dota_hist.db', sample_n=300):
    pool, meta, pairwise, counter = load_artifacts(db_path=db_path)
    mids = sample_matches(db_path, n=sample_n)
    random.shuffle(mids)
    mids = mids[:min(len(mids), sample_n)]
    # Note: weights are embedded in draft_score; here we only try different GAMMA values by monkeypatching compute_team_synergy exponent
    from draft_score import GAMMA as oldG
    best = {'gamma': oldG, 'acc': -1}
    for gamma in [0.5, 0.75, 1.0, 1.25, 1.5]:
        try:
            import importlib
            ds = importlib.import_module('draft_score')
            ds.GAMMA = gamma
            res = evaluate(mids, pool, meta, pairwise, counter, db_path=db_path)
            acc = res.get('accuracy',0)
            print(f'Gamma={gamma} -> acc={acc} on {res.get("total")}')
            if acc > best['acc']:
                best = {'gamma': gamma, 'acc': acc, 'res': res}
        except Exception as e:
            print('error testing gamma', gamma, e)
    # restore
    try:
        ds.GAMMA = oldG
    except:
        pass
    return best

if __name__ == '__main__':
    print('Running quick backtest (may be slow depending on DB size)...')
    out = simple_grid_search()
    print('Best:', out)
