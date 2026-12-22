import pandas as pd
# Electricity: residential, state level, % change Aug 2025 -> Aug 2026
prices = pd.read_csv("https://raw.githubusercontent.com/LEMAITRF/LEMAITRF.github.io/refs/heads/main/electricity_prices_us_by_state_long.csv")
res = prices[(prices["Level"] == "State") & (prices["Sector"] == "Residential")]
wide = res.pivot_table(index="Area", columns="Date", values="Value").reset_index()
wide["price_change_pct"] = (wide["2026/08/01"] - wide["2025/08/01"]) / wide["2025/08/01"]

# Data centres: 2026 count only (single source)
dc = pd.read_csv("https://raw.githubusercontent.com/LEMAITRF/LEMAITRF.github.io/refs/heads/main/data_centres_us_by_state_long.csv")
dc26 = dc[dc["Date"] == "2026/10/01"][["State", "Value"]]
dc26.columns = ["Area", "data_centres"]

# Join, and check for state names that didn't match
merged = wide[["Area", "price_change_pct"]].merge(dc26, on="Area", how="outer", indicator=True)
print(merged[merged["_merge"] != "both"])   # fix any spelling mismatches, then re-run

merged = merged[merged["_merge"] == "both"].drop(columns="_merge")
merged.to_csv("dc_vs_prices.csv", index=False)

# Rank correlation: less sensitive to outliers like Virginia and Hawaii
print(merged[["data_centres", "price_change_pct"]].corr(method="spearman"))

df = pd.read_csv(
    "https://raw.githubusercontent.com/LEMAITRF/LEMAITRF.github.io/refs/heads/main/Graph_replica.csv",
    encoding="utf-8-sig"   # strips the invisible character
)
print(df.columns.tolist())   # should print ['country', 'year', 'value']

df.to_csv("/Users/demulder/Documents/PP434 - Data Visualisation/Graph_replica.csv", index=False)