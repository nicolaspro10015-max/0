# aggregate_stats.py
import sqlite3, json, os, csv, time
from typing import Dict, Any
DB = os.environ.get("DB_PATH", "dota_hist.db")
OUT_JSON = "data/all_stats.json"
OUT_CSV = "data/all_stats.csv"
REQUEST_LOG = os.environ.get("OPENDOTA_REQUEST_LOG", "data/request_log.jsonl")
os.makedirs("data", exist_ok=True)

def load_request_log(path=REQUEST_LOG):
    out = []
    if not os.path.exists(path):
        return out
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except:
                continue
    return out

def aggregate_from_db(db=DB):
    conn = sqlite3.connect(db)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM matches")
    total_matches = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM player_matches")
    total_player_records = cur.fetchone()[0]
    cur.execute("SELECT hero_id, COUNT(1) as games, SUM(win) as wins FROM player_matches GROUP BY hero_id")
    hero_rows = cur.fetchall()
    hero_stats = {}
    total_games = sum(r[1] for r in hero_rows) or 1
    for hero_id, games, wins in hero_rows:
        hero_stats[int(hero_id)] = {"games": games, "wins": wins, "winrate": wins/max(1,games), "pickrate": games/total_games}
    cur.execute("SELECT account_id, COUNT(1) as games FROM player_matches GROUP BY account_id ORDER BY games DESC LIMIT 50")
    top_players = [{"account_id": r[0], "games": r[1]} for r in cur.fetchall()]
    conn.close()
    return {"total_matches": total_matches, "total_player_records": total_player_records, "hero_stats": hero_stats, "top_players": top_players}

def build_all():
    db_stats = aggregate_from_db()
    reqs = load_request_log()
    req_ts = {}
    for r in reqs:
        h = time.strftime("%Y-%m-%dT%H:00:00", time.gmtime(r.get("ts", time.time())))
        req_ts[h] = req_ts.get(h, 0) + 1
    all_stats = {
        "generated_at": int(time.time()),
        "db": db_stats,
        "requests": {"total": len(reqs), "per_hour": req_ts},
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(all_stats, f, ensure_ascii=False, indent=2)
    with open(OUT_CSV, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["metric","value"])
        writer.writerow(["total_matches", db_stats["total_matches"]])
        writer.writerow(["total_player_records", db_stats["total_player_records"]])
        writer.writerow(["total_requests", len(reqs)])
    print("Wrote", OUT_JSON, OUT_CSV)

if __name__ == "__main__":
    build_all()