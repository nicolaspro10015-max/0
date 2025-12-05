import pandas as pd
df = pd.read_csv(r"data\match_features.csv")
df.to_parquet(r"data\match_features.parquet", index=False)
print("Wrote data\\match_features.parquet")