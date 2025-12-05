# viz.py
import json, os
import matplotlib.pyplot as plt
import seaborn as sns
import pandas as pd
from collections import Counter

sns.set(style="whitegrid")
os.makedirs("reports", exist_ok=True)

def plot_requests_time_series(all_stats_path="data/all_stats.json"):
    with open(all_stats_path, "r", encoding="utf-8") as f:
        s = json.load(f)
    per_hour = s.get("requests", {}).get("per_hour", {})
    if not per_hour:
        print("No request data")
        return
    df = pd.Series(per_hour).sort_index()
    df.index = pd.to_datetime(df.index)
    plt.figure(figsize=(12,4))
    df.plot(kind="line", marker="o")
    plt.title("Requests per hour")
    plt.ylabel("Requests")
    plt.tight_layout()
    plt.savefig("reports/requests_per_hour.png")
    plt.close()

def plot_top_heroes(all_stats_path="data/all_stats.json", top_n=20):
    with open(all_stats_path, "r", encoding="utf-8") as f:
        s = json.load(f)
    hero_stats = s.get("db", {}).get("hero_stats", {})
    items = sorted(hero_stats.items(), key=lambda x: -x[1]["games"])[:top_n]
    heroes = [str(k) for k,_ in items]
    games = [v["games"] for _,v in items]
    plt.figure(figsize=(10,6))
    sns.barplot(x=games, y=heroes, palette="viridis")
    plt.xlabel("Games")
    plt.ylabel("Hero ID")
    plt.title("Top heroes by games")
    plt.tight_layout()
    plt.savefig("reports/top_heroes.png")
    plt.close()

if __name__ == "__main__":
    plot_requests_time_series()
    plot_top_heroes()