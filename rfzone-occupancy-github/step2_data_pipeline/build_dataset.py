#!/usr/bin/env python3
"""STEP 2 - data pipeline: data/raw/sheet_*.csv  ->  data/processed/dataset.csv

Merges every sheet CSV (from collect.py or labeler.html), drops unlabeled / CALIBRATING rows,
then adds rolling features over the last W seconds so the model sees short-term trends.

  python3 step2_data_pipeline/build_dataset.py [--win 5]
"""
import argparse, glob, json, os, re, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from csi_features import ROLL, WIN2, baseline_from_df, normalize_df, source_group

root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data"))
PROJ = root                      # the project's own data/ folder: holds baseline.json (empty-room calibration of YOUR sensors)
ap = argparse.ArgumentParser()
ap.add_argument("--win", type=int, default=5, help="rolling window in rows (1 row = 1 s)")
ap.add_argument("--win2", type=int, default=WIN2, help="long rolling window in rows for the _m30/_s30 features (0 = off)")
ap.add_argument("--data", default=root, help="data folder containing raw/ (default: the project's data/)")
ap.add_argument("--zones", default=None, help="zones.json to apply (default: <data>/zones.json if present)")
ap.add_argument("--no-zones", action="store_true", help="keep the labels exactly as recorded")
ap.add_argument("--normalize", action="store_true", help="opt-in: use change-versus-empty-room features (needs an empty-room baseline for your sensors). Default: plain signal features, the model predicts immediately")
ap.add_argument("--baseline", default=os.path.join(PROJ, "baseline.json"), help="empty-room baseline of your sensors (made on the Training page)")
a = ap.parse_args()
root = os.path.abspath(a.data)

files = sorted(glob.glob(f"{root}/raw/sheet_*.csv"))
if not files:
    raise SystemExit("no data/raw/sheet_*.csv found - run step 1 first")
parts = []
for f in files:
    try:
        d = pd.read_csv(f)
    except pd.errors.EmptyDataError:
        continue
    d["session"] = os.path.basename(f)
    parts.append(d)
new = [any(c.startswith("csi_dif") for c in d.columns) for d in parts]
if any(new) and not all(new):          # sheets recorded before the richer features existed cannot be mixed in
    print("skipped (recorded before the richer features existed):", ", ".join(d["session"].iloc[0] for d, n_ in zip(parts, new) if not n_ and len(d)))
    parts = [d for d, n_ in zip(parts, new) if n_]
df = pd.concat(parts, ignore_index=True)
df["label"] = df["label"].astype(str).str.strip()
# zones: relabel every row that has a head-count by the zone it falls into (data/zones.json, edited on the Training page)
zp = a.zones or os.path.join(root, "zones.json")
if os.path.exists(zp) and "people" in df.columns and not a.no_zones:
    Z = json.load(open(zp))["zones"]
    def zone(p):
        n = int(float(p) + 0.5)
        return next((z["name"] for z in Z if z["min"] <= n <= z["max"]), None)
    has = df["people"].notna()
    df["label_raw"] = df["label"]
    df.loc[has, "label"] = df.loc[has, "people"].map(zone).fillna(df.loc[has, "label"])
    print("zones applied:", ", ".join(f"{z['name']} ({z['min']}-{z['max']} people)" for z in Z))
df = df[~df["label"].str.lower().isin(["unlabeled", "calibrating", "nan", ""])]
npk = [c for c in df.columns if c.startswith("n_pkts")]      # n_pkts, or n_pkts_n1, n_pkts_n2 ... (multi-node)
df = df[(df[npk] >= 5).all(axis=1)]                          # drop seconds where any node had too few packets

if "quality" in df.columns:                                  # web recorder marks warm-up / poor seconds quality=0
    df = df[df["quality"] == 1]
# ---- baseline normalisation: signal = change versus the EMPTY room of that data source ----
meta = {"normalized": False}
if a.normalize:
    df["src"] = df["session"].map(source_group)
    nodes = sorted({int(m.group(1)) for c in df.columns if (m := re.match(r"rssi_mean_n(\d+)$", c))})
    kept = []
    for src, g in df.groupby("src", sort=False):
        if src == "own" and os.path.exists(a.baseline):
            base = json.load(open(a.baseline))["nodes"]
            if any(f"n{k}" not in base for k in nodes):
                print("  baseline.json does not cover all sensors: own data skipped"); continue
            print(f"  {src}: baseline from {os.path.relpath(a.baseline)}")
        else:
            e = g[g["people"] == 0] if "people" in g.columns else g.iloc[0:0]
            if len(e) < 20:
                print(f"  {src}: NO empty-room baseline ({len(e)} empty seconds; need 20+): {len(g)} rows skipped. "
                      "Press 'Calibrate empty room' on the Training page.")
                continue
            base = baseline_from_df(e, nodes)
            print(f"  {src}: baseline from {len(e)} empty seconds in the data")
        kept.append(normalize_df(g, base, nodes))
    if not kept:
        raise SystemExit("nothing to train on: no data source has an empty-room baseline")
    df = pd.concat(kept, ignore_index=True)
    meta["normalized"] = True

# rolling windows must not span two labels: number contiguous label blocks inside each session
df = df.copy()
df["block"] = (df["label"] != df.groupby("session")["label"].shift()).cumsum()

feat = []
for _, g in df.groupby(["session", "block"], sort=False):   # roll inside each session+label block only
    g = g.copy()
    for c in [c for c in g.columns if c.startswith(ROLL)]:
        r = g[c].rolling(a.win, min_periods=1)
        g[f"{c}_avg"], g[f"{c}_std"] = r.mean(), r.std().fillna(0)
        if a.win2 > 1:
            r2 = g[c].rolling(a.win2, min_periods=1)
            g[f"{c}_m30"], g[f"{c}_s30"] = r2.mean(), r2.std().fillna(0)
    feat.append(g)
out = pd.concat(feat, ignore_index=True).drop(columns="block")
os.makedirs(f"{root}/processed", exist_ok=True)
out.to_csv(f"{root}/processed/dataset.csv", index=False)
meta["win2"] = a.win2
json.dump(meta, open(f"{root}/processed/meta.json", "w"))
print(f"{len(out)} rows from {len(files)} file(s) -> data/processed/dataset.csv")
print(out["label"].value_counts().to_string())
