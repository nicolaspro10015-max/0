import sqlite3, pandas as pd
conn = sqlite3.connect(r"C:\Users\Dany\Desktop\main1\dota_hist.db")
df = pd.read_sql_query("SELECT * FROM match_features", conn)
df.to_csv(r"C:\Users\Dany\Desktop\main1\data\match_features.csv", index=False)
print("Wrote data\\match_features.csv")
conn.close()