# viz_interactive.py
import json, os
import plotly.express as px
import pandas as pd

with open("data/all_stats.json","r",encoding="utf-8") as f:
    s = json.load(f)

reqs = s.get("requests", {}).get("per_hour", {})
if reqs:
    df = pd.DataFrame({"hour": list(reqs.keys()), "count": list(reqs.values())})
    df["hour"] = pd.to_datetime(df["hour"])
    fig = px.line(df, x="hour", y="count", title="Requests per hour")
    fig.write_html("reports/requests_per_hour.html", include_plotlyjs="cdn")

hero_stats = s.get("db", {}).get("hero_stats", {})
if hero_stats:
    dfh = pd.DataFrame([{"hero_id": int(k), **v} for k,v in hero_stats.items()])
    fig2 = px.scatter(dfh, x="pickrate", y="winrate", size="games", hover_name="hero_id",
                      title="Hero pickrate vs winrate")
    fig2.write_html("reports/hero_pick_win_scatter.html", include_plotlyjs="cdn")